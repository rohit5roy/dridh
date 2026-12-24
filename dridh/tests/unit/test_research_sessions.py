"""R4: research sessions, budgets, stopping, and OpenCode execution pairing (RESEARCH.md §3.2, §11; tests in §14).

The plugin side (the all-events cursor, gap detection, re-subscription and the three-state ``idle`` classification) is
tested in the plugin's own suite; these tests drive Dridh with the signals the plugin forwards.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import evidence, executions, findings, sessions
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

AGENT = "dridh/researcher"
OC = "ses_research_0001"
OTHER = "ses_research_0002"


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "orders"
    (root / "orders").mkdir(parents=True)
    (root / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    return amount\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first")
    info, _ = init_workspace(root, mode="existing")
    return info


def tx(info):
    store = StateStore(info.state_db, info.workspace_id)
    store.open()

    class Tx:
        def __enter__(self):
            self.cm = store.transaction()
            return self.cm.__enter__()

        def __exit__(self, *exc):
            try:
                return self.cm.__exit__(*exc)
            finally:
                store.close()

    return Tx()


def start(info, question: str = "Why do refunds post twice?", **kwargs) -> str:
    with tx(info) as connection:
        result = sessions.start(connection, info, question=question, mode=kwargs.pop("mode", "codebase"),
                                actor="agent:dridh/researcher", **kwargs)
    return result.get("session_id")


def state(info, session_id: str = "RS-001") -> tuple[str, str | None]:
    with tx(info) as connection:
        row = sessions.get(connection, session_id)
        return row["state"], row["pause_reason"]


def event(info, type_: str, seq: int, *, continuous_from: int | None = 0, source: str = "live", oc: str = OC,
          data: dict | None = None) -> dict:
    with tx(info) as connection:
        return executions.on_event(connection, opencode_session_id=oc, type_=type_, seq=seq, event_id=f"evt_{seq}",
                                   continuous_from=continuous_from, source=source, data=data or {})


def operation(info, idle: dict, session_id: str = "RS-001", oc: str = OC) -> None:
    with tx(info) as connection:
        executions.on_operation(connection, session_id=session_id, opencode_session_id=oc, agent=AGENT, idle=idle)


def bind(info, session_id: str = "RS-001", oc: str = OC) -> None:
    with tx(info) as connection:
        executions.bind(connection, session_id, oc, AGENT)


V = lambda n: {"state": "value", "value": n}  # noqa: E731
UNSET = {"state": "unset"}
UNAVAILABLE = {"state": "unavailable"}


# --------------------------------------------------------------------------------------------- sessions


def test_start_lists_open_sessions_and_creates_another_only_when_told(project) -> None:
    assert start(project) == "RS-001"
    with tx(project) as connection:
        again = sessions.start(connection, project, question="Something else", mode="codebase", actor="a")
    assert again["created"] is False and again["open_sessions"][0]["session_id"] == "RS-001"
    assert start(project, "Something else", new=True) == "RS-002"
    with tx(project) as connection:
        assert sessions.get(connection, "RS-002")["folder"] == "002-SOMETHING-ELSE"


def test_a_comparison_needing_the_web_without_a_search_provider_is_refused_with_how_to_set_one_up(project) -> None:
    """A comparison of outside products (browsers, vendors) needs public web pages; with no search provider such a
    session could cite nothing, so none is opened and the person is told how to configure one."""
    for sources in (["web"], ["web", "code"]):
        with pytest.raises(DridhError) as refused:
            start(project, "Which browser is best for agentic development?", mode="comparison", sources=sources)
        assert refused.value.code is ErrorCode.DEPENDENCY_UNAVAILABLE
        assert "no web search provider is configured" in refused.value.message
        assert "research.search" in refused.value.recovery and "dridh.yaml" in refused.value.recovery
    with tx(project) as connection:
        assert connection.execute("SELECT count(*) FROM research_session").fetchone()[0] == 0


def test_a_comparison_from_the_codebase_or_what_the_person_provides_works_without_a_search_provider(project) -> None:
    with tx(project) as connection:
        code = sessions.start(connection, project, question="Which retry helper should the payment code use?",
                              mode="comparison", actor="a", sources=["code"])
        given = sessions.start(connection, project, question="Which of the two vendors' quotes is cheaper?",
                               mode="comparison", actor="a", sources=["provided"], new=True)
        silent = sessions.start(connection, project, question="Compare the two caches", mode="comparison", actor="a",
                                new=True)
    assert code["created"] and code["sources"] == ["code"] and given["sources"] == ["provided"]
    assert "can cite only this codebase and what you provide" in silent["note"]  # not said: told what it can use


def test_each_mode_records_where_its_evidence_comes_from_and_unknown_sources_are_refused(project) -> None:
    with tx(project) as connection:
        assert sessions.start(connection, project, question="Q", mode="codebase", actor="a")["sources"] == ["code"]
        events = connection.execute("SELECT detail_json FROM research_session_event WHERE event='opened'").fetchall()
    assert '"sources":["code"]' in events[0][0]
    with pytest.raises(DridhError, match="Unknown evidence source"):
        start(project, "Q2", mode="comparison", sources=["rumour"], new=True)


def test_the_cli_needs_the_kind_of_research_and_lists_what_is_available(project) -> None:
    dridh = str(Path(sys.executable).with_name("dridh"))
    missing = subprocess.run([dridh, "research", "start", "Which cache?", "--json", "--project", str(project.project_root)],
                             capture_output=True, text=True, check=False)
    assert missing.returncode != 0 and "Say which kind of research" in missing.stderr and "comparison: available" in missing.stderr
    explicit = subprocess.run([dridh, "research", "start", "Which cache?", "--mode", "comparison", "--source", "code",
                               "--json", "--project", str(project.project_root)], capture_output=True, text=True, check=False)
    assert explicit.returncode == 0, explicit.stderr
    assert json.loads(explicit.stdout)["sources"] == ["code"]


def test_the_disclosure_lists_jev_only_when_its_advisory_review_applies(project, monkeypatch) -> None:
    """Jev reviews dossiers when a provider is configured and research.review.enabled is on; only then does it receive
    research, so only then is it a recipient. Unconfigured, or switched off, it receives nothing and is not listed."""
    from dridh.config.dridh_yaml import ResearchConfig, ResearchReviewConfig
    from dridh.jev import providers
    from dridh.research import disclosure

    configured = {"configured": True, "providers": [{"name": "remote-judge", "model": "judge-1", "base_url": "https://judge.example/v1"}]}
    monkeypatch.setattr(providers, "status", lambda workspace: configured)
    shown = disclosure.disclosure(project)
    assert [r["role"] for r in shown["recipients"]] == ["dridh/researcher", "dridh/reporter", "jev"]  # the Report Writer reads the dossier
    assert shown["recipients"][2]["model"] == "judge-1" and "advice" in shown["recipients"][2]["purpose"]
    monkeypatch.setattr(sessions, "research_config", lambda workspace: ResearchConfig(review=ResearchReviewConfig(enabled=False)))
    assert [r["role"] for r in disclosure.disclosure(project)["recipients"]] == ["dridh/researcher", "dridh/reporter"]
    monkeypatch.undo()
    monkeypatch.setattr(providers, "status", lambda workspace: {"configured": False, "providers": []})
    assert [r["role"] for r in disclosure.disclosure(project)["recipients"]] == ["dridh/researcher", "dridh/reporter"]


def test_an_unavailable_mode_is_refused(project) -> None:
    with pytest.raises(DridhError, match="not available"):
        start(project, mode="build_vs_buy")
    with pytest.raises(DridhError, match="Unknown research mode"):
        start(project, mode="astrology")
    modes = {m["mode"]: m for m in sessions.capabilities(project)["modes"]}
    assert modes["codebase"]["available"] and modes["problem"]["available"]
    assert not modes["build_vs_buy"]["available"] and "search provider" in modes["build_vs_buy"]["reason"]


def test_an_install_without_the_researcher_can_research_nothing(project, tmp_path: Path, monkeypatch) -> None:
    """Capability detection from what is installed (§3.1): a Dridh install from before research has no Researcher."""
    config = tmp_path / "opencode-config"
    (config / "dridh").mkdir(parents=True)
    (config / "dridh" / "install-manifest.json").write_text("{}")
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(config))
    caps = sessions.capabilities(project)
    assert caps["available"] is False and "dridh install" in caps["reason"]
    assert not any(m["available"] for m in caps["modes"])
    with pytest.raises(DridhError, match="not available"):
        start(project)
    (config / "agents" / "dridh").mkdir(parents=True)
    (config / "agents" / "dridh" / "researcher.md").write_text("Role identifier: dridh/researcher\n")
    assert sessions.capabilities(project)["available"] is True
    assert start(project) == "RS-001"


def test_status_is_the_one_payload_both_panels_show(project) -> None:
    start(project)
    with tx(project) as connection:
        sessions.record_plan(connection, "RS-001", {"questions": ["Is refund() idempotent?", "Does the provider retry?"],
                                                    "method": "read the payment code"}, "agent")
        payload = sessions.status(connection, "RS-001")
    assert payload["state"] == "OPEN" and payload["shown_as"] == "Open" and payload["step"] == "capturing"
    assert payload["counts"] == {"captures": 0, "findings": 0, "open_questions": 2, "verified": 0, "corroborated": 0,
                                 "inferred": 0, "contested": 0, "unverified": 0, "questions": 2}
    assert payload["summary"] == ["0 findings · 0 verified", "0 questions resolved · 2 outstanding"]
    assert payload["warnings"] == [] and payload["budget_shown"] is None
    assert set(payload["budget"]) == {"total_tokens", "model_cost_usd", "duration_minutes", "captures", "captured_bytes",
                                      "operations"}
    assert payload["controls"] == ["stop", "change", "close"] and payload["plan_revision"] == 1  # change: steer the brief


# -------------------------------------------------------------------------------------------- budgets


@pytest.mark.parametrize(("limit", "fill"), [
    ("max_total_tokens", lambda c: sessions.record_usage(c, "RS-001", "tokens", 1000)),
    ("max_model_cost_usd", lambda c: sessions.record_usage(c, "RS-001", "cost_usd", 0.5)),
    ("max_operations", lambda c: [sessions.record_usage(c, "RS-001", "operation", 1) for _ in range(10)]),
])
def test_each_budget_limit_pauses_at_the_limit_and_refuses_until_resumed(project, limit: str, fill) -> None:
    start(project)
    small = {"max_total_tokens": 1000, "max_model_cost_usd": 0.5, "max_operations": 10}
    with sqlite3.connect(project.state_db) as connection:
        budget = json.loads(connection.execute("SELECT budget_json FROM research_session").fetchone()[0])
        connection.execute("UPDATE research_session SET budget_json=?", (json.dumps({**budget, limit: small[limit]}),))
    with tx(project) as connection:
        fill(connection)
    with pytest.raises(DridhError, match="budget limit"):
        with tx(project) as connection:
            sessions.require_open(connection, "RS-001", "agent")
    # the pause is stored even though the operation was refused
    assert state(project) == ("PAUSED", "budget")
    with pytest.raises(DridhError, match="not open"):
        with tx(project) as connection:
            sessions.require_open(connection, "RS-001", "agent")


def test_a_pause_the_researcher_takes_itself_is_not_shown_as_a_limit_reached(project) -> None:
    """Found reviewing the panels: the Researcher's own research.pause (taken when a limit is near) was shown as "a budget
    limit was reached" beside a meter at 0 tokens. Only a limit Dridh measured says it was reached."""
    start(project)
    with tx(project) as connection:
        sessions.agent_pause(connection, "RS-001", "agent", ["Which tests call refund()?"])
    with tx(project) as connection:
        own = sessions.status(connection, "RS-001")
    assert own["shown_as"] == "Paused by the Researcher: a budget limit is near"
    assert own["pause_detail"] == "Unanswered: Which tests call refund()?" and "still unanswered" in own["next"]
    assert own["budget_shown"] is None  # nothing is near its limit: no meter claiming one was reached
    start(project, "Q2", new=True)
    with tx(project) as connection:
        sessions.record_usage(connection, "RS-002", "tokens", json.loads(sessions.get(connection, "RS-002")["budget_json"])["max_total_tokens"])
    with pytest.raises(DridhError, match="budget limit"):
        with tx(project) as connection:
            sessions.require_open(connection, "RS-002", "agent")
    with tx(project) as connection:
        measured = sessions.status(connection, "RS-002")
    assert measured["shown_as"] == "Paused: a budget limit was reached"
    assert measured["budget_shown"]["reason"] == "limit reached" and measured["budget_shown"]["percent"] == 100


def _turn(connection, started: datetime, ended: datetime | None, *, first_operation: datetime | None = None) -> None:
    """A Researcher turn as the execution log records it: its start, its first research operation (by default at its
    start) and its end."""
    connection.execute("INSERT INTO research_execution (session_id, opencode_session_id, active, outcome, created_at, settled_at, "
                       "first_operation_at) VALUES ('RS-001', 'ses_r', ?, ?, ?, ?, ?)",
                       (0 if ended else 1, "succeeded" if ended else None, started.isoformat(),
                        ended.isoformat() if ended else None, (first_operation or started).isoformat()))


def test_captures_and_captured_size_and_duration_count_towards_the_budget(project) -> None:
    start(project)
    now = datetime.now(UTC)
    with tx(project) as connection:
        evidence.capture_code(connection, project, session_id="RS-001", repository="orders", root=project.project_root,
                              path="orders/payments.py", actor="a")
        _turn(connection, now, None)  # the Researcher is working
        used = sessions.usage(connection, "RS-001", now=now + timedelta(minutes=20))
    assert used["captures"] == 1 and used["captured_bytes"] > 0 and 19.9 <= used["duration_minutes"] <= 20.1


def test_research_time_counts_only_the_researchers_turns(project) -> None:
    """An open session that waits (for the person, or with nothing running) does not use its time budget."""
    start(project)
    now = datetime.now(UTC)
    with tx(project) as connection:
        _turn(connection, now, now + timedelta(minutes=10))  # a ten-minute turn, then nothing for hours
        sessions.record_step_usage(connection, "RS-001", (1000, True), 0.01)  # its one model step, reported in full
        later = sessions.usage(connection, "RS-001", now=now + timedelta(hours=9))
        assert 9.9 <= later["duration_minutes"] <= 10.1
        assert sessions.exceeded(connection, "RS-001", now=now + timedelta(hours=9)) == []


def test_a_turn_without_a_recorded_end_counts_at_most_the_turn_time_limit(project) -> None:
    start(project)
    now = datetime.now(UTC)
    with tx(project) as connection:
        limit = json.loads(sessions.get(connection, "RS-001")["budget_json"])["max_turn_minutes"]
        _turn(connection, now, None)
        used = sessions.usage(connection, "RS-001", now=now + timedelta(hours=9))
    assert used["duration_minutes"] == pytest.approx(limit, abs=0.2)


def test_research_time_starts_at_the_first_research_operation_not_at_the_turns_start(project) -> None:
    """The turn starts at 10:00, its first research operation comes at 10:05 and it ends at 10:15: 10 minutes."""
    start(project)
    at = datetime.now(UTC)
    with tx(project) as connection:
        _turn(connection, at, at + timedelta(minutes=15), first_operation=at + timedelta(minutes=5))
        used = sessions.usage(connection, "RS-001", now=at + timedelta(hours=1))
    assert used["duration_minutes"] == pytest.approx(10, abs=0.1)


def test_a_turn_that_ended_counts_in_full_even_past_the_turn_time_limit(project) -> None:
    start(project)
    at = datetime.now(UTC)
    with tx(project) as connection:
        limit = json.loads(sessions.get(connection, "RS-001")["budget_json"])["max_turn_minutes"]
        _turn(connection, at, at + timedelta(minutes=limit + 15))
        used = sessions.usage(connection, "RS-001", now=at + timedelta(hours=9))
    assert used["duration_minutes"] == pytest.approx(limit + 15, abs=0.1)


def test_a_turn_with_no_research_operation_yet_counts_no_research_time(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 1)  # the turn started; it has not done research yet
    with tx(project) as connection:
        assert sessions.usage(connection, "RS-001", now=datetime.now(UTC) + timedelta(minutes=20))["duration_minutes"] == 0
    operation(project, V(1))  # its first research operation: research time starts now
    with tx(project) as connection:
        used = sessions.usage(connection, "RS-001", now=datetime.now(UTC) + timedelta(minutes=5))
    assert used["duration_minutes"] == pytest.approx(5, abs=0.1)


def test_time_while_paused_is_not_research_time(project) -> None:
    start(project)
    now = datetime.now(UTC)
    with tx(project) as connection:
        sessions.stop(connection, "RS-001", "cli:person")  # paused from now on
        _turn(connection, now + timedelta(minutes=1), now + timedelta(minutes=15))
        used = sessions.usage(connection, "RS-001", now=now + timedelta(hours=1))
    assert used["duration_minutes"] < 0.1


def test_the_researcher_pauses_itself_at_a_budget_and_says_what_is_unanswered(project) -> None:
    start(project)
    with tx(project) as connection:
        result = sessions.agent_pause(connection, "RS-001", "agent", ["Does the provider retry?"])
    assert result["paused"] and result["pause_reason"] == "budget" and "provider retry" in result["pause_detail"]


# ----------------------------------------------------------------------------------- stop, resume, close


def test_after_stop_every_operation_is_refused_earlier_work_stays_and_resume_continues(project) -> None:
    start(project)
    with tx(project) as connection:
        record = evidence.capture_code(connection, project, session_id="RS-001", repository="orders",
                                       root=project.project_root, path="orders/payments.py", actor="a")
        findings.record_finding(connection, project, session_id="RS-001", claim="refund() returns the amount.",
                                classification="VERIFIED", evidence=[f"{record['evidence_id']}.1"], actor="a")
        sessions.stop(connection, "RS-001", "cli:person")
    assert state(project) == ("PAUSED", "stopped")
    with pytest.raises(DridhError):
        with tx(project) as connection:
            evidence.capture_code(connection, project, session_id="RS-001", repository="orders",
                                  root=project.project_root, path="orders/payments.py", lines=(1, 1), actor="a")
    with pytest.raises(DridhError):
        with tx(project) as connection:
            findings.record_finding(connection, project, session_id="RS-001", claim="x", classification="UNVERIFIED",
                                    evidence=[], why_unverified="y", actor="a")
    with pytest.raises(DridhError):
        with tx(project) as connection:
            sessions.require_open(connection, "RS-001", "agent")
    with tx(project) as connection:
        assert len(findings.list_findings(connection, "RS-001")) == 1  # earlier work remains
        sessions.resume(connection, "RS-001", "cli:person")
    assert state(project) == ("OPEN", None)
    with tx(project) as connection:
        sessions.close(connection, "RS-001", "cli:person")
    with pytest.raises(DridhError):
        with tx(project) as connection:
            sessions.resume(connection, "RS-001", "cli:person")
    with sqlite3.connect(project.state_db) as connection, pytest.raises(sqlite3.DatabaseError, match="read-only"):
        connection.execute("UPDATE research_session SET state='OPEN'")


@pytest.mark.parametrize("command", ["stop", "resume", "close"])
def test_stop_resume_and_close_are_refused_to_agents(project, command: str) -> None:
    start(project)
    dridh = Path(sys.executable).with_name("dridh")
    result = subprocess.run([str(dridh), "research", command, "RS-001", "--project", str(project.project_root), "--json"],
                            capture_output=True, text=True, timeout=60, env={**os.environ, "DRIDH_AGENT_SESSION": "1"})
    assert result.returncode != 0 and "agent" in (result.stdout + result.stderr).lower()
    assert state(project) == ("OPEN", None)


def test_the_cli_stop_and_resume_work_for_a_person(project) -> None:
    start(project)
    dridh = Path(sys.executable).with_name("dridh")
    env = {k: v for k, v in os.environ.items() if k != "DRIDH_AGENT_SESSION"}
    stopped = subprocess.run([str(dridh), "research", "stop", "RS-001", "--project", str(project.project_root), "--json"],
                             capture_output=True, text=True, timeout=60, env=env)
    assert stopped.returncode == 0, stopped.stderr
    assert json.loads(stopped.stdout)["shown_as"] == "Stopped by you"
    resumed = subprocess.run([str(dridh), "research", "resume", "RS-001", "--project", str(project.project_root), "--json"],
                             capture_output=True, text=True, timeout=60, env=env)
    assert resumed.returncode == 0 and json.loads(resumed.stdout)["state"] == "OPEN"


def test_a_session_stopped_by_the_person_and_resumed_from_the_panel_is_open_with_stop_change_close(project) -> None:
    """The desktop card's Resume runs exactly `research resume RS-N` (the command table lists it): afterwards both panels read
    the session as Open, with the controls of an open session. (A 2.5 desktop journey step checks the same on the screen.)"""
    from dridh.ui.state import workspace_state

    start(project)
    dridh = Path(sys.executable).with_name("dridh")
    env = {k: v for k, v in os.environ.items() if k != "DRIDH_AGENT_SESSION"}
    with tx(project) as connection:
        sessions.stop(connection, "RS-001", "cli:person")
    before = workspace_state(project)["research"]["sessions"][0]
    assert (before["shown_as"], before["controls"]) == ("Stopped by you", ["resume", "change", "close"])
    resumed = subprocess.run([str(dridh), "research", "resume", "RS-001", "--json", "--project", str(project.project_root)],
                             capture_output=True, text=True, timeout=60, env=env)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    after = workspace_state(project)["research"]["sessions"][0]
    assert (after["state"], after["shown_as"], after["controls"]) == ("OPEN", "Open", ["stop", "change", "close"])
    # resuming again is a no-op, not an error: the person may press it twice
    again = subprocess.run([str(dridh), "research", "resume", "RS-001", "--json", "--project", str(project.project_root)],
                           capture_output=True, text=True, timeout=60, env=env)
    assert again.returncode == 0 and json.loads(again.stdout)["resumed"] is False


# ----------------------------------------------------------------------------- execution events (§3.2)


def test_events_pause_only_the_bound_session_with_the_right_reason(project) -> None:
    start(project)
    start(project, "Another question", new=True)
    bind(project, "RS-001", OC)
    bind(project, "RS-002", OTHER)
    event(project, "session.execution.started", 10)
    event(project, "session.execution.interrupted", 12, data={"reason": "user"})
    assert state(project, "RS-001") == ("PAUSED", "interrupted") and state(project, "RS-002") == ("OPEN", None)
    with tx(project) as connection:
        assert sessions.get(connection, "RS-001")["pause_detail"] == "user"


def test_a_failed_turn_pauses_with_the_redacted_error(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 1)
    fake_key = "sk-" + "ABCDEFGHIJKLMNOPQRSTUVWX"  # assembled here so the repository's secret scan sees no key
    event(project, "session.execution.failed", 2, data={"error": {"type": "api", "message": f"rate limited {fake_key}"}})
    assert state(project) == ("PAUSED", "failed")
    with tx(project) as connection:
        detail = sessions.get(connection, "RS-001")["pause_detail"]
    assert "rate limited" in detail and fake_key not in detail


def test_a_late_interrupted_after_stop_does_not_overwrite_stopped(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 1)
    with tx(project) as connection:
        sessions.stop(connection, "RS-001", "cli:person")
    event(project, "session.execution.interrupted", 2, data={"reason": "user"})
    assert state(project) == ("PAUSED", "stopped")


def test_a_tool_abort_then_the_turns_interrupted_and_a_repeated_event_are_one_transition(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 1)
    with tx(project) as connection:
        executions.on_tool_abort(connection, "RS-001", OC)
    event(project, "session.execution.interrupted", 2, data={"reason": "user"})
    assert event(project, "session.execution.interrupted", 2)["conclusion"] == "ignored: already applied"
    with tx(project) as connection:
        paused = connection.execute("SELECT count(*) FROM research_session_event WHERE event='paused'").fetchone()[0]
    assert paused == 1 and state(project) == ("PAUSED", "interrupted")


def test_a_succeeded_turn_keeps_the_session_open_and_pairs_only_once(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 1)
    assert event(project, "session.execution.succeeded", 5, continuous_from=0)["conclusion"] == "paired: succeeded"
    assert state(project) == ("OPEN", None)
    assert event(project, "session.execution.failed", 6)["applied"] is False  # the execution is already paired


def test_a_gap_means_the_terminal_is_not_paired_and_the_outcome_is_unknown(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 10)
    result = event(project, "session.execution.succeeded", 20, continuous_from=15)  # 11..14 were missed
    assert result["conclusion"].startswith("ignored: not paired") and state(project) == ("PAUSED", "outcome_unknown")


def test_b_missed_then_c_live_is_not_paired_with_b_but_replay_recovers_both(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 10)  # B
    event(project, "session.execution.started", 20, continuous_from=15)  # C (B's terminal was missed)
    assert state(project) == ("PAUSED", "outcome_unknown")  # B settled unknown
    event(project, "session.execution.succeeded", 25, continuous_from=15)  # C's terminal, live
    with tx(project) as connection:
        history = executions.history(connection, "RS-001")
    assert history[0]["outcome"] == "unknown" and history[1]["outcome"] == "succeeded"
    # replay fills the gap: B's own terminal at 12 is paired with B and refines the unknown
    result = event(project, "session.execution.interrupted", 12, continuous_from=0, source="replay", data={"reason": "shutdown"})
    assert result["conclusion"].startswith("refined: interrupted")
    assert state(project) == ("PAUSED", "interrupted")


@pytest.mark.parametrize(("terminal", "reason"), [("session.execution.interrupted", "interrupted"),
                                                  ("session.execution.failed", "failed"),
                                                  ("session.execution.succeeded", "awaiting_resume")])
def test_outcome_unknown_is_refined_only_by_a_paired_terminal_of_that_execution(project, terminal: str, reason: str) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 10)
    with tx(project) as connection:
        executions.reconcile(connection, opencode_session_id=OC, idle=UNAVAILABLE)
    assert state(project) == ("PAUSED", "outcome_unknown")
    event(project, terminal, 30, continuous_from=0, source="replay", data={"reason": "user"})
    assert state(project) == ("PAUSED", reason)
    assert event(project, terminal, 30, source="replay")["applied"] is False  # a duplicate changes nothing


def test_an_unpaired_terminal_leaves_outcome_unknown(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 10)
    with tx(project) as connection:
        executions.reconcile(connection, opencode_session_id=OC, idle=UNAVAILABLE)
    event(project, "session.execution.succeeded", 30, continuous_from=20, source="replay")
    assert state(project) == ("PAUSED", "outcome_unknown")


def test_after_resume_a_late_terminal_of_the_old_execution_changes_only_its_history(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 10)  # A
    with tx(project) as connection:
        executions.reconcile(connection, opencode_session_id=OC, idle=UNAVAILABLE)
        sessions.resume(connection, "RS-001", "cli:person")
    event(project, "session.execution.started", 40, continuous_from=0)  # B
    event(project, "session.execution.failed", 12, continuous_from=0, source="replay")  # A's late terminal
    assert state(project) == ("OPEN", None)
    with tx(project) as connection:
        history = executions.history(connection, "RS-001")
    assert history[0]["outcome"] == "failed" and history[-1]["outcome"] is None and history[-1]["active"] == 1


def test_a_terminal_older_than_the_active_start_is_ignored(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 50)
    assert event(project, "session.execution.failed", 40)["applied"] is False
    assert state(project) == ("OPEN", None)


def test_events_for_an_unbound_conversation_are_ignored(project) -> None:
    start(project)
    bind(project)
    assert event(project, "session.execution.failed", 3, oc="ses_unrelated_9")["applied"] is False
    assert state(project) == ("OPEN", None)


def test_a_turn_that_starts_before_its_first_research_call_is_paired_when_it_ends(project) -> None:
    """The Researcher's turn starts (and the plugin forwards it) before its first research call binds the conversation:
    the start is held, adopted at binding, and the turn's interrupted event then pairs with it (seen in the real app)."""
    start(project)
    assert event(project, "session.execution.started", 2)["applied"] is False  # not bound yet: held
    operation(project, UNSET)  # the first research call binds it and adopts the held start
    assert event(project, "session.execution.interrupted", 9, data={"reason": "user"})["conclusion"] == "paired: interrupted"
    assert state(project) == ("PAUSED", "interrupted")


def test_a_held_start_of_a_turn_that_already_ended_is_not_adopted(project) -> None:
    start(project)
    event(project, "session.execution.started", 2)
    event(project, "session.execution.succeeded", 3)  # that turn ended before any research call
    operation(project, UNSET)
    with tx(project) as connection:
        row = connection.execute("SELECT started_seq FROM research_execution").fetchone()
    assert row[0] is None


# ------------------------------------------------------------------------------- operations and idle


@pytest.mark.parametrize(("first", "later"), [(V(1000), V(1000)), (UNSET, UNSET)])
def test_an_operation_with_the_recorded_idle_keeps_the_execution_running(project, first, later) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 1)
    operation(project, first)
    operation(project, later)
    assert state(project) == ("OPEN", None)


@pytest.mark.parametrize(("first", "later"), [(V(1000), V(2000)), (UNSET, V(1000)), (V(1000), UNAVAILABLE),
                                              (UNAVAILABLE, V(1000))])
def test_a_different_or_unavailable_idle_settles_the_execution_and_refuses_the_operation(project, first, later) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 1)
    operation(project, first)
    with pytest.raises(DridhError, match="refused"):
        operation(project, later)
    assert state(project) == ("PAUSED", "outcome_unknown")


def test_known_unset_then_a_value_then_replay_supplies_the_real_outcome(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 1)
    operation(project, UNSET)
    with pytest.raises(DridhError):
        operation(project, V(500))
    with tx(project) as connection:
        assert evidence.list_evidence(connection, project, "RS-001") == []  # nothing was written
    event(project, "session.execution.succeeded", 4, continuous_from=0, source="replay")
    assert state(project) == ("PAUSED", "awaiting_resume")


# --------------------------------------------------------------------------------------- reconciliation


def test_reconcile_with_idle_unchanged_waits_and_with_idle_changed_is_unknown(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 1)
    operation(project, V(1000))
    with tx(project) as connection:
        assert executions.reconcile(connection, opencode_session_id=OC, idle=V(1000))["conclusion"] == "still running"
    assert state(project) == ("OPEN", None)
    with tx(project) as connection:
        result = executions.reconcile(connection, opencode_session_id=OC, idle=V(2000))
    assert "may belong to a later turn" in result["conclusion"] and state(project) == ("PAUSED", "outcome_unknown")


def test_reconcile_past_the_turn_time_limit_is_unknown(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 1)
    operation(project, V(1000))
    with tx(project) as connection:
        result = executions.reconcile(connection, opencode_session_id=OC, idle=V(1000),
                                      now=datetime.now(UTC) + timedelta(hours=3))
    assert "turn time limit" in result["conclusion"] and state(project) == ("PAUSED", "outcome_unknown")


def test_reconcile_with_a_changed_busy_or_no_recorded_values_is_unknown(project) -> None:
    start(project)
    bind(project)
    event(project, "session.execution.started", 1)
    with tx(project) as connection:  # no research operation yet: nothing recorded to compare with
        assert "no recorded values" in executions.reconcile(connection, opencode_session_id=OC, idle=V(1000))["conclusion"]
    assert state(project) == ("PAUSED", "outcome_unknown")


def test_session_summaries_never_establish_an_outcome(project) -> None:
    """Only events pair; reconcile never applies a success, failure or interruption from a read."""
    start(project)
    bind(project)
    event(project, "session.execution.started", 1)
    operation(project, V(1000))
    with tx(project) as connection:
        executions.reconcile(connection, opencode_session_id=OC, idle=V(1001), busy=999)
        assert executions.history(connection, "RS-001")[0]["outcome"] == "unknown"


# ------------------------------------------------------------------------------------------- panels (§8.4)


def test_both_panels_read_the_same_research_status_from_ui_state(project) -> None:
    from dridh.ui.state import research_summary, workspace_state

    start(project)
    with tx(project) as connection:
        sessions.stop(connection, "RS-001", "cli:person")
    summary = workspace_state(project)["research"]
    assert summary == research_summary(project)
    shown = summary["sessions"][0]
    assert (shown["session_id"], shown["shown_as"], shown["controls"]) == ("RS-001", "Stopped by you", ["resume", "change", "close"])
    assert shown["next"].startswith("Resume")
    with tx(project) as connection:
        sessions.close(connection, "RS-001", "cli:person")
    after = research_summary(project)
    assert after["sessions"] == [] and after["closed"]["controls"] == []  # no control a closed session cannot use


def test_the_research_list_puts_what_needs_the_person_first_and_says_each_state_once(project) -> None:
    """From the UX review: stopped and open sessions were listed above dossiers waiting for a decision, and a card said
    "Dossier in review · in review"."""
    from dridh.ui.state import research_summary

    for question in ("Q1", "Q2", "Q3", "Q4", "Q5"):
        start(project, question, new=True)
    with tx(project) as connection:
        sessions.stop(connection, "RS-002", "cli:person")
        connection.execute("UPDATE research_session SET state='IN_REVIEW' WHERE id='RS-003'")
        connection.execute("UPDATE research_session SET state='APPROVED' WHERE id='RS-004'")
    listed = research_summary(project)["sessions"]
    assert [s["session_id"] for s in listed] == ["RS-003", "RS-002", "RS-005", "RS-001", "RS-004"]
    shown = {s["session_id"]: s for s in listed}
    assert shown["RS-003"]["step_shown"] is None and shown["RS-004"]["step_shown"] is None  # the state says it all
    assert shown["RS-001"]["step_shown"] == shown["RS-001"]["step"] and shown["RS-002"]["step_shown"]


def test_the_panels_show_what_the_research_established_by_classification() -> None:
    from dridh.research.sessions import _summary, _warnings

    counts = {"findings": 6, "verified": 2, "corroborated": 1, "inferred": 1, "contested": 1, "unverified": 1,
              "validation": "passing", "questions": 3, "open_questions": 1}
    assert _summary(counts, None) == ["6 findings · 2 verified · 1 corroborated · 1 inferred", "Validation passing",
                                      "2 questions resolved · 1 outstanding"]
    assert _warnings(counts, None) == ["1 contested finding", "1 unverified finding"]
    stale = {"status": "IN_REVIEW", "stale": True, "revision": 1}
    assert _summary(counts, stale)[-1] == "Dossier in review · revision 1"
    assert _warnings(counts, stale)[0].startswith("Evidence changed since capture. Approval is blocked")  # never silent
    # From the UX review: after the person requested changes, the card still told them to request changes.
    for decided in ("CHANGES_REQUESTED", "REJECTED"):
        assert not any("Evidence changed" in w for w in _warnings(counts, {**stale, "status": decided}))
    assert "approved dossier cites has changed" in _warnings(counts, {**stale, "status": "APPROVED"})[0]


@pytest.mark.parametrize(("used", "running", "state", "reason", "shown"), [
    (790, False, "OPEN", None, "near limit"),        # idle, 79%: shown (warned from 75%)
    (750, False, "OPEN", None, "near limit"),        # 75%: the first warning
    (700, False, "OPEN", None, None),                # 70%: hidden
    (1000, False, "OPEN", None, "near limit"),       # 100%
    (100, True, "OPEN", None, "running"),            # running: one compact indicator
    (1000, False, "PAUSED", "budget", "limit reached"),
    (100, False, "PAUSED", "stopped", None),         # paused by the person, far from a limit
    (900, True, "IN_REVIEW", None, None),            # in review, decided or closed: never
    (900, False, "APPROVED", None, None),
    (900, False, "REJECTED", None, None),
    (900, False, "CLOSED", None, None),
])
def test_one_budget_shows_only_when_it_matters(used, running, state, reason, shown) -> None:
    """Budgets are about cost and safety, never research quality."""
    from dridh.research.sessions import _budget_shown

    budget = {"operations": {"used": used, "limit": 1000}, "total_tokens": {"used": 10, "limit": 400000}}
    hit = [("operations", "limit reached")] if state == "PAUSED" and reason == "budget" else []
    result = _budget_shown(budget, running, state, hit)
    assert (result or {}).get("reason") == shown
    if result:
        assert result["name"] == "operations" and result["percent"] == round(used / 10)  # the one closest to its limit


# ----------------------------------------------------------------------------------- tokens and cost, as reported


FULL_STEP = {"tokens": {"input": 1200, "output": 300, "reasoning": 50, "cache": {"read": 4000, "write": 0}}, "cost": 0.0042}


def completeness(info, session_id: str = "RS-001") -> dict[str, str]:
    with tx(info) as connection:
        return {name: value["state"] for name, value in sessions.completeness(connection, session_id).items()}


def test_each_model_step_counts_its_tokens_and_cost_against_the_budget(project) -> None:
    start(project)
    bind(project)
    assert event(project, "session.step.ended", 5, continuous_from=0, data=FULL_STEP)["conclusion"] == "usage recorded"
    assert event(project, "session.step.ended", 5, data=FULL_STEP)["conclusion"] == "ignored: already applied"  # once per step
    with tx(project) as connection:
        used = sessions.usage(connection, "RS-001")
        status = sessions.status(connection, "RS-001")
    # input 1200 + output 300 + reasoning 50 + cache write 0; the 4000 cache reads are kept apart, never counted
    assert used["total_tokens"] == 1550 and used["cache_read_tokens"] == 4000 and used["model_cost_usd"] == pytest.approx(0.0042)
    assert status["budget"]["total_tokens"]["completeness"] == "complete" == status["budget"]["model_cost_usd"]["completeness"]


def test_with_no_usage_events_after_a_turn_the_totals_are_unavailable_not_zero(project) -> None:
    from dridh.research import view

    start(project)
    bind(project)
    event(project, "session.execution.started", 1)
    operation(project, V(1))
    assert completeness(project) == {"total_tokens": "complete", "model_cost_usd": "complete"}  # nothing ended yet
    event(project, "session.execution.succeeded", 2)  # the turn ended and no step reported anything
    assert completeness(project) == {"total_tokens": "unavailable", "model_cost_usd": "unavailable"}
    with tx(project) as connection:
        rows = {row["name"]: row for row in view._budget(sessions.status(connection, "RS-001"))}
    assert rows["total_tokens"]["used"] is None and rows["total_tokens"]["text"] == "tokens: not reported by the model provider"
    assert rows["model_cost_usd"]["text"] == "USD: not reported by the model provider"
    assert rows["captures"]["used"] == 0 and "text" not in rows["captures"]  # what Dridh counts itself is always known


def test_a_partial_token_breakdown_is_never_taken_for_the_whole(project) -> None:
    from dridh.research import view

    start(project)
    bind(project)
    assert event(project, "session.step.ended", 6, data={"tokens": {"input": 100}, "cost": 0.001})["conclusion"] == \
        "usage recorded in part"
    assert completeness(project) == {"total_tokens": "partial", "model_cost_usd": "complete"}
    with tx(project) as connection:
        rows = {row["name"]: row for row in view._budget(sessions.status(connection, "RS-001"))}
    assert rows["total_tokens"]["text"].startswith("tokens: at least 100 of ")
    assert "some model steps reported only part of it" in rows["total_tokens"]["text"]


def test_a_step_with_no_figure_after_a_complete_one_makes_the_total_partial(project) -> None:
    start(project)
    bind(project)
    event(project, "session.step.ended", 5, data=FULL_STEP)
    event(project, "session.step.ended", 6, data={"tokens": {"input": "many"}, "cost": -1})  # nothing usable
    assert completeness(project) == {"total_tokens": "partial", "model_cost_usd": "partial"}
    with tx(project) as connection:
        assert sessions.usage(connection, "RS-001")["total_tokens"] == 1550  # a lower bound, never more than reported


def test_a_gap_in_the_event_history_marks_the_totals_as_possibly_incomplete(project) -> None:
    start(project)
    bind(project)
    event(project, "session.step.ended", 5, data=FULL_STEP)
    assert completeness(project)["total_tokens"] == "complete"
    event(project, "session.step.ended", 9, continuous_from=9, data=FULL_STEP)  # 6 to 8 were never seen
    assert completeness(project) == {"total_tokens": "gap", "model_cost_usd": "gap"}


def test_a_set_limit_never_passes_on_a_total_that_cannot_be_established(project) -> None:
    start(project)
    bind(project)
    event(project, "session.step.ended", 5, data={"tokens": {"input": 100}})  # tokens in part, no cost
    with tx(project) as connection:
        over = sessions.exceeded(connection, "RS-001")
    assert any(o.startswith("tokens cannot be established (some model steps reported only part of it)") for o in over)
    assert any(o.startswith("USD cannot be established (not reported by the model provider)") for o in over)


def test_resuming_goes_on_with_the_figure_as_it_stands_and_a_later_incomplete_step_pauses_again(project) -> None:
    start(project)
    bind(project)
    event(project, "session.step.ended", 5, data={"tokens": {"input": 100}, "cost": 0.001})
    with tx(project) as connection:
        assert sessions.check_before_model_call(connection, "RS-001", "opencode:model.request")
        assert sessions.get(connection, "RS-001")["pause_reason"] == "budget"
        sessions.resume(connection, "RS-001", "cli:person")
        assert sessions.check_before_model_call(connection, "RS-001", "opencode:model.request") is None
        assert sessions.get(connection, "RS-001")["state"] == "OPEN"
    assert completeness(project)["total_tokens"] == "partial"  # still said: the person went on with it as it stands
    event(project, "session.step.ended", 6, data={"tokens": {"input": 100}, "cost": 0.001})
    with tx(project) as connection:
        assert sessions.check_before_model_call(connection, "RS-001", "opencode:model.request")


def test_the_budget_is_checked_before_each_model_call_not_only_before_the_next_research_operation(project) -> None:
    start(project)
    bind(project)
    with tx(project) as connection:
        limit = json.loads(sessions.get(connection, "RS-001")["budget_json"])["max_total_tokens"]
    event(project, "session.step.ended", 5, data={"tokens": {"input": limit, "output": 0, "reasoning": 0,
                                                             "cache": {"read": 0, "write": 0}}, "cost": 0.0})
    assert state(project) == ("OPEN", None)  # nothing has asked yet
    with tx(project) as connection:
        refused = sessions.check_before_model_call(connection, "RS-001", "opencode:model.request")
    assert refused and "paused at its budget" in refused and state(project) == ("PAUSED", "budget")
    with tx(project) as connection:  # and the next call too, until the limit is raised or the person resumes
        assert sessions.check_before_model_call(connection, "RS-001", "opencode:model.request")


def test_model_steps_that_end_before_the_first_research_call_count_once_it_binds(project) -> None:
    start(project)
    assert event(project, "session.execution.started", 1)["conclusion"] == "not bound to a research session"
    assert event(project, "session.step.ended", 2, data=FULL_STEP)["conclusion"] == "not bound to a research session"
    operation(project, V(1))  # the first research call binds the conversation: the held step is this turn's
    operation(project, V(1))
    with tx(project) as connection:
        assert sessions.usage(connection, "RS-001")["total_tokens"] == 1550  # once
    event(project, "session.step.ended", 3, continuous_from=1, data=FULL_STEP)
    with tx(project) as connection:
        assert sessions.usage(connection, "RS-001")["total_tokens"] == 3100  # the 8,000 cache reads are not counted
    assert completeness(project)["total_tokens"] == "complete"


def test_a_brief_that_names_the_browser_says_its_signed_in_pages_go_to_the_model() -> None:
    model = {"recipients": [{"role": "dridh/researcher", "model": "m", "provider": "p", "label": "Remote"}]}
    plain = sessions._disclosure_line(model, {"sources": [{"kind": "web"}]})
    with_browser = sessions._disclosure_line(model, {"sources": [{"kind": "web"}, {"kind": "browser"}]})
    assert "signed-in" not in plain
    assert with_browser.startswith(plain) and "Pages from your signed-in browser are read with your logins, sent to the Researcher's model" in with_browser


def test_cache_reads_are_reported_beside_the_total_never_counted(project) -> None:
    """The bug behind "437,272 of 400,000 tokens, 1 page, 0 findings": with most of a long context cached, every
    step counted its cached context again. Counted: input + output + reasoning + cache write."""
    from dridh.research import view

    start(project)
    bind(project)
    step = {"tokens": {"input": 2000, "output": 500, "reasoning": 0, "cache": {"read": 50000, "write": 0}}, "cost": 0.01}
    assert event(project, "session.step.ended", 5, continuous_from=0, data=step)["conclusion"] == "usage recorded"
    with tx(project) as connection:
        used = sessions.usage(connection, "RS-001")
        status = sessions.status(connection, "RS-001")
        rows = {row["name"]: row for row in view._budget(status)}
    assert used["total_tokens"] == 2500 and used["cache_read_tokens"] == 50000
    assert status["budget"]["total_tokens"]["cache_reads"] == 50000
    assert rows["total_tokens"]["text"] == "tokens: 2,500 of 4,000,000 · cache reads 50,000 (not counted)"


def test_a_limit_is_warned_at_75_and_90_percent_before_it_pauses(project) -> None:
    start(project)
    bind(project)
    with tx(project) as connection:
        limit = sessions.status(connection, "RS-001")["budget"]["total_tokens"]["limit"]
        assert sessions.status(connection, "RS-001")["budget_warnings"] == []

    def step_with(tokens: int, seq: int) -> dict:
        data = {"tokens": {"input": tokens, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}, "cost": 0.001}
        return event(project, "session.step.ended", seq, continuous_from=0 if seq == 5 else seq - 1, data=data)

    step_with(int(limit * 0.75), 5)
    with tx(project) as connection:
        warned = {w["name"]: w["percent"] for w in sessions.status(connection, "RS-001")["budget_warnings"]}
        shown = sessions.status(connection, "RS-001")["budget_shown"]
    assert warned["total_tokens"] == 75 and shown and shown["name"] == "total_tokens" and shown["reason"] == "near limit"

    step_with(int(limit * 0.15), 6)
    with tx(project) as connection:
        warned = {w["name"]: w["percent"] for w in sessions.status(connection, "RS-001")["budget_warnings"]}
        shown = sessions.status(connection, "RS-001")["budget_shown"]
    assert warned["total_tokens"] == 90 and shown["percent"] == 90  # before the pause at 100%


def test_resume_refuses_while_a_limit_is_reached_and_names_used_of_allowed(project) -> None:
    from dridh.common.errors import ErrorCode

    start(project)
    bind(project)
    with sqlite3.connect(project.state_db) as connection:
        budget = json.loads(connection.execute("SELECT budget_json FROM research_session").fetchone()[0])
        connection.execute("UPDATE research_session SET budget_json=?", (json.dumps({**budget, "max_total_tokens": 1000}),))
    step = {"tokens": {"input": 2000, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}, "cost": 0.001}
    event(project, "session.step.ended", 5, continuous_from=0, data=step)
    with tx(project) as connection:
        sessions.pause(connection, "RS-001", "budget", "agent")
        with pytest.raises(DridhError) as raised:
            sessions.resume(connection, "RS-001", "cli:person")
        assert raised.value.code is ErrorCode.BUDGET_EXCEEDED
        assert any("tokens 2,000 of 1,000" in detail for detail in raised.value.details), raised.value.details
        assert "form in your chat" in (raised.value.recovery or "")
        # raising the limit is the way out, then resume works - and never lowered
        with pytest.raises(DridhError):
            sessions.extend_budget(connection, "RS-001", {"max_total_tokens": 500}, "cli:person")
        sessions.extend_budget(connection, "RS-001", {"max_total_tokens": 10_000}, "cli:person")
        assert sessions.resume(connection, "RS-001", "cli:person")["resumed"] is True


def test_continue_records_the_request_and_hands_the_same_session_back(project) -> None:
    from dridh.hooks import context_text

    start(project)
    bind(project)
    with tx(project) as connection:
        result = sessions.continue_session(connection, "RS-001", "cli:person")
        assert sessions.status(connection, "RS-001")["continue_requested"] is True
    assert result["session_id"] == "RS-001" and result["resumed"] is False  # already open: nothing to resume
    text = context_text({"feature": None, "mode": "new", "research": {"sessions": [{"session_id": "RS-001", "continue_requested": True}]}})
    assert "RS-001: the person asked to continue; hand it to the Researcher now (the same session, never a new one)." in text
    with tx(project) as connection:
        sessions.pause(connection, "RS-001", "interrupted", "agent")
        again = sessions.continue_session(connection, "RS-001", "cli:person")
    assert again["resumed"] is True and again["state"] == "OPEN"


def test_the_research_page_always_carries_the_cache_reads_beside_the_tokens(project) -> None:
    from dridh.research import view

    start(project)
    with tx(project) as connection:
        page = view.build(connection, project, "RS-001")
    tokens = next(row for row in page["budget"] if row["name"] == "total_tokens")
    assert tokens["cache_reads"] == 0  # zero is said, so a panel can write "cache reads: 0, not counted"
    assert all("cache_reads" not in row for row in page["budget"] if row["name"] != "total_tokens")


# ------------------------------------------------------------------- missed usage is counted from the conversation's total


def _total(steps: int, *, cost: float | None = None) -> dict:
    """OpenCode's own total of a conversation after so many FULL_STEPs."""
    part = FULL_STEP["tokens"]
    return {"tokens": {"input": part["input"] * steps, "output": part["output"] * steps, "reasoning": part["reasoning"] * steps,
                       "cache": {"read": part["cache"]["read"] * steps, "write": 0}},
            "cost": FULL_STEP["cost"] * steps if cost is None else cost}


def _step(info, seq: int, *, continuous_from: int = 0, totals: dict | None = None, data: dict | None = None) -> None:
    with tx(info) as connection:
        executions.on_event(connection, opencode_session_id=OC, type_="session.step.ended", seq=seq, event_id=f"evt_{seq}",
                            continuous_from=continuous_from, source="live", data=FULL_STEP if data is None else data, totals=totals)


def _used(info) -> dict:
    with tx(info) as connection:
        return sessions.usage(connection, "RS-001")


def test_missed_steps_are_counted_from_the_total_and_do_not_pause(project) -> None:
    start(project)
    bind(project)
    _step(project, 5, totals=_total(1))
    _step(project, 9, continuous_from=9, totals=_total(4))  # 6 to 8 were never seen: two steps were in them
    assert _used(project)["total_tokens"] == 4 * 1550 and _used(project)["model_cost_usd"] == pytest.approx(4 * 0.0042)
    assert _used(project)["cache_read_tokens"] == 4 * 4000
    assert completeness(project) == {"total_tokens": "complete", "model_cost_usd": "complete"}
    with tx(project) as connection:
        assert sessions.check_before_model_call(connection, "RS-001", "opencode:model.request") is None
        assert sessions.get(connection, "RS-001")["state"] == "OPEN"
    _step(project, 10, continuous_from=9, totals=_total(5))
    assert _used(project)["total_tokens"] == 5 * 1550  # the next step counts once


def test_a_step_already_in_the_total_when_it_arrives_is_not_counted_twice(project) -> None:
    start(project)
    bind(project)
    _step(project, 5, totals=_total(1))
    _step(project, 9, continuous_from=9, totals=_total(4))  # the total was read when step 10 had ended, too
    _step(project, 10, continuous_from=9, totals=_total(4))
    assert _used(project)["total_tokens"] == 4 * 1550


def test_a_gap_without_a_usable_total_pauses_until_a_later_event_settles_it(project) -> None:
    start(project)
    bind(project)
    _step(project, 5, totals=_total(3))
    _step(project, 9, continuous_from=9)  # OpenCode could not be asked
    assert completeness(project)["total_tokens"] == "gap"
    _step(project, 10, continuous_from=9, totals=_total(2))  # a total below what the steps reported proves nothing
    assert completeness(project)["total_tokens"] == "gap"
    _step(project, 11, continuous_from=9, totals=_total(6))
    assert completeness(project)["total_tokens"] == "complete" and _used(project)["total_tokens"] == 6 * 1550


def test_a_lost_limit_check_still_pauses_when_the_total_is_over_the_limit(project) -> None:
    start(project)
    bind(project)
    with tx(project) as connection:
        connection.execute("UPDATE research_session SET budget_json=json_set(budget_json, '$.max_total_tokens', 5000)")
    _step(project, 5, totals=_total(1))
    _step(project, 9, continuous_from=9, totals=_total(4))  # 6,200 tokens, most of them never seen as events
    with tx(project) as connection:
        assert sessions.check_before_model_call(connection, "RS-001", "opencode:model.request")
        shown = sessions.status(connection, "RS-001")["budget_shown"]
    assert shown["name"] == "total_tokens" and shown["reason"] == "limit reached"


def test_a_pause_names_what_stopped_it_never_the_limit_nearest_to_full(project) -> None:
    from dridh.approvals import chat_cards

    start(project)
    bind(project)
    with tx(project) as connection:
        connection.execute("UPDATE research_session SET budget_json=json_set(budget_json, '$.max_operations', 10)")
        sessions.record_usage(connection, "RS-001", "operation", 3)  # 30% of its limit, the nearest to full
    _step(project, 5)
    _step(project, 9, continuous_from=9)
    with tx(project) as connection:
        assert sessions.check_before_model_call(connection, "RS-001", "opencode:model.request")
        status = sessions.status(connection, "RS-001")
    assert status["budget_shown"]["name"] == "total_tokens" and status["budget_shown"]["cause"] == "could not be counted"
    text = chat_cards.paused_text(status)
    assert "No limit was reached" in text and "Tokens: at least 3,100 of 4,000,000" in text and "limit reached)" not in text


def test_a_model_without_a_price_says_the_cost_limit_cannot_stop_it(project) -> None:
    from dridh.approvals import chat_cards
    from dridh.research import view

    start(project)
    bind(project)
    free = {**FULL_STEP, "cost": 0}
    _step(project, 5, data=free)
    with tx(project) as connection:
        status = sessions.status(connection, "RS-001")
        assert sessions.exceeded(connection, "RS-001") == []  # said, never a pause of its own
    row = next(r for r in view._budget(status) if r["name"] == "model_cost_usd")
    assert row["used"] is None and "reports none" in row["text"] and "cannot stop this research" in row["text"]
    assert "cost limit cannot stop this research" in chat_cards.paused_text(status)
    _step(project, 6)  # a step with a price: the limit measures again
    with tx(project) as connection:
        assert "unpriced" not in sessions.status(connection, "RS-001")["budget"]["model_cost_usd"]


# ----------------------------------------------------------- a turn cut off from Dridh's view still ends as it ended


def _turn_event(info, type_: str, seq: int, busy: int | None, *, continuous_from: int = 0, data: dict | None = None) -> dict:
    with tx(info) as connection:
        return executions.on_event(connection, opencode_session_id=OC, type_=type_, seq=seq, event_id=f"evt_{seq}", continuous_from=continuous_from,
                                   data=data or {}, turn={} if busy is None else {"busy": busy})


def test_a_turn_that_ends_after_a_cut_is_paired_by_opencodes_own_record(project) -> None:
    start(project)
    operation(project, V(1))
    _turn_event(project, "session.execution.started", 10, 500)
    ended = _turn_event(project, "session.execution.succeeded", 40, 500, continuous_from=30)  # 11 to 29 were missed
    assert ended["conclusion"] == "paired: succeeded" and state(project) == ("OPEN", None)


@pytest.mark.parametrize("busy", [None, 700])
def test_an_end_that_may_belong_to_another_turn_is_still_not_taken(project, busy: int | None) -> None:
    start(project)
    operation(project, V(1))
    _turn_event(project, "session.execution.started", 10, 500)
    ended = _turn_event(project, "session.execution.succeeded", 40, busy, continuous_from=30)
    assert "not paired" in ended["conclusion"] and state(project) == ("PAUSED", "outcome_unknown")


@pytest.mark.parametrize(("outcome", "expected"), [("succeeded", ("OPEN", None)), ("failed", ("PAUSED", "failed")), ("interrupted", ("PAUSED", "interrupted"))])
def test_an_end_that_was_missed_altogether_is_read_from_opencode(project, outcome: str, expected: tuple) -> None:
    start(project)
    operation(project, V(1))
    _turn_event(project, "session.execution.started", 10, 500)
    with tx(project) as connection:
        read = executions.reconcile(connection, opencode_session_id=OC, idle={"state": "value", "value": 900},
                                    turn={"busy": 500, "idle": 900, "outcome": outcome})
    assert read["conclusion"] == f"settled: {outcome}" and state(project) == expected


def test_the_outcome_of_the_turn_before_is_never_taken_for_the_running_one(project) -> None:
    start(project)
    operation(project, V(400))
    _turn_event(project, "session.execution.started", 10, 500)
    with tx(project) as connection:  # still running: idle and outcome are the last turn's
        read = executions.reconcile(connection, opencode_session_id=OC, idle={"state": "value", "value": 400},
                                    turn={"busy": 500, "idle": 400, "outcome": "succeeded"})
    assert read["conclusion"] == "still running" and state(project) == ("OPEN", None)
