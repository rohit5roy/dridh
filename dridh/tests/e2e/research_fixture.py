#!/usr/bin/env python3
"""Researches for the journeys of the real apps, made as in use: asked, planned and started through the bridge, with scripted agents (research_driver.py).

`research_fixture.py panel PROJECT`        a new project: RS-001 with a finished report that waits, and RS-002, stopped by the person.
`research_fixture.py report PROJECT`       in an existing project: a finished report that waits.
`research_fixture.py engineering PROJECT`  a story whose engineering checks found something, for the panel's story card.

Run with Dridh's own Python. Prints the project and the session IDs as JSON.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

os.environ.setdefault("DRIDH_SITE_RANKS", "off")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import research_driver as driver  # noqa: E402

SECOND = "after a restart, can our queue send the same job twice? we will store jobs if so"


def _project(project: Path):
    from dridh.workspace.layout import init_workspace, open_workspace

    code = project / "orders" / "queue.py"
    if not code.is_file():
        code.parent.mkdir(parents=True, exist_ok=True)
        code.write_text(driver.QUEUE)
        if not (project / ".git").exists():
            subprocess.run(["git", "init", "-q", "-b", "main", str(project)], check=True)
        driver.git(project, "add", "orders")
        driver.git(project, "commit", "-q", "-m", "The queue")
    return open_workspace(project) if (project / ".opencode" / "dridh" / "workspace.json").is_file() else init_workspace(project, mode="existing")[0]


def report(project: Path) -> dict[str, str]:
    """Made in a copy and put in at once: an OpenCode that has the project open would start the agents itself."""
    from dridh.state import stamp

    with tempfile.TemporaryDirectory(prefix="dridh-fixture-") as folder:
        copy = Path(folder) / project.name
        shutil.copytree(project, copy, symlinks=True)
        descriptor = copy / ".opencode" / "dridh" / "workspace.json"
        descriptor.write_text(descriptor.read_text().replace(str(project), str(copy)))
        info = _project(copy)
        driver.running(info).run()
        there = Path(".opencode/dridh/state/dridh.sqlite")
        with closing(sqlite3.connect(copy / there)) as made, closing(sqlite3.connect(project / there, timeout=30)) as live:
            made.backup(live)
        shutil.copytree(copy / "docs" / "dridh" / "research", project / "docs" / "dridh" / "research", dirs_exist_ok=True)
        shutil.copytree(copy / "orders", project / "orders", dirs_exist_ok=True)
        with sqlite3.connect(project / there) as live:
            stamp.write(project / ".opencode" / "dridh", live)  # the open panels look again
    return {"project": str(project), "session": "RS-001"}


def panel(project: Path) -> dict[str, str]:
    from dridh.research import sessions
    from dridh.state.store import StateStore

    info = _project(project)
    driver.MODELS = [{"id": "dridhtest/scripted", "name": "Scripted", "provider": "Stub", "input": 0, "output": 0, "tools": True}]  # the one model of tui_smoke.py's OpenCode
    work = driver.running(info)
    work.run()
    work.start(SECOND, parts={"decide": "we will store jobs if so", "area": "our queue", "change": "store jobs", "limits": "after a restart"}, new=True)
    work.run()
    work.answer("start", subject="RS-002")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.stop(connection, "RS-002", "human:Dridh E2E Reviewer")
    return {"project": str(project), "waits": "RS-001", "stopped": "RS-002"}


def engineering(project: Path) -> dict[str, str]:
    """A story attempt carrying the engineering checks and a feature-wide gate: the panel shows a failed architecture
    rule with its finding, a measured warning and a blocking delivery finding to accept."""
    from dridh.state.execution import ExecutionRepository
    from dridh.state.runs import RunRepository
    from dridh.state.store import StateStore

    info = _project(project)
    finding = "ENG-0123456789"
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        source = connection.execute("SELECT feature_id, planner_session_id, plan_digest FROM execution_run "
                                    "ORDER BY created_at DESC LIMIT 1").fetchone()
        if source is None:
            raise SystemExit("the engineering fixture needs an execution run")
        story = connection.execute("SELECT story_id FROM story WHERE workspace_id=? ORDER BY story_id LIMIT 1",
                                   (info.workspace_id,)).fetchone()[0]
        repo = RunRepository(connection, info.workspace_id)
        run = repo.create_run(feature_id=source["feature_id"], planner_session_id=source["planner_session_id"],
                              plan_digest=source["plan_digest"], max_parallel=1, max_repairs=0,
                              confirmed_by="Dridh E2E Reviewer", actor="human:Dridh E2E Reviewer")
        repo.open_lot(run_id=run["id"], kind="PATHFINDER", story_ids=[story], threshold_percent=None, actor="t")
        attempt = repo.start_attempt(run_id=run["id"], story_id=story, kind="IMPLEMENT", actor="t")
        repo.finish_attempt(attempt["id"], status="FAILED", commit_sha=None, actor="t", evidence={"engineering": {
            "architecture": {"state": "failed", "findings": [f"{finding} AR-01: CMP-02 depends on CMP-01, which AR-01 forbids (src/orders/sender.py:12)."]},
            "duplicates": {"state": "passed", "findings": []},
            "invariants": {"state": "passed", "findings": []},
            "interfaces": {"state": "passed", "findings": []},
            "measured": {"state": "warning", "findings": ["SRP-FUNCTION: placeOrder is 120 lines (limit 80)."]}}})
        ExecutionRepository(connection, info.workspace_id).record_gate(
            gate_id="feature-engineering-desktop", story_id=story, gate="FEATURE_ENGINEERING", status="FAIL",
            evidence={"findings": [{"id": finding, "check": "architecture", "rule": "AR-01",
                                    "message": "CMP-02 depends on CMP-01, which AR-01 forbids",
                                    "path": "src/orders/sender.py", "blocking": True}], "blocking": 1, "warnings": 0})
    return {"run": run["id"], "story": story, "finding": finding}


def main(argv: list[str]) -> int:
    run = {"panel": panel, "report": report, "engineering": engineering}
    if len(argv) != 3 or argv[1] not in run:
        print(__doc__, file=sys.stderr)
        return 2
    print(json.dumps(run[argv[1]](Path(argv[2]).resolve())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
