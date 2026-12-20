// The OpenCode 2.6 desktop plugin (rune/): its pure logic, its reader, and that its pty helper is the one the 2.5 plugin ships.
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { createRequire } from "node:module"
import test from "node:test"

const require = createRequire(import.meta.url)
const model = require("../rune/model.js")
const { createReader } = require("../rune/reader.js")
const helper = require("../rune/helper.js")

test("a bridge reply is the data, or Dridh's own error", () => {
  assert.deepEqual(model.parseResult('{"a":1}', "", false), { ok: true, data: { a: 1 } })
  const refused = model.parseResult('{"ok":false,"error":{"code":"X","message":"no","recovery":"do y"}}', "", true)
  assert.equal(refused.ok, false)
  assert.equal(refused.error.recovery, "do y")
  assert.equal(model.parseResult("", "boom\n", true).error.message, "boom")
})

test("status rows keep their symbols, words and details", () => {
  const rows = model.statusEntries({ items: [{ id: "browse", label: "Browse", state: "attention", reason: "off", details: [{ name: "x", state: "on", note: "x is on" }] }, { id: "bad", label: "?", state: "weird" }] })
  assert.equal(rows.length, 1)
  assert.equal(rows[0].symbol, "▲")
  assert.deepEqual(rows[0].details, ["x is on"])
})

test("a status action's command picks the flow", () => {
  assert.equal(model.statusAction(["jev", "key", "openrouter"]).provider, "openrouter")
  assert.equal(model.statusAction(["workspace", "recreate"]).kind, "workspace")
  assert.equal(model.statusAction(["jev", "check"]).kind, "check")
  assert.equal(model.statusAction(["nothing"]).kind, "none")
})

test("the evaluator flags say 'no key' out loud", () => {
  assert.deepEqual(model.evaluatorBase({ preset: "opencode", address: " https://x ", keyEnv: "" }), ["--preset", "opencode", "--base-url", "https://x", "--no-key-env"])
})

test("the reader reads state when the stamp moves or 30 s pass, one read at a time", async () => {
  let clock = 0, stamp = "a", reads = 0
  const reader = createReader({ now: () => clock, readState: async () => ++reads, readStamp: async () => stamp })
  await reader.tick(); await reader.tick(); await reader.tick()
  assert.equal(reads, 1)
  stamp = "b"; await reader.tick()
  assert.equal(reads, 2)
  clock += 31000; await reader.tick()
  assert.equal(reads, 3)
  assert.equal(reader.snapshot().state, 3)
})

test("the reader backs off after a failure", async () => {
  let clock = 0, fail = true, reads = 0
  const reader = createReader({ now: () => clock, readState: async () => { reads++; if (fail) throw new Error("down"); return 1 }, readStamp: async () => String(clock) })
  await reader.tick()
  assert.ok(reader.snapshot().error)
  clock += 100; await reader.tick()
  assert.equal(reads, 1)
  fail = false; clock += 5000; await reader.tick()
  assert.equal(reader.snapshot().state, 1)
})

test("the pty helper is the one the 2.5 desktop plugin ships", () => {
  const source = readFileSync(new URL("../gui/src/confirm.py", import.meta.url), "utf8")
  assert.equal(helper.SOURCE, source)
})

test("the plugin folder declares what it needs and nothing else", () => {
  const toml = readFileSync(new URL("../rune/plugin.toml", import.meta.url), "utf8")
  assert.match(toml, /capabilities = \["process"\]/)
  assert.match(toml, /^id = "dridh"/m)
})

test("the reader refreshes when only the database or its write-ahead log changed, the stamp untouched", async () => {
  const { mkdtemp, mkdir, writeFile, utimes, stat, readFile } = await import("node:fs/promises")
  const { tmpdir } = await import("node:os")
  const { join } = await import("node:path")
  const project = await mkdtemp(join(tmpdir(), "dridh-rune-"))
  const folder = join(project, ".opencode", "dridh")
  await mkdir(join(folder, "state"), { recursive: true })
  for (const file of ["stamp", "state/dridh.sqlite", "state/dridh.sqlite-wal"]) await writeFile(join(folder, file), "1")
  const readText = async (path) => ({ text: await readFile(path, "utf8") })
  const statOf = async (path) => ({ modified: (await stat(path)).mtimeMs })
  let reads = 0
  const reader = createReader({ readState: async () => ++reads, readStamp: () => model.compositeStamp(project, readText, statOf) })
  await reader.tick(); await reader.tick()
  assert.equal(reads, 1) // nothing changed: one read
  const later = new Date(Date.now() + 5000)
  await utimes(join(folder, "state", "dridh.sqlite-wal"), later, later) // a write that skipped the stamp
  await reader.tick()
  assert.equal(reads, 2)
  const later2 = new Date(Date.now() + 9000)
  await utimes(join(folder, "state", "dridh.sqlite"), later2, later2)
  await reader.tick()
  assert.equal(reads, 3)
})


test("the tick loop uses the host's scheduler when it has one, a timer otherwise, and never a half-provided task API", () => {
  assert.equal(model.tickStrategy({ task: { spawn() {}, wait() {} } }), "task")
  assert.equal(model.tickStrategy({}), "timer")
  assert.equal(model.tickStrategy({ task: { spawn() {} } }), "timer")  // no wait: not usable
  assert.equal(model.tickStrategy(undefined), "timer")
})


test("the helper's own exit line wins over the host's fallback when it arrives in time", () => {
  const host = { event: "exit", code: 2, stdout: "", tty: "The confirmation helper stopped before Dridh answered." }
  const helper = { event: "exit", code: 2, stdout: '{"ok":false,"error":{"code":"VALIDATION_FAILED","message":"No such option: --project"}}', tty: "" }
  assert.equal(model.chooseExit(host, helper, 300), helper)   // the real error, 300 ms later
  assert.equal(model.chooseExit(host, helper, 5000), host)     // too late: the host's is what there is
  assert.equal(model.chooseExit(host, null, 100), host)
})

test("the first meaningful error line is read from terminal text, borders and all", () => {
  const tty = "╭──────────────────────────╮\n│ Error (INVALID_TRANSITION): Only a paused session can be resumed. │\n│   - RS-002 is OPEN          │\n╰──────────────────────────╯"
  assert.match(model.firstErrorLine(tty), /^Error \(INVALID_TRANSITION\): Only a paused session can be resumed\./)
  assert.equal(model.firstErrorLine("\n\n│ No such option: --project │\n"), "No such option: --project")
  assert.equal(model.firstErrorLine(""), "")
})
