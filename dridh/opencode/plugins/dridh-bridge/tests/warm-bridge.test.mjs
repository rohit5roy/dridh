import assert from "node:assert/strict"
import { execFileSync, spawn } from "node:child_process"
import { chmodSync, mkdtempSync, readFileSync, realpathSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join, resolve } from "node:path"
import test from "node:test"

import { keepNewest } from "../dist/index.js"
import { BridgeClient } from "../dist/bridge-client.js"
import { AGENT_OPERATIONS, WARM_OPERATIONS, WarmBridge } from "../dist/warm-bridge.js"

const REAL = resolve(import.meta.dirname, "../../../../.venv/bin/dridh")
const folder = () => realpathSync(mkdtempSync(join(tmpdir(), "dridh-warm-")))
const sleep = (ms) => new Promise((done) => setTimeout(done, ms))
const running = (pid) => { try { process.kill(pid, 0); return true } catch { return false } }
async function gone(pid, ms = 5000) { for (const end = Date.now() + ms; Date.now() < end; await sleep(50)) if (!running(pid)) return true; return false }

/** A helper that writes its process number, then answers each line as `body` says. */
function fake(body) {
  const cwd = folder()
  const executable = join(cwd, "dridh")
  writeFileSync(executable, `#!${process.execPath}
const fs = require("node:fs"); fs.appendFileSync(${JSON.stringify(join(cwd, "pids"))}, process.pid + "\\n")
let n = 0, rest = ""
process.stdin.on("data", (chunk) => { rest += chunk; const lines = rest.split("\\n"); rest = lines.pop(); for (const line of lines) { n++; ${body} } })
process.stdin.on("end", () => { if (process.argv[3] === "--serve") process.exit(0); const line = rest; ${body} })
`)
  chmodSync(executable, 0o755)
  return { cwd, executable, pids: () => readFileSync(join(cwd, "pids"), "utf8").trim().split("\n").map(Number) }
}

test("a burst of questions starts one helper, in order, and it ends when nothing more is asked", async () => {
  const helper = fake(`process.stdout.write(line + "é" + n + "\\n")`)
  const warm = new WarmBridge({ ...helper, idleMs: 200 })
  const answers = await Promise.all(["a", "b", "c"].map((ask) => warm.ask(ask, 5000)))
  assert.deepEqual(answers.map((a) => a.line), ["aé1", "bé2", "cé3"])
  assert.equal(helper.pids().length, 1)
  assert.ok(await gone(helper.pids()[0]), "it ended by itself")
  assert.equal((await warm.ask("d", 5000)).line, "dé1") // and a new one answers the next question
  warm.close()
  assert.ok(await gone(helper.pids()[1]))
})

test("only a real hang ends the helper; the next question gets a new one", async () => {
  const helper = fake(`if (line !== "hang") process.stdout.write(line + "\\n")`)
  const warm = new WarmBridge(helper)
  const hung = warm.ask("hang", 700)
  const next = warm.ask("next", 5000)
  assert.equal((await hung).timedOut, true)
  assert.equal((await next).line, "next")
  assert.ok(await gone(helper.pids()[0]))
  warm.close()
})

test("cancelling a question answers at once and disturbs nobody else", async () => {
  const helper = fake(`fs.appendFileSync(${JSON.stringify(join(tmpdir(), `dridh-asked-${process.pid}`))}, line + "\\n"); setTimeout(() => process.stdout.write(line + "\\n"), line === "slow" ? 600 : 0)`)
  const warm = new WarmBridge(helper)
  const stop = new AbortController(), never = new AbortController()
  const began = Date.now()
  const slow = warm.ask("slow", 5000, stop.signal)
  const waiting = warm.ask("waiting", 5000, never.signal)
  const after = warm.ask("after", 5000)
  setTimeout(() => { stop.abort(); never.abort() }, 100)
  assert.equal((await slow).cancelled, true)
  assert.equal((await waiting).cancelled, true)
  assert.ok(Date.now() - began < 500, "neither waited for the answer")
  assert.equal((await after).line, "after", "not the answer of the cancelled one")
  assert.equal(warm.starts, 1)
  assert.deepEqual(readFileSync(join(tmpdir(), `dridh-asked-${process.pid}`), "utf8").trim().split("\n"), ["slow", "after"], "what was cancelled while it waited was never asked")
  const gone_already = new AbortController(); gone_already.abort()
  assert.equal((await warm.ask("x", 5000, gone_already.signal)).cancelled, true)
  warm.close()
})

test("a question that would wait for a website is handed back, and the helper stays", async () => {
  const helper = fake(`process.stdout.write(line === "web" ? '{"apart":true}\\n' : line + "\\n")`)
  const warm = new WarmBridge(helper)
  assert.equal(await warm.ask("web", 5000), undefined)
  assert.equal((await warm.ask("on", 5000)).line, "on")
  assert.equal(warm.starts, 1)
  warm.close()
})

test("the hooks and the agents have a helper each, and long work a process of its own", async () => {
  const helper = fake(`const q = JSON.parse(line); setTimeout(() => process.stdout.write(JSON.stringify({ protocol_version: 1, request_id: q.request_id, ok: true, data: { pid: process.pid } }) + "\\n"), q.operation === "research.dossier" ? 700 : 0)`)
  const client = new BridgeClient({ executable: helper.executable, workspaceRoot: helper.cwd, warm: true })
  const caller = { source: "plugin", agent: "dridh/investigator", session_id: "s" }
  let answered = false
  const long = client.call("research.dossier", {}, { caller }).then((data) => { answered = true; return data })
  const hook = await client.call("hook.context", {}, { caller })
  assert.equal(answered, false, "the hook did not wait for the agent")
  const [first, second] = [await long, await client.call("research.finding", {}, { caller })]
  assert.equal(first.pid, second.pid)
  assert.notEqual(first.pid, hook.pid)
  assert.notEqual((await client.call("research.dossier", {}, { caller: { ...caller, agent: "dridh/coordinator" } })).pid, first.pid)
  client.close()
})

test("a helper that dies on a question fails that question only, and an unknown option turns it off", async () => {
  const dying = fake(`if (line === "die") process.exit(1); process.stdout.write(line + "\\n")`)
  const warm = new WarmBridge(dying)
  assert.equal((await warm.ask("die", 5000)).exitCode, 1)
  assert.equal((await warm.ask("on", 5000)).line, "on")
  warm.close()
  assert.equal(await warm.ask("after", 5000), undefined) // closed: a process of its own
  const old = fake("process.exit(2)")
  const none = new WarmBridge(old)
  assert.equal(await none.ask("a", 5000), undefined)
  assert.equal(await none.ask("b", 5000), undefined)
  assert.equal(none.starts, 1)
  const missing = new WarmBridge({ executable: "/no/such/dridh", cwd: old.cwd })
  assert.match((await missing.ask("a", 5000)).spawnError, /ENOENT/)
})

test("an updated Dridh hands the question back, so it is asked again elsewhere", async () => {
  const helper = fake(`process.stdout.write(n === 1 ? "one\\n" : '{"stale":true}\\n')`)
  const warm = new WarmBridge(helper)
  assert.equal((await warm.ask("a", 5000)).line, "one")
  assert.equal(await warm.ask("b", 5000), undefined)
  assert.ok(await gone(helper.pids()[0]))
  warm.close()
})

test("no decision, key or secret goes to the helper", () => {
  for (const operation of ["approval.record", "approval.key", "approval.secret", "hook.brief_answer"]) assert.ok(!WARM_OPERATIONS.has(operation) && !AGENT_OPERATIONS.has(operation), operation)
  for (const slow of ["search", "open", "official", "code", "code.calls", "code.history", "review", "plan"]) assert.ok(!AGENT_OPERATIONS.has(`research.${slow}`), slow)
})

test("the real helper ends when the OpenCode that started it is killed", async () => {
  const cwd = folder()
  execFileSync("git", ["init", "-q"], { cwd })
  const script = `import { WarmBridge } from ${JSON.stringify(resolve(import.meta.dirname, "../dist/warm-bridge.js"))}
const warm = new WarmBridge({ executable: ${JSON.stringify(REAL)}, cwd: ${JSON.stringify(cwd)} })
const ask = JSON.stringify({ protocol_version: 1, request_id: crypto.randomUUID(), workspace_root: ${JSON.stringify(cwd)}, operation: "runtime.ping", payload: {} })
const answer = await warm.ask(ask, 20000)
console.log(JSON.parse(answer.line).ok, warm.child.pid)
setInterval(() => {}, 1000)`
  const parent = spawn(process.execPath, ["--input-type=module", "-e", script], { stdio: ["ignore", "pipe", "inherit"] })
  const [ok, pid] = String(await new Promise((done) => parent.stdout.once("data", done))).trim().split(" ")
  assert.equal(ok, "true")
  assert.ok(running(Number(pid)))
  parent.kill("SIGKILL")
  assert.ok(await gone(Number(pid)))
})

test("other agents' conversations never take the place of a newer one", () => {
  const map = new Map()
  for (let i = 0; i < 30; i++) keepNewest(map, `s${i}`, i, 20)
  keepNewest(map, "s10", "again", 20)
  keepNewest(map, "new", 1, 20)
  assert.equal(map.size, 20)
  assert.ok(map.has("s10") && map.has("new") && !map.has("s11"))
})
