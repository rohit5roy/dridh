#!/usr/bin/env python3
"""How much CPU an idle Dridh panel costs: the real CLI calls a panel makes, counted and timed.

    measure_panel_cpu.py --project DIR [--seconds N] [--generate-files N]

``before`` is what the panels did: ``dridh ui stamp`` every 1.5 s and ``dridh ui state`` every 5 s.
``after`` is what they do now (src/state-reader.ts): the stamp is a FILE (a stat and a read, no process), and
``dridh ui state`` runs only when the stamp changed or every 30 s.

Each mode really runs its calls for N seconds (default 60) with an idle project, and reports the process launches and the
CPU seconds of those child processes per minute. ``--generate-files N`` first creates a throw-away repository with N small
source files (it is deleted afterwards), to show that the code index is not walked on every call.
"""
from __future__ import annotations

import argparse
import os
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

STAMP_EVERY, STATE_EVERY_BEFORE, STATE_EVERY_AFTER = 1.5, 5.0, 30.0


def dridh(*args: str, project: Path) -> None:
    subprocess.run([sys.executable, "-m", "dridh", *args, "--json", "--project", str(project)], cwd=project, capture_output=True, check=False,
                   env={**os.environ, "DRIDH_OUTPUT": "json"}, timeout=300)


def cpu_children() -> float:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def generate(root: Path, files: int) -> None:
    """A repository of N small Python files in nested folders, a Git repository, and a Dridh workspace."""
    for index in range(files):
        folder = root / "pkg" / f"mod{index // 200:03d}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"unit{index:05d}.py").write_text(f"def function_{index}(value):\n    return value + {index}\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=m", "-c", "user.email=m@example.test", "commit", "-q", "-m", "generated"], cwd=root, check=True)
    dridh("init", "--mode", "existing", project=root)


def run(mode: str, project: Path, seconds: float) -> dict[str, float]:
    stamp_file = project / ".opencode" / "dridh" / "stamp"
    launches = {"ui stamp": 0, "ui state": 0}
    file_reads = 0
    started, cpu_before = time.monotonic(), cpu_children()
    next_stamp, next_state, last_stamp = started, started, None
    while time.monotonic() - started < seconds:
        now = time.monotonic()
        if mode == "before":
            if now >= next_stamp:
                dridh("ui", "stamp", project=project)
                launches["ui stamp"] += 1
                next_stamp = now + STAMP_EVERY
            if now >= next_state:
                dridh("ui", "state", project=project)
                launches["ui state"] += 1
                next_state = now + STATE_EVERY_BEFORE
        else:
            if now >= next_stamp:  # a file read, no process
                try:
                    current = stamp_file.read_text(encoding="utf-8")
                except OSError:
                    current = None
                file_reads += 1
                next_stamp = now + STAMP_EVERY
                if current != last_stamp and current is not None:
                    last_stamp, next_state = current, now
            if now >= next_state:
                dridh("ui", "state", project=project)
                launches["ui state"] += 1
                next_state = now + STATE_EVERY_AFTER
        time.sleep(0.05)
    elapsed = time.monotonic() - started
    per_minute = 60.0 / elapsed
    return {"python_launches_per_minute": sum(launches.values()) * per_minute, "state_per_minute": launches["ui state"] * per_minute,
            "stamp_processes_per_minute": launches["ui stamp"] * per_minute, "stamp_file_reads_per_minute": file_reads * per_minute,
            "cpu_seconds_per_minute": (cpu_children() - cpu_before) * per_minute}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", type=Path, help="An existing project with a Dridh workspace (default: a new small one).")
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--generate-files", type=int, default=0, help="Create a repository with this many source files and measure that.")
    args = parser.parse_args()
    temporary: Path | None = None
    if args.project:
        project = args.project.resolve()
    else:
        temporary = Path(tempfile.mkdtemp(prefix="dridh-cpu-"))
        project = temporary / "project"
        project.mkdir()
        if args.generate_files:
            generate(project, args.generate_files)
        else:
            (project / "app.py").write_text("print('hello')\n")
            dridh("init", "--mode", "new", project=project)
    try:
        dridh("ui", "state", project=project)  # warm the caches the first call fills, like a panel already open
        label = f"{args.generate_files} source files" if args.generate_files else "small project"
        print(f"{label}, idle, {args.seconds:g} s of real calls per mode, per minute:")
        for mode in ("before", "after"):
            r = run(mode, project, args.seconds)
            print(f"  {mode:<6} python launches {r['python_launches_per_minute']:5.1f}  (ui state {r['state_per_minute']:4.1f}, ui stamp {r['stamp_processes_per_minute']:4.1f})"
                  f"  stamp file reads {r['stamp_file_reads_per_minute']:5.1f}  CPU {r['cpu_seconds_per_minute']:5.1f} s")
    finally:
        if temporary:
            shutil.rmtree(temporary, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
