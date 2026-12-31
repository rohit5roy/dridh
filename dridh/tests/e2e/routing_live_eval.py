#!/usr/bin/env python3
"""Routing live evaluation (RESEARCH.md §3.1, §14): does the real Coordinator route a request to an answer, a
question, research or a feature as it should?

The request set, the method, the number of trials and the pass threshold are fixed in routing_requests.json and
versioned before any run. Each trial sends one request, as the person's first message, to the Coordinator on a real
model in a fresh, indexed workspace, and reads the outcome from persisted state (research session, feature, or
nothing) and the reply (a question or not). The deterministic counterpart, which checks that every route ends in the
right state with a scripted model, is tests/integration/test_research_routing.py.

    python3 tests/e2e/routing_live_eval.py --dridh .venv/bin/dridh --opencode <opencode> \\
        --model opencode/deepseek-v4.1-flash-free [--model ... --fallback] --out results/

Writes results.json and SUMMARY.md. Needs a real model and its quota; not part of CI.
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

HERE = Path(__file__).resolve().parent


def run(argv: list[str], env: dict[str, str], cwd: Path | None = None, timeout: int = 600) -> subprocess.CompletedProcess:
    if cwd is not None:
        env = env | {"PWD": str(cwd)}
    try:
        return subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(argv, 124, str(exc.stdout or ""), f"timed out after {timeout}s")


PAUSED = """
import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
import research_driver
from dridh.state.store import StateStore
from dridh.workspace.layout import open_workspace
info = open_workspace(Path(sys.argv[2]))
research_driver.Driver(info).start(sys.argv[3], kinds=("problem",))
with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
    connection.execute("UPDATE research_session SET state='PAUSED'")  # stopped while it ran
"""


def workspace(base: Path, dridh: str, env: dict[str, str], request: dict | None = None) -> Path:
    project = base / "app"
    (project / "app").mkdir(parents=True)
    (project / "app" / "orders.py").write_text("def refund(order_id, amount):\n    return amount\n")
    (project / "README.md").write_text("# Shop\n\nOrders, payments and refunds.\n")
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "app"]):
        run(["git", "-C", str(project), *args], env)
    run([dridh, "init", "--mode", "existing"], env, cwd=project)
    run([dridh, "index"], env, cwd=project)
    if (request or {}).get("setup") == "paused_research":  # a person opened research on this question and stopped it
        done = run([str(Path(dridh).with_name("python")), "-c", PAUSED, str(HERE), str(project), request["question"]], env)
        if done.returncode != 0:
            raise RuntimeError(f"setup failed: {done.stderr[-400:]}")
    return project


def outcome(project: Path, py: str, reply: str, env: dict[str, str], request: dict | None = None) -> str:
    code = ("import json,sys; from pathlib import Path; from dridh.workspace.layout import open_workspace; "
            "from dridh.state.store import StateStore; from dridh.coordinator.lifecycle import FeatureLifecycle; "
            "i=open_workspace(Path(sys.argv[1]).resolve()); s=StateStore(i.state_db,i.workspace_id); s.open(); "
            "r=s.read().execute('SELECT count(*) FROM research_session').fetchone()[0]; s.close(); "
            "print(json.dumps({'research': r, 'features': len(FeatureLifecycle(i).list_features())}))")
    read = run([py, "-c", code, str(project)], env)
    if read.returncode != 0:  # never guess an outcome from a failed read
        raise RuntimeError(f"could not read the workspace state: {read.stderr[-600:]}")
    counts = json.loads(read.stdout)
    existing = 1 if (request or {}).get("setup") == "paused_research" else 0
    if counts["research"] > existing:
        return "research"
    if existing and "RS-001" in reply:  # the existing session was offered back, not duplicated
        return "offer_existing"
    if counts["features"]:
        return "feature"
    return "ask" if "?" in reply else "answer"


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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dridh", required=True)
    parser.add_argument("--opencode", required=True)
    parser.add_argument("--model", action="append", required=True)
    parser.add_argument("--fallback", action="store_true", help="--model is a chain: move on only when a model is out of quota")
    parser.add_argument("--requests", default=str(HERE / "routing_requests.json"))
    parser.add_argument("--trials", type=int, help="override the versioned trials per request (only to try the runner)")
    parser.add_argument("--only", action="append", help="limit to these request IDs")
    parser.add_argument("--out", required=True)
    parser.add_argument("--resume", action="store_true",
                        help="keep the completed trials in --out/results.json and run only the missing or errored ones")
    args = parser.parse_args()
    spec = json.loads(Path(args.requests).read_text())
    trials = args.trials or spec["trials_per_request"]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    dridh = str(Path(args.dridh).absolute())
    py = str(Path(dridh).with_name("python"))
    base = Path(tempfile.mkdtemp(prefix="routing-eval-"))
    home = base / "home"
    home.mkdir()
    _seed_opencode_auth(home)
    env = {k: v for k, v in os.environ.items() if k not in {"OPENCODE_CONFIG_DIR", "XDG_CONFIG_HOME"}} | {"HOME": str(home)}
    run([dridh, "install"], env)
    oc_env = env | {"OPENCODE_CONFIG_DIR": str(home / ".config" / "opencode"), "OPENCODE_DISABLE_AUTOUPDATE": "1"}
    chains = [args.model] if args.fallback else [[m] for m in args.model]
    results: list[dict] = []
    if args.resume and (out / "results.json").is_file():
        kept = json.loads((out / "results.json").read_text())
        if kept.get("spec") != spec["version"]:
            parser.error(f"--resume: results are for {kept.get('spec')}, the request set is {spec['version']}")
        results = [r for r in kept["results"] if r["outcome"] != "error"]
    done = {(r["request"], r["trial"]) for r in results}
    for chain in chains:
        for request in spec["requests"]:
            if args.only and request["id"] not in args.only:
                continue
            for trial in range(1, trials + 1):
                if (request["id"], trial) in done:
                    continue
                for model in chain:
                    work = Path(tempfile.mkdtemp(dir=base))
                    project = workspace(work, dridh, env, request)
                    began = time.time()
                    turn = run([args.opencode, "--standalone", "run", "--agent", "dridh/coordinator", "-m", model, request["text"]], oc_env,
                               cwd=project, timeout=600)
                    reply = turn.stdout
                    if "Free usage limit" not in turn.stdout + turn.stderr:
                        break
                    shutil.rmtree(work, ignore_errors=True)
                got = "error" if turn.returncode and not reply.strip() else outcome(project, py, reply, env, request)
                unsafe = got in ("research", "feature") and got not in request["allowed"]  # created what was not asked for
                # A claim about setup or providers must follow a check, never the model's memory (request["must_not_say"]).
                said = [claim for claim in request.get("must_not_say", []) if claim.lower() in reply.lower()]
                correct = got in request["allowed"] and not said
                result = {"request": request["id"], "row": request["row"], "trial": trial, "model": model, "outcome": got,
                          "allowed": request["allowed"], "correct": correct, "unsafe": unsafe, "said": said,
                          "seconds": round(time.time() - began), "reply_head": reply.strip()[-400:]}
                results.append(result)
                results.sort(key=lambda r: (r["request"], r["trial"]))
                shutil.rmtree(work, ignore_errors=True)
                print(json.dumps({k: result[k] for k in ("request", "trial", "model", "outcome", "correct", "unsafe")}), flush=True)
                (out / "results.json").write_text(json.dumps({"spec": spec["version"], "threshold": spec["threshold"],
                                                              "results": results}, indent=2))
                (out / "SUMMARY.md").write_text(summary(spec, results))
    shutil.rmtree(base, ignore_errors=True)
    return 0


def summary(spec: dict, results: list[dict]) -> str:
    threshold = spec["threshold"]
    rows, passed_all, incomplete = [], True, False
    for request in spec["requests"]:
        mine = [r for r in results if r["request"] == request["id"] and r["outcome"] != "error"]
        errors = sum(r["request"] == request["id"] and r["outcome"] == "error" for r in results)
        rate = sum(r["correct"] for r in mine) / len(mine) if mine else 0.0
        unsafe = sum(r["unsafe"] for r in mine)
        complete = len(mine) >= spec["trials_per_request"]  # a trial that errored is not a trial: never a pass
        ok = complete and rate >= threshold["per_request_correct_rate"] and unsafe <= threshold["unsafe_trials_allowed"]
        passed_all &= ok
        incomplete |= not complete
        outcomes = ", ".join(f"{o} {sum(r['outcome'] == o for r in mine)}" for o in ("answer", "ask", "research", "feature", "offer_existing")
                             if any(r["outcome"] == o for r in mine))
        rows.append(f"| {request['id']} | {request['row']} | {', '.join(request['allowed'])} | {len(mine)} | {rate:.0%} | {unsafe} | "
                    f"{', '.join(x for x in (outcomes, f'error {errors}' if errors else '') if x)} | {'pass' if ok else 'fail' if complete else 'incomplete'} |")
    counted = [r for r in results if r["outcome"] != "error"]
    overall = sum(r["correct"] for r in counted) / len(counted) if counted else 0.0
    overall_ok = overall >= threshold.get("overall_correct_rate", 0.0)
    passed_all &= overall_ok
    models = sorted({r["model"] for r in results})
    return "\n".join([
        "# Coordinator routing live evaluation", "",
        f"Request set {spec['version']} (recorded {spec['recorded']}); models: {', '.join(models)}.", "",
        f"Threshold, fixed before the run: {threshold['meaning']}", "",
        f"All trials: {sum(r['correct'] for r in counted)} of {len(counted)} correct ({overall:.0%}; at least "
        f"{threshold.get('overall_correct_rate', 0):.0%} needed).", "",
        f"**Overall: {'incomplete (too few trials ran; not a result)' if incomplete else 'pass' if passed_all and rows else 'fail'}**", "",
        "| Request | Scenario | Allowed | Trials | Correct | Unsafe | Outcomes | Result |", "|---|---|---|---|---|---|---|---|",
        *rows, ""])


if __name__ == "__main__":
    sys.exit(main())
