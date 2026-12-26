"""How long Dridh needs for a research as it is: the steps every agent waits for, and where the time goes. It works on a copy that it makes and
removes itself, so it can be given the project of a research that runs.

Usage: python research_profile.py PROJECT [RS-001]    (with the Python that Dridh is installed in)
"""

import cProfile
import io
import json
import pstats
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from dridh.research import dossier, flow, view
from dridh.state.store import StateStore
from dridh.workspace.layout import open_workspace


def copied(project: Path, folder: Path) -> Path:
    """The project's records at another place. The database is copied by SQLite, so it is whole also while someone writes to it."""
    root, dridh = folder / project.name, Path(".opencode") / "dridh"
    shutil.copytree(project / dridh, root / dridh, ignore=shutil.ignore_patterns("dridh.sqlite*", "*.lock", "*.alive", "secret*"))
    with closing(sqlite3.connect(f"{(project / dridh / 'state' / 'dridh.sqlite').as_uri()}?mode=ro", uri=True)) as here, \
            closing(sqlite3.connect(root / dridh / "state" / "dridh.sqlite")) as there:
        here.backup(there)
    described = root / dridh / "workspace.json"
    described.write_text(json.dumps({**json.loads(described.read_text()), "project_root": str(root)}))
    if (project / ".git").exists():
        shutil.copytree(project / ".git", root / ".git")
    return root


def main() -> None:
    with tempfile.TemporaryDirectory() as folder:
        measure(copied(Path(sys.argv[1]).resolve(), Path(folder).resolve()), sys.argv[2] if len(sys.argv) > 2 else "RS-001")


def measure(project: Path, session: str) -> None:
    info = open_workspace(project)
    with StateStore(info.state_db, info.workspace_id) as store:
        read = store.read()
        for table in ("research_finding", "research_finding_evidence", "research_evidence_revision", "research_excerpt", "research_candidate"):
            print(f"{table:28s} {read.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]}")
        steps = {"questions": lambda: flow.standing(read, info, session), "dossier": lambda: dossier.render(read, info, session), "summary": lambda: view.summary(read, info, session)}
        for name, step in steps.items():
            taken = []
            for _ in range(2):
                began = time.perf_counter()
                step()
                taken.append(time.perf_counter() - began)
            print(f"{name:28s} {taken[0]:6.2f} s, again {taken[1]:6.2f} s")
        watched, out = cProfile.Profile(), io.StringIO()
        watched.runcall(steps["dossier"])
        pstats.Stats(watched, stream=out).sort_stats("cumtime").print_stats(25)
        print(out.getvalue())


if __name__ == "__main__":
    main()
