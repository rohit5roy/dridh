"""The rules of now: few questions, two searches for a fact, one review of several questions, and a second try only for what the decision needs."""

from __future__ import annotations

import re

import pytest
from integration.test_research_funnel import PARTS as FUNNEL_PARTS
from integration.test_research_funnel import PLAN, TECH, Stop, begin, by_page, collect, shop, stages, store, world  # noqa: F401 - world is a fixture
from research_driver import AGENTS, CODE_PLAN, Driver, Refused, look_in_code, make_project, pass_all, question, questions_of, sorts_all, write_report

from dridh.research import flow, plan, ready, review, trust
from dridh.research import question as questions

LONG = """# Our queue

can our queue send the same job twice? need to know if we fix it or replace it

## 1. Sending

Look at what happens when a send fails.

## 2. Tests

Which cases do our tests leave out?

## 3. Restart

What is lost when the process stops?

## 4. Deliverables

The report must include a summary and a risk list.

### 4.1 Verdict

End with one of FIX or REPLACE, and say why.

## 5. Evidence rules

Every price has a link and a date.
"""
PARTS = {"decide": "need to know if we fix it or replace it", "area": "our queue", "change": "fix it or replace it", "limits": "need to know"}
TECH_PARTS = {"decide": "I will pick one", "use": "our orders service", "fits": "our orders service", "runs": "our own data centre", "limits": "in our own data centre"}
REPORT = [{"part": "4. Deliverables", "as": "content"}, {"part": "5. Evidence rules", "as": "rule"}]


@pytest.fixture
def info(tmp_path, monkeypatch):
    monkeypatch.setattr(ready, "jev_ready", lambda workspace: {"ok": True, "detail": "judge answers", "did": ""})
    monkeypatch.setattr(review, "judge", lambda workspace, claims, opener=None: {"answers": {c["finding_id"]: 0.97 for c in claims}, "by": "judge", "detail": ""})
    return make_project(tmp_path)


def start(info, **agents) -> Driver:
    driver = Driver(info, {**AGENTS, **agents})
    driver.bridge("research.start", {"kinds": ["codebase"], "person_messages": ["hello", LONG], "parts": PARTS}, agent="dridh/coordinator", session="ses_chat")
    return driver


def planned(**more) -> dict:
    asked = [{**q, "serves": ["can our queue send the same job twice?", "Look at what happens when a send fails."] if n == 0 else "Which cases do our tests leave out?" if n == 1 else "What is lost when the process stops?"}
             for n, q in enumerate(CODE_PLAN["questions"])]
    return {**CODE_PLAN, "questions": asked, "for_report": REPORT, **more}


def body(info) -> dict:
    from dridh.state.store import StateStore

    with StateStore(info.state_db, info.workspace_id) as opened:
        return plan.current(opened.read(), "RS-001")


# ------------------------------------------------------------------------------------------------ the plan


def test_a_plan_is_small_and_what_the_report_must_have_is_no_question(info):
    refused = []

    def planning(call, task):
        one = CODE_PLAN["questions"][0]
        for asked, more in ((26, {}), (16, {})):
            with pytest.raises(Refused) as wrong:
                call("plan", planned(questions=[*planned()["questions"], *({**one, "text": f"What about line {n}?", "serves": "our queue"} for n in range(asked - 5))], **more))
            refused.append(str(wrong.value))
        for text in ("Does the final report include all deliverables?", "Does every important finding have a link?", "How current is this research?"):
            with pytest.raises(Refused, match="asks about the research itself.*under for_report"):
                call("plan", planned(questions=[*planned()["questions"], {**one, "text": text, "serves": "Every price has a link and a date."}]))
        with pytest.raises(Refused, match=r"for_report\[1\].part"):
            call("plan", planned(for_report=[{"part": "A nice chapter"}]))
        assert call("plan", planned())["plan"] == 1, "every heading is served or goes into the report, also the smaller one under it"

    driver = start(info, plan=planning)
    driver.run()
    assert "26, and at most 25" in refused[0] and "10 to 15 are normal" in refused[1] and "why_so_many" in refused[1]
    detail = driver.waiting()["detail"]
    assert "Looks into 5 questions" in detail and "Goes straight into the report" in detail and "- 4. Deliverables" in detail and "not covered" not in detail


def test_headings_copied_with_their_marks_and_what_a_comparison_does_not_ask(info):
    """A real plan had three questions, headings with "##" that Dridh did not recognise, and each rule twice."""
    heard = []

    def planning(call, task):
        first = {**CODE_PLAN["questions"][0], "serves": "## 1. Sending"}
        given = {**CODE_PLAN, "questions": [first, *({**q, "serves": "our queue"} for q in CODE_PLAN["questions"][1:])],
                 "for_report": [{"part": "## 4. Deliverables"}, {"part": "The report must include a summary and a risk list."}, {"part": "## 5. Evidence rules", "as": "rule"}, {"part": "# Our queue", "as": "background"}]}
        heard.append(call("plan", given))
        heard.append(call("plan", given))
        given["questions"].append({"text": "What is lost on a restart, and which cases are not tested?", "aspect": "asked", "done_when": "Both are listed", "needs": ["what is lost"],
                                   "serves": ["What is lost when the process stops?", "Which cases do our tests leave out?"]})
        heard.append(call("plan", given))

    driver = start(info, plan=planning)
    driver.run()
    assert heard[0]["not_planned"] == heard[1]["not_planned"] == ["3. Restart"], "the title of the request stands only for itself"
    assert "the plan has 5, and 10 to 15 are normal" in heard[0]["next"] and heard[2]["plan"] == 1
    assert body(info)["for_report"] == [{"part": "4. Deliverables", "as": "content"}, {"part": "5. Evidence rules", "as": "rule"}, {"part": "Our queue", "as": "background"}]
    assert "Our queue\n" not in driver.waiting()["detail"].split("Goes straight into the report")[1].split("\n\n")[0]


def test_build_versus_buy_includes_the_comparison():
    """A real plan collected, checked and scored the options twice, once for each kind."""
    assert questions.kinds_of(["comparison", "build_vs_buy", "market"]) == ["market", "build_vs_buy"]


def test_ordinary_questions_about_the_world_are_not_taken_for_questions_about_the_report():
    for fine in ("What does the annual report of the vendor say about revenue?", "How large is the market?", "Which research studies measure it?", "What do users say about each queue?", "Is the claim of 99.9% true?"):
        assert questions.about_the_report(fine) == "", fine


def test_a_change_touches_only_what_was_asked_for(info):
    def planning(call, task):
        if "cost" not in task["prompt"]:
            call("plan", planned())
            return
        call("plan", {"change": {"questions": [{"id": "Q2", "done_when": "We know the three cases"}, {"text": "What does it cost to run?", "aspect": "docs", "done_when": "A number a month",
                                                                                                       "needs": ["the cost a month"], "serves": "our queue"}], "remove": ["Q4"]}})

    driver = start(info, plan=planning)
    driver.run()
    before = body(info)
    driver.answer("change", "Add what it costs, and leave out Q4")
    driver.run()
    after = body(info)
    assert [q["text"] for q in after["questions"]] == [*[q["text"] for q in before["questions"] if q["id"] != "Q4"], "What does it cost to run?"]
    assert after["questions"][1]["done_when"] == "We know the three cases" and after["questions"][0] == before["questions"][0]
    assert all(after[k] == before[k] for k in ("title", "sources", "assumptions", "for_report")) and after["revision"] == 2


def test_the_report_has_what_the_person_asked_it_to_have_and_the_reviewer_checks_each_part(info):
    heard, rounds_of = [], []

    def writes(call, task):
        given = call("report.context")
        heard.append(given["asked_of_the_report"])
        if len(heard) == 1:
            with pytest.raises(Refused, match="asked: the person asks the report itself for these.*4. Deliverables"):
                write_report(call, task)
        call("report.write", {"synthesis": {"asked": [{"part": "4. Deliverables", "text": "We recommend to FIX it, because the retry is the only cause [Q1-F1]."}]}})

    def reads(call, task):
        rounds_of.append(task["prompt"])
        assert [a["part"] for a in call("report.read")["asked_of_the_report"]] == ["4. Deliverables", "5. Evidence rules"]
        understood = {"asked": "Whether a job can be sent twice", "why": "To fix or replace the queue", "found": "Yes, on a retry", "do": "Check the id"}
        with pytest.raises(Refused, match="Not said yet: 4. Deliverables; 5. Evidence rules"):
            call("report.review", {"understood": understood, "concerns": []})
        call("report.review", {"understood": understood, "concerns": [], "asked": [{"part": "4. Deliverables", "done": len(rounds_of) > 1, "missing": "The risk list is not there"},
                                                                                    {"part": "5. Evidence rules", "done": True}]})

    driver = start(info, plan=lambda call, task: call("plan", planned()), write=writes, **{"review-report": reads})
    driver.run()
    driver.answer("start")
    driver.run()
    assert "End with one of FIX or REPLACE" in heard[0][0]["their_words"], "with everything under the heading"
    assert len(rounds_of) == 2 and "The risk list is not there" in rounds_of[1]
    text = next((info.project_root / "docs/dridh/research").rglob("002-RESEARCH-REPORT.md")).read_text()
    assert "## What you asked the report to say" in text and "### 4. Deliverables" in text and driver.waiting()["kind"] == "research.report"


# ------------------------------------------------------------------------------------------------ searching


def test_two_searches_for_a_fact_and_only_the_result_itself(world):  # noqa: F811
    own = "https://alphaq.example"
    world.pages.update({f"{own}/home": "Alpha Queue. It retries failed jobs.", f"{own}/docs": "More about it."})
    world.found = lambda query: [f"{own}/home"]
    seen = []

    def looks(call, task):
        if question(task) != "Q1" or seen:
            raise Stop
        given = call("search", {"query": "alpha queue retry failed jobs", "need": "N1"})
        first = call("open", {"result": f"{given['discovery_id']}#1"})
        assert first["pages_left"].startswith("No more pages")
        with pytest.raises(Refused, match="only the search result itself is read"):
            call("open", {"url": f"{own}/docs"})
        assert any("N2, what it costs a year: 0 of 2 searches" in m for m in call("done", {"answer": "It does."})["missing"]), "it is not given up unsearched"
        for words in ("alpha queue licence price", "what alpha queue costs"):
            call("search", {"query": words, "need": "N2"})
        with pytest.raises(Refused, match="2 searches for N2 are done, the most for one fact"):
            call("search", {"query": "alpha queue cost per year", "need": "N2"})
        call("search", {"query": "alpha queue retries jobs again", "need": "N1"})
        with pytest.raises(Refused, match="4 searches are done, the most for this step"):
            call("search", {"query": "something else about queues"})
        call("done", {"answer": "It does.", "missing": "The price"})
        if call("done", {"answer": "It does.", "missing": "The price"}):
            seen.append(True)

    with pytest.raises((Stop, Refused)):
        begin(world, TECH, ("technology",), {"investigate": looks}, TECH_PARTS).run()
    with store(world) as opened:
        assert flow.tries(opened.read(), "RS-001", "Q1") == 1


# ------------------------------------------------------------------------------------------------ settling


def test_several_questions_are_reviewed_together_once_and_only_what_matters_gets_a_second_try(info):
    """Q1: only said wrongly. Q2: needed for the decision. Q3: a gap that changes nothing."""
    looks, reviews, challenges = [], [], []

    def looks_in_code(call, task):
        looks.append((question(task), task["prompt"]))
        if question(task) == "Q3" or question(task) == "Q2" and "try 1" in task["title"]:
            call("done", {"answer": "Nothing was found.", "missing": "It"})
            call("done", {"answer": "Nothing was found.", "missing": "It"})
        elif "correction" in task["title"]:
            call("done", {"answer": "Yes. A retry sends the same job again."})
        else:
            look_in_code(call, task)

    def judges(call, task):
        reviews.append(task)
        if question(task) == "the whole":
            found = re.findall(r"Q\d+-F\d+", task["prompt"])
            claims = [{"finding": f, "proven": True, "why": "The line does it"} for f in found]
            assert claims and "one to 3 facts the whole answer rests on" in str(call("review", {"claims": claims, "concerns": []})["left"])
            call("review", {"claims": [], "concerns": [], "against": [{"question": q, "what": f"A check before it is sent, for {q}"} for q in ("Q1", "Q2", "Q4", "Q5")][:3]})
            return
        ids = re.findall(r"Q\d+-F\d+", task["prompt"])
        call("review", {"claims": [{"finding": i, "proven": True, "why": "The line does it"} for i in ids], "concerns": [
            {"place": "Q1", "what": "Say that it is the same job", "why": "They asked exactly that", "needs": "wording"},
            {"place": "Q2", "what": "Find where the retry is called", "why": "It decides between fix and replace", "needs": "evidence"}]})

    def against(call, task):
        challenges.append(task["title"])
        with pytest.raises(Refused, match="The research is at its end"):  # in a real run one more question here cost ten minutes
            call("question", {"text": "Is there another queue?", "done_when": "We know", "serves": "our queue", "needs": ["its name"]})
        AGENTS["challenge"](call, task)

    driver = start(info, plan=lambda call, task: call("plan", planned()), investigate=looks_in_code, review=judges, challenge=against,
                   write=lambda call, task: _with_part(call, task), **{"review-report": _good})
    driver.run()
    driver.answer("start")
    driver.run()
    assert [questions_of(r) for r in reviews] == [["Q1", "Q2", "Q3", "Q4", "Q5"], []], "five together, once; then the whole"
    assert "Q3" in reviews[0]["prompt"] and "Nothing was found; is that important for the decision?" in reviews[0]["prompt"]
    counted = {q: sum(name == q for name, _ in looks) for q in ("Q1", "Q2", "Q3", "Q4", "Q5")}
    assert counted == {"Q1": 2, "Q2": 2, "Q3": 1, "Q4": 1, "Q5": 1}
    assert len(challenges) == 1 and "Q1 and Q2 and Q4" in challenges[0], "one single doc-level challenge agent handles all counter-evidence items together"
    assert "This is try 2 of 2" in next(p for q, p in reversed(looks) if q == "Q2") and "Find where the retry is called" in next(p for q, p in reversed(looks) if q == "Q2")
    from dridh.state.store import StateStore

    with StateStore(info.state_db, info.workspace_id) as opened:
        now = flow.standing(opened.read(), info, "RS-001")
    assert {q: item["state"] for q, item in now.items()} == {"Q1": "proven", "Q2": "proven", "Q3": "unable", "Q4": "proven", "Q5": "proven"}
    assert driver.waiting()["kind"] == "research.report"


def _with_part(call, task):
    with pytest.raises(Refused):
        write_report(call, task)
    call("report.write", {"synthesis": {"asked": [{"part": "4. Deliverables", "text": "We recommend to FIX it, because the retry is the cause [Q1-F1]."}]}})


def _good(call, task):
    call("report.read")
    call("report.review", {"understood": {"asked": "Whether a job can be sent twice", "why": "To fix or replace the queue", "found": "Yes, on a retry", "do": "Check the id"}, "concerns": [],
                           "asked": [{"part": p["part"], "done": True} for p in REPORT]})


def test_a_research_ends_even_when_nothing_is_ever_found(info):
    looks = []

    def nothing(call, task):
        looks.append(question(task))
        call("done", {"answer": "Nothing was found.", "missing": "All of it"})
        call("done", {"answer": "Nothing was found.", "missing": "All of it"})

    def never_content(call, task):
        call("review", {"claims": [], "concerns": [{"place": q, "what": "Find it all the same", "why": "They need it to decide", "needs": "evidence"} for q in questions_of(task) or ["Q1"]]})

    driver = start(info, plan=lambda call, task: call("plan", planned(for_report=[*REPORT])), investigate=nothing, review=never_content, write=lambda call, task: (_ for _ in ()).throw(Stop()))
    driver.run()
    driver.answer("start")
    with pytest.raises(Stop):
        driver.run()
    assert all(looks.count(q) == 2 for q in ("Q1", "Q2", "Q3", "Q4", "Q5"))


# ------------------------------------------------------------------------------------------------ a whole comparison


def test_a_comparison_goes_through_the_funnel_with_one_review_of_the_finalists(world, monkeypatch):  # noqa: F811
    names, order, reviewed = shop(world, good=16, wrong=6), [], []
    monkeypatch.setattr(trust, "official", lambda product, package="", get=None, proxy=None: [{"url": f"https://{product.lower()}.example", "basis": "wikidata", "name": product}])
    for name in names:
        world.pages[f"https://{name.lower()}.example/price"] = f"{name}: a licence costs 90 USD a year."

    def fact(call, name, need, words, page=""):
        call("official", {"product": name})
        source = call("open", {"url": f"https://{name.lower()}.example{page}"})["evidence"]
        return call("finding", {"claim": f"{name}: {words}", "proves": "It counts", "about": "product", "classification": "VERIFIED", "need": need, **({"option": name} if need == "M1" else {}),
                                "quotes": [{"source": source, "words": words}]})["finding"]

    def looks(call, task):
        qid = question(task)
        order.append(qid)
        if qid == "Q1":
            collect(call, names[1:])
            assert call("candidate", {"name": names[0], "url": f"https://{names[0].lower()}.example", "line": "A job queue", "found_in": "the comparison I read"})["new"], "Dridh knows the last search itself"
            for words in ("another word for queues", "background work for services"):
                call("search", {"query": words})
            assert call("done", {"answer": "They are listed."})["done"] is True, "that the names are still judged is not its work"
        elif qid == "Q2":
            assert "no cells, no scores" in task["prompt"]
            with pytest.raises(Refused, match="no short list yet"):
                call("cell", {"option": names[0], "criterion": "cost", "why": "Not stated"})
            mine = task["prompt"].split("Your options: ")[1].splitlines()[0].split("; ")
            assert len(mine) == 10, "single agent handles all 10 options in one try"
            world.pages[f"https://github.com/maker/{mine[0].lower()}"] = f"{mine[0]} keeps jobs."
            assert call("open", {"url": f"https://github.com/maker/{mine[0].lower()}"})["evidence"], "its repository is its own page"
            for name in mine:
                for must, words in (("M1", "It runs on your own servers."), ("M2", "It retries failed jobs.")):
                    call("decide", {"name": name, "stage": "meets", "meets": must, "why": words, "finding": fact(call, name, must, words)})
            # Choose the short list in the same single try (no extra agent spawned)
            left = [n for n, stage in stages(world).items() if stage == "in"]
            for name in left[:3]:
                with store(world) as opened:
                    kept = opened.read().execute("SELECT id FROM research_finding WHERE question='Q2' AND claim LIKE ?", (f"{name}:%",)).fetchone()[0]
                call("decide", {"name": name, "stage": "short", "why": "It fits best", "finding": kept})
            call("done", {"answer": "All are decided and three finalists chosen."})
        else:
            mine = task["prompt"].split("Your options: ")[1].splitlines()[0].split("; ")
            assert len(mine) == 3, "single agent handles all 3 finalists in one try"
            assert "- cost (Cost a year): a number in USD" in task["prompt"]
            for name in mine:
                kept = fact(call, name, "cost", "a licence costs 90 USD a year.", "/price")
                for criterion in ("cost", *(c["id"] for c in PLAN["criteria"] if c["id"] != "cost")):
                    call("cell", {"option": name, "criterion": criterion, "value": "90", "finding": kept} if criterion == "cost" else {"option": name, "criterion": criterion, "why": "Not stated"})
                for what in ("since", "maintainers", "users"):
                    assert call("cell", {"option": name, "criterion": what, "value": "?", "why": "Not stated"})["state"] == "MISSING"
            assert "Dridh calculates the scores" in call("done", {"answer": f"{mine[0]} has a weighted score of 92/100."})["next"]
            call("done", {"answer": "The values are filled in."})

    def judges(call, task):
        reviewed.append(question(task))
        pass_all(call, task)

    driver = begin(world, PLAN, agents={"investigate": looks, "second": lambda call, task: sorts_all(call, task, by_page) if "sorting" in task["title"] else AGENTS["second"](call, task), "review": judges})
    driver.run()
    found = list(stages(world).values())
    assert (found.count("short"), found.count("later"), found.count("other")) == (3, 6, 6)
    assert reviewed == ["Q2 and Q3", "the whole"], "nothing is reviewed before there is something to choose from"
    assert order == ["Q1", "Q2", "Q3"], "strictly one agent per question per try: no parallel shares"
    assert driver.waiting()["kind"] == "research.report", driver.roles()


def test_the_options_come_before_other_questions(world):  # noqa: F811
    """On the laptop the question that collects the options was number 61 of 74, and a question about the options was reviewed before there was one."""
    also = [{"text": f"What about {a}?", "kind": "technology", "aspect": a, "done_when": "It is known", "serves": "I will pick one", "needs": ["it"]} for a in ("claims", "tests", "fit", "limits", "upkeep", "others")]
    both = {**PLAN, "questions": [*also, *({**q, "kind": "comparison", "after": []} for q in PLAN["questions"])]}
    driver = begin(world, both, ("comparison", "technology"), parts={**TECH_PARTS, **FUNNEL_PARTS})
    first = driver.hook("research_next", "dridh/coordinator", owner="w")["start"]
    assert question(first[0]) == "Q7" and not {question(t) for t in first} & {"Q8", "Q9"} and all(Driver.role(t) == "investigate" for t in first)
