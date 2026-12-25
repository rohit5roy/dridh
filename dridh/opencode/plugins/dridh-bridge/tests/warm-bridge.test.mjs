import assert from "node:assert/strict"
import { execFileSync, spawn } from "node:child_process"
import { chmodSync, mkdtempSync, readFileSync, realpathSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join, resolve } from "node:path"
import test from "node:test"

import { keepNewest } from "../dist/index.js"
import { WARM_OPERATIONS, WarmBridge } from "../dist/warm-bridge.js"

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
process.stdin.on("end", () => process.exit(0))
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

test("a question that takes too long or is cancelled ends the helper; the next one gets a new one", async () => {
  const helper = fake(`if (line !== "hang") process.stdout.write(line + "\\n")`)
  const warm = new WarmBridge(helper)
  const hung = warm.ask("hang", 700)
  const next = warm.ask("next", 5000)
  assert.equal((await hung).timedOut, true)
  assert.equal((await next).line, "next")
  assert.ok(await gone(helper.pids()[0]))
  const stop = new AbortController()
  const cancelled = warm.ask("hang", 5000, stop.signal)
  setTimeout(() => stop.abort(), 100)
  assert.equal((await cancelled).cancelled, true)
  assert.ok(await gone(helper.pids()[1]))
  warm.close()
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
  for (const operation of ["approval.record", "approval.key", "approval.secret", "hook.brief_answer"]) assert.ok(!WARM_OPERATIONS.has(operation), operation)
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
