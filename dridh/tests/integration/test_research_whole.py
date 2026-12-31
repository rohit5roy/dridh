"""A research from the person's question to the report they approve, driven as OpenCode drives it (tests/e2e/research_driver.py)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from research_driver import AGENTS, ASK, CODE_PLAN, SMALL, STRONG, Driver, Refused, look_in_code, make_project, pass_all, question

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import flow, plan, ready, review, sessions
from dridh.research import question as questions
from dridh.state.store import StateStore


@pytest.fixture
def info(tmp_path, monkeypatch):
    monkeypatch.setenv("DRIDH_SITE_RANKS", "off")
    monkeypatch.setattr(ready, "jev_ready", lambda workspace: {"ok": True, "detail": "judge answers", "did": ""})
    monkeypatch.setattr(review, "judge", lambda workspace, claims, opener=None: {"answers": {c["finding_id"]: 0.97 for c in claims}, "by": "judge", "detail": ""})
    return make_project(tmp_path)


JUDGE = review.judge  # the real one; the fixture replaces it
COMPLETE = {"decide": "if we fix it or replace it", "area": "our queue", "change": "fix it or replace it", "limits": "need to know"}


@pytest.fixture
def planned_before(monkeypatch):
    """A research planned before the rounds: each question is reviewed by itself and has three tries. test_research_rounds.py has the rules of now."""
    monkeypatch.setattr(plan, "RULES", plan.FUNNEL)


def begin(info, agents=None, **more) -> Driver:
    driver = Driver(info, {**AGENTS, **(agents or {})})
    assert driver.start(parts=COMPLETE, **more)["state"] == "PLANNING"
    driver.run()
    assert driver.waiting()["kind"] == "research.start"
    driver.answer("start")
    return driver


def rows(info, sql: str, *values) -> list[dict]:
    with StateStore(info.state_db, info.workspace_id) as store:
        return [dict(r) for r in store.read().execute(sql, values)]


def dossier(info) -> str:
    return next((Path(info.project_root) / "docs/dridh/research").glob("*/001-RESEARCH-DOSSIER.md")).read_text()


def report_text(info) -> str:
    return next((Path(info.project_root) / "docs/dridh/research").glob("*/002-RESEARCH-REPORT.md")).read_text()


# ------------------------------------------------------------------------------------------------- the question


def test_the_question_is_kept_exactly_as_the_person_typed_it(info):
    typed = "can our queue   send the same JOB twice??\n need to know if we fix it or replace it, thx"
    driver = Driver(info, AGENTS)
    driver.start("can our queue send the same job twice??", person_messages=["hi", typed], parts={})
    assert rows(info, "SELECT words FROM research_words WHERE part='question'") == [{"words": typed}]
    assert "\n".join("> " + line for line in typed.splitlines()) in dossier(info)


def test_an_agent_can_neither_reword_the_question_nor_answer_for_the_person(info):
    driver = Driver(info, AGENTS)
    with pytest.raises(Refused, match="your|not yours"):
        driver.start("Investigate the idempotency of the job queue", person_messages=[ASK])
    with pytest.raises(Refused, match="not the person's words"):
        driver.start(parts={"limits": "It must stay within the current stack"})
    assert rows(info, "SELECT * FROM research_session") == []
    with pytest.raises(Refused, match="not the person's words"):
        driver.start(parts=COMPLETE | {"limits": "none at all"})


def test_a_complete_question_asks_nothing(info):
    driver = Driver(info, AGENTS)
    assert driver.start(parts=COMPLETE) ["missing"] == []
    assert driver.waiting() is None


@pytest.mark.parametrize("kind", list(questions.KINDS))
def test_each_kind_asks_only_for_what_is_missing_one_at_a_time(info, kind):
    driver = Driver(info, AGENTS)
    needed = [p for p in questions.parts_of([kind]) if not p.optional]
    driver.start(kinds=(kind,), parts={"decide": "if we fix it or replace it"}, suggestions={needed[1].key: ["Yes", "No"]})
    asked = []
    while (now := driver.waiting()) and now["kind"] == "research.question":
        asked.append(now["title"])
        assert [a["value"] for a in now["answers"]][-2:] == ["own", "unknown"]
        driver.answer("suggested-1" if len(asked) == 1 else "unknown")
    assert asked == [p.asks for p in needed if p.key != "decide"]
    said = rows(info, "SELECT part, words, known FROM research_words ORDER BY id")
    assert {"part": needed[1].key, "words": "Yes", "known": 1} in said and all(r["words"] == "" for r in said if not r["known"])
    assert rows(info, "SELECT state FROM research_session") == [{"state": "PLANNING"}]


def test_several_kinds_ask_a_shared_part_once_and_run_in_the_order_they_help(info):
    kinds = questions.kinds_of(["feasibility", "market", "competitive"])
    assert kinds == ["market", "competitive", "feasibility"]
    parts = [p.key for p in questions.parts_of(kinds)]
    assert parts.count("place") == 1 and parts[0] == "decide" and parts[-1] == "known"


def test_an_answer_in_the_chat_counts_like_one_on_the_form(info):
    driver = Driver(info, AGENTS)
    driver.start(parts={k: v for k, v in COMPLETE.items() if k != "area"})
    say = {"session_id": "RS-001", "part": "area", "words": "the retry"}
    with pytest.raises(Refused, match="not the person's words"):
        driver.bridge("research.answer", {**say, "person_messages": ["something else"]}, agent="dridh/coordinator", session="ses_chat")
    done = driver.bridge("research.answer", {**say, "person_messages": ["I mean the retry of it"]}, agent="dridh/coordinator", session="ses_chat")
    assert done["state"] == "PLANNING" and driver.waiting() is None


def test_the_same_message_is_one_research_until_the_person_stopped_it(info):
    driver = Driver(info, AGENTS)
    assert driver.start(parts={})["session_id"] == "RS-001"
    again = driver.start(parts=COMPLETE, new=True)  # a model that calls it twice: what it points at now is added
    assert again["created"] is False and again["session_id"] == "RS-001" and again["state"] == "PLANNING"
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.move(connection, "RS-001", "PAUSED", "human:Sam", allowed=("PLANNING",))
    stopped = driver.start(parts=COMPLETE)
    assert stopped["created"] is False and stopped["stopped"] is True and "begin again from the start" in stopped["next"]
    assert driver.start(parts=COMPLETE, new=True)["session_id"] == "RS-002", "the person stopped the first one and wants it from the start"
    assert driver.start(parts=COMPLETE, new=True)["session_id"] == "RS-002", "and a second call does not make a third"
    assert {r["id"]: r["state"] for r in rows(info, "SELECT id, state FROM research_session")} == {"RS-001": "PAUSED", "RS-002": "PLANNING"}


def test_another_question_needs_a_yes(info):
    driver = Driver(info, AGENTS)
    driver.start(parts=COMPLETE)
    other = "is our queue fast enough? we decide next week"
    assert driver.start(other, parts={})["open"][0]["session_id"] == "RS-001"
    assert driver.start(other, parts={}, new=True)["session_id"] == "RS-002"
    driver.start("which queue is best? we want to pick one", parts={}, new=True)
    waiting = driver.bridge("approval.pending", {})["decisions"]
    assert [d["subject"] for d in waiting if d["kind"] == "research.question"] == ["RS-002"]


# ------------------------------------------------------------------------------------------------- the whole way


def test_from_the_question_to_the_approved_report(info):
    driver = begin(info)
    driver.run()
    now = driver.waiting()
    assert now["kind"] == "research.report" and [a["value"] for a in now["answers"]] == ["read-report", "approve", "text", "facts"]
    text = dossier(info)
    assert text.count("✅ Enough evidence") == 5 and "| Q1-F1 |" in text and "“return deliver(job)”" in text and "🟢 our own code" in text
    written = report_text(info)
    heads = re.findall(r"^## (.*)$", written, re.M)
    assert heads[:2] == ["Contents", "In short"]
    assert heads[-5:] == ["What we were asked, and why", "How we looked", "What we found, question by question", "Sources, and how far to trust them", "Models and cost"]
    assert heads.index("In short") < heads.index("What to do next") < heads.index("What we found, question by question")
    assert ASK in written and not re.search(r"Q\d-F\d|EV-\d|CAL-\d", written.split("\n---\n")[0])
    assert driver.answer("approve")["report"]["decision"] == "APPROVED"
    assert driver.waiting() is None and driver.step() == []
    assert rows(info, "SELECT state FROM research_session") == [{"state": "APPROVED"}]


def test_nobody_is_asked_between_the_start_and_the_report(info):
    driver = begin(info)
    while driver.step():
        now = driver.waiting()
        assert now is None or now["kind"] == "research.report"


def test_each_agent_runs_on_its_own_model_and_any_other_is_blocked(info):
    driver = begin(info)
    driver.run()
    used = {(t["role"], t["model"]) for t in rows(info, "SELECT role, model FROM research_task")}
    assert used == {("plan", STRONG), ("investigate", SMALL), ("challenge", SMALL), ("review", STRONG), ("write", STRONG), ("review-report", STRONG)}
    driver.answer("approve")
    driver = Driver(info, AGENTS)
    driver.start("can our queue send the same job twice?? need to know if we fix it or replace it, again", parts=COMPLETE, new=True)
    driver.run()
    driver.answer("start")
    task = driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"][0]
    driver.hook("research_began", task["agent"], "ses_x", task=task["task"])
    blocked = driver.hook("model", task["agent"], "ses_x", model=STRONG)
    assert blocked["allowed"] is False and SMALL in blocked["message"] and "nothing was sent" in blocked["message"]
    assert driver.hook("model", task["agent"], "ses_x", model=SMALL)["allowed"] is True
    assert driver.hook("model", "dridh/investigator", "ses_unknown", model=SMALL)["allowed"] is False


# ------------------------------------------------------------------------------------------------- tries, parallel, crashes


def nothing_found(call, task):
    call("note", {"kind": "dead_end", "text": f"Looked in place {task['title']}"})
    call("done", {"answer": "There is no answer yet.", "missing": "Any proof"})


@pytest.mark.usefixtures("planned_before")
def test_a_question_without_an_answer_ends_after_three_tries_and_the_rest_goes_on(info):
    def look(call, task):
        (nothing_found if question(task) == "Q3" else look_in_code)(call, task)

    driver = begin(info, {"investigate": look})
    driver.run()
    tries = rows(info, "SELECT attempt, size FROM research_task WHERE question='Q3' AND role='investigate' ORDER BY id")
    assert tries == [{"attempt": 1, "size": "small"}, {"attempt": 2, "size": "small"}, {"attempt": 3, "size": "strong"}]
    assert "⛔ Unable to find an answer" in dossier(info) and dossier(info).count("✅ Enough evidence") == 4
    written = report_text(info)
    assert "We were unable to find an answer in 3 tries. Where we looked:" in written and "## What we could not find, and who could tell" in written
    assert driver.waiting()["kind"] == "research.report"


def test_an_agent_that_stops_too_early_hears_once_what_is_missing(info):
    heard = []

    def early(call, task):
        if question(task) != "Q1" or heard:
            return look_in_code(call, task)
        heard.append(call("done", {"answer": "Yes."}))
        look_in_code(call, task)

    begin(info, {"investigate": early}).run()
    assert heard[0]["done"] is False and "nothing is recorded yet" in heard[0]["missing"][0]
    assert rows(info, "SELECT attempt FROM research_task WHERE question='Q1' AND role='investigate'") == [{"attempt": 1}], "the same try went on"


@pytest.mark.usefixtures("planned_before")
def test_the_next_try_is_told_what_is_missing(info):
    driver = begin(info, {"investigate": nothing_found})
    driver.run()
    second = next(t for t in driver.started if "Q1, try 2" in t["title"])
    assert "try 2 of 3" in second["prompt"] and "Everything: nothing is recorded yet" in second["prompt"]


def test_at_most_three_work_at_the_same_time_and_two_windows_share_the_work(info):
    driver = begin(info)
    first = driver.hook("research_next", "dridh/coordinator", owner="window-1")
    second = driver.hook("research_next", "dridh/coordinator", owner="window-2")
    assert len(first["start"]) == 4 and second["start"] == [] and second["working"] == 4 and second["waiting"] == 1
    assert len({t["title"] for t in first["start"]}) == 4


def test_a_provider_with_too_many_requests_gets_fewer_agents_and_the_person_reads_why(info):
    from dridh.research import view

    driver = begin(info)
    given = driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"]
    for n, task in enumerate(given):
        driver.hook("research_began", task["agent"], f"ses_{n}", task=task["task"])
    assert len(given) == 4
    asked = driver.hook("research_next", "dridh/coordinator", owner="window-1", busy=[{"chat": "ses_0", "why": "Rate limit exceeded."}])
    assert asked["progress"] == [{"chat": "ses_chat", "line": "Dridh · RS-001 · 0 of 5 questions looked into, 0 settled · agents: 6 used"}]
    with StateStore(info.state_db, info.workspace_id) as store:
        assert view.summary(store.read(), info, "RS-001")["says"] == "the provider says: Rate limit exceeded. It goes on by itself"

    def end(n):
        driver.hook("research_ended", given[n]["agent"], f"ses_{n}", outcome="failed", detail="gone")
        with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
            connection.execute("UPDATE research_task SET not_before=NULL")

    end(1)
    assert driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"] == [], "three are at work, one fewer than four"
    end(2)
    assert len(driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"]) == 1, "one refusal does not stop the others"


def test_a_fault_in_dridh_is_said_and_the_other_research_goes_on(info, monkeypatch):
    from dridh.research import view

    driver = begin(info)
    given = driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"]
    monkeypatch.setattr(flow, "advance", lambda *a: 1 / 0)
    assert "start" in driver.hook("research_next", "dridh/coordinator", owner="window-1") and given
    with StateStore(info.state_db, info.workspace_id) as store:
        assert "a fault in Dridh stops it (ZeroDivisionError" in view.summary(store.read(), info, "RS-001")["says"]


@pytest.mark.usefixtures("planned_before")
def test_what_was_found_is_judged_before_more_is_looked_for(info):
    driver = begin(info)
    first = driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"]
    assert [question(t) for t in first] == ["Q1", "Q2", "Q3", "Q4"]
    for n, task in enumerate(first):
        driver.hook("research_began", task["agent"], f"ses_{n}", task=task["task"])
        look_in_code(lambda op, payload=None, n=n, task=task: driver.bridge(f"research.{op}", payload or {}, agent=task["agent"], session=f"ses_{n}"), task)
    assert [t["title"] for t in driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"]] == [f"RS-001: review of Q{n}" for n in (1, 2, 3, 4)]


def test_an_answer_that_tells_about_the_work_is_asked_for_again_once(info):
    said = []

    def talks(call, task):
        if question(task) == "Q1" and not said:
            said.append(call("done", {"answer": "The Reviewer note is resolved."}))
            assert said[0]["done"] is False and "Reviewer note" in said[0]["next"]
        look_in_code(call, task)

    begin(info, agents={"investigate": talks}).run()
    assert said and "Reviewer note is resolved" not in dossier(info)


def test_nobody_starts_while_the_disk_is_full_and_the_person_is_told(info, monkeypatch):
    from dridh.research import view

    driver = begin(info)
    real = flow.shutil.disk_usage
    monkeypatch.setattr(flow.shutil, "disk_usage", lambda place: real(place)._replace(free=1_000_000))
    full = driver.hook("research_next", "dridh/coordinator", owner="window-1")
    assert full["start"] == [] and full["waiting"] and "disk is almost full" in full["progress"][0]["line"]
    with StateStore(info.state_db, info.workspace_id) as store:
        assert "disk is almost full" in view.summary(store.read(), info, "RS-001")["says"]
    monkeypatch.setattr(flow.shutil, "disk_usage", real)
    assert driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"], "it goes on by itself"


def test_a_crash_or_a_failed_request_never_uses_up_a_try(info):
    driver = begin(info)
    given = driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"]
    driver.hook("research_began", given[0]["agent"], "ses_a", task=given[0]["task"])
    put_back = driver.hook("research_ended", given[0]["agent"], "ses_a", outcome="failed", detail="429 too many requests")
    assert put_back["waits"] >= 20
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:  # the other two lost their OpenCode
        connection.execute("UPDATE research_task SET seen_at='2020-01-01T00:00:00+00:00', not_before=NULL WHERE state IN ('RUNNING','READY')")
    driver.owner = "window-2"
    driver.run()
    assert {t["attempt"] for t in rows(info, "SELECT attempt FROM research_task WHERE role='investigate'")} == {1}
    assert driver.waiting()["kind"] == "research.report"


def test_an_agent_that_stops_without_finishing_is_asked_to_go_on_twice(info):
    seen = []

    def lazy(call, task):
        seen.append(task["task"])

    driver = begin(info, {"investigate": lazy})
    driver.step()
    assert len(seen) == 12 and all(seen.count(task) == 3 for task in set(seen))
    assert {r["state"] for r in rows(info, "SELECT state FROM research_task WHERE role='investigate' AND attempt=1 LIMIT 3")} == {"DONE"}


def test_stop_interrupts_and_resume_goes_on_with_the_same_try(info, monkeypatch):
    driver = begin(info)
    given = driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"]
    driver.hook("research_began", given[0]["agent"], "ses_a", task=given[0]["task"])
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.stop(connection, "RS-001", "human:Sam")
    assert driver.hook("research_next", "dridh/coordinator", owner="window-1") == {"start": [], "interrupt": ["ses_a"], "running": [], "working": 0, "waiting": 0, "progress": [], "asks": False}
    with pytest.raises(Refused, match="ended"):
        driver.bridge("research.dossier", {}, agent="dridh/investigator", session="ses_a")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.resume(connection, "RS-001", "human:Sam")
    driver.run()
    assert {t["attempt"] for t in rows(info, "SELECT attempt FROM research_task WHERE role='investigate' AND state='DONE'")} == {1}


def test_the_report_can_be_asked_for_at_any_time(info):
    driver = begin(info, {"investigate": nothing_found})
    driver.step()
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.write_up(connection, "RS-001", "human:Sam")
    before = len(driver.started)
    driver.run()
    assert driver.roles()[before:] == ["write", "review-report"]
    assert "⛔ Unable to find an answer" in report_text(info)


# ------------------------------------------------------------------------------------------------- the reviewer


@pytest.mark.usefixtures("planned_before")
def test_what_the_reviewer_doubts_goes_back_and_what_speaks_against_is_looked_for(info):
    seen = {}

    def strict(call, task):
        qid = question(task)
        if qid == "Q2" and qid not in seen:
            seen[qid] = True
            call("review", {"claims": [{"finding": "Q2-F1", "proven": True, "why": "The line says so"}], "against": "An id that is checked",
                            "concerns": [{"what": "Say who calls the retry", "why": "The answer depends on how often it runs"}]})
            return
        pass_all(call, task)

    def more(call, task):
        if "try 2" in task["title"]:
            assert "Say who calls the retry" in task["prompt"]
            call("finding", {"claim": "The job is sent again without a check.", "proves": "Every retry duplicates", "about": "code", "classification": "VERIFIED",
                             "quotes": [{"source": "EV-001", "words": "def retry(job):"}]})
            call("done", {"answer": "Yes, each time."})
        else:
            look_in_code(call, task)

    driver = begin(info, {"review": strict, "investigate": more})
    driver.run()
    assert [r["attempt"] for r in rows(info, "SELECT attempt FROM research_task WHERE question='Q2' AND role='investigate'")] == [1, 2]
    challenge = next(t for t in driver.started if t["title"].endswith("against Q1"))
    assert "A check of the job before it is sent" in challenge["prompt"]
    assert rows(info, "SELECT COUNT(*) AS n FROM research_concern WHERE solved_by IS NULL") == [{"n": 0}]


@pytest.mark.usefixtures("planned_before")
def test_a_review_that_leaves_something_out_is_refused_with_everything_it_lacks(info):
    problems = []

    def vague(call, task):
        if not problems and question(task) != "the whole":
            with pytest.raises(Refused) as refused:
                call("review", {"claims": [], "concerns": [{"what": "Better", "why": "Hm"}]})
            problems.append(str(refused.value))
        pass_all(call, task)

    begin(info, {"review": vague}).run()
    assert all(part in problems[0] for part in ("say whether its words prove it", "against:", "exactly what has to change", "why it matters"))


@pytest.mark.usefixtures("planned_before")
def test_many_claims_are_judged_a_few_at_a_time_and_each_is_kept(info):
    seen = []

    def in_parts(call, task):
        qid = question(task)
        if seen or qid == "the whole":
            return pass_all(call, task)
        words = sorted(set(re.findall(rf"{qid}-F\d+", call("dossier", {"question": qid})["content"])))
        first = call("review", {"claims": [{"finding": words[0], "proven": True, "why": "The words say exactly this"}]})
        seen.append((words, first))
        nearly = call("review", {"claims": [{"finding": i, "proven": True, "why": "The words say exactly this"} for i in words[1:]], "concerns": []})
        assert nearly["done"] is False and nearly["left"][0].startswith("against:")
        rest = call("review", {"against": "A check of the job's id before sending"})
        seen.append(rest)

    def two_findings(call, task):
        saved = call("code", {"path": "orders/queue.py", "lines": [1, 10]})
        call("finding", {"claim": f"A job goes out through deliver ({question(task)}).", "proves": "There is one way out", "about": "code", "classification": "VERIFIED",
                         "quotes": [{"source": saved["evidence"], "words": "return deliver(job)"}]})
        call("finding", {"claim": f"The retry sends it again ({question(task)}).", "proves": "Duplicates come from our code", "about": "code", "classification": "VERIFIED", "contradicts": True,
                         "quotes": [{"source": saved["evidence"], "words": "return deliver(job)"}]})
        call("done", {"answer": "Yes. A retry sends the job again.", "missing": ""})

    begin(info, {"review": in_parts, "investigate": two_findings}).run()
    (words, first), rest = seen[0], seen[1]
    assert len(words) == 2 and first["done"] is False and first["left"] == words[1:] and "saved" in first["next"]
    assert rest["done"] is True
    judged = rows(info, "SELECT finding_id, judge FROM research_verdict WHERE finding_id IN (?, ?)", *words)
    assert {tuple(r.values()) for r in judged} == {(w, j) for w in words for j in ("reviewer", "jev")}, "Jev is asked about the first ones too"


@pytest.mark.usefixtures("planned_before")
def test_where_jev_differs_the_reviewer_looks_again_and_a_lasting_doubt_is_shown(info, monkeypatch):
    monkeypatch.setattr(review, "judge", lambda workspace, claims, opener=None: {"answers": {c["finding_id"]: 0.1 if c["finding_id"] == "Q1-F1" else 0.9 for c in claims}, "by": "judge", "detail": ""})
    again = []

    def firm(call, task):
        qid = question(task)
        if qid in ("Q1", "Q2"):
            first = call("review", {"claims": [{"finding": f"{qid}-F1", "proven": True, "why": "The line says so"}], "against": "An id that is checked"})
            if qid == "Q1":
                assert first["look_again"][0]["finding"] == "Q1-F1" and first["done"] is False
                again.append(call("review", {"claims": [{"finding": "Q1-F1", "proven": True, "why": "I read the page again: it does"}]})["done"])
        else:
            pass_all(call, task)

    begin(info, {"review": firm}).run()
    assert again == [True] and "Not fully confirmed" in dossier(info)


def test_a_claim_jev_cannot_read_or_a_fault_of_jev_never_stops_a_review(info, monkeypatch):
    from types import SimpleNamespace

    from dridh.jev import providers
    from dridh.jev.client import MAX_STATE_CHARS

    seen = []

    def evaluate(state, asked, fallback):
        assert len(state) <= MAX_STATE_CHARS
        seen.append(state)
        if "faulty" in state:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "Jev is broken")
        return SimpleNamespace(decided_by_jev=True, answers={"proves": {"noul": 0.9}}, provider="judge", model="jev", detail="")

    monkeypatch.setattr(providers, "build_chain", lambda workspace, opener=None: SimpleNamespace(enabled=True, evaluate=evaluate))

    def claim(name, text, around):
        return {"finding_id": name, "claim": f"{name} holds", "reasoning": None, "quotes": [{"place": "a page", "text": text, "around": around}]}

    said = JUDGE(info, [claim("Q1-F1", "short words", "x" * 3000), claim("Q1-F2", "w" * 2500, "x" * 3900), claim("Q1-F3", "w" * 5000, "x" * 6000), claim("Q1-F4", "faulty", "faulty")])
    assert said["answers"] == {"Q1-F1": 0.9, "Q1-F2": 0.9} and said["detail"] == "Jev is broken"
    assert "x" * 3000 in seen[0] and "w" * 2500 in seen[1] and "xxx" not in seen[1], "the words are never cut; what stands around them may be left out"


def test_a_review_that_keeps_ending_without_a_result_is_said(info):
    from dridh.research import view

    begin(info, {"review": lambda call, task: None}).run()
    for _ in range(3):
        with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
            connection.execute("UPDATE research_task SET not_before=NULL")
        driver = Driver(info, {**AGENTS, "review": lambda call, task: None})
        driver.run()
    with StateStore(info.state_db, info.workspace_id) as store:
        assert "times without a result" in view.summary(store.read(), info, "RS-001")["says"]


def test_without_any_jev_the_strong_model_gives_the_second_opinion_and_the_report_says_so(info, monkeypatch):
    monkeypatch.setattr(review, "judge", lambda workspace, claims, opener=None: {"answers": {}, "by": "", "detail": "Jev did not answer"})
    driver = begin(info)
    driver.run()
    assert driver.roles().count("second") == 1, "one for all five questions, as the review"
    assert {(r["judge"], r["by_model"]) for r in rows(info, "SELECT judge, by_model FROM research_verdict")} == {("reviewer", STRONG), ("jev", f"{STRONG}, in place of Jev")}
    assert "The strong model answers Jev's questions instead" in report_text(info)


def test_the_report_goes_back_at_most_three_times_and_then_comes_with_the_concern(info):
    def never_happy(call, task):
        call("report.read")
        call("report.review", {"understood": {"asked": "not clear", "why": "To decide", "found": "Yes", "do": "Check"}, "concerns": [{"what": "Say what was asked at the start", "why": "A newcomer cannot follow it"}]})

    driver = begin(info, {"review-report": never_happy})
    driver.run()
    assert driver.roles().count("write") == 2 and driver.roles().count("review-report") == 2
    assert "The Reviewer still has a concern" in driver.waiting()["detail"] and "Say what was asked at the start" in driver.waiting()["detail"]


# ------------------------------------------------------------------------------------------------- the person's decision


def test_a_change_of_the_text_goes_to_the_writer_and_is_reviewed_again(info):
    driver = begin(info)
    driver.run()
    before = len(driver.started)
    driver.answer("text", "Shorter, and without the word queue")
    driver.run()
    assert driver.roles()[before:] == ["write", "review-report"] and "Shorter, and without the word queue" in driver.started[before]["prompt"]
    assert driver.waiting()["revision"] == 2


@pytest.mark.usefixtures("planned_before")
def test_a_change_of_the_facts_is_looked_into_before_the_report_is_written_again(info):
    driver = begin(info)
    driver.run()
    before = len(driver.started)
    driver.answer("facts", "How often does the retry run in a day?")
    driver.run()
    assert driver.roles()[before:] == ["investigate", "review", "challenge", "review", "write", "review-report"]
    assert "How often does the retry run in a day?" in report_text(info)


def test_a_report_changed_by_hand_or_since_it_was_shown_is_not_approved(info):
    driver = begin(info)
    driver.run()
    path = next((Path(info.project_root) / "docs/dridh/research").glob("*/reports/*.md"))
    path.write_text(path.read_text() + "\nmore")
    with pytest.raises(Refused, match="changed after it was written"):
        driver.answer("approve")


def test_the_plan_can_be_changed_before_it_starts(info):
    driver = Driver(info, AGENTS)
    driver.start(parts=COMPLETE)
    driver.run()
    driver.answer("change", "Leave the documentation out")
    driver.run()
    assert driver.roles() == ["plan", "plan"] and "Leave the documentation out" in driver.started[-1]["prompt"]
    assert driver.waiting()["revision"] == 2


def test_a_plan_without_a_finish_line_for_its_kind_is_refused_with_every_problem(info):
    seen = []

    def poor(call, task):
        if not seen:
            with pytest.raises(Refused) as refused:
                call("plan", {**CODE_PLAN, "questions": [{**CODE_PLAN["questions"][0], "serves": "improve the architecture"}]})
            seen.append(str(refused.value))
        AGENTS["plan"](call, task)

    begin(info, {"plan": poor})
    assert "the person's own words" in seen[0] and "the path through the code" in seen[0] and "what the tests say" in seen[0]


def test_changing_the_models_from_the_live_list(info):
    driver = Driver(info, AGENTS)
    driver.start(parts=COMPLETE)
    driver.run()
    driver.answer("models")
    small = driver.waiting()
    assert small["kind"] == "models.pick" and small["subject"] == "small" and [a["value"] for a in small["answers"]] == [SMALL, STRONG]
    assert small["answers"][0]["label"] == "Free · Tiny · free · suggested"
    driver.answer(STRONG)
    assert [a["value"] for a in driver.waiting()["answers"]] == [STRONG]  # the strong one never costs less than the small one
    driver.answer(STRONG)
    assert driver.waiting()["kind"] == "research.start" and driver.waiting()["use"] == {"small": STRONG, "strong": STRONG}


def test_a_model_that_disappears_is_asked_for_and_never_swapped(info):
    driver = begin(info)
    live = Path(info.root) / "models-live.json"
    live.write_text(json.dumps([m | {"id": "free/other", "name": "Other"} if m["id"] == SMALL else m for m in json.loads(live.read_text())]))
    assert driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"] == []
    now = driver.waiting()
    assert now["kind"] == "models.pick" and f"{SMALL} is no longer offered" in now["detail"]
    driver.answer("free/other")
    driver.run()
    assert {r["model"] for r in rows(info, "SELECT model FROM research_task WHERE role='investigate'")} == {"free/other"}


def test_a_model_that_only_refuses_is_asked_about_and_its_agents_go_on_with_the_new_one(info):
    driver = begin(info)
    first = driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"]
    for n, task in enumerate(first):
        driver.hook("research_began", task["agent"], f"ses_{n}", task=task["task"])

    def refused(minutes):
        return driver.hook("research_next", "dridh/coordinator", owner="window-1", busy=[{"chat": "ses_0", "why": "Rate limit exceeded.", "minutes": minutes}])

    short = refused(5)
    assert short["interrupt"] == [] and not short["asks"] and driver.waiting() is None, "a short refusal is waited for"
    assert refused(15)["asks"], "no agent ended, so the plugin has to be told that a form waits"
    asked = driver.waiting()
    assert asked["kind"] == "models.pick" and asked["subject"] == "small" and "only refused for 15 minutes" in asked["detail"] and "Rate limit exceeded." in asked["detail"]
    driver.answer(STRONG)
    assert driver.waiting() is None
    after = refused(16)
    assert not after["asks"] and after["interrupt"] == ["ses_0"] and [(t["title"], t["model"]) for t in after["start"]] == [("RS-001: Q1, try 1", STRONG)], "the same try, on the model they chose"
    assert len(rows(info, "SELECT 1 FROM research_session_event WHERE event='model_refuses'")) == 1


def test_a_long_answer_is_kept_whole_and_one_that_is_too_long_is_sent_back(info):
    """Answers were cut in the middle of a sentence; the Reviewer sent them back, and that cost a try."""
    long = "Yes. " + "A retry sends the job again. " * 310 + "This is its last sentence."
    assert 9_000 < len(long) < 12_000
    read = []

    def looks(call, task):
        saved = call("code", {"path": "orders/queue.py", "lines": [1, 10]})
        call("finding", {"claim": f"The retry sends the job again ({question(task)}).", "proves": "Duplicates come from our code", "about": "code", "classification": "VERIFIED",
                         "quotes": [{"source": saved["evidence"], "words": "return deliver(job)"}]})
        with pytest.raises(Refused, match="too long to keep: .* at most 12,000. Nothing was cut"):
            call("done", {"answer": long + long})
        with pytest.raises(Refused, match="The note is too long"):
            call("note", {"kind": "remark", "text": "word " * 1000})
        call("done", {"answer": long})

    def reviews(call, task):
        read.append(call("dossier", {"question": "Q1"})["content"])
        AGENTS["review"](call, task)

    driver = begin(info, {"investigate": looks, "review": reviews})
    for _ in range(3):
        driver.step()
    assert "This is its last sentence." in read[0] and "This is its last sentence." in dossier(info)
    assert {r["n"] for r in rows(info, "SELECT COUNT(DISTINCT attempt) n FROM research_task WHERE role='investigate' AND state='DONE' GROUP BY question")} == {1}


def test_the_dossier_file_keeps_up_by_itself_and_no_agent_waits_for_it(info, monkeypatch):
    from dridh.research import dossier as file

    driver = begin(info)
    times, real = [], file._written.copy()

    def asked():
        driver.hook("research_next", "dridh/coordinator", owner="window-1")

    monkeypatch.setattr(file, "_written", real)
    monkeypatch.setattr(file, "write", lambda workspace, session: times.append(session) or "path")
    asked()
    assert len(times) == 0, "deferred while tasks are returned to start immediately"
    asked()
    first = len(times)
    assert first == 1
    asked()
    assert len(times) == first, "nothing changed, or it was written a moment ago"
    real.clear()
    asked()
    assert len(times) == first + 1
    monkeypatch.setattr(file, "EVERY", 0.0)
    asked()
    assert len(times) == first + 1, "the same records are not written twice"


def wording(needs, times):
    """A Reviewer that finds something about Q1 this many times before it is content."""
    asked = []

    def reviews(call, task):
        if question(task) != "Q1" or len(asked) >= times:
            AGENTS["review"](call, task)
            return
        asked.append(task["title"])
        text = call("dossier", {"question": "Q1"})["content"]
        ids = re.findall(r"^\| (Q1-F\d+) \|", text, re.M)
        call("review", {"claims": [{"finding": i, "proven": True, "why": "The words say exactly this"} for i in ids], "against": "A check of the job before it is sent",
                        "concerns": [{"what": "Say that only a failed job is sent again", "why": "They would fix too much otherwise", "needs": needs}]})

    return reviews, asked


def later_only_answers(call, task):
    if task["title"].endswith("try 1"):
        AGENTS["investigate"](call, task)
        return
    call("done", {"answer": "Yes. A retry sends it again."})


@pytest.mark.usefixtures("planned_before")
def test_what_is_only_said_wrongly_is_corrected_and_costs_no_try(info):
    told = []

    def looks(call, task):
        if "correction" in task["title"]:
            told.append((task["prompt"], task["model"]))
            call("done", {"answer": "Yes. A retry sends only a failed job again."})
            return
        AGENTS["investigate"](call, task)

    reviews, _ = wording("wording", 1)
    begin(info, {"investigate": looks, "review": reviews}).run()
    assert len(told) == 1 and "Say that only a failed job is sent again" in told[0][0] and "nothing has to be looked up" in told[0][0] and told[0][1] == STRONG
    assert rows(info, "SELECT COUNT(DISTINCT attempt) n, MAX(attempt) m FROM research_task WHERE question='Q1' AND role='investigate'") == [{"n": 1, "m": 1}]
    said = dossier(info).split("## Q1:")[1].split("## Q2:")[0]
    assert "**Answer so far:** Yes. A retry sends only a failed job again.\n" in said and "sends the job again. Yes" not in said
    assert rows(info, "SELECT state FROM research_session") == [{"state": "REVIEW"}]


@pytest.mark.usefixtures("planned_before")
def test_corrections_end_and_what_has_to_be_looked_up_costs_a_try(info):
    looks = later_only_answers

    reviews, asked = wording("wording", 99)
    begin(info, {"investigate": looks, "review": reviews}).run(rounds=80)
    done = rows(info, "SELECT attempt, COUNT(*) n FROM research_task WHERE question='Q1' AND role='investigate' AND state='DONE' GROUP BY attempt")
    assert done == [{"attempt": n, "n": 3} for n in (1, 2, 3)], "each try and two corrections; then it is over"
    assert rows(info, "SELECT state FROM research_session") == [{"state": "REVIEW"}]


@pytest.mark.usefixtures("planned_before")
def test_what_has_to_be_looked_up_costs_a_try(info):
    reviews, _ = wording("evidence", 1)
    begin(info, {"investigate": later_only_answers, "review": reviews}).run()
    assert rows(info, "SELECT MAX(attempt) m FROM research_task WHERE question='Q1' AND role='investigate'") == [{"m": 2}]


def test_the_reviewer_cannot_ask_the_writer_for_what_dridh_draws(info):
    refused = []

    def reviews(call, task):
        call("report.read")
        say = {"understood": {"asked": "Whether a job can be sent twice", "why": "To fix or replace the queue", "found": "Yes, on a retry", "do": "Check the id"}}
        if not refused:
            with pytest.raises(Refused, match="is drawn by Dridh") as error:
                call("report.review", {**say, "concerns": [{"place": "report", "what": "In 'From every option to the short list', change the row of Alpha", "why": "It contradicts the text above it"}]})
            refused.append(str(error.value))
        call("report.review", {**say, "concerns": []})

    begin(info, {"review-report": reviews}).run()
    assert refused and rows(info, "SELECT state FROM research_session") == [{"state": "REVIEW"}]


def test_a_fault_in_dridh_is_said_in_the_chat(info):
    driver = begin(info)
    first = driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"]
    driver.hook("research_began", first[0]["agent"], "ses_0", task=first[0]["task"])
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        connection.execute("UPDATE research_session SET chat='ses_chat'")
        sessions._event(connection, "RS-001", "stuck", "dridh", detail={"why": "research.finding: ValueError: x"})
    lines = [p["line"] for p in driver.hook("research_next", "dridh/coordinator", owner="window-1")["progress"]]
    assert len(lines) == 1 and "a fault in Dridh: research.finding: ValueError: x" in lines[0] and "goes on" in lines[0]


def test_the_code_index_is_there_when_an_agent_needs_it(info):
    from dridh.code_reacher.indexer import _current_run

    looked = []

    def looks(call, task):
        if not looked:
            with StateStore(info.state_db, info.workspace_id) as store:
                assert _current_run(store.read(), info.workspace_id, ".") is None
            looked.append(call("code.calls", {"symbol": "retry", "direction": "callees"}))
            looked.append(call("code.history", {}))
            with pytest.raises(Refused, match="where it would stand"):
                call("finding", {"claim": "Nothing checks the job.", "claim_kind": "ABSENCE", "scope": "orders/queue.py", "proves": "It can come twice", "about": "code", "classification": "VERIFIED"})
        look_in_code(call, task)

    begin(info, agents={"investigate": looks}).run()
    assert looked[1]["captured"], "without a path: the latest commits"


def test_nothing_of_the_flow_is_an_agents_choice(info):
    """No operation starts an agent, decides for the person or approves: those are Dridh's and the person's."""
    from dridh.research.operations import OPERATIONS

    assert not [op for op in OPERATIONS if any(word in op for word in ("approve", "begin", "resume", "stop", "close", "model"))]
    assert flow.TRIES == 3


@pytest.mark.usefixtures("planned_before")
def test_what_was_missing_before_is_not_shown_for_ever(info):
    """A Reviewer asked six times to have an old "Still missing" note deleted, which nobody can do."""
    said, seen = iter(("The price", "The date", "")), []

    def looks(call, task):
        seen.append(call("dossier", {"question": question(task)})["content"])
        saved = call("code", {"path": "orders/queue.py", "lines": [1, 10]})
        if question(task) != "Q1":
            look_in_code(call, task)
            return
        if len([s for s in seen if "## Q1:" in s]) == 1:
            call("finding", {"claim": "The retry sends the job again.", "proves": "Duplicates come from our code", "about": "code", "classification": "VERIFIED",
                             "quotes": [{"source": saved["evidence"], "words": "return deliver(job)"}]})
        call("done", {"answer": "Yes. A retry sends the job again.", "missing": next(said)})

    reviews, _ = wording("evidence", 2)
    begin(info, {"investigate": looks, "review": reviews}).run()
    mine = [s for s in seen if "## Q1:" in s]
    assert len(mine) == 3 and "The price" in mine[1] and "The price" not in mine[2] and "The date" in mine[2]
    assert "Still missing: " not in dossier(info), "the last one left nothing open"


def test_a_year_is_a_year_and_a_unit_has_no_underscore():
    from dridh.research import report

    assert report.measure(2011, "year") == "2011" and report.measure("3", "year") == "3 years" and report.measure("1.50", "person_day") == "1.5 person days"


def test_a_fact_the_report_lacks_is_looked_for_once_and_then_cited(info):
    """In a real run the Reviewer wanted two drawbacks in the report that stood in a note only: three rounds later they still cited a wrong source."""
    asked, wrote = [], []

    def reads(call, task):
        asked.append(task["title"])
        missing = {"what": "Say that a job is lost on a restart", "why": "They would trust it with orders otherwise", "needs": "evidence"}
        if len(asked) == 1:
            with pytest.raises(Refused, match="is drawn by Dridh"):
                call("report.review", {"understood": UNDERSTOOD, "concerns": [{"what": "Cite the releases in the table How established each one is", "why": "The source is wrong"}]})
        if len(asked) == 2:
            with pytest.raises(Refused, match="looked for once already"):
                call("report.review", {"understood": UNDERSTOOD, "concerns": [missing]})
        call("report.review", {"understood": UNDERSTOOD, "concerns": [missing] if len(asked) == 1 else []})

    def looks(call, task):
        if "For the report: " not in task["prompt"]:
            look_in_code(call, task)
            return
        saved = call("code", {"path": "orders/queue.py", "lines": [1, 10]})
        call("finding", {"claim": "Jobs are kept in a list only.", "proves": "A restart loses them", "about": "code", "classification": "VERIFIED", "quotes": [{"source": saved["evidence"], "words": "jobs = []"}]})
        call("done", {"answer": "They are lost."})

    def writes(call, task):
        wrote.append((task["prompt"], [q["id"] for q in call("report.context")["questions"]]))
        AGENTS["write"](call, task)

    driver = begin(info, {"investigate": looks, "write": writes, "review-report": reads})
    driver.run()
    assert len(asked) == 2 and len(wrote) == 2 and "Say that a job is lost on a restart" in wrote[1][0]
    assert wrote[0][1] == wrote[1][1], "the person did not ask that question, so the report does not list it"
    assert sum(t["title"].endswith("review of the whole") for t in driver.started) == 1 and rows(info, "SELECT COUNT(*) n FROM research_concern WHERE place='report' AND solved_by IS NULL")[0]["n"] == 0
    assert "For the report" not in report_text(info) and driver.waiting()["kind"] == "research.report"


UNDERSTOOD = {"asked": "Whether a job can be sent twice", "why": "To fix or replace the queue", "found": "Yes, on a retry", "do": "Check the id"}


def test_key_numbers_are_few_and_a_unit_is_written_out():
    from dridh.research import calculator, report

    assert any("9, at most 8" in p for p in report.check({"questions": [], "findings": [], "session": {"kinds": ["codebase"]}, "evidence": [], "calculations": [], "comparison": {}},
                                                         {}, {"title": "x", "answer": {}, "key_numbers": [{"label": "a", "value": 1, "ref": "Q1-F1"}] * 9}))
    with pytest.raises(DridhError, match="Write the unit out"):
        calculator.written_out("PW")
    for fine in ("USD/month", "person_week", "GB", "ms", "jobs/s", "%", "INR/person/year"):
        calculator.written_out(fine)
