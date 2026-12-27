"""How long agents wait for Dridh in a big research: three of them at once, through the built plugin and real programs, as OpenCode calls it.

Usage: python research_load.py [--findings 1000] [--pages 1000] [--options 800] [--rounds 12]    (with the Python that Dridh is installed in)
It makes its own project in a folder it removes, and fails when a call is refused or when 95 of 100 short calls need longer than --goal seconds.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["DRIDH_SITE_RANKS"] = "off"
from research_crowd import WORDS, enlarge  # noqa: E402
from research_driver import AGENTS, Driver, make_project  # noqa: E402

from dridh.research import ready  # noqa: E402
from dridh.state.store import StateStore  # noqa: E402

CLIENT = Path(__file__).resolve().parents[2] / "opencode/plugins/dridh-bridge/dist/bridge-client.js"
ASKS = """
import { BridgeClient } from %(client)s
const client = new BridgeClient({ executable: %(dridh)s, workspaceRoot: %(project)s, warm: true, timeoutMs: 60_000 })
const agents = %(agents)s, taken = {}, refused = []
async function ask(operation, payload, caller) {
  const began = performance.now()
  try { return await client.call(operation, payload, { caller }) }
  catch (error) { refused.push(`${operation}: ${error.message}`) }
  finally { (taken[operation] ??= []).push(performance.now() - began) }
}
let over = false
async function works(chat, number) {
  const caller = { source: "plugin", agent: "dridh/investigator", session_id: chat }, call = (name, payload) => ask(`research.${name}`, payload, caller)
  for (let round = 0; round < %(rounds)s; round++) {
    await call("dossier", { question: `Q${number + 1}` })
    await call("read", { evidence: `EV-${100 + round}`, find: "every job" })
    await call("candidate", { name: `Late ${number} ${round} Mailer`, url: "https://late.example", line: "Another one" })
    await call("finding", { claim: `Mailer ${number}-${round} runs on your own servers.`, proves: "It can be used", about: "product", classification: "VERIFIED",
      quotes: [{ source: `EV-${200 + round}`, words: %(words)s }] })
    await call("note", { kind: "dead_end", text: `Nothing in place ${number}-${round}` })
    await ask("hook.context", { agent: caller.agent, session_id: chat }, caller)
  }
}
async function plugin() {
  while (!over) { await ask("hook.research_next", { agent: "dridh/coordinator", owner: "window-1" }, { source: "plugin", agent: "dridh/coordinator" }); await new Promise((done) => setTimeout(done, 1500)) }
}
const watch = plugin()
await Promise.all(agents.map(works))
over = true
await watch
client.close()
console.log(JSON.stringify({ taken, refused }))
"""


def main() -> int:
    parser = argparse.ArgumentParser()
    for name, default in (("findings", 1000), ("pages", 1000), ("options", 800), ("rounds", 12)):
        parser.add_argument(f"--{name}", type=int, default=default)
    parser.add_argument("--goal", type=float, default=0.3)
    asked = parser.parse_args()
    ready.jev_ready = lambda workspace: {"ok": True, "detail": "", "did": ""}
    with tempfile.TemporaryDirectory(prefix="dridh-load-") as folder:
        info = make_project(Path(folder).resolve())
        driver = Driver(info, AGENTS)
        driver.start(parts={"decide": "if we fix it or replace it", "area": "our queue", "change": "fix it or replace it", "limits": "need to know"})
        driver.run()
        driver.answer("start")
        agents = []
        for task in driver.hook("research_next", "dridh/coordinator", owner="window-1")["start"]:
            agents.append(f"ses_load_{task['task']}")
            driver.hook("research_began", task["agent"], agents[-1], task=task["task"])
        with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
            enlarge(connection, info, "RS-001", findings=asked.findings, pages=asked.pages, options=asked.options)
        script = ASKS % {"client": json.dumps(CLIENT.as_uri()), "dridh": json.dumps(str(Path(sys.executable).parent / "dridh")), "project": json.dumps(str(info.project_root)),
                         "agents": json.dumps(agents), "rounds": asked.rounds, "words": json.dumps(WORDS)}
        said = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        if said.returncode:
            print(said.stderr)
            return 1
        found = json.loads(said.stdout.splitlines()[-1])
    print(f"{len(agents)} agents at once, {asked.findings} findings, {asked.pages} pages, {asked.options} options")
    every = sorted(t for name, times in found["taken"].items() if name.startswith("research.") for t in times)
    for name, times in sorted(found["taken"].items()):
        ranked = sorted(times)
        print(f"{name:26s} {len(times):4d} calls   half under {ranked[len(ranked) // 2] / 1000:6.2f} s   slowest {ranked[-1] / 1000:6.2f} s")
    late = every[int(len(every) * 0.95)] / 1000
    print(f"95 of 100 calls under {late:.2f} s (goal {asked.goal}); refused: {len(found['refused'])}", *found["refused"][:5], sep="\n")
    return int(bool(found["refused"]) or late > asked.goal)


if __name__ == "__main__":
    raise SystemExit(main())
