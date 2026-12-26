// The OpenCode 2.6 desktop plugin (rune/): its pure logic, and its reader; a decision is a form in the chat and a key is set on OpenCode's key screen, never in the panel.
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { createRequire } from "node:module"
import test from "node:test"

const require = createRequire(import.meta.url)
const model = require("../rune/model.js")
const { createReader } = require("../rune/reader.js")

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

test("the plugin folder declares what it needs and nothing else", () => {
  const toml = readFileSync(new URL("../rune/plugin.toml", import.meta.url), "utf8")
  assert.match(toml, /capabilities = \["process"\]/)
  assert.match(toml, /^id = "dridh"/m)
})

test("the desktop's reader follows the stamp, and never takes the database's own files for a change", async () => {
  const { mkdtemp, mkdir, writeFile, stat, readFile, rm } = await import("node:fs/promises")
  const { tmpdir } = await import("node:os")
  const { join } = await import("node:path")
  const project = await mkdtemp(join(tmpdir(), "dridh-rune-"))
  const folder = join(project, ".opencode", "dridh")
  await mkdir(join(folder, "state"), { recursive: true })
  await writeFile(join(folder, "stamp"), "1")
  const wal = join(folder, "state", "dridh.sqlite-wal")
  const readText = async (path) => ({ text: await readFile(path, "utf8") })
  const statOf = async (path) => ({ modified: (await stat(path)).mtimeMs })
  let reads = 0
  // as SQLite does it: the read makes the write-ahead log and takes it away again, slowly enough for a tick to see it
  const reader = createReader({ readState: async () => { reads++; await writeFile(wal, String(reads)); await nested(); await rm(wal); return reads },
    readStamp: () => model.compositeStamp(project, readText, statOf) })
  let inside = false
  const nested = async () => { if (!inside) { inside = true; void reader.tick(); await new Promise((done) => setTimeout(done, 20)); inside = false } }
  for (let i = 0; i < 10; i++) await reader.tick()
  assert.equal(reads, 1)
  await writeFile(join(folder, "stamp"), "2")
  await reader.tick()
  assert.equal(reads, 2)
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

test("the search toast says ready only when search is ready", () => {
  assert.deepEqual(model.searchOutcome({ status: "ready", detail: "answered" }), { title: "Search is ready", text: "answered", variant: "success" })
  assert.equal(model.searchOutcome({ status: "checked" }).variant, "success")
  const off = model.searchOutcome({ status: "off", detail: "Web search is off: Dridh's own SearXNG needs Docker running." })
  assert.equal(off.variant, "default")
  assert.notEqual(off.title, "Search is ready")
  assert.match(off.text, /needs Docker/)
  assert.equal(model.searchOutcome({ status: "failed", detail: "no answer" }).title, "Search could not be prepared")
  for (const data of [{ status: "ready" }, { status: "off" }, { status: "failed" }, undefined]) assert.ok(model.TOAST_VARIANTS.includes(model.searchOutcome(data).variant))
  assert.equal(model.searchOutcome(undefined).variant, "default")
})

test("every toast is shown in a tone the host knows: a warning is an error toast, never refused", () => {
  assert.equal(model.toastVariant("warning"), "error")
  assert.equal(model.toastVariant("success"), "success")
  assert.equal(model.toastVariant(undefined), "default")
  assert.equal(model.toastVariant("nonsense"), "default")
  // the host refuses a toast with any other tone ("unknown ToastVariant `warning`"): the one place that shows toasts maps it
  const source = readFileSync(new URL("../rune/init.js", import.meta.url), "utf8")
  assert.match(source, /variant: model\.toastVariant\(variant\)/)
  assert.doesNotMatch(source, /Toast\.Show\(\{[^}]*variant: "warning"/)
})

test("a jev check reply is read for the provider asked about, and a terminal error box is not a message", () => {
  const reply = { ok: true, passed: false, results: [{ name: "opencode", ok: true, status: "ANSWERED" }, { name: "x", ok: false, status: "KEY_REFUSED" }] }
  assert.equal(model.pickCheck(reply, "x").status, "KEY_REFUSED")
  assert.equal(model.pickCheck(reply).name, "opencode")
  assert.equal(model.pickCheck({ ok: false, status: "FAILED" }).status, "FAILED")
  const box = "Usage: dridh jev check [OPTIONS]\n╭─ Error ───╮\n│ Got unexpected extra argument(s) (opencode) │\n╰───────────╯\n"
  assert.equal(model.parseResult("", box, true).error.message, "Got unexpected extra argument(s) (opencode)")
})

test("the update toast says updated only when it was", () => {
  assert.equal(model.updateOutcome({ action: "updated", from: "0.18.0", version: "0.18.1" }).variant, "success")
  assert.equal(model.updateOutcome({ action: "up_to_date", version: "0.18.0" }).title, "Dridh is up to date")
  const skipped = model.updateOutcome({ ok: false, action: "skipped", reason: "Dridh was not installed by the install command" })
  assert.equal(skipped.title, "Dridh was not updated")
  assert.equal(skipped.variant, "error")
  assert.match(skipped.text, /not installed/)
  for (const data of [{ action: "offline" }, { action: "busy", reason: "work is running" }, undefined]) assert.equal(model.updateOutcome(data).title, "Dridh was not updated")
})

test("numbers, settings values, the key toast and a need's line read as sentences", () => {
  assert.equal(model.groupNumber(4000000), "4,000,000")
  assert.equal(model.groupNumber(20000000), "20,000,000")
  assert.equal(model.groupNumber(0.2), "0.2")
  assert.equal(model.groupNumber(5), "5")
  assert.equal(model.groupNumber(999), "999")
  assert.equal(model.settingValue([]), "none")
  assert.equal(model.settingValue([25, 50, 100]), "25, 50, 100")
  assert.equal(model.settingValue(null), "not set")
  assert.equal(model.settingValue(true), "true")
  assert.equal(model.needLine({ title: "Stopped by you.", detail: "Resume when you want it to continue, or close it." }), "Stopped by you: Resume when you want it to continue, or close it.")
  assert.equal(model.needLine({ title: "Decide on the dossier" }), "Decide on the dossier")
})

test("a refused key says so first, and the provider's JSON is a sentence or nothing", () => {
  const refused = { ok: false, status: "KEY_REFUSED", kind: "systemone", builtin: true, name: "opencode", key_hint: "key: saved in your Dridh settings",
    detail: "SystemOne refused the key saved in your Dridh settings. The free model needs no key. Provider detail: {\"error\":{\"message\":\"Invalid API key\"}}" }
  assert.equal(model.keySavedTitle(refused, "opencode"), "Key saved, but SystemOne refused it")
  assert.match(model.checkMessage(refused), /The provider says: Invalid API key/)
  assert.match(model.keyToastBody(refused), /^The provider says: Invalid API key\. SystemOne refused/)
  assert.ok(model.keyToastBody(refused).length < 220, "short enough for the toast to show it whole")
  assert.doesNotMatch(model.checkMessage(refused), /\{|\}/)
  const cut = { ...refused, detail: "SystemOne refused the key. Provider detail: {\"erro" }
  assert.equal(model.cleanDetail(cut.detail), "SystemOne refused the key.")
  assert.doesNotMatch(model.checkMessage(cut), /\{|Provider detail/)
  assert.equal(model.keySavedTitle({ ok: true }, "opencode"), "Key saved for opencode")
  assert.equal(model.keySavedTitle({ ok: false, status: "UNAVAILABLE", name: "x", base_url: "https://example.org" }, "x"), "Key saved, but x could not be reached")
  assert.equal(model.keySavedTitle({ ok: false, status: "WHATEVER" }, "x"), "Key saved, but the check failed")
})

test("the desktop panel asks for no decision and no key itself: it says where, as the terminal panel does", async () => {
  const { readFileSync } = await import("node:fs")
  const source = readFileSync(new URL("../rune/init.js", import.meta.url), "utf8")
  assert.doesNotMatch(source, /decide\(|helper|secret: true|PromptAsync|"jev", "key"/)  // no typed confirmation, no key prompt
  for (const call of ["approveDocument", "Answer in the chat", "Stop, go on or close"]) assert.match(source, new RegExp(call))
  assert.match(source, /if \(act\.kind === "workspace"\) return inChat\(/)
  assert.match(source, /button\("Set key", ctxHandler\(\(\) => keyScreen\(p\.name\)\)\)/)
  const { inOpenCodeRoute } = await import("../dist/in-opencode.js")
  assert.equal(model.IN_CHAT, inOpenCodeRoute(["designer", "approve"]))  // the same words in both panels
  for (const said of [model.KEY_SCREEN, inOpenCodeRoute(["jev", "key"])]) assert.match(said, /key screen[\s\S]*never typed in the chat/)
})

test("every page of the desktop panels scrolls and wraps, and the research page opens the report", async () => {
  const { readFileSync } = await import("node:fs")
  const source = readFileSync(new URL("../rune/init.js", import.meta.url), "utf8")
  assert.match(source, /const page = .*grow: 1, minH: 0, scrollY: true/)
  for (const key of ["overview", "research", "research-session", "settings"]) assert.match(source, new RegExp(`return page\\("${key}"`))
  assert.match(source, /const WRAP = \{ w: "full", minW: 0, wrap: true \}/)
  assert.match(source, /button\("Open report", ctxHandler\(\(\) => openReport\(project, session, view\.report\.path\)\)/)
  assert.match(source, /ui\.markdown\(\{ source: report\.text/)  // drawn as a page, not as Markdown code
})

test("the desktop panel opens a document by the field Dridh sends, and shows no internal state code", async () => {
  const { readFileSync } = await import("node:fs")
  const source = readFileSync(new URL("../rune/init.js", import.meta.url), "utf8")
  const state = readFileSync(new URL("../../../../src/dridh/ui/state.py", import.meta.url), "utf8")
  assert.match(state, /"document": generated\.get\("path"\)/)
  assert.match(source, /doc\.document \? \[button\("Open", ctxHandler\(\(\) => openDocument\(project, d\)\)\)\]/)
  assert.match(source, /run\(project, \["ui", "document", d\.key\]\)/)
  assert.match(source, /ui\.markdown\(\{ source: reading\.text/)  // drawn as a page with its diagrams, not as Markdown code
  assert.doesNotMatch(source, /doc\.path/)
  assert.doesNotMatch(source, /\[(r|closed)\.session_id, \1\.state/)
})
