#!/usr/bin/env python3
"""Jev review live evaluation (RESEARCH.md §5.6, R12): does a real Jev provider catch what is wrong with a dossier, and
leave a sound one alone?

Runs the known-answer corpus (src/dridh/research/review_benchmark.py) through the same code a real review uses, against a
real model, and scores recall, false positives and unusable answers. Not part of CI: it needs a model and its quota.

    python3 tests/e2e/review_live_eval.py --opencode-go --model beam-contributor --model subq-savant-1.4-free \\
        --trials 3 --out results/

``--opencode-go`` sends the requests through a local forwarder to OpenCode Go's OpenAI-compatible endpoint with the key from
OPENCODE_API_KEY (never printed or stored); otherwise give --base-url and --key-env for any OpenAI-compatible provider.
Writes results.json and SUMMARY.md. Read the rates over trials, not one run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

GO_URL = "https://opencode.ai/zen/go/v1"


def forwarder(upstream: str, key: str) -> tuple[ThreadingHTTPServer, int]:
    """A local address that forwards to OpenCode Go, adding what it needs (its session header and the key)."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            request = urllib.request.Request(upstream + self.path, data=body, method="POST", headers={
                "Content-Type": "application/json", "Authorization": f"Bearer {key}", "x-opencode-session": "dridh-review-eval",
                "User-Agent": "dridh-review-eval/1.0", "Accept": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310 - the fixed upstream above
                    payload, status = response.read(), response.status
            except urllib.error.HTTPError as exc:
                payload, status = exc.read(), exc.code
            except OSError as exc:
                payload, status = json.dumps({"error": str(exc)}).encode(), 502
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", action="append", required=True)
    parser.add_argument("--opencode-go", action="store_true")
    parser.add_argument("--base-url")
    parser.add_argument("--key-env", default="OPENCODE_API_KEY")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--case", action="append")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    if not args.opencode_go and not args.base_url:
        parser.error("give --opencode-go or --base-url")
    from dridh.jev.client import JevClient
    from dridh.jev.providers import JevChain
    from dridh.research import review_benchmark as corpus

    key = os.environ.get(args.key_env, "")
    base = args.base_url
    if args.opencode_go:
        _server, port = forwarder(GO_URL, key)
        base = f"http://127.0.0.1:{port}"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []
    for model in args.model:
        client = JevClient(base_url=base, model=model, api_key="" if args.opencode_go else key, kind="openai_compatible",
                           name="opencode-go" if args.opencode_go else "provider", timeout_seconds=30)
        for entry in corpus.cases():
            if args.case and entry["id"] not in args.case:
                continue
            for trial in range(1, args.trials + 1):
                result = {**corpus.run_case(entry, JevChain([client])), "trial": trial, "model": model}
                results.append(result)
                print(json.dumps({k: result[k] for k in ("id", "trial", "model", "found", "expected", "false_positives", "unanswered")}),
                      flush=True)
                (out / "results.json").write_text(json.dumps(results, indent=2))
    models = sorted({r["model"] for r in results})
    (out / "SUMMARY.md").write_text(f"Models: {', '.join(models)}; trials per case: {args.trials}.\n\n" + corpus.summary(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
