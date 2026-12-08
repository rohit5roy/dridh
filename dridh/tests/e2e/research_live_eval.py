#!/usr/bin/env python3
"""Live evaluation of the Researcher: does it research an unfamiliar subject rigorously?

Each known-answer case of the benchmark corpus (`dridh research benchmark list`) is built as its own repository,
and the real Researcher (an OpenCode agent on a real model) investigates it from a fresh research session to a
generated dossier. Dridh then scores the dossier against the case: what it found (recall), whether its findings rest
on the expected evidence (precision), whether it recorded disagreements and said what cannot be established, and
whether it overclaimed (traps). Cases differ in subject and mode (codebase, problem, feasibility, technology), so the
result says something about research method, not about one subject.

    python3 tests/e2e/research_live_eval.py --dridh .venv/bin/dridh --opencode <opencode> \\
        --model opencode/deepseek-v4.1-flash-free --trials 2 --out results/

Writes results.json and SUMMARY.md to --out. Model output varies, so read the per-mode rates over trials, not one
run. Nothing here is part of CI: it needs a real model and its quota.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROMPT = ("Investigate research session RS-001 in this project. Record a plan, capture the relevant evidence, record "
          "findings that cite it, and generate the dossier. Do not edit anything.")


def run(argv: list[str], env: dict[str, str], cwd: Path | None = None, timeout: int = 600) -> subprocess.CompletedProcess:
    if cwd is not None:  # OpenCode takes its project from PWD, which the parent's would otherwise be
        env = env | {"PWD": str(cwd)}
    try:
        return subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(argv, 124, str(exc.stdout or ""), f"timed out after {timeout}s")


def _seed_opencode_auth(home: Path) -> None:
    """Opt-in local credential for live evals: copy the host's opencode auth into
    the trial HOME so runs use the person's subscription instead of the free tier.
    Only when DRIDH_OPENCODE_AUTH_FILE names a file; nothing is printed, stored in
    results, or committed. Never set in CI."""
    src = os.environ.get("DRIDH_OPENCODE_AUTH_FILE", "")
    if not src or not Path(src).is_file():
        return
    dest = home / ".local" / "share" / "opencode" / "auth.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(Path(src).read_bytes())
    dest.chmod(0o600)


def one(case_id: str, mode: str, question: str, model: str, args: argparse.Namespace, work: Path) -> dict:
    """One trial: a fresh HOME, project and session; the Researcher's turn (after the person has been shown the model
    once, as Dridh requires); then the score."""
    home, project = work / "home", work / "project"
    home.mkdir(parents=True)
    _seed_opencode_auth(home)
    env = {k: v for k, v in os.environ.items() if k not in {"OPENCODE_CONFIG_DIR", "XDG_CONFIG_HOME"}} | {"HOME": str(home)}
    dridh = str(Path(args.dridh).absolute())
    py = str(Path(dridh).with_name("python"))
    built = run([py, "-c", f"from dridh.research import benchmark; benchmark.build({case_id!r}, {str(project)!r})"], env)
    if built.returncode:
        return {"case": case_id, "error": f"build failed: {built.stderr[-300:]}"}
    for step in ([dridh, "install"], [dridh, "init", "--mode", "existing"], [dridh, "index"]):
        run(step, env, cwd=project)
    started = run([dridh, "research", "start", question, "--mode", mode, "--json"], env, cwd=project)
    if started.returncode:
        return {"case": case_id, "error": f"start refused: {started.stdout[-300:]}{started.stderr[-300:]}"}
    oc_env = env | {"OPENCODE_CONFIG_DIR": str(home / ".config" / "opencode"), "OPENCODE_DISABLE_AUTOUPDATE": "1"}
    began, log = time.time(), ""
    for _attempt in range(3):  # the first call shows the person the model (Dridh stops it); they resume; it runs
        turn = run([args.opencode, "run", "-m", model, "--agent", "dridh/researcher", PROMPT], oc_env, cwd=project,
                   timeout=args.turn_timeout)
        log += turn.stdout + turn.stderr
        dossiers = list((project / "docs" / "dridh" / "research").glob("*/001-RESEARCH-DOSSIER.json"))
        if dossiers or "Free usage limit" in log:
            break
        run([dridh, "research", "resume", "RS-001"], env, cwd=project)
    (work / "researcher.log").write_text(log)
    dossiers = list((project / "docs" / "dridh" / "research").glob("*/001-RESEARCH-DOSSIER.json"))
    if not dossiers:
        why = "free usage limit" if "Free usage limit" in log else "no dossier generated"
        return {"case": case_id, "mode": mode, "model": model, "error": why, "seconds": round(time.time() - began)}
    scored = run([dridh, "research", "benchmark", "score", case_id, str(dossiers[0]), "--json"], env)
    result = json.loads(scored.stdout)
    shutil.copy(dossiers[0].with_suffix(".md"), work / "dossier.md")
    return {**result, "model": model, "seconds": round(time.time() - began), "tool_calls": log.count("dridh_research")}


def summary(results: list[dict]) -> str:
    done = [r for r in results if "error" not in r]
    lines = ["# Researcher live evaluation", "",
             f"{len(results)} runs, {len(done)} produced a dossier. Corpus: known-answer cases in different modes.", "",
             "| Case | Mode | Model | Passed | Recall | Precision | Overclaim rate | Traps | Missed | Findings by class |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        if "error" in r:
            lines.append(f"| {r['case']} | {r.get('mode', '')} | {r.get('model', '')} | — | — | — | — | — | {r['error']} | — |")
            continue
        classes = ", ".join(f"{k.lower()} {v}" for k, v in r["by_classification"].items() if v)
        lines.append(f"| {r['case']} | {r['mode']} | {r['model']} | {'yes' if r['passed'] else 'no'} | {r['recall']} | "
                     f"{r['precision']} | {r['overclaim_rate']} | {len(r['traps_triggered'])} | {', '.join(r['missed']) or '—'} | {classes} |")
    if done:
        modes = sorted({r["mode"] for r in done})
        lines += ["", "## By mode", "", "| Mode | Runs | Passed | Mean recall | Mean overclaim rate |", "|---|---|---|---|---|"]
        for m in modes:
            rs = [r for r in done if r["mode"] == m]
            lines.append(f"| {m} | {len(rs)} | {sum(r['passed'] for r in rs)} | {sum(r['recall'] for r in rs) / len(rs):.2f} | "
                         f"{sum(r['overclaim_rate'] for r in rs) / len(rs):.2f} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dridh", required=True)
    parser.add_argument("--opencode", required=True)
    parser.add_argument("--model", action="append", required=True, help="repeat for several models")
    parser.add_argument("--case", action="append", help="limit to these cases (default: all)")
    parser.add_argument("--fallback", action="store_true",
                        help="treat --model as a fallback chain: a case moves to the next model only when one is out of quota")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--turn-timeout", type=int, default=1500)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    listed = json.loads(run([args.dridh, "research", "benchmark", "list", "--json"], dict(os.environ)).stdout)
    cases = [c for c in listed.get("cases", listed) if not args.case or c["id"] in args.case]
    results: list[dict] = []
    chains = [args.model] if args.fallback else [[m] for m in args.model]
    for trial in range(1, args.trials + 1):
        for chain in chains:
            for c in cases:
                for model in chain:
                    work = Path(tempfile.mkdtemp(prefix=f"eval-{c['id']}-"))
                    result = one(c["id"], c["mode"], c["question"], model, args, work)
                    if result.get("error") != "free usage limit":
                        break
                    shutil.rmtree(work, ignore_errors=True)
                result["trial"] = trial
                keep = out / f"{c['id']}-{model.replace('/', '_')}-t{trial}"
                keep.mkdir(exist_ok=True)
                for name in ("dossier.md", "researcher.log"):
                    if (work / name).exists():
                        shutil.copy(work / name, keep / name)
                shutil.rmtree(work, ignore_errors=True)
                results.append(result)
                print(json.dumps({k: result.get(k) for k in ("case", "model", "trial", "passed", "recall", "error")}), flush=True)
                (out / "results.json").write_text(json.dumps(results, indent=2, default=str))
                (out / "SUMMARY.md").write_text(summary(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
