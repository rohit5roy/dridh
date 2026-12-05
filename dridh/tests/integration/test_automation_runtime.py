"""Post-approval automation: the risk engine, repair convergence, Jev gating, the DRIDH-AUTO system writer, the
supervisor, qualification and notifications. Everything here runs without a model."""

from __future__ import annotations

import ast
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from dridh.automation import repair
from dridh.automation.evidence import jev_passes
from dridh.automation.qualification import check_report, current_fingerprint, import_report, sign_off, usable
from dridh.automation.supervisor import AutomationSupervisor
from dridh.automation.system_approval import SystemDecisionRequest, record_system_decision
from dridh.common.errors import DridhError
from dridh.risk.engine import RISK_POLICY_VERSION, Change, classify, parse_name_status
from dridh.risk.flags import RISK_FLAGS
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

ROOT = Path(__file__).resolve().parents[2]
NO_FLAGS = dict.fromkeys(RISK_FLAGS, False)


@pytest.fixture()
def workspace(tmp_path: Path):
    (tmp_path / "project").mkdir()
    info, _ = init_workspace(tmp_path / "project", mode="new")
    return info


def _post_approval(info, extra: str = "") -> None:
    path = info.root / "dridh.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text + "\nexecution:\n  containers:\n    mode: docker\nworkflow:\n  automation:\n    mode: post_approval\n" + extra, encoding="utf-8")


# ---------------------------------------------------------------- configuration and pins


def test_ci_always_tests_the_newest_opencode_and_the_recorded_version_is_supported():
    from dridh.diagnostics import OPENCODE_MINIMUM
    from dridh.integrations.opencode import PINNED_OPENCODE_VERSION

    ci = ROOT.parent / ".github/scripts/opencode-cli"
    assert "@opencode/cli" not in json.loads((ci / "package.json").read_text()).get("dependencies", {})
    assert not (ci / "package-lock.json").exists()  # resolved from npm when a job runs, never locked
    assert tuple(int(part) for part in PINNED_OPENCODE_VERSION.split(".")) >= OPENCODE_MINIMUM


def test_post_approval_is_off_by_default_and_requires_docker_verification(workspace):
    from dridh.automation.settings import automation_config, post_approval
    from dridh.config.dridh_yaml import DridhConfig

    assert automation_config(workspace).mode == "manual" and not post_approval(workspace)
    with pytest.raises(ValueError, match="containers.mode: docker"):
        DridhConfig.model_validate({"workspace": {"id": "w", "root": "."}, "workflow": {"automation": {"mode": "post_approval"}}})
    config = DridhConfig.model_validate({"workspace": {"id": "w", "root": "."}, "execution": {"containers": {"mode": "docker"}},
                                         "workflow": {"automation": {"mode": "post_approval"}}})
    assert config.workflow.automation.qualification.max_total_tokens == 225_000  # 1.5x the 150k upper estimate


# ---------------------------------------------------------------- risk engine


def test_owned_ordinary_changes_with_explicit_no_flags_are_auto_eligible():
    result = classify([Change("M", "src/orders/service.py"), Change("A", "tests/test_orders.py")], NO_FLAGS)
    assert (result.outcome, result.matched, result.policy_version) == ("AUTO_ELIGIBLE", [], RISK_POLICY_VERSION)


def test_a_design_without_risk_declarations_is_unknown_so_human_review():
    result = classify([Change("M", "src/orders/service.py")], None)
    assert result.outcome == "HUMAN_REVIEW" and result.matched[0]["rule"] == "NO_DESIGN_RISK_FLAGS"


@pytest.mark.parametrize(("change", "rule", "outcome"), [
    (Change("A", ".env"), "SECRET_MATERIAL", "BLOCKED"),
    (Change("A", "config/server.pem"), "SECRET_MATERIAL", "BLOCKED"),
    (Change("M", "src/auth/login.py"), "SECURITY_PATH", "HUMAN_REVIEW"),
    (Change("A", "db/migrations/0002_orders.sql"), "SCHEMA_OR_MIGRATION", "HUMAN_REVIEW"),
    (Change("M", "api/openapi.yaml"), "PUBLIC_CONTRACT", "HUMAN_REVIEW"),
    (Change("M", ".github/workflows/ci.yml"), "INFRASTRUCTURE", "HUMAN_REVIEW"),
    (Change("M", "package-lock.json"), "DEPENDENCY_CHANGE", "HUMAN_REVIEW"),
    (Change("M", "pyproject.toml"), "DEPENDENCY_CHANGE", "HUMAN_REVIEW"),
    (Change("M", ".opencode/dridh/dridh.yaml"), "DRIDH_CONTROL", "HUMAN_REVIEW"),
    (Change("D", "src/orders/old.py"), "DELETION", "HUMAN_REVIEW"),
    (Change("R100", "src/orders/new.py", "src/orders/old.py"), "RENAME", "HUMAN_REVIEW"),
    (Change("A", "src/link", None, "120000"), "SYMLINK", "HUMAN_REVIEW"),
])
def test_each_rule_matches_the_actual_change(change, rule, outcome):
    result = classify([change], NO_FLAGS)
    assert result.outcome == outcome and rule in [m["rule"] for m in result.matched]


def test_design_flags_raise_the_level_and_a_destructive_migration_blocks():
    assert classify([Change("M", "src/a.py")], {**NO_FLAGS, "handles_personal_data": True}).outcome == "HUMAN_REVIEW"
    assert classify([Change("M", "src/a.py")], {**NO_FLAGS, "destructive_migration": True}).outcome == "BLOCKED"


def test_git_name_status_and_raw_modes_are_parsed():
    changes = parse_name_status("M\tsrc/a.py\nR087\tsrc/old.py\tsrc/new.py\nD\tsrc/gone.py\n",
                                ":100644 120000 abc def T\tsrc/a.py\n")
    assert [(c.status, c.path, c.old_path, c.mode) for c in changes] == [
        ("M", "src/a.py", None, "120000"), ("R087", "src/new.py", "src/old.py", None), ("D", "src/gone.py", None, None)]


# ---------------------------------------------------------------- repair convergence and Jev


def test_repair_convergence_stops_on_repeats_and_no_progress_but_not_on_infrastructure():
    first = ["Tests (pytest) exited 1: test_order failed at line 12 after 0.31s"]
    same = ["Tests (pytest) exited 1: test_order failed at line 40 after 1.2s"]  # volatile numbers normalised away
    previous = {"fingerprint": repair.fingerprint(first), "diff_digest": "d1"}
    assert repair.verdict(first, "d1", None) == "CONTINUE"
    assert repair.verdict(same, "d1", previous) == "NO_PROGRESS"
    assert repair.verdict(same, "d2", previous) == "REPEATED_FAILURE"
    assert repair.verdict(["Tests exited 1: test_other failed"], "d2", previous) == "CONTINUE"
    assert repair.verdict(["The test environment failed, not the code"], "d1", previous) == "INFRASTRUCTURE"


@pytest.mark.parametrize(("result", "ok"), [
    (None, False),
    ({"used_fallback": True, "status": "UNAVAILABLE"}, False),
    ({"flagged": True, "decision": "REPAIR", "readiness": 0.9, "threshold": 0.8}, False),
    ({"readiness": 0.7, "threshold": 0.8}, False),
    ({"readiness": 0.85, "threshold": 0.8, "decision": "PROCEED"}, True),
])
def test_jev_can_only_hold_never_pass_what_is_missing(result, ok):
    assert jev_passes(result)[0] is ok


# ---------------------------------------------------------------- the system decision writer


@pytest.mark.parametrize("decision_type", ["EXECUTION_STARTED", "HUMAN_APPROVAL", "USE_CASE_APPROVAL", "FEATURE_COMPLETION",
                                           "PLANNER_APPROVAL", "LOT_REVIEW_APPROVAL", "SYSTEM_RELEASE", "ANYTHING"])
def test_the_system_writer_refuses_everything_but_its_four_types(workspace, decision_type):
    with pytest.raises(DridhError) as raised:
        record_system_decision(workspace, SystemDecisionRequest(decision_type=decision_type, feature_id="f", idempotency_key="k"))
    assert raised.value.code.value == "AUTHORIZATION_DENIED"


def test_a_hold_is_recorded_as_dridh_auto_with_its_marker_and_replays_once(workspace):
    request = SystemDecisionRequest(decision_type="AUTOMATION_HOLD", feature_id="f", subject_kind="LOT", subject_id="l1",
                                    reasons=("risk outcome HUMAN_REVIEW",), idempotency_key="hold:l1")
    first = record_system_decision(workspace, request)
    again = record_system_decision(workspace, request)
    assert (first["actor_type"], first["actor_name"], first["provenance_marker"]) == ("SYSTEM", "DRIDH-AUTO", "DRIDH-AUTO/SYSTEM/AUTOMATION_HOLD")
    assert first["source_module"] == "dridh.automation.system_approval" and not first["replayed"]
    assert again["replayed"] and again["id"] == first["id"]
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        assert store.read().execute("SELECT COUNT(*) FROM system_decision").fetchone()[0] == 1


def test_a_hold_needs_a_subject_and_a_reason_and_ready_needs_earned_evidence(workspace):
    with pytest.raises(DridhError):
        record_system_decision(workspace, SystemDecisionRequest(decision_type="AUTOMATION_HOLD", feature_id="f", idempotency_key="h"))
    with pytest.raises(DridhError):  # no such planner session: nothing to load, so nothing is recorded
        record_system_decision(workspace, SystemDecisionRequest(decision_type="PLAN_EXECUTION_READY", feature_id="f",
                                                                planner_session_id="planner-missing", idempotency_key="r"))
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        assert store.read().execute("SELECT COUNT(*) FROM system_decision").fetchone()[0] == 0


def test_only_the_supervisor_and_policy_services_import_the_system_writer():
    allowed = {"automation/supervisor.py", "automation/plan_readiness.py", "automation/lot_release.py", "automation/system_approval.py"}
    source = ROOT / "src" / "dridh"
    offenders = []
    for path in source.rglob("*.py"):
        relative = str(path.relative_to(source))
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if any(name.endswith("system_approval") for name in names) and relative not in allowed:
                offenders.append(relative)
    assert offenders == []
    plugin = (ROOT / "opencode" / "plugins" / "dridh-bridge").rglob("*.ts")
    assert not [p for p in plugin if "node_modules" not in str(p) and "system_approval" in p.read_text(encoding="utf-8")]


# ---------------------------------------------------------------- supervisor


def test_in_manual_mode_the_supervisor_does_nothing(workspace):
    result = AutomationSupervisor(workspace).tick()
    assert result["mode"] == "manual" and result["actions"] == []


def test_post_approval_waits_for_a_signed_off_qualification_and_says_so(workspace):
    _post_approval(workspace)
    result = AutomationSupervisor(workspace).tick()
    assert "qualification" in result["blocked"]
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        kinds = [r[0] for r in store.read().execute("SELECT kind FROM notification")]
    assert kinds == ["QUALIFICATION_REQUIRED"]


def test_one_supervisor_leads_a_workspace(workspace):
    first, second = AutomationSupervisor(workspace, owner="a"), AutomationSupervisor(workspace, owner="b")
    assert first.acquire_leadership() and not second.acquire_leadership()
    first.release_leadership()
    assert second.acquire_leadership()


def test_jobs_run_once_retry_on_failure_and_recover_after_a_dead_driver(workspace):
    supervisor = AutomationSupervisor(workspace, owner="a")
    calls: list[int] = []
    assert supervisor.run_job("X", "f", "job:1", lambda: calls.append(1) or {"ok": 1})["status"] == "SUCCEEDED"
    assert supervisor.run_job("X", "f", "job:1", lambda: calls.append(2))["ran"] is False
    assert calls == [1]

    def boom():
        raise DridhError("WORKER_FAILED", "provider down")  # type: ignore[arg-type]
    results = [supervisor.run_job("Y", "f", "job:2", boom, max_attempts=2)["status"] for _ in range(3)]
    assert results[:2] == ["QUEUED", "FAILED"]
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        assert store.read().execute("SELECT kind FROM notification").fetchone()[0] == "AUTOMATION_FAILED"
        past = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
        with store.transaction() as connection:
            connection.execute("INSERT INTO automation_job(id,workspace_id,feature_id,kind,idempotency_key,status,lease_owner,lease_expires_at,"
                               "created_at,updated_at) VALUES('j3',?,'f','Z','job:3','RUNNING','dead',?,?,?)",
                               (workspace.workspace_id, past, past, past))
    assert supervisor.recover() == ["j3"]


def test_pause_and_stop_are_recorded_per_feature(workspace):
    supervisor = AutomationSupervisor(workspace)
    assert supervisor.feature_control("f") == "ACTIVE"
    supervisor.control("f", "FEATURE_PAUSED", actor="cli:me")
    assert supervisor.feature_control("f") == "PAUSED"
    supervisor.control("f", "FEATURE_STOPPED", actor="cli:me")
    assert supervisor.feature_control("f") == "STOPPED"


# ---------------------------------------------------------------- qualification and notifications


def _report(**metrics):
    scenarios = [{"kind": kind, "live_model_invoked": True} for kind in
                 ("first_pass", "repair_converges", "repeated_failure_escalates", "ownership_in_contract", "ownership_out_of_contract", "dependency_pause")]
    base = {"false_releases": 0, "approval_boundary_violations": 0, "repair_convergence": 0.8, "unnecessary_escalation_rate": 0.1}
    return {"scenarios": scenarios, "metrics": {**base, **metrics}}


def test_a_report_must_meet_the_predeclared_thresholds_with_live_models():
    assert check_report(_report()) == []
    assert any("false_releases" in p for p in check_report(_report(false_releases=1)))
    stub = {**_report(), "scenarios": [{"kind": "first_pass", "live_model_invoked": False}]}
    assert any("not run against a live model" in p for p in check_report(stub))


def test_a_passing_report_qualifies_only_after_a_human_sign_off(workspace):
    failed = import_report(workspace, _report(false_releases=2))
    assert failed["status"] == "FAILED" and not usable(workspace)[0]
    pending = import_report(workspace, _report())
    assert pending["status"] == "PASSED_PENDING_SIGNOFF" and not usable(workspace)[0]
    with StateStore(workspace.state_db, workspace.workspace_id) as store, pytest.raises(sqlite3.IntegrityError):
        store.connection.execute("UPDATE automation_qualification SET status='QUALIFIED' WHERE id=?", (pending["id"],))
    with pytest.raises(DridhError):
        sign_off(workspace, pending["id"], reviewer="DRIDH-AUTO")
    signed = sign_off(workspace, pending["id"], reviewer="Rohit Roy")
    assert signed["status"] == "QUALIFIED" and usable(workspace)[0]
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        decision = store.read().execute("SELECT decision_type, actor_name FROM human_decision WHERE id=?", (signed["signoff_decision_id"],)).fetchone()
    assert tuple(decision) == ("QUALIFICATION_SIGNOFF", "Rohit Roy")


def test_a_qualification_stops_counting_when_the_runtime_changes(workspace, monkeypatch):
    sign_off(workspace, import_report(workspace, _report())["id"], reviewer="Rohit Roy")
    before = current_fingerprint(workspace)
    monkeypatch.setattr("dridh.risk.engine.RISK_POLICY_VERSION", "9.9")
    assert current_fingerprint(workspace) != before and not usable(workspace)[0]


def test_notifications_are_durable_idempotent_and_keep_their_delivery_status(workspace, monkeypatch):
    from dridh.notifications import inbox

    monkeypatch.setattr(inbox, "os_command", lambda title, message: None)
    first = inbox.notify(workspace, feature_id="f", severity="ACTION_REQUIRED", kind="LOT_HELD", title="t", message="m", idempotency_key="n1")
    inbox.notify(workspace, feature_id="f", severity="ACTION_REQUIRED", kind="LOT_HELD", title="t", message="m", idempotency_key="n1")
    items = inbox.inbox(workspace)
    assert len(items) == 1 and items[0]["os_delivery"] == "UNAVAILABLE"
    inbox.acknowledge(workspace, first["id"])
    assert inbox.inbox(workspace) == [] and len(inbox.inbox(workspace, include_acknowledged=True)) == 1


# ---------------------------------------------------------------- dependency changes and ownership requests

def test_a_dependency_change_waits_for_a_human_approval_of_that_exact_diff(workspace, monkeypatch):
    from dridh.automation import dependencies

    monkeypatch.setattr("dridh.notifications.inbox.deliver_to_os", lambda *a, **k: False, raising=False)
    diff = "+requests==2.32.0\n"
    dependencies.request(workspace, feature_id=None, run_id="run-1", story_id="ST-01", paths=["requirements.txt"], diff=diff)
    dependencies.request(workspace, feature_id=None, run_id="run-1", story_id="ST-01", paths=["requirements.txt"], diff=diff)  # once
    digest = dependencies.diff_digest(diff)
    assert dependencies.pending(workspace, "run-1", "ST-01")["diff_sha256"] == digest
    assert not dependencies.approved(workspace, "run-1", "ST-01", digest)
    with pytest.raises(DridhError):
        dependencies.approve(workspace, "run-1", "ST-02", reviewer="Rohit")  # nothing pending for that story
    result = dependencies.approve(workspace, "run-1", "ST-01", reviewer="Rohit")
    assert result["decision"] == "APPROVED"
    assert dependencies.approved(workspace, "run-1", "ST-01", digest)
    assert not dependencies.approved(workspace, "run-1", "ST-01", dependencies.diff_digest("+requests==3.0.0\n"))  # another diff
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        connection = store.read()
        assert connection.execute("SELECT COUNT(*) FROM automation_event WHERE kind='DEPENDENCY_REVIEW_REQUIRED'").fetchone()[0] == 1
        row = connection.execute("SELECT actor_type, decision_type FROM human_decision WHERE subject_kind='DEPENDENCY_CHANGE'").fetchone()
        assert tuple(row) == ("HUMAN", "DEPENDENCY_APPROVAL")
    with pytest.raises(DridhError):
        dependencies.approve(workspace, "run-1", "ST-01", reviewer="DRIDH-AUTO")  # the reserved identity is never a person


def test_agent_instructions_keep_decisions_with_people_and_the_executor_in_its_worktree():
    import yaml

    agents = ROOT / "opencode" / "agents" / "dridh"
    for name in ("coordinator", "planner", "ideator", "technical-designer", "executor"):
        assert "## Approvals and automation" in (agents / f"{name}.md").read_text(encoding="utf-8"), name
    executor = (agents / "executor.md").read_text(encoding="utf-8")
    permissions = yaml.safe_load(executor.split("---")[1])["permissions"]
    assert {"action": "external_directory", "resource": "*", "effect": "deny"} in permissions
    assert "ownership_request" in executor


def test_token_and_cost_budgets_are_read_from_the_usage_log(tmp_path):
    from dridh.automation.budget import exceeded, usage_since
    from dridh.observability.usage import USAGE_LOG

    log = tmp_path / USAGE_LOG
    log.parent.mkdir(parents=True)
    log.write_text("\n".join(json.dumps(e) for e in (
        {"at": "2026-01-01T09:00:00+00:00", "input": 900, "output": 100, "cost": 5.0},          # before the run
        {"at": "2026-01-01T10:05:00+00:00", "input": 400, "output": 50, "reasoning": 50, "cache_read": 99999, "cost": 0.4},
        {"at": "2026-01-01T10:06:00+00:00", "input": 400, "output": 100, "cost": 0.2},
    )) + "\n", encoding="utf-8")
    used = usage_since(tmp_path, "2026-01-01T10:00:00+00:00")
    assert used == {"invocations": 2, "tokens": 1000, "cost_usd": 0.6}
    assert exceeded(tmp_path, "2026-01-01T10:00:00+00:00", max_tokens=5000, max_cost_usd=1.0) is None
    assert "token budget" in exceeded(tmp_path, "2026-01-01T10:00:00+00:00", max_tokens=999, max_cost_usd=1.0)
    assert "cost budget" in exceeded(tmp_path, "2026-01-01T10:00:00+00:00", max_tokens=5000, max_cost_usd=0.5)


def test_an_open_notification_is_the_next_action_only_when_the_lifecycle_asks_nothing():
    from dridh.ui.state import _automation_action

    assert _automation_action({"open": 0, "notifications": []}) is None
    one = {"open": 1, "notifications": [{"title": "Lot 2 is held for your review"}]}
    assert _automation_action(one) == {"kind": "automation", "text": "Lot 2 is held for your review: dridh automation notifications."}
    three = {"open": 3, "notifications": [{"title": "Lot 2 is held for your review"}]}
    assert "(and 2 more)" in _automation_action(three)["text"]


def test_the_supervisor_pauses_a_run_whose_recorded_usage_passes_the_budget(workspace, monkeypatch):
    from dridh.observability.usage import USAGE_LOG

    _post_approval(workspace, "    budgets:\n      max_total_tokens: 1000\n")
    log = workspace.project_root / USAGE_LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps({"at": datetime.now(UTC).isoformat(), "input": 900, "output": 200, "cost": 0}) + "\n")
    paused: list[tuple] = []

    class Controller:
        def status(self, run_id):
            return {"run": {"status": "RUNNING", "created_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()}, "lots": []}

        def _set_run(self, run_id, status, reason, actor):
            paused.append((run_id, status, reason, actor))

    monkeypatch.setattr("dridh.notifications.inbox.deliver_to_os", lambda *a, **k: "UNAVAILABLE")
    actions = AutomationSupervisor(workspace)._drive(Controller(), {"id": "feature-1", "slug": "f"}, "run-1", None)
    assert actions and actions[0]["action"] == "budget_pause" and "token budget of 1000" in actions[0]["reason"]
    assert paused == [("run-1", "PAUSED", "Run token budget of 1000 exhausted (1100 used).", "system:DRIDH-AUTO")]
