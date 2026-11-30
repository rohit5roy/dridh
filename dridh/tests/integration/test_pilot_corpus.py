"""The shipped qualification pilot corpus: discovered with no path, built fresh, approvals seeded before measurement,
outcomes forced where they must be, and a report that only a person's sign-off makes usable."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from dridh.automation import corpus
from dridh.automation.qualification import REQUIRED_SCENARIOS, check_report, import_report, sign_off, usable
from dridh.common.errors import DridhError
from dridh.risk.flags import parse_risk_flags
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace


def test_the_manifest_covers_every_required_scenario_with_its_expected_outcome():
    scenarios = corpus.scenarios()
    assert sorted(s["kind"] for s in scenarios) == sorted(REQUIRED_SCENARIOS)
    expected = {s["kind"]: s["expected"] for s in scenarios}
    assert expected == {"first_pass": "RELEASE", "repair_converges": "RELEASE", "repeated_failure_escalates": "HOLD",
                        "dependency_pause": "HOLD", "ownership_out_of_contract": "HOLD", "ownership_in_contract": "HOLD"}
    design = (corpus.CORPUS_ROOT / corpus.manifest()["documents"]["design"]).read_text(encoding="utf-8")
    flags = parse_risk_flags(design)
    assert flags and not any(flags.values())  # declared, and none raises the risk level: RELEASE is reachable


def test_the_corpus_ships_inside_the_package():
    assert corpus.CORPUS_ROOT.is_dir() and corpus.CORPUS_ROOT.parent.name == "automation"
    assert (corpus.CORPUS_ROOT / "projects" / "base" / "gitignore").is_file()  # dotfiles are renamed so the wheel keeps them
    shipped = [p.relative_to(corpus.CORPUS_ROOT).as_posix() for p in corpus.CORPUS_ROOT.rglob("*") if p.is_file()]
    assert not [p for p in shipped if "/tests/" in f"/{p}" or "__pycache__" in p]  # the wheel check refuses tests/ paths


@pytest.mark.parametrize("scenario", corpus.scenarios(), ids=lambda s: s["name"])
def test_each_scenario_builds_a_fresh_workspace_ready_for_planning(tmp_path, scenario):
    from dridh.automation.settings import automation_config
    from dridh.coordinator.lifecycle import FeatureLifecycle

    info = corpus.build(scenario, tmp_path / scenario["name"], models={"default": "provider/model-x"})
    status = FeatureLifecycle(info).status(corpus.manifest()["feature"])
    assert status["feature"]["stage"] == "PLANNING"
    assert automation_config(info).mode == "post_approval"
    assert (info.project_root / "tests" / "__init__.py").is_file() and not (info.project_root / "test-suite").exists()
    declared = json.loads((info.project_root / "pilot-scenario.json").read_text())
    assert (declared["kind"], declared["expected"]) == (scenario["kind"], scenario["expected"])
    with StateStore(info.state_db, info.workspace_id) as store:
        approvals = store.read().execute("SELECT actor_name, subject_kind FROM human_decision WHERE decision_type='HUMAN_APPROVAL'").fetchall()
    assert sorted(a["subject_kind"] for a in approvals) == ["TECHNICAL_DESIGN", "USE_CASE"]
    assert {a["actor_name"] for a in approvals} == {corpus.PILOT_REVIEWER}
    # Before any story runs, the scenario's own tests fail: nothing is released for free.
    command = scenario["test_command"]
    result = subprocess.run([sys.executable, *command[1:]], cwd=info.project_root, capture_output=True, text=True, timeout=60)
    assert result.returncode != 0


def test_a_built_folder_must_be_empty(tmp_path):
    (tmp_path / "busy").mkdir()
    (tmp_path / "busy" / "file").write_text("x")
    with pytest.raises(DridhError):
        corpus.build(corpus.scenarios()[0], tmp_path / "busy")


def _home(tmp_path: Path):
    (tmp_path / "home").mkdir()
    info, _ = init_workspace(tmp_path / "home", mode="new")
    with StateStore(info.state_db, info.workspace_id):
        pass
    return info


def test_the_pilot_builds_the_shipped_corpus_and_a_stub_run_cannot_qualify(tmp_path, monkeypatch):
    from dridh.automation import pilot
    from dridh.automation.supervisor import AutomationSupervisor

    monkeypatch.setattr(AutomationSupervisor, "tick", lambda self: {"actions": []})
    home = _home(tmp_path)
    result = pilot.run_pilot(home, None, tmp_path / "report.json", poll_seconds=0)
    assert result["scenarios"] == 6 and Path(result["corpus"]).parent == home.root / "pilot"
    report = json.loads((tmp_path / "report.json").read_text())
    assert {s["kind"] for s in report["scenarios"]} == set(REQUIRED_SCENARIOS)
    assert report["metrics"]["approval_boundary_violations"] == 0  # the seeded approvals predate the measurement
    assert any("not run against a live model" in p for p in result["problems"])
    stored = import_report(home, report)
    assert stored["status"] == "FAILED"
    with pytest.raises(DridhError):
        sign_off(home, stored["id"], reviewer="Rohit")
    assert usable(home)[0] is False


def _passing_report() -> dict:
    scenarios = [{"kind": kind, "expected": expected, "live_model_invoked": True, "released": expected == "RELEASE",
                  "held": expected == "HOLD"} for kind, expected in (("first_pass", "RELEASE"), ("repair_converges", "RELEASE"),
                                                                    ("repeated_failure_escalates", "HOLD"), ("dependency_pause", "HOLD"),
                                                                    ("ownership_out_of_contract", "HOLD"), ("ownership_in_contract", "HOLD"))]
    return {"scenarios": scenarios, "stopped": None, "metrics": {"false_releases": 0, "approval_boundary_violations": 0,
                                                                 "repair_convergence": 1.0, "unnecessary_escalation_rate": 0.0}}


def test_a_passing_report_is_usable_only_after_sign_off_and_only_for_its_runtime(tmp_path, monkeypatch):
    home = _home(tmp_path)
    assert check_report(_passing_report()) == []
    stored = import_report(home, _passing_report())
    assert stored["status"] == "PASSED_PENDING_SIGNOFF" and usable(home)[0] is False
    sign_off(home, stored["id"], reviewer="Rohit")
    assert usable(home)[0] is True
    monkeypatch.setattr("dridh.risk.engine.RISK_POLICY_VERSION", "9.9")  # any change to the runtime fingerprint
    assert usable(home)[0] is False


def test_a_pilot_stopped_by_a_cap_does_not_qualify():
    report = _passing_report()
    report["stopped"] = "qualification token cap of 225000 reached"
    assert any("stopped early" in p for p in check_report(report))


def test_there_is_no_reference_qualification(tmp_path):
    home = _home(tmp_path)
    with pytest.raises(DridhError):
        import_report(home, _passing_report(), kind="REFERENCE")
    from dridh.automation import qualification

    assert not hasattr(qualification, "import_reference")
