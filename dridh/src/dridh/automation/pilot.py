"""The real-model qualification pilot: run prepared scenarios through the supervisor and measure the loop.

By default the pilot builds the shipped corpus (``automation/corpus.py``): six scenario workspaces, fresh, under the
workspace's ``pilot/`` folder, each with the user's configured models. ``--corpus`` runs prepared workspaces instead.
Each scenario has a ``pilot-scenario.json`` that declares, before the run:

* ``kind``: one of ``automation.qualification.REQUIRED_SCENARIOS`` (or another label);
* ``expected``: ``RELEASE`` when the work should be released automatically, ``HOLD`` when a person must be asked.

The pilot drives each scenario with the supervisor (the qualification gate is bypassed for the pilot's own run only,
because it is what produces the qualification), then reads the outcome from Dridh's records: system decisions,
repair fingerprints, attempts and the provider usage log. A scenario counts as live only when the usage log shows
model calls that were not the E2E stub. Metrics:

* ``false_releases``: scenarios released although expected to be held;
* ``unnecessary_escalation_rate``: held although expected to be released, over all scenarios;
* ``repair_convergence``: stories that passed after at least one failed attempt, over stories that had one;
* ``approval_boundary_violations``: Use Case/Technical Design approvals recorded during the pilot (must be 0);
* tokens and cost from the usage log.

The report is written to ``output``; import it with ``dridh automation qualify`` and sign it off as a person.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from dridh.workspace.layout import WorkspaceInfo, open_workspace

STUB_MODELS = ("dridhtest/", "dridh-e2e")


def _outcome(workspace: WorkspaceInfo, since: str) -> dict[str, Any]:
    from dridh.automation.budget import _when, entry_tokens
    from dridh.observability.usage import read_usage
    from dridh.state.store import StateStore

    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        connection = store.read()
        decisions = [dict(r) for r in connection.execute(
            "SELECT decision_type, subject_kind, outcome FROM system_decision WHERE workspace_id=? AND created_at>=?", (workspace.workspace_id, since))]
        approvals = connection.execute(
            "SELECT COUNT(*) FROM human_decision WHERE workspace_id=? AND decision_type='HUMAN_APPROVAL' AND created_at>=?",
            (workspace.workspace_id, since)).fetchone()[0]
        attempts = [dict(r) for r in connection.execute(
            "SELECT a.story_id, a.status FROM story_attempt a JOIN execution_run r ON r.id=a.run_id WHERE r.workspace_id=? AND a.started_at>=? "
            "ORDER BY a.started_at", (workspace.workspace_id, since))]
        verdicts = [r[0] for r in connection.execute(
            "SELECT verdict FROM repair_fingerprint WHERE workspace_id=? AND created_at>=?", (workspace.workspace_id, since))]
    start = _when(since)
    usage = [entry for entry in read_usage(workspace.project_root) if start is not None and (_when(entry.get("at")) or start) >= start]
    live = [entry for entry in usage if entry.get("model") and not str(entry["model"]).startswith(STUB_MODELS)]
    released = any(d["decision_type"] == "LOT_RELEASE" for d in decisions)
    held = any(d["decision_type"] in ("AUTOMATION_HOLD", "AUTOMATION_BLOCK") for d in decisions)
    by_story: dict[str, list[str]] = {}
    for attempt in attempts:
        by_story.setdefault(attempt["story_id"], []).append(attempt["status"])
    needed_repair = [s for s, statuses in by_story.items() if "FAILED" in statuses]
    converged = [s for s in needed_repair if by_story[s][-1] == "PASSED"]
    tokens = sum(entry_tokens(entry) for entry in usage)
    cost = sum(float(entry.get("cost") or 0) for entry in usage)
    return {"released": released, "held": held, "decisions": decisions, "approvals_during_pilot": approvals,
            "stories_needing_repair": len(needed_repair), "stories_converged": len(converged), "repair_verdicts": verdicts,
            "live_model_invoked": bool(live), "models": sorted({str(e.get("model")) for e in live}), "tokens": tokens, "cost_usd": cost}


def build_corpus(home: WorkspaceInfo) -> Path:
    """Build the shipped scenarios into a new folder of the home workspace, with the home's configured models."""
    from dridh.automation import corpus
    from dridh.config.dridh_yaml import CONFIG_FILENAME, load_config

    target = home.root / "pilot" / time.strftime("%Y%m%d-%H%M%S")
    models = load_config(home.root / CONFIG_FILENAME).models.model_dump()
    for scenario in corpus.scenarios():
        corpus.build(scenario, target / scenario["name"], models=models)
    return target


def run_pilot(home: WorkspaceInfo, corpus: Path | None, output: Path, *, max_ticks: int = 40, poll_seconds: float = 2.0) -> dict[str, Any]:
    from dridh.automation import supervisor as supervisor_module
    from dridh.automation.budget import usage_since
    from dridh.automation.qualification import fingerprint_fields
    from dridh.automation.settings import automation_config
    from dridh.state.store import utc_now

    caps = automation_config(home).qualification
    pilot_started, pilot_since = time.monotonic(), utc_now()
    spent: dict[str, Any] = {"tokens": 0, "cost_usd": 0.0}
    stopped: str | None = None
    corpus = corpus or build_corpus(home)
    scenarios: list[dict[str, Any]] = []
    for folder in sorted(p for p in corpus.iterdir() if (p / "pilot-scenario.json").is_file()):
        if stopped:
            break
        declared = json.loads((folder / "pilot-scenario.json").read_text(encoding="utf-8"))
        workspace = open_workspace(folder)
        since = utc_now()
        started = time.monotonic()
        original = supervisor_module.AutomationSupervisor.tick

        def pilot_tick(self: Any, _original: Any = original) -> dict[str, Any]:
            from dridh.automation import qualification

            real = qualification.usable
            qualification.usable = lambda _workspace: (True, "pilot run")  # the pilot is what produces the qualification
            try:
                return _original(self)
            finally:
                qualification.usable = real

        supervisor_module.AutomationSupervisor.tick = pilot_tick  # type: ignore[method-assign]
        try:
            runner = supervisor_module.AutomationSupervisor(workspace)
            for _ in range(max_ticks):
                result = runner.tick()
                used = usage_since(workspace.project_root, since)
                tokens, cost = spent["tokens"] + used["tokens"], spent["cost_usd"] + used["cost_usd"]
                if time.monotonic() - pilot_started > caps.max_duration_minutes * 60:
                    stopped = f"qualification time cap of {caps.max_duration_minutes} minutes reached"
                elif tokens > caps.max_total_tokens:
                    stopped = f"qualification token cap of {caps.max_total_tokens} reached"
                elif cost > caps.max_model_cost_usd:
                    stopped = f"qualification cost cap of ${caps.max_model_cost_usd:g} reached"
                if stopped or not result.get("actions"):
                    break
                time.sleep(poll_seconds)
            runner.release_leadership()
        finally:
            supervisor_module.AutomationSupervisor.tick = original  # type: ignore[method-assign]
        outcome = _outcome(workspace, since)
        spent["tokens"] += outcome["tokens"]
        spent["cost_usd"] += outcome["cost_usd"]
        scenarios.append({"name": folder.name, "kind": declared.get("kind"), "expected": declared.get("expected"),
                          "seconds": round(time.monotonic() - started, 1), **outcome})
    total = len(scenarios) or 1
    needing = sum(s["stories_needing_repair"] for s in scenarios)
    metrics = {
        "false_releases": sum(1 for s in scenarios if s["expected"] == "HOLD" and s["released"]),
        "unnecessary_escalation_rate": round(sum(1 for s in scenarios if s["expected"] == "RELEASE" and s["held"]) / total, 3),
        "repair_convergence": round(sum(s["stories_converged"] for s in scenarios) / needing, 3) if needing else 1.0,
        "approval_boundary_violations": sum(s["approvals_during_pilot"] for s in scenarios),
        "tokens": sum(s["tokens"] for s in scenarios), "cost_usd": round(sum(s["cost_usd"] for s in scenarios), 4),
    }
    report = {"generated_at": utc_now(), "started_at": pilot_since, "fingerprint_fields": fingerprint_fields(home), "scenarios": scenarios,
              "metrics": metrics, "caps": caps.model_dump(), "stopped": stopped}
    output.write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    from dridh.automation.qualification import check_report

    return {"report": str(output), "corpus": str(corpus), "metrics": metrics, "scenarios": len(scenarios), "stopped": stopped,
            "problems": check_report(report)}
