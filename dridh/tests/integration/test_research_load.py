"""A big research must not make every step slow. What is counted here is work, not seconds: so it says the same on every computer."""

from __future__ import annotations

import sqlite3
import time

import pytest
from research_crowd import WORDS, enlarge
from research_driver import AGENTS, Driver, make_project

from dridh.common import bridge
from dridh.research import comparison, coverage, dossier, evidence, flow, ready, report
from dridh.state.store import StateStore

FINDINGS, PAGES, OPTIONS = 1000, 1000, 800


class Work:
    """How often something expensive was done, and whether others had to wait for it."""

    def __init__(self) -> None:
        self.weighed = self.files = self.locked = self.gathered = 0

    def of(self, step) -> tuple[int, int, int]:
        """(findings weighed, of them while the database was locked, dossier files written) by one step."""
        self.weighed = self.files = self.locked = 0
        step()
        return self.weighed, self.locked, self.files


@pytest.fixture(scope="module")
def big(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DRIDH_SITE_RANKS", "off")
        patch.setattr(ready, "jev_ready", lambda workspace: {"ok": True, "detail": "judge answers", "did": ""})
        info = make_project(tmp_path_factory.mktemp("big"))
        driver = Driver(info, AGENTS)
        driver.start(parts={"decide": "if we fix it or replace it", "area": "our queue", "change": "fix it or replace it", "limits": "need to know"})
        driver.run()
        driver.answer("start")
        for task in driver.hook("research_next", "dridh/coordinator", owner=driver.owner)["start"]:
            driver.started.append({**task, "chat": f"ses_big_{task['task']}"})
            driver.hook("research_began", task["agent"], f"ses_big_{task['task']}", task=task["task"])
        work, weigh, write, gather = Work(), coverage._weigh, dossier.write, report._gather
        driver.call = lambda operation, payload=None, by=-1: driver.bridge(f"research.{operation}", payload or {}, agent=driver.started[by]["agent"], session=driver.started[by]["chat"])
        saved = driver.call("code", {"path": "orders/queue.py", "lines": [1, 10]})
        driver.call("finding", {"claim": "The retry sends the job again.", "proves": "Duplicates come from our code", "about": "code", "classification": "VERIFIED",
                                "quotes": [{"source": saved["evidence"], "words": "return deliver(job)"}]})
        with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
            enlarge(connection, info, "RS-001", findings=FINDINGS, pages=PAGES, options=OPTIONS)

        def counted(connection: sqlite3.Connection, workspace, finding):
            work.weighed += 1
            work.locked += connection.in_transaction and not connection.execute("PRAGMA query_only").fetchone()[0]
            return weigh(connection, workspace, finding)

        def written(*args, **more):
            work.files += 1
            return write(*args, **more)

        def gathered(*args):
            work.gathered += 1
            return gather(*args)

        patch.setattr(comparison, "FITTING", 10 * OPTIONS)
        patch.setattr(coverage, "_weigh", counted)
        patch.setattr(dossier, "write", written)
        patch.setattr(report, "_gather", gathered)
        yield driver, work


def told(driver):
    return driver.started[-1]["title"].split(": ")[1].split(",")[0]


def test_nothing_is_weighed_twice_and_never_while_others_wait(big):
    driver, work = big
    mine = {"question": told(driver)}
    first = work.of(lambda: driver.call("dossier", mine))
    assert first[0] >= FINDINGS and first[1:] == (0, 0)
    assert work.of(lambda: driver.call("dossier", mine)) == (0, 0, 0)
    quote = {"claim": "It runs on our own servers.", "proves": "It can be used", "about": "product", "classification": "VERIFIED", "contradicts": True, "quotes": [{"source": "EV-010", "words": WORDS}]}
    kept = {}
    assert work.of(lambda: kept.update(driver.call("finding", quote)))[0] <= 2
    assert work.of(lambda: driver.call("candidate", {"name": "Zork Mailer", "url": "https://zork.example", "line": "Another one", "found_in": "EV-010"})) == (0, 0, 0)
    assert work.of(lambda: driver.call("read", {"evidence": "EV-010", "find": "every job"})) == (0, 0, 0)
    assert work.of(lambda: driver.call("note", {"kind": "dead_end", "text": "Nothing there"})) == (0, 0, 0)
    assert work.of(lambda: driver.call("withdraw", {"finding": kept["finding"], "reason": "It is about an old version"}))[1:] == (0, 0)
    assert work.of(lambda: driver.call("done", {"answer": "Yes, it does."}))[1] == 0


def test_who_works_next_is_decided_without_weighing_under_the_lock_and_keeps_the_file_up(big, monkeypatch):
    driver, work = big
    monkeypatch.setattr(dossier, "_written", {})
    weighed, locked, files = work.of(lambda: driver.hook("research_next", "dridh/coordinator", owner=driver.owner))
    assert locked == 0 and files == 0  # deferred when tasks are dispatched so the claim reply returns immediately
    weighed2, locked2, files2 = work.of(lambda: driver.hook("research_next", "dridh/coordinator", owner=driver.owner))
    assert locked2 == 0 and files2 == 1
    assert work.of(lambda: driver.hook("research_next", "dridh/coordinator", owner=driver.owner)) == (0, 0, 0)


def test_a_new_program_has_to_begin_anew_so_saving_a_page_weighs_nothing_at_all(big, monkeypatch):
    """Searching and opening a page run in a program of their own, which remembers nothing."""
    from dridh.research import remembered, web_evidence

    driver, work = big
    monkeypatch.setattr(remembered, "_results", {})
    monkeypatch.setattr(dossier, "_written", {})
    monkeypatch.setattr("dridh.research.bridge_ops._allowed", lambda *a: None)
    monkeypatch.setattr("dridh.research.limits.opening", lambda *a, **k: {"depth": 1})
    text = "Can a job be delivered twice, and what about the flow, the tests, the docs and the change? " * 3
    monkeypatch.setattr(web_evidence, "read_page", lambda config, url, look_up: web_evidence.Page(f"WEB:{url}", text, {"url": url, "final_url": url, "title": "New", "published": None}, []))
    assert work.of(lambda: driver.call("open", {"url": "https://new.example/page"}, by=-2)) == (0, 0, 0)


def test_the_records_of_a_report_are_gathered_once_for_all_its_pages(big):
    driver, work = big
    info = driver.info
    with StateStore(info.state_db, info.workspace_id) as store:
        with store.reading() as connection:
            pages = report.context(connection, info, "RS-001", 1)["pages"]
        assert pages > 20
        for page in range(1, pages + 1):
            with store.reading() as connection:
                assert report.context(connection, info, "RS-001", page)["page"] == page
        assert work.gathered == 1
        with store.transaction() as connection:
            comparison.add_candidate(connection, "RS-001", name="Late Works", url="https://late.example", line="New", actor="agent:x")
        with store.reading() as connection:
            assert "Late Works" in str(report.records(connection, info, "RS-001")["comparison"]), "a change is seen at once"
    assert work.gathered == 2


def test_many_read_while_one_writes(big):
    """The four agents of a window: none is refused because another one is at work."""
    driver, _ = big
    info = driver.info
    with StateStore(info.state_db, info.workspace_id) as writer, writer.transaction() as connection:
        connection.execute("INSERT INTO research_tip (session_id, question, source, words, said_by, recorded_at) VALUES ('RS-001', 'Q9', 'EV-011', 'x', 'x', 'now')")
        began = time.monotonic()
        for _ in range(3):
            assert driver.call("dossier", {"question": "Q1"}, by=-2)["pages"] >= 1
            assert "found" in driver.call("read", {"evidence": "EV-012", "find": "every job"}, by=-2)
        assert time.monotonic() - began < 8, "a writer is waited for up to ten seconds, by each: nobody did"


def test_what_only_reads_cannot_write(big):
    driver, _ = big
    info = driver.info
    with StateStore(info.state_db, info.workspace_id) as store:
        with pytest.raises(sqlite3.OperationalError, match="readonly"), store.reading() as connection:
            flow.add(connection, "RS-001", "review", question="Q1")
        with store.transaction() as connection:
            connection.execute("UPDATE research_task SET seen_at=seen_at")  # and afterwards writing works again


def test_a_quote_that_needs_the_website_leaves_the_program_that_serves_the_others(big, monkeypatch):
    driver, _ = big
    info = driver.info
    monkeypatch.setattr(bridge, "_serving", True)
    real = evidence.get
    monkeypatch.setattr(evidence, "get", lambda *a, **k: {**real(*a, **k), "type": "BROWSER"})
    with StateStore(info.state_db, info.workspace_id) as store:
        count = store.read().execute("SELECT COUNT(*) FROM research_finding").fetchone()[0]
    with pytest.raises(bridge.Apart):
        driver.call("finding", {"claim": "It keeps every job.", "proves": "It is safe", "about": "product", "classification": "VERIFIED", "quotes": [{"source": "EV-020", "words": WORDS}]}, by=-2)
    with StateStore(info.state_db, info.workspace_id) as store:
        assert store.read().execute("SELECT COUNT(*) FROM research_finding").fetchone()[0] == count, "nothing was done yet, so it can be asked again elsewhere"
