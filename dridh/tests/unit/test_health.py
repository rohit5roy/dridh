"""Health, activity and discovery status: what Dridh reports when it becomes active."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from dridh.health import health
from dridh.hooks import context_text
from dridh.state.invocations import InvocationRepository
from dridh.state.store import StateStore
from dridh.ui import activity as ui_activity
from dridh.ui.state import workspace_state
from dridh.workspace.layout import init_workspace


@pytest.fixture()
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in ("DRIDH_JEV_URL", "DRIDH_JEV_API_KEY", "OPENCODE_PROVIDER_CREDENTIAL", "OPENROUTER_API_KEY", "OPENCODE_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENCODE_AUTH_FILE", str(tmp_path / "no-auth.json"))
    return monkeypatch


def by_id(report: dict) -> dict[str, dict]:
    return {c["id"]: c for c in report["checks"]}


def test_a_new_workspace_without_credentials_says_what_is_missing_and_how_to_fix_it(tmp_path: Path, clean_env) -> None:
    info, _ = init_workspace(tmp_path, mode="new")
    report = health(info)
    checks = by_id(report)
    assert report["healthy"] is True and report["discovery_ready"] is True and report["full"] is False
    assert checks["workspace"]["state"] == "ok" and "schema" in checks["workspace"]["detail"]
    assert checks["code"]["state"] == "info"  # a new codebase has nothing to index
    assert checks["models"]["state"] == "warn" and "opencode auth login" in checks["models"]["fix"]
    assert checks["jev"]["state"] == "info" and "/dridh-actions" in checks["jev"]["fix"]
    assert report["summary"] == "1 thing needs attention." and report["problems"][0].startswith("Agent models:")
    assert "docker" not in checks and "git" not in checks  # quick mode reads local state only


def test_a_sign_in_dridh_cannot_see_is_no_problem_once_a_model_answered(tmp_path: Path, clean_env) -> None:
    import sqlite3

    clean_env.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    (tmp_path / "data" / "opencode").mkdir(parents=True)
    with sqlite3.connect(tmp_path / "data" / "opencode" / "opencode.db") as connection:
        connection.execute("CREATE TABLE session_message (id TEXT, type TEXT)")
        connection.execute("INSERT INTO session_message VALUES ('m1', 'user')")
    (tmp_path / "orders").mkdir()
    info, _ = init_workspace(tmp_path / "orders", mode="new")
    assert by_id(health(info))["models"]["state"] == "warn"  # asked, never answered
    with sqlite3.connect(tmp_path / "data" / "opencode" / "opencode.db") as connection:
        connection.execute("INSERT INTO session_message VALUES ('m2', 'assistant')")
    assert by_id(health(info))["models"]["state"] == "ok"


def test_credentials_are_found_and_never_printed(tmp_path: Path, clean_env) -> None:
    clean_env.setenv("OPENROUTER_API_KEY", "synthetic-health-secret-77")
    info, _ = init_workspace(tmp_path, mode="new")
    report = health(info)
    assert by_id(report)["models"]["state"] == "ok" and report["summary"] == "Dridh is ready."
    assert "synthetic-health-secret-77" not in json.dumps(report)


def test_an_existing_codebase_that_is_not_indexed_cannot_start_discovery(tmp_path: Path, clean_env) -> None:
    (tmp_path / "app.py").write_text("def quote(p, q):\n    return p * q\n")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    info, _ = init_workspace(tmp_path, mode="existing")
    report = health(info)
    code = by_id(report)["code"]
    assert code["state"] == "warn" and "not indexed" in code["detail"] and "/dridh-index" in code["fix"]
    assert report["discovery_ready"] is False
    state = workspace_state(info)
    assert state["trigger"]["start"] == {"available": False, "kind": "feature", "feature": None, "blocked": "Index the code first."}


def test_jev_that_is_set_up_but_keyless_or_not_answering_is_called_out(tmp_path: Path, clean_env) -> None:
    from dridh.config.dridh_yaml import JevProviderConfig
    from dridh.jev import providers

    info, _ = init_workspace(tmp_path, mode="new")
    providers.upsert(info, JevProviderConfig(name="router", kind="openai_compatible", base_url="https://openrouter.ai/api/v1", model="m", key_env="OPENROUTER_API_KEY"), first=True)
    jev = by_id(health(info))["jev"]
    assert jev["state"] == "warn" and "key screen" in jev["fix"] and "free model" in jev["fix"]
    clean_env.setenv("OPENROUTER_API_KEY", "x")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        from dridh.state.execution import JevRepository

        for i in range(3):
            JevRepository(conn, info.workspace_id).provider_health(health_id=f"h{i}", provider="router", status="UNAVAILABLE", model="m")
    jev = by_id(health(info))["jev"]
    assert jev["state"] == "warn" and "did not answer" in jev["detail"] and "/dridh-evaluator" in jev["fix"]


def test_live_checks_jev_with_a_short_timeout_and_sample_text_only(tmp_path: Path, clean_env) -> None:
    from dridh.config.dridh_yaml import JevProviderConfig
    from dridh.jev import providers

    clean_env.setenv("GATEWAY_KEY", "x")
    info, _ = init_workspace(tmp_path, mode="new")
    providers.upsert(info, JevProviderConfig(name="gw", kind="openai_compatible", base_url="http://127.0.0.1:9", model="m", key_env="GATEWAY_KEY"), first=True)
    report = health(info, live=True)
    jev = by_id(report)["jev"]
    assert report["live"] is True and jev["state"] == "warn" and "did not answer" in jev["detail"]


def test_a_slow_jev_in_the_quick_live_check_is_not_called_broken(tmp_path: Path, clean_env, monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.config.dridh_yaml import JevProviderConfig
    from dridh.jev import providers

    clean_env.setenv("GATEWAY_KEY", "x")
    info, _ = init_workspace(tmp_path, mode="new")
    providers.upsert(info, JevProviderConfig(name="gw", kind="openai_compatible", base_url="http://127.0.0.1:9", model="m",
                                             key_env="GATEWAY_KEY", timeout_seconds=30), first=True)
    monkeypatch.setattr(providers, "probe", lambda spec, timeout=None: {"ok": False, "status": "TIMEOUT", "detail": "slow"})
    jev = by_id(health(info, live=True))["jev"]
    assert jev["state"] == "info" and "quick check" in jev["detail"] and "30 s" in jev["detail"]
    assert "Choose another" not in jev["fix"]


def test_full_mode_adds_git_docker_and_opencode(tmp_path: Path, clean_env) -> None:
    info, _ = init_workspace(tmp_path, mode="new")
    checks = by_id(health(info, full=True))
    assert {"git", "docker", "opencode"} <= set(checks)


def test_a_broken_check_is_reported_not_raised(tmp_path: Path, clean_env, monkeypatch: pytest.MonkeyPatch) -> None:
    info, _ = init_workspace(tmp_path, mode="new")
    monkeypatch.setattr("dridh.jev.providers.status", lambda _info: (_ for _ in ()).throw(RuntimeError("boom")))
    jev = by_id(health(info))["jev"]
    assert jev["state"] == "warn" and "RuntimeError" in jev["detail"] and "boom" not in jev["detail"]


# --- activity ------------------------------------------------------------------------------------------------------

def record(info, operation: str, *, agent: str = "dridh/coordinator", ok: bool = True) -> None:
    from types import SimpleNamespace

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        InvocationRepository(conn, info.workspace_id).record(
            request_id=f"r-{operation}-{id(object())}", operation=operation, caller=SimpleNamespace(source="hook", agent=agent, session_id="s1"),
            payload={}, ok=ok, error_code=None if ok else "X", started=__import__("time").monotonic())


def test_activity_is_none_until_a_dridh_agent_has_done_something(tmp_path: Path, clean_env) -> None:
    info, _ = init_workspace(tmp_path, mode="new")
    assert ui_activity.activity(info) == {"state": "none"}


def test_activity_says_working_while_an_execution_is_open_and_names_the_last_action(tmp_path: Path, clean_env) -> None:
    info, _ = init_workspace(tmp_path, mode="new")
    record(info, "opencode.event:session.execution.started")
    record(info, "opencode.tool:dridh_bridge:ideator.answer")
    now = ui_activity.activity(info)
    assert now["state"] == "working" and now["agent"] == "dridh/coordinator" and now["label"] == "Ideator: recording your answer"
    record(info, "opencode.event:session.idle")
    after = ui_activity.activity(info)
    assert after["state"] == "idle" and after["seconds_ago"] < 30


def test_labels_are_plain_words_for_every_bridge_operation_and_a_fallback_for_others() -> None:
    from dridh.common.protocol import ALLOWED_OPERATIONS

    missing = [op for op in ALLOWED_OPERATIONS if not op.startswith("hook.") and op not in ui_activity.OPERATION_LABELS]
    assert missing == []
    assert ui_activity.label_for("opencode.tool:dridh_code:lookup") == "Searching the code"
    assert ui_activity.label_for("opencode.tool:bash") == "Using bash"


# --- discovery and the trigger ---------------------------------------------------------------------------------------

def test_with_no_feature_the_panel_says_nothing_starts_by_itself_and_offers_to_start(tmp_path: Path, clean_env) -> None:
    info, _ = init_workspace(tmp_path, mode="new")
    state = workspace_state(info)
    trigger = state["trigger"]
    assert "nothing starts by itself" in trigger["text"] and trigger["start"] == {"available": True, "kind": "feature", "feature": None, "blocked": None}
    assert state["discovery"] is None and state["health"]["summary"]


def test_discovery_reports_topics_and_what_is_next(tmp_path: Path, clean_env) -> None:
    from dridh.coordinator.lifecycle import FeatureLifecycle
    from dridh.ideator.service import IdeatorService

    info, _ = init_workspace(tmp_path, mode="new")
    lifecycle = FeatureLifecycle(info)
    lifecycle.create_feature("Order intake", actor="test")
    state = workspace_state(info)
    assert state["trigger"]["start"]["kind"] == "discovery" and state["trigger"]["start"]["available"] is True

    service = IdeatorService(info)
    started = service.start("Take orders from customers.")
    lifecycle.bind_session("order-intake", "ideator_session_id", started["session_id"], actor="test")
    service.record_answer(started["session_id"], topic="problem", question="What problem?", answer="Orders are taken by phone.", source="human")
    service.record_answer(started["session_id"], topic="scope", question="Scope?", answer="", source="human", unresolved=True)
    found = workspace_state(info)["discovery"]
    assert (found["answered"], found["total"], found["unresolved"]) == (2, 14, 1)
    assert found["next"] == "why_for_whom" and found["next_label"] == "Why, and for whom"
    states = {t["topic"]: t["state"] for t in found["topics"]}
    assert states["problem"] == "answered" and states["scope"] == "unresolved" and states["why_for_whom"] == "next" and states["solution"] == "todo"
    text = workspace_state(info)["trigger"]["text"]
    assert "2 of 14 topics answered" in text and "Why, and for whom" in text and "every topic is answered or marked unresolved" in text


# --- what the agent sees -----------------------------------------------------------------------------------------------

def test_the_agent_is_told_to_ask_before_starting_a_feature_and_to_mention_problems_once() -> None:
    text = context_text({"feature": None, "mode": "new", "health": {"problems": ["Code index: The code is not indexed, so discovery cannot look at it yet."]}})
    assert "Start a feature for this?" in text and "Questions are just questions" in text
    assert "Dridh health: Code index" in text and "Mention this to the person once" in text
    with_feature = context_text({"mode": "new", "feature": {"slug": "x", "stage": "IDEATION", "stage_label": "Use Case discovery", "status": "ACTIVE", "blockers": []},
                                 "discovery": {"answered": 3, "total": 14, "next": "scope", "ready_to_generate": False}, "health": {"problems": []}})
    assert "Discovery: 3 of 14 topics answered; next topic: scope." in with_feature and "Dridh health" not in with_feature


# --- the bridge and the CLI --------------------------------------------------------------------------------------------

def test_runtime_health_through_the_bridge_and_dridh_health_on_the_command_line(tmp_path: Path, clean_env) -> None:
    import os
    import uuid

    info, _ = init_workspace(tmp_path, mode="new")
    env = {**os.environ, "OPENCODE_AUTH_FILE": str(tmp_path / "none.json"), "OPENROUTER_API_KEY": ""}
    request = json.dumps({"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(tmp_path), "operation": "runtime.health", "payload": {}})
    out = subprocess.run([sys.executable, "-m", "dridh", "bridge"], input=request, capture_output=True, text=True, timeout=60, env=env)
    reply = json.loads(out.stdout)
    assert reply["ok"] is True and reply["data"]["full"] is False and {c["id"] for c in reply["data"]["checks"]} >= {"workspace", "code", "models", "jev"}

    missing = tmp_path / "elsewhere"
    missing.mkdir()
    gone = subprocess.run([sys.executable, "-m", "dridh", "bridge"], capture_output=True, text=True, timeout=60, env=env,
                          input=json.dumps({"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(missing), "operation": "runtime.health", "payload": {}}))
    assert json.loads(gone.stdout)["data"]["workspace"] is False

    cli = subprocess.run([sys.executable, "-m", "dridh", "health", "--quick", "--workspace", str(tmp_path), "--json"], capture_output=True, text=True, timeout=60, env=env)
    assert cli.returncode == 0, cli.stderr
    assert json.loads(cli.stdout)["summary"]
    from dridh.cli.render import render

    text = render(json.loads(cli.stdout), "health")
    assert text.startswith("Dridh health:") and "✓ Workspace" in text and "Add --live" in text


def test_discovery_is_over_once_the_use_cases_are_written(tmp_path: Path, clean_env) -> None:
    """A feature past discovery must not show '0 of 14 topics' (seen in the desktop app with an approved fixture)."""
    from tests.e2e.planner_test_helpers import seed_approved_baseline

    info, _ = seed_approved_baseline(tmp_path / "proj", feature="Order intake")
    state = workspace_state(info)
    assert state["discovery"] is None
    assert state["trigger"]["text"] == "" and state["trigger"]["start"]["available"] is False


# --- a folder Dridh does not know yet ----------------------------------------------------------------------------------

def _bridge(root: Path, operation: str, payload: dict, caller: dict | None = None) -> dict:
    import os
    import uuid

    request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(root), "operation": operation, "payload": payload}
    if caller:
        request["caller"] = caller
    out = subprocess.run([sys.executable, "-m", "dridh", "bridge"], input=json.dumps(request), capture_output=True, text=True, timeout=60, env=dict(os.environ))
    return json.loads(out.stdout)


def test_in_an_unset_folder_the_coordinator_is_told_to_set_it_up_itself_after_one_question(tmp_path: Path) -> None:
    caller = {"source": "plugin", "agent": "dridh/coordinator", "session_id": "ses_setup"}
    context = _bridge(tmp_path, "hook.context", {"agent": "dridh/coordinator", "session_id": "ses_setup"}, caller)["data"]["text"]
    assert "not set up" in context and "new codebase or an existing repository" in context and "workspace.init" in context
    assert "never guess the mode" in context and "never send them to /dridh" in context

    health = _bridge(tmp_path, "runtime.health", {})["data"]
    assert health["workspace"] is False and health["setup"]["needed"] is True and health["setup"]["modes"] == ["new", "existing"]
    assert health["setup"]["then"] == "workspace.init {mode}" and not any("/dridh" in p for p in health["problems"])


def test_the_coordinator_sets_up_with_the_mode_it_was_given_and_the_context_then_changes(tmp_path: Path) -> None:
    caller = {"source": "plugin", "agent": "dridh/coordinator", "session_id": "ses_setup"}
    made = _bridge(tmp_path, "workspace.init", {"mode": "existing"}, caller)
    assert made["ok"] is True and made["data"]["created"] is True and made["data"]["workspace"]["mode"] == "existing"
    context = _bridge(tmp_path, "hook.context", {"agent": "dridh/coordinator", "session_id": "ses_setup"}, caller)["data"]["text"]
    assert "not set up" not in context and "no feature yet" in context


def test_the_instructions_agree_with_what_the_bridge_says() -> None:
    """The inconsistency that was fixed: health used to send the person to /dridh while the instructions said set up yourself."""
    text = (Path(__file__).resolve().parents[2] / "opencode" / "agents" / "dridh" / "coordinator.md").read_text()
    assert "never send the person to `/dridh` or a terminal for this" in text
    assert "The one exception is a project that is not set up (`workspace: false`)" in text
    assert "pass that answer as `mode` to `workspace.init`; never guess it" in text  # the older rule, still in agreement


def test_jev_status_in_an_unset_folder_is_a_plain_answer_not_an_error(tmp_path: Path) -> None:
    reply = _bridge(tmp_path, "jev.status", {}, {"source": "plugin", "agent": "dridh/coordinator", "session_id": "ses_setup"})
    assert reply["ok"] is True and reply["data"]["workspace"] is False and reply["data"]["needs_choice"] is False


def test_health_says_which_research_this_project_can_do_and_a_live_check_asks_the_search_provider(
        tmp_path: Path, clean_env) -> None:
    import yaml

    from dridh.research import search

    info, _ = init_workspace(tmp_path, mode="new")
    checks = by_id(health(info))
    assert checks["research"]["state"] == "info" and "research.search" in checks["research"]["fix"]
    config_path = info.root / "dridh.yaml"
    config = yaml.safe_load(config_path.read_text())
    config.setdefault("research", {})["search"] = {"providers": [{"name": "local", "kind": "searxng", "base_url": "http://127.0.0.1:9"}]}
    config_path.write_text(yaml.safe_dump(config))
    assert by_id(health(info))["research"]["state"] == "ok"  # quick: configuration only, nothing is asked
    answers = {"ok": b'{"results": [{"url": "https://a.example", "title": "A", "content": "x"}]}', "html": b"<html>"}
    clean_env.setattr(search, "_transport", lambda request, timeout: answers["ok"])
    live = by_id(health(info, live=True))["research"]
    assert live["state"] == "ok" and "local found 1 result in" in live["detail"]  # a real search: how many came back
    clean_env.setattr(search, "_transport", lambda request, timeout: answers["html"])
    live = by_id(health(info, live=True))["research"]
    assert live["state"] == "warn" and "not with JSON" in live["detail"] and "search.formats" in live["fix"]


def test_health_warns_when_documents_would_show_as_raw_markdown(tmp_path: Path, clean_env) -> None:
    from dridh.install import glow

    info, _ = init_workspace(tmp_path, mode="new")
    assert by_id(health(info))["rendering"]["state"] == "ok"  # the stand-in glow (tests/conftest.py)
    clean_env.setattr(glow, "find", lambda env=None: None)
    rendering = by_id(health(info))["rendering"]
    assert rendering["state"] == "warn" and "raw Markdown" in rendering["detail"] and "dridh install" in rendering["fix"]
