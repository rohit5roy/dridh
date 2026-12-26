"""How long Dridh needs for a research as it is: the steps every agent waits for, and where the time goes. It only reads; give it a copy of a project.

Usage: python research_profile.py PROJECT [RS-001]    (with the Python that Dridh is installed in)
"""

import cProfile
import io
import pstats
import sys
import time

from dridh.research import dossier, flow, view
from dridh.state.store import StateStore
from dridh.workspace.layout import open_workspace


def main() -> None:
    info, session = open_workspace(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "RS-001"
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
