"""Web research with made-up pages: trust, the shared board, a comparison from wide to narrow, several kinds in one report, and services that fail."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from research_driver import AGENTS, STRONG, Driver, Refused, make_project, question

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import board, comparison, coverage, findings, flow, plan, ranks, ready, remembered, report, review, search, searxng_local, trust, view, web_evidence
from dridh.research import dossier as dossiers
from dridh.state.store import StateStore

ASK = "compare job queues for our orders service, it must run in our own data centre, I will pick one"
PAGES = {
    "https://alphaq.example/docs": "Alpha Queue documentation. Jobs are delivered at least once. Alpha Queue runs on your own servers. A licence costs 1200 USD a year.",
    "https://betaq.example/docs": "Beta Queue documentation. Jobs are delivered exactly once by design. Beta Queue runs on your own servers. A licence costs 900 USD a year.",
    "https://gammaq.example/docs": "Gamma Queue documentation. Gamma Queue is a hosted service and cannot be installed on your own machines at all.",
    "https://blog-one.example/post": "I ran Alpha Queue for two years and it lost no job in all that time, even when servers failed again and again.",
    "https://blog-two.example/post": "Our tests over six months show the same: Alpha Queue kept every job through forty planned failures of its servers.",
    "https://copy.example/post": "I ran Alpha Queue for two years and it lost no job in all that time, even when servers failed again and again.",
}


@pytest.fixture
def info(tmp_path, monkeypatch):
    monkeypatch.setenv("DRIDH_SITE_RANKS", "off")
    monkeypatch.setattr(ready, "jev_ready", lambda workspace: {"ok": True, "detail": "judge answers", "did": ""})
    monkeypatch.setattr(ready, "search_ready", lambda workspace: {"ok": True, "detail": "it answers", "did": ""})
    monkeypatch.setattr(review, "judge", lambda workspace, claims, opener=None: {"answers": {c["finding_id"]: 0.97 for c in claims}, "by": "judge", "detail": ""})
    monkeypatch.setattr(searxng_local, "available", lambda *a, **k: (True, ""))
    monkeypatch.setattr(searxng_local, "resolve", lambda provider, *a, **k: provider)
    asked: dict[str, list[str]] = {"pages": [], "searches": []}

    def read(config, url, *, look_up, fetcher=None):
        asked["pages"].append(url)
        if url not in PAGES:
            raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "The page answered 404.")
        return web_evidence.Page(f"WEB:{url}", PAGES[url], {"url": url, "final_url": url, "title": PAGES[url].split(".")[0], "published": None}, [])

    def run(providers, *, fallback, query, limit=10, filters=None, transport=None):
        asked["searches"].append(query)
        return {"query": query, "provider": "own", "filters": {}, "results": [{"title": u, "url": u, "snippet": ""} for u in PAGES], "fallback_used": False,
                "diagnostics": {"engines_unresponsive": [], "warning": ""}}

    monkeypatch.setattr(web_evidence, "read_page", read)
    monkeypatch.setattr(search, "run", run)
    monkeypatch.setattr(trust, "official", lambda product, package="", get=None, proxy=None: [
        {"url": f"https://{product.split()[0].lower()}q.example", "basis": "wikidata", "name": product}] if product.endswith("Queue") else [])
    remembered_or_new = coverage.weigh

    def always_the_same(connection, workspace, finding):
        kept = remembered_or_new(connection, workspace, finding)
        assert kept == coverage._weigh(connection, workspace, finding), "a remembered result is out of date"
        return kept

    monkeypatch.setattr(coverage, "weigh", always_the_same)
    monkeypatch.setattr(plan, "RULES", 1)  # a research that was planned before the funnel keeps its rules; test_research_funnel.py has the new ones
    made = make_project(tmp_path)
    made_asked[str(made.project_root)] = asked
    return made


made_asked: dict[str, dict[str, list[str]]] = {}
PARTS = {"decide": "I will pick one", "needs": "must run in our own data centre", "rules_out": "must run in our own data centre", "scale": "our orders service",
         "matters": "must run in our own data centre", "limits": "in our own data centre"}
PLAN = {"title": "Which job queue?", "options_are": "A job queue that runs jobs for our service; no mail service", "sources": [{"kind": "web", "why": "the products' own pages"}], "must_haves": ["Runs in our own data centre"],
        "criteria": [{"id": "own", "name": "Runs on our own servers", "weight": 60, "why": "You said it must", "based_on": "must run in our own data centre", "kind": "categorical",
                      "mapping": {"yes": 1, "no": 0}, "definition": "It can be installed", "evidence": "its documentation"},
                     {"id": "cost", "name": "Cost a year", "weight": 40, "why": "The rest is close", "kind": "numeric", "direction": "lower", "unit": "USD", "definition": "Licence for a year",
                      "evidence": "its price page"}],
        "questions": [{"text": "Which job queues are there?", "aspect": "wide", "done_when": "Two searches bring no new name", "serves": "compare job queues"},
                      {"text": "Which run in our data centre?", "aspect": "must", "done_when": "Each is in or out", "serves": "must run in our own data centre", "after": ["Q1"]},
                      {"text": "What do they cost?", "aspect": "deep", "done_when": "Every cell is filled", "serves": "I will pick one", "after": ["Q2"]}]}


def compare(call, task):
    qid = question(task)
    if qid == "Q1":
        call("search", {"query": "job queue"})
        for name in ("Alpha", "Beta", "Gamma"):
            call("candidate", {"name": f"{name} Queue", "url": f"https://{name.lower()}q.example", "line": "A job queue", "found_in": "D-001"})
        assert "Is the list complete?" in str(call("finding", fact("https://alphaq.example/docs", call, "Alpha Queue delivers jobs at least once.", "Jobs are delivered at least once."))["your_question_still_needs"])
        call("search", {"query": "queue software self hosted"})
        call("search", {"query": "background job servers"})
    elif qid == "Q2":
        for name, words, stage in (("Alpha", "Alpha Queue runs on your own servers.", "short"), ("Beta", "Beta Queue runs on your own servers.", "short"),
                                   ("Gamma", "cannot be installed on your own machines at all", "out")):
            made = call("finding", fact(f"https://{name.lower()}q.example/docs", call, f"{name} Queue: {words}", words, f"{name} Queue"))
            assert made["proof"] == "first-hand"
            call("decide", {"name": f"{name} Queue", "stage": stage, "why": "It must run in our own data centre", "finding": made["finding"], **({"misses": "M1"} if stage == "out" else {})})
    else:
        for name, price in (("Alpha", "1200"), ("Beta", "900")):
            if "Your options: " in task["prompt"] and f"Your options: {name} Queue\n" not in task["prompt"]:
                continue  # each looks closely at one option
            made = call("finding", {**fact(f"https://{name.lower()}q.example/docs", call, f"A licence of {name} Queue costs {price} USD a year.", f"A licence costs {price} USD a year.", f"{name} Queue"),
                                    "numbers": [{"value": price, "unit": "USD", "observation": 1}]})
            call("cell", {"option": f"{name} Queue", "criterion": "cost", "value": price, "unit": "USD", "finding": made["finding"]})
            if name == "Alpha":
                call("cell", {"option": "Alpha Queue", "criterion": "since", "value": "2016, by its first release", "finding": made["finding"]})
                left = call("cell", {"option": "Alpha Queue", "criterion": "users", "why": "Its page names nobody"})["left"]
                assert any('Alpha Queue: Who maintains it, and how many (criterion "maintainers")' in item for item in left), left
                call("cell", {"option": "Alpha Queue", "criterion": "maintainers", "value": "one person", "finding": made["finding"]})
                with pytest.raises(Refused, match="Say it in a few words"):
                    call("cell", {"option": "Alpha Queue", "criterion": "maintainers", "value": "x" * 130, "finding": made["finding"]})
            else:
                for what in comparison.ESTABLISHED:
                    call("cell", {"option": f"{name} Queue", "criterion": what, "why": "Not stated"})
            call("cell", {"option": f"{name} Queue", "criterion": "own", "value": "yes", "finding": {"Alpha": "Q2-F1", "Beta": "Q2-F2"}[name]})
    call("done", {"answer": "It is settled."})


def fact(url: str, call, claim: str, words: str, product: str = "Alpha Queue") -> dict:
    call("official", {"product": product})
    return {"claim": claim, "proves": "It counts for the choice", "about": "product", "classification": "VERIFIED", "quotes": [{"source": call("open", {"url": url})["evidence"], "words": words}]}


def begin(info, planned=PLAN, kinds=("comparison",), agents=None, parts=PARTS) -> Driver:
    driver = Driver(info, {**AGENTS, "plan": lambda call, task: call("plan", planned), "investigate": compare, **(agents or {})})
    driver.start(ASK, kinds, parts=parts)
    driver.run()
    driver.answer("start")
    return driver


def folder(info) -> Path:
    return next((Path(info.project_root) / "docs/dridh/research").iterdir())


def store(info) -> StateStore:
    return StateStore(info.state_db, info.workspace_id)


# ------------------------------------------------------------------------------------------------- a comparison


def test_a_comparison_goes_from_every_option_to_the_scores(info):
    driver = begin(info)
    driver.run()
    text, written = (folder(info) / "001-RESEARCH-DOSSIER.md").read_text(), (folder(info) / "002-RESEARCH-REPORT.md").read_text()
    assert "**3 names found**" in text and "Alpha Queue, Beta Queue, Gamma Queue" in text
    review = next(t for t in driver.started if t["title"].endswith("review of Q1"))
    assert "asks only for the names" in review["prompt"], "what each can do is not asked of the list"
    assert "### Every option found (3)" in text and "❌ out" in text and text.count("⭐ short list") == 2
    assert "| Runs on our own servers | 60 | You said it must | Your words: “must run in our own data centre” |" in text
    assert "We found 3 options: 1 ruled out; 2 looked at closely (" in written and "Beta Queue (leads)" in written
    assert "| Cost a year | 1,200 USD" in written and "1200" not in re.findall(r"Beta Queue.*", written)[0]
    assert "official site of Alpha Queue (wikidata)" in written
    assert "**How established each one is.** This gives no points" in written and re.search(r"\| Since when it exists \| 2016, by its first release \S+ \| not known \|", written)
    assert "| Who uses it | not known | not known |" in written and "Who uses it" not in written.split("## Scores")[-1]
    assert len(made_asked[str(info.project_root)]["pages"]) == 3  # each page was fetched once


def test_a_name_the_reviewer_misses_is_added_by_it_and_costs_no_try(info):
    def adds(call, task):
        if question(task) == "Q1":
            assert "add it yourself" in task["prompt"]
            call("candidate", {"name": "Delta Queue", "url": "https://deltaq.example", "line": "A well-known one"})
            with store(info) as opened:
                assert comparison.quiet_searches(opened.read(), "RS-001") == 2, "the count goes on"
        AGENTS["review"](call, task)

    class Stop(Exception):
        pass

    def look(call, task):
        if question(task) != "Q1":
            raise Stop
        compare(call, task)

    driver = begin(info, agents={"review": adds, "investigate": look})
    with pytest.raises(Stop):
        driver.run()
    with store(info) as opened:
        assert flow.tries(opened.read(), "RS-001", "Q1") == 1
        assert "Delta Queue" in [c["name"] for c in comparison.candidates(opened.read(), "RS-001")]


def test_many_options_are_shared_out_and_together_are_one_try(info):
    names = [f"{word} Queue" for word in ("Alpha", *(f"Other{n:02d}" for n in range(1, 20)))]
    shares, chosen = [], []

    def many(call, task):
        qid, prompt = question(task), task["prompt"]
        if qid == "Q1":
            for n, words in enumerate(("job queue", "queue software self hosted", "background job servers")):
                call("search", {"query": words})
                for name in names if n == 0 else ():
                    call("candidate", {"name": name, "url": f"https://alphaq.example/{name[:7]}", "line": "A job queue"})
        elif qid == "Q2" and "Choose the short list" in prompt:
            chosen.append(task["title"])
            call("decide", {"name": "Alpha Queue", "stage": "short", "why": "It fits best", "finding": "Q2-F1"})
        elif qid == "Q2":
            mine = prompt.split("Your options: ")[1].splitlines()[0].split("; ")
            shares.append(mine)
            for name in mine:
                if len(shares) == 1 and name == mine[-1]:  # it forgot one: it hears of its own only
                    early = call("done", {"answer": "Done."})
                    assert early["done"] is False and early["missing"] == [f"Not settled yet: {name}"]
                made = call("finding", fact("https://alphaq.example/docs", call, f"{name} is judged by what this says.", "Alpha Queue runs on your own servers."))
                call("decide", {"name": name, "stage": "in", "why": "It runs on our own servers", "finding": made["finding"]})
        else:
            raise Stop
        call("done", {"answer": f"{len(shares)} shares done."})

    class Stop(Exception):
        pass

    driver = begin(info, agents={"investigate": many})
    with pytest.raises(Stop):
        driver.run()
    assert [len(s) for s in shares] == [10, 10] and sorted(sum(shares, [])) == sorted(names)
    assert chosen == ["RS-001: Q2, try 1"]
    with store(info) as opened:
        assert flow.tries(opened.read(), "RS-001", "Q2") == 1
        judged = [f["finding_id"] for f in review.to_judge(opened.read(), "RS-001", "Q2")]
    assert len(judged) < 20, "only what the short list and the ruled-out ones rest on"


def test_options_with_the_same_score_are_called_a_tie():
    def said(text, second="60.00"):
        scores = {"names": {"a": "Alpha Queue", "b": "Beta Queue"}, "results": [{"option": "a", "total": ["60.00", "60.00"]}, {"option": "b", "total": [second, second]}]}
        return report._ties({"comparison": {"scores": scores}}, [("answer.text", "answer", text)])

    assert "Alpha Queue and Beta Queue have the same score" in said("Take Alpha Queue. Beta Queue is a close second.")[0]
    assert said("Alpha Queue leads by points.") and not said("Alpha Queue leads to fewer duplicates.")
    assert not said("Alpha Queue and Beta Queue tie; the smaller effort speaks for Alpha Queue.") and not said("Another one comes second.")
    assert not said("Beta Queue is a close second.", second="55.00") and not report._ties({}, [])


def crowd(number=250):
    """Many options, as a wide search brings them: a few fit, some are something else, one the person named."""
    return ["Orders Service", *(f"{'Fit' if n % 8 == 1 else 'Mail' if n % 2 == 0 else 'Other'}{n:03d} Queue" for n in range(1, number))]


def sorts(call, task):
    """The Reviewer as a sorter: it marks each page, then takes the first of those that seem to fit best."""
    if "sorting the options" not in task["title"]:
        return AGENTS["second"](call, task)
    assert task["agent"] == "dridh/reviewer" and task["model"] == STRONG
    given, seen = call("sort"), 0
    assert given["the_person_asked"] == ASK
    while "options" in given:
        page = dict(re.findall(r"^(\d+)\. ([^:\n]+):", given["options"], re.M))
        assert len(page) <= 100 and "Runs in our own data centre" in given["must_haves"]
        seen += len(page)
        with pytest.raises(Refused, match="no options with these numbers"):
            call("sort", {"marks": {"9999": 3}})
        given = call("sort", {"marks": {n: 9 if name.startswith("Fit") else 0 if name.startswith("Mail") else 2 for n, name in page.items()}})
    listed = re.findall(r"^(\d+)\. ([^(]+) \(", given["seem_to_fit_best"], re.M)
    assert listed[0][1] == "Orders Service", "what the person named comes first, whatever its mark"
    with pytest.raises(Refused, match="Choose exactly 20"):
        call("sort", {"best": [int(listed[0][0])]})
    assert call("sort", {"best": [int(n) for n, _ in listed if n != listed[0][0]][:20]})["done"] is True


def wide_then(names, must, fits):
    """An Investigator that lists ``names``, and decides the options it is given: in when ``fits`` says so."""
    def looks(call, task):
        if question(task) == "Q1":
            for n, words in enumerate(("job queue", "queue software self hosted", "background job servers")):
                call("search", {"query": words})
                for name in names if n == 0 else ():
                    call("candidate", {"name": name, "url": f"https://alphaq.example/{comparison.key_of(name)}", "line": "What it does"})
        elif question(task) == "Q2" and "Your options: " in task["prompt"]:
            mine = task["prompt"].split("Your options: ")[1].splitlines()[0].split("; ")
            must.append((task["title"], mine))
            made = call("finding", fact("https://alphaq.example/docs", call, ", ".join(mine) + " run on our own servers.", "Alpha Queue runs on your own servers."))
            for name in mine:
                call("decide", {"name": name, "why": "What its own page says", "finding": made["finding"], **({"stage": "in"} if fits(name) else {"stage": "out", "misses": "M1"})})
        else:
            raise Stop
        call("done", {"answer": "Done."})

    return looks


class Stop(Exception):
    pass


def test_of_many_options_only_the_best_twenty_are_looked_into(info):
    names, must = crowd(), []
    driver = begin(info, agents={"investigate": wide_then(names, must, lambda name: True), "second": sorts})
    with pytest.raises(Stop):
        driver.run()
    looked = [name for _, mine in must for name in mine]
    assert [len(mine) for _, mine in must] == [10, 10] and "Orders Service" in looked and sum(n.startswith("Fit") for n in looked) == 19
    assert [t["title"] for t in driver.started].count("RS-001: sorting the options of Q1") == 1
    with store(info) as opened:
        connection = opened.read()
        assert flow.tries(connection, "RS-001", "Q2") == 1
        stages = {c["name"]: c["stage"] for c in comparison.candidates(connection, "RS-001")}
        assert stages["Mail002 Queue"] == "other" and stages["Other003 Queue"] == "later" and "new" not in stages.values()
        shown = dossiers.read(connection, info, "RS-001", "Q2", 1)["content"]
        assert "Options (20 of the 250 found)" in shown and "Mail002" not in shown, "an agent is not given hundreds of names it has nothing to do with"
        assert not comparison.to_sort(connection, "RS-001")
        text = "\n".join(report._every_option({"candidates": comparison.candidates(connection, "RS-001")}))
        counted = report._compared("long_list", {"candidates": comparison.candidates(connection, "RS-001")})[0]
    assert "**Not looked at closely (" in text and "nobody checked" in text and "Other003 Queue" in text and "**Something else (" in text
    assert "| Other003 Queue |" not in text and "not looked into, because others seemed to fit better" in counted


def test_the_next_ten_follow_only_when_too_few_of_the_best_fit(info):
    names, must = crowd(), []
    driver = begin(info, agents={"investigate": wide_then(names, must, lambda name: not name.startswith("Orders") and int(name.split()[0][-3:]) > 150), "second": sorts})
    with pytest.raises(Stop):
        driver.run()
    assert [len(mine) for _, mine in must] == [10, 10, 10] and {title for title, _ in must} == {"RS-001: Q2, try 1"}, "options nobody had yet cost no further try"


def test_checks_of_every_option_that_nobody_began_give_way_to_the_sorting(info, monkeypatch):
    """A research that was at work before an update: 250 options were shared out one by one."""
    names, must = crowd(), []
    real = comparison.to_sort
    monkeypatch.setattr(comparison, "to_sort", lambda connection, session: [])
    look = wide_then(names, must, lambda name: True)

    def until_two(call, task):
        if len(must) == 2:
            raise Stop
        look(call, task)

    driver = begin(info, agents={"investigate": until_two, "second": sorts})
    with pytest.raises(Stop):
        driver.run()
    monkeypatch.setattr(comparison, "to_sort", real)
    driver.agents["investigate"], driver.owner = look, "window-2"
    with store(info) as opened, opened.transaction() as connection:
        connection.execute("UPDATE research_task SET seen_at='2000-01-01T00:00:00+00:00' WHERE state='RUNNING'")
    already = [name for _, mine in must for name in mine]
    with pytest.raises(Stop):
        driver.run()
    more = [name for _, mine in must[2:] for name in mine]
    assert len(must) <= 4 and not set(more) & set(already), "what was decided stays, and only the rest of the best is looked into"
    with store(info) as opened:
        connection = opened.read()
        assert connection.execute("SELECT COUNT(*) FROM research_task WHERE state='CANCELLED' AND result='the options are sorted first'").fetchone()[0] > 15
        assert flow.tries(connection, "RS-001", "Q2") == 1


def test_sorting_that_comes_to_no_end_is_ended_by_the_marks(info):
    names, must = crowd(130), []

    def gives_up(call, task):
        if "sorting" not in task["title"]:
            return AGENTS["second"](call, task)
        page = re.findall(r"^(\d+)\. ([^:\n]+):", call("sort").get("options", ""), re.M)
        if len(page) == 100:
            call("sort", {"marks": {n: 9 if name.startswith("Fit") else 0 for n, name in page}})

    driver = begin(info, agents={"investigate": wide_then(names, must, lambda name: True), "second": gives_up})
    with pytest.raises(Stop):
        for _ in range(12):
            driver.step()
            with store(info) as opened, opened.transaction() as connection:
                connection.execute("UPDATE research_task SET not_before=NULL")
    looked = [name for _, mine in must for name in mine]
    assert len(looked) == 20 and sum(n.startswith("Fit") for n in looked) >= 12 and "Orders Service" in looked


def test_a_correction_goes_first_and_no_question_takes_every_agent(info, monkeypatch):
    driver = begin(info)
    monkeypatch.setattr(flow, "advance", lambda *a: None)
    with store(info) as opened, opened.transaction() as connection:
        waits = [flow.add(connection, "RS-001", "investigate", question=q) for q in ("Q2", "Q2", "Q2", "Q2", "Q3")]
        judge = flow.add(connection, "RS-001", "review", question="Q3")
        small = flow.add(connection, "RS-001", "investigate", question="Q1", told=flow.CORRECT + "say it right")
    given = driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"]
    assert [t["task"] for t in given] == [small, judge, waits[0], waits[1]]
    with store(info) as opened, opened.transaction() as connection:
        connection.execute("UPDATE research_task SET state='DONE' WHERE id IN (?, ?)", (small, judge))
    given = driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"]
    assert [t["task"] for t in given] == [waits[2], waits[4]], "the fourth agent is for the other question"
    with store(info) as opened, opened.transaction() as connection:
        connection.execute("UPDATE research_task SET state='DONE' WHERE id=?", (waits[4],))
    given = driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"]
    assert waits[3] in [t["task"] for t in given], "when nobody else waits it may have them all"


def test_the_short_list_stays_short_and_the_reviewer_knows_it(info):
    names, refused = [f"Alpha{n} Queue" for n in range(1, 8)], []

    def many(call, task):
        if question(task) == "Q1":
            for n, words in enumerate(("job queue", "queue software self hosted", "background job servers")):
                call("search", {"query": words})
                for name in names if n == 0 else ():
                    call("candidate", {"name": name, "url": "https://alphaq.example/docs", "line": "A job queue"})
        elif not refused:
            made = call("finding", fact("https://alphaq.example/docs", call, " and ".join(names) + " run on our own servers.", "Alpha Queue runs on your own servers."))
            for name in names[:5]:
                call("decide", {"name": name, "stage": "short", "why": "It fits", "finding": made["finding"]})
            with pytest.raises(Refused, match="short list is full"):
                call("decide", {"name": names[5], "stage": "short", "why": "It fits too", "finding": made["finding"]})
            refused.append(True)
            call("decide", {"name": names[0], "stage": "in", "why": "It fits less well", "finding": made["finding"]})
            call("decide", {"name": names[5], "stage": "short", "why": "It fits better", "finding": made["finding"]})
            call("decide", {"name": names[6], "stage": "in", "why": "It fits less well", "finding": made["finding"]})
        call("done", {"answer": "Done."})

    class Stop(Exception):
        pass

    def reviews(call, task):
        if question(task) == "Q2":
            assert "short on purpose" in task["prompt"]
            raise Stop
        AGENTS["review"](call, task)

    with pytest.raises(Stop):
        begin(info, agents={"investigate": many, "review": reviews}).run()


def test_an_option_goes_out_only_for_a_must_have_it_was_shown_to_miss(info):
    refused = []

    def lazy(call, task):
        if question(task) == "Q2" and not refused:
            made = call("finding", fact("https://alphaq.example/docs", call, "Alpha Queue runs on your own servers.", "Alpha Queue runs on your own servers."))
            for given in ({"why": "Not in the list, not evaluated", "misses": "M1", "finding": made["finding"]}, {"why": "There are enough", "finding": made["finding"]},
                          {"why": "It cannot run in our own data centre", "misses": "M1", "finding": made["finding"]}):
                with pytest.raises(Refused) as no:
                    call("decide", {"name": "Gamma Queue", "stage": "out", **given})
                refused.append(str(no.value))
        if question(task) == "Q1":
            return compare(call, task)
        call("done", {"answer": "Not settled."})

    class Written(Exception):
        pass

    def write(call, task):
        raise Written

    with pytest.raises(Written):  # nothing on the short list, and the research still reaches its report
        begin(info, agents={"investigate": lazy, "write": write}).run()
    assert "none met every must-have" in (folder(info) / "001-RESEARCH-DOSSIER.md").read_text()
    assert "not looked into yet" in refused[0] and "only for a must-have that it misses" in refused[1] and "says nothing about Gamma Queue" in refused[2]


def test_weights_need_a_reason_and_the_persons_words_when_they_claim_them(info):
    seen = []

    def poor(call, task):
        bad = {**PLAN, "criteria": [{**PLAN["criteria"][0], "based_on": "judgement"}, {**PLAN["criteria"][1], "weight": 30, "based_on": "cost matters most"}]}
        if not seen:
            with pytest.raises(Refused) as refused:
                call("plan", bad)
            seen.append(str(refused.value))
        call("plan", PLAN)

    begin(info, agents={"plan": poor})
    assert "make 90, not 100" in seen[0] and "the person's own words for it" in seen[0]


def test_several_kinds_give_one_report_with_one_answer(info):
    planned = {**PLAN, "questions": [*({**q, "kind": "comparison"} for q in PLAN["questions"]),
                                  *({"text": f"About {a}?", "kind": "feasibility", "aspect": a, "done_when": f"{a} is known", "needs": [f"the {a}"], "serves": "I will pick one"} for a in ("conditions", "effort", "risks", "test"))]}

    def look(call, task):
        if question(task) in ("Q1", "Q2", "Q3"):
            compare(call, task)
            return
        call("finding", fact("https://alphaq.example/docs", call, f"Alpha Queue runs on your own servers ({question(task)}).", "Alpha Queue runs on your own servers."))
        call("done", {"answer": "It is known."})

    driver = begin(info, planned, ("feasibility", "comparison"), {"investigate": look}, PARTS | dict.fromkeys(("works", "by_when", "means"), "I will pick one"))
    driver.run()
    written = (folder(info) / "002-RESEARCH-REPORT.md").read_text()
    heads = re.findall(r"^## (.*)$", written, re.M)
    assert written.count("## In short") == 1 and heads.index("Feasibility study") < heads.index("Comparison") < heads.index("How it fits together")


# ------------------------------------------------------------------------------------------------- trust


def judged(info, url: str, about: str, facts: list | None = None) -> dict:
    with store(info) as opened, opened.transaction() as connection:
        if facts:
            trust.learn(connection, trust.site_of(url), facts)
        return trust.judge(connection, {"type": "WEB", "source": {"final_url": url}}, about)


def test_the_owner_is_right_about_its_product_and_not_about_how_good_it_is(info):
    known = [{"fact": "official", "value": "Alpha Queue", "basis": "wikidata"}, {"fact": "rank", "value": 912345, "basis": "majestic"}]
    assert judged(info, "https://alphaq.example/docs", "product", known) | {"site": ""} == {"level": "high", "why": "official site of Alpha Queue (wikidata)", "first_hand": True, "site": ""}
    assert judged(info, "https://alphaq.example/docs", "quality")["level"] == "low"


def test_a_famous_site_proves_nothing_and_a_new_or_paid_one_is_low(info):
    assert judged(info, "https://reddit.com/r/x", "product", [{"fact": "rank", "value": 48, "basis": "majestic"}])["level"] == "low"
    assert judged(info, "https://reddit.com/r/x", "opinion")["level"] == "medium"
    famous = judged(info, "https://news.example/a", "product", [{"fact": "rank", "value": 5, "basis": "majestic"}])
    assert famous["first_hand"] is False and famous["level"] == "medium"
    assert "very new" in judged(info, "https://fresh.example", "product", [{"fact": "age", "value": trust.utc_now()[:10], "basis": "rdap"}])["why"]
    with store(info) as opened, opened.transaction() as connection:
        assert trust.judge(connection, {"type": "WEB", "source": {"final_url": "https://x.example", "sponsored": "affiliate link"}}, "quality")["level"] == "low"


def test_a_lookalike_of_an_official_site_is_named(info):
    judged(info, "https://alphaqueue.example", "product", [{"fact": "official", "value": "Alpha Queue", "basis": "wikidata"}])
    assert "looks like alphaqueue.example" in judged(info, "https://alphaqueve.example", "product")["why"]


def test_opening_a_site_again_changes_nothing_but_a_confirmation_does(info):
    with store(info) as opened, opened.transaction() as connection:
        before = trust.record(connection, "a.example")
        for _ in range(5):
            trust.judge(connection, {"type": "WEB", "source": {"final_url": "https://a.example/x"}}, "product")
        assert trust.record(connection, "a.example") == before == {"confirmed": 0, "wrong": 0}
        for _ in range(2):
            trust.judged(connection, "a.example", 1, "another source says the same", "RS-001:Q1-F1")
        assert trust.record(connection, "a.example") == {"confirmed": 1, "wrong": 0}


def test_an_owner_from_a_directory_never_replaces_the_one_on_the_legal_page(info):
    with store(info) as opened, opened.transaction() as connection:
        trust.learn(connection, "a.example", [{"fact": "owner", "value": "Now Ltd", "basis": "its own legal page"}])
        trust.learn(connection, "a.example", [{"fact": "owner", "value": "Former Ltd", "basis": "directory"}])
        assert trust.owner(connection, "a.example") == "Now Ltd"
        trust.learn(connection, "b.example", [{"fact": "owner", "value": "Former Ltd", "basis": "directory"}])
        assert trust.owner(connection, "b.example") is None


def test_copies_count_once_and_two_owners_are_needed(info):
    seen = {}

    def look(call, task):
        if question(task) != "Q1" or seen:
            compare(call, task) if question(task) == "Q1" else call("done", {"answer": "No."})
            return
        first, other, copy = (call("open", {"url": f"https://{h}.example/post"})["evidence"] for h in ("blog-one", "blog-two", "copy"))
        claim = {"claim": "Alpha Queue lost no job.", "proves": "It is reliable", "about": "quality", "classification": "CORROBORATED"}
        one = {"source": first, "words": "it lost no job in all that time, even when servers failed again and again."}
        assert "copied_from" in call("finding", {**claim, "claim": "Alpha Queue never lost a job.", "quotes": [one, {**one, "source": copy}]})["kept_as"]
        two = {"source": other, "words": "Alpha Queue kept every job through forty planned failures of its servers."}
        assert "not established who is behind" in call("finding", {**claim, "claim": "Alpha Queue kept each job.", "quotes": [one, two]})["kept_as"]
        seen["one"] = call("finding", {**claim, "classification": "VERIFIED", "quotes": [one]})
        seen["both"] = call("finding", {**claim, "claim": "Alpha Queue kept all jobs.", "classification": "VERIFIED", "quotes": [one, two]})
        call("done", {"answer": "It seems so."})

    begin(info, agents={"investigate": look}).step()
    assert seen["one"]["proof"] == "weak" and "independent" in seen["one"]["needs"] and seen["both"]["proof"] == "weak"


def test_a_claim_without_its_words_on_the_page_is_refused(info):
    seen = []

    def look(call, task):
        if question(task) == "Q1" and not seen:
            source = call("open", {"url": "https://alphaq.example/docs"})["evidence"]
            body = {"claim": "Alpha Queue is fast.", "proves": "It is quick", "about": "product", "classification": "VERIFIED"}
            for quotes, why in (([], "No claim without a quote"), ([{"source": source, "words": "Alpha Queue is the fastest queue."}], "not in")):
                with pytest.raises(Refused, match=why):
                    call("finding", {**body, "quotes": quotes})
            seen.append(call("finding", {**body, "claim": "Delivery is at least once.", "quotes": [{"source": source, "words": "Jobs are  delivered\nat least once."}]}))
        call("done", {"answer": "No."})

    begin(info, agents={"investigate": look}).step()
    assert seen[0]["finding"] == "Q1-F1"


def test_outside_services_get_only_names_and_may_all_be_silent(monkeypatch):
    monkeypatch.setattr(ranks, "rank", lambda domain: None)
    asked = []

    def silent(url):
        asked.append(url)

    found = {f["fact"]: f["value"] for f in trust.look_up("https://docs.shop.example/private/path?token=abc", silent)}
    assert found == {"rank": "not known", "age": "not known"}
    assert trust.official("Alpha Queue", "npm/alphaq", silent) == []
    assert asked and not any(part in url for url in asked for part in ("private", "token", "docs."))


# ------------------------------------------------------------------------------------------------- the board


def test_a_page_that_fits_another_question_is_passed_on_once(info):
    words = "The retry of a job uses the same identifier, so a duplicate job is noticed by the receiver when the identifier repeats."
    paragraph, share = board.best_paragraph("Nothing here.\n" + words, "Does a duplicate job keep the same identifier on a retry?")
    assert paragraph == words and share >= 0.5
    assert board.best_paragraph("Our cookies help us to improve this site for all of our many readers here.", "Does a duplicate job keep its identifier?") == ("", 0.0)
    begin(info)
    with store(info) as opened, opened.transaction() as connection:
        assert board.tell(connection, "RS-001", question="Q3", source="EV-001", words="See the price", said_by="the Investigator of Q1")
        assert not board.tell(connection, "RS-001", question="Q3", source="EV-001", words="again", said_by="Dridh")
        assert [t["source"] for t in board.tips(connection, "RS-001", "Q3")] == ["EV-001"] and board.tips(connection, "RS-001", "Q3") == []


# ------------------------------------------------------------------------------------------------- services


def test_a_search_that_fails_is_restarted_waited_for_and_costs_no_try(info, monkeypatch):
    stopped, broken = [], [True]
    works = search.run

    def flaky(*args, **kwargs):
        if broken[0]:
            raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "The search service does not answer.")
        return works(*args, **kwargs)

    monkeypatch.setattr(search, "run", flaky)
    monkeypatch.setattr(searxng_local, "stop", lambda *a, **k: stopped.append(1))

    def look(call, task):
        if broken[0]:
            with pytest.raises(Refused, match="does not work now"):
                call("search", {"query": "job queue"})
            assert "taken up again" in call("done", {"answer": "Nothing yet.", "waits_for": "search"})["next"]
            return
        compare(call, task)

    driver = begin(info, agents={"investigate": look})
    driver.step()
    assert stopped and driver.step() == []
    broken[0] = False
    with store(info) as opened, opened.transaction() as connection:
        connection.execute("UPDATE research_task SET not_before=NULL")
    driver.run()
    with store(info) as opened:
        assert {r[0] for r in opened.read().execute("SELECT attempt FROM research_task WHERE role='investigate'")} == {1}
    assert "Search: The search service does not answer." in (folder(info) / "002-RESEARCH-REPORT.md").read_text()


def test_waiting_for_a_service_that_works_is_refused(info):
    seen = []

    def look(call, task):
        if not seen:
            with pytest.raises(Refused, match="worked when it was last used"):
                call("done", {"answer": "Later.", "waits_for": "search"})
            seen.append(1)
        call("done", {"answer": "No."})

    begin(info, agents={"investigate": look}).step()
    assert seen


def test_a_plan_with_the_browser_is_refused_until_a_page_was_opened_with_it(info):
    seen = []

    def plan(call, task):
        if not seen:
            with pytest.raises(Refused, match="Try the browser before"):
                call("plan", {**PLAN, "sources": [{"kind": "browser", "why": "a page behind a login"}]})
            seen.append(1)
        call("plan", PLAN)

    begin(info, agents={"plan": plan})
    assert seen


def test_the_browser_is_connected_again_three_times_then_the_person_is_told(info):
    begin(info)
    with store(info) as opened, opened.transaction() as connection:
        assert [ready.browser_failed(connection, "RS-001", "closed")["reconnect"] for _ in range(4)] == [True, True, True, False]
        assert "open your browser" in ready.lines(connection, "RS-001")[-1]
        ready.browser_worked(connection, "RS-001")
        assert ready.browser_failed(connection, "RS-001", "closed")["reconnect"] is True


def test_old_prices_are_not_recent_enough(info, monkeypatch):
    begin(info).run()
    with store(info) as opened, opened.transaction() as connection:
        connection.execute("DROP TRIGGER IF EXISTS research_evidence_revision_no_update")
        connection.execute("UPDATE research_evidence_revision SET source_json=json_set(source_json, '$.published', '2019-01-01')")
        monkeypatch.setattr(remembered, "_results", {})  # a saved page never changes; this one was changed by hand
        finding = next(f for f in coverage.findings.list_findings(connection, "RS-001") if f["finding_id"] == "Q3-F1")
        assert coverage.weigh(connection, info, finding)["old"] == "2019-01-01"
        assert "Something newer" in coverage.checks(connection, info, "RS-001", "Q3")["missing"][0]


# ------------------------------------------------------------------------------------------------- a report is not lost to one mistake


def written(info):
    with store(info) as kept:
        return report.latest(kept.read(), "RS-001")


def test_only_what_changes_is_sent_again(info):
    seen = []

    def writes(call, task):
        kept = {}

        def first(operation, payload=None):
            if operation == "report.write":
                kept.update(payload["synthesis"])
                return None
            return call(operation, payload)

        AGENTS["write"](first, task)
        right = kept["answer"]["text"]
        with pytest.raises(Refused, match="not among the records") as refused:
            call("report.write", {"synthesis": {**kept, "answer": {**kept["answer"], "text": "It fits [Q9-F9]."}}})
        assert "Send only what you change" in str(refused.value)
        seen.append(kept["title"])
        call("report.write", {"answer": {"text": right}})  # beside `synthesis`: taken as meant

    begin(info, agents={"write": writes}).run()
    assert seen and written(info)["revision"] == 1


def test_a_field_no_report_has_is_named_once_and_never_stands_in_the_way(info):
    """A stray field was kept with the text, and nothing the writer sent could take it away: the report was never written."""
    seen = []

    def writes(call, task):
        kept = {}

        def first(operation, payload=None):
            if operation == "report.write":
                kept.update(payload["synthesis"])
                return None
            return call(operation, payload)

        AGENTS["write"](first, task)
        actions = [{**kept["actions"][0], "stray": "x"}]
        with pytest.raises(Refused, match="disagree: not a field") as refused:
            call("report.write", {"synthesis": {**kept, "disagree": "stray", "actions": actions, "parts": {**kept["parts"], "nosuch.part": {"paragraphs": ["x"]}}}})
        assert "nosuch.part: not a part" in str(refused.value) and "stray" in str(refused.value) and "sent as null is removed" in str(refused.value)
        seen.append(call("report.write", {"synthesis": {"title": kept["title"]}})["revision"])

    begin(info, agents={"write": writes}).run()
    assert seen == [1] and written(info)["revision"] == 1


def test_an_option_is_judged_in_one_place_only(info):
    """Two tables judged the same options and said different things; the writer could change only one of them."""
    seen = []

    def writes(call, task):
        def with_all(operation, payload=None):
            if operation == "report.write":
                with store(info) as kept:
                    listed = comparison.candidates(kept.read(), "RS-001")
                short, others = [c["name"] for c in listed if c["stage"] == "short"], [c["name"] for c in listed if c["stage"] != "short"]
                assert short and others
                every = [{"id": n, "verdict": "unknown", "facts": ""} for n in (*short, *others)]
                with pytest.raises(Refused, match="options: only what was looked at closely") as refused:
                    call(operation, {"synthesis": {**payload["synthesis"], "options": every}})
                assert all(n in str(refused.value) for n in others)
                seen.append(True)
                return call(operation, {"synthesis": {"options": every[:len(short)]}})
            return call(operation, payload)

        AGENTS["write"](with_all, task)

    begin(info, agents={"write": writes}).run()
    assert seen and written(info)["revision"] == 1


def test_a_report_that_is_only_hard_to_read_comes_back_three_times_at_most(info):
    refused = []

    def writes(call, task):
        def long(operation, payload=None):
            if operation == "report.write":
                answer = payload["synthesis"]["answer"]
                payload["synthesis"]["answer"] = {**answer, "text": answer["text"].rstrip(".") + ", and" + " so on" * 30 + "."}
                for _ in range(3):
                    with pytest.raises(Refused, match="right, but hard to read") as error:
                        call(operation, payload)
                    refused.append(str(error.value))
            return call(operation, payload)

        AGENTS["write"](long, task)

    begin(info, agents={"write": writes}).run()
    assert len(refused) == 3 and "a sentence of" in refused[0] and written(info)["revision"] == 1


def test_a_field_sent_as_null_is_removed(info):
    begin(info)
    task = {"session_id": "RS-001", "id": 99}
    report.keep_draft(info, task, {"title": "T", "together": {"text": "One.", "disagree": "Two."}, "risks": []})
    with store(info) as kept:
        out = report.whole(kept.read(), info, task, {"synthesis": {"together": {"disagree": None}, "risks": None}})["synthesis"]
    assert out == {"title": "T", "together": {"text": "One."}}


def test_what_was_weighed_is_weighed_again_only_when_something_changed(info, monkeypatch):
    begin(info).run()
    counted, real = [], coverage._weigh
    monkeypatch.setattr(coverage, "_weigh", lambda c, w, f: (counted.append(f["finding_id"]), real(c, w, f))[1])
    monkeypatch.setattr(coverage, "weigh", lambda c, w, f: remembered.weighed(c, f, lambda: coverage._weigh(c, w, f)))

    def weigh_all():
        counted.clear()
        with store(info) as kept:
            for f in findings.list_findings(kept.read(), "RS-001"):
                coverage.weigh(kept.read(), info, f)
        return sorted(set(counted))

    def change(do):
        with store(info) as kept, kept.transaction() as connection:
            do(connection)

    weigh_all()
    assert weigh_all() == [], "nothing changed, in a new connection"
    with store(info) as kept:
        every = findings.list_findings(kept.read(), "RS-001")
        first = every[0]
        site = coverage._weigh(kept.read(), info, first)["sources"][0]["site"]
    change(lambda c: review._verdict(c, "RS-001", first["finding_id"], "reviewer", False, None, "not so", ""))
    assert weigh_all() == [first["finding_id"]], "one verdict: one finding"
    change(lambda c: comparison.add_candidate(c, "RS-001", name="Zeta Mailer", url="https://zeta.example", line="Another one", found_in="", actor="agent:x"))
    assert weigh_all() == [], "a new option that no claim names changes nothing"
    word = first["claim"].split()[0]
    change(lambda c: comparison.add_candidate(c, "RS-001", name=f"{word} (Zz)", url="https://zz.example", line="Another one", found_in="", actor="agent:x"))
    assert first["finding_id"] in weigh_all(), "one that it names does"
    change(lambda c: trust.learn(c, site, [{"fact": "sponsored", "value": "yes", "basis": "page"}]))
    again = weigh_all()
    assert first["finding_id"] in again and len(again) < len(every), "only the findings from that site"
    try:
        with store(info) as kept, kept.transaction() as connection:
            review._verdict(connection, "RS-001", first["finding_id"], "reviewer", True, None, "undone", "")
            assert coverage.weigh(connection, info, first)["judged"] == "proven"
            raise RuntimeError("undone")
    except RuntimeError:
        pass
    with store(info) as kept:
        assert coverage.weigh(kept.read(), info, first)["judged"] == "doubted", "an undone transaction is not remembered"


def test_what_rested_on_a_withdrawn_finding_is_open_again_and_the_report_is_written(info):
    class Stop(Exception):
        pass

    def writes(call, task):
        with store(info) as kept, kept.transaction() as connection:
            used = next(c for c in comparison.cells(connection, "RS-001").values() if c["finding"])["finding"]
            findings.withdraw_finding(connection, session_id="RS-001", finding_id=used, reason="wrong page", actor="agent:dridh/reviewer")
            assert used not in {c["finding"] for c in [*comparison.cells(connection, "RS-001").values(), *comparison.candidates(connection, "RS-001")]}
        AGENTS["write"](call, task)
        raise Stop  # with a try left, the question is looked into again

    with pytest.raises(Stop):
        begin(info, agents={"write": writes}).run()
    assert written(info)["revision"] == 1


def test_a_mark_without_its_record_does_not_stop_the_report():
    dossier = {"findings": [], "calculations": [], "evidence": []}
    assert report._numbered("It fits[^Q3-F17].", dossier, {}) == "It fits.\n"


def test_a_fault_in_dridh_is_said_to_the_person(info, monkeypatch):
    class Stop(Exception):
        pass

    def writes(call, task):
        monkeypatch.setattr(report, "compose", lambda *a, **k: {}["gone"])
        with pytest.raises(Refused, match="fault in Dridh"):
            AGENTS["write"](call, task)
        raise Stop

    with pytest.raises(Stop):
        begin(info, agents={"write": writes}).run()
    with store(info) as kept:
        assert "a fault in Dridh stops it (research.report.write: KeyError" in view.summary(kept.read(), info, "RS-001")["says"]


def test_not_seen_on_one_page_does_not_rule_an_option_out(info):
    class Stop(Exception):
        pass

    def hasty(call, task):
        if question(task) != "Q2":
            return compare(call, task)
        made = call("finding", fact("https://alphaq.example/docs", call, "Alpha Queue runs on our own servers.", "Alpha Queue runs on your own servers."))
        out = {"name": "Alpha Queue", "stage": "out", "why": "Our own data centre is not documented in its README", "misses": "M1", "finding": made["finding"]}
        call("search", {"query": "Alpha Queue alternatives"})
        with pytest.raises(Refused, match="does not show that Alpha Queue lacks it"):
            call("decide", out)
        call("search", {"query": "Alpha Queue install in own data centre"})
        assert call("decide", out)["stage"] == "out"
        raise Stop

    with pytest.raises(Stop):
        begin(info, agents={"investigate": hasty}).run()


def test_a_name_found_later_does_not_open_a_finished_list_again(info):
    class Stop(Exception):
        pass

    def later(call, task):
        if question(task) != "Q2":
            return compare(call, task)
        with store(info) as kept, kept.transaction() as connection:
            before = flow.standing(connection, info, "RS-001")["Q1"]
            comparison.add_candidate(connection, "RS-001", name="Delta Queue", url="https://delta.example", actor="agent:dridh/investigator")
            assert flow.standing(connection, info, "RS-001")["Q1"]["state"] == before["state"] and before["checks_ok"]
            assert flow.standing(connection, info, "RS-001")["Q1"]["checks_ok"]
        raise Stop

    with pytest.raises(Stop):
        begin(info, agents={"investigate": later}).run()


def test_many_quotes_are_weighed_in_a_moment(info, monkeypatch):
    """Every pair of sources once, and only until it is enough: all combinations of sixteen took longer than an agent waits."""
    asked = []
    monkeypatch.setattr(trust, "same_origin", lambda connection, a, b: (asked.append((a, b)), (None, "not known"))[1])
    sources = [{"site": f"site{n % 20}.example", "key": (f"EV-{n:03}", 1)} for n in range(60)]
    assert coverage._apart(None, sources) == (1, 3) and len(asked) <= 3
    assert coverage._apart(None, sources[:1] * 9) == (1, 1), "nine quotes of one page are one source"
    asked.clear()
    monkeypatch.setattr(trust, "same_origin", lambda connection, a, b: (asked.append((a, b)), (True, "copied"))[1])
    assert coverage._apart(None, sources) == (1, 1) and len(asked) == 20 * 19 / 2
    apart = {("EV-000", "EV-002"): False}
    monkeypatch.setattr(trust, "same_origin", lambda connection, a, b: (apart.get(tuple(sorted((a[0], b[0]))), True), ""))
    assert coverage._apart(None, sources[:3])[0] == 2
