// The TUI part (tui/index.tsx) is compiled by OpenCode itself when it loads the plugin, so a syntax error would only
// show up as a silently missing Dridh UI. Parse it here with the plugin's TypeScript compiler (tsc 7 has no JavaScript
// API, so the CLI runs). Only syntax errors (TS1xxx, JSX TS17xxx) fail the test: OpenCode supplies @opentui/solid and
// its types at load time, so type errors from their absence here are expected.
import { test } from "node:test"
import assert from "node:assert/strict"
import { existsSync, readFileSync } from "node:fs"
import { spawnSync } from "node:child_process"
import { fileURLToPath } from "node:url"

const source = readFileSync(new URL("../tui/index.tsx", import.meta.url), "utf8")
const pkg = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"))

test("tui/index.tsx parses as TSX without syntax errors", () => {
  const tsc = fileURLToPath(new URL("../node_modules/.bin/tsc", import.meta.url))
  const file = fileURLToPath(new URL("../tui/index.tsx", import.meta.url))
  const run = spawnSync(tsc, ["--ignoreConfig", "--noEmit", "--pretty", "false", "--jsx", "preserve", "--target", "es2022", "--module", "esnext",
    "--moduleResolution", "bundler", "--skipLibCheck", "--types", "node", file], { encoding: "utf8" })
  assert.ok(run.status !== null, `tsc did not run: ${run.error}`)
  const syntax = `${run.stdout}${run.stderr}`.split("\n").filter((line) => /error TS(1\d{3}|17\d{3}):/.test(line))
  assert.deepEqual(syntax, [])
})

test("the TUI plugin uses OpenCode's JSX runtime and defines one plugin", () => {
  assert.match(source, /@jsxImportSource @opentui\/solid/)
  assert.match(source, /export default Plugin\.define\(\{\s*id: "dridh"/)
})

test("it only shells out to the dridh CLI (and glow), never to an approval it could type itself", () => {
  // Approvals are typed by the person in Dridh's own terminal prompt; the plugin must not pass a confirmation.
  assert.doesNotMatch(source, /--confirmation/)
  assert.doesNotMatch(source, /APPROVE (PLAN|[0-9a-f])/)
})


test("the TUI finds dridh with the same resolver as the server bridge, shipped beside it in dist/", () => {
  assert.ok(source.includes('from "../dist/executable.js"'), "imports the shared resolver")
  assert.ok(existsSync(new URL("../dist/executable.js", import.meta.url)), "npm run build produces dist/executable.js")
  assert.ok(source.includes("const bin = () => resolveDridhExecutable()"))
  assert.ok(!source.includes("process.env.DRIDH_BIN"), "no second, diverging lookup")
})

test("every dridh command the TUI starts goes through the resolver", () => {
  const starts = [...source.matchAll(/\b(execFile|spawn)\(([^,]+),/g)].map((match) => `${match[1]}(${match[2].trim()}`)
  assert.deepEqual(starts.sort(), ["execFile(executable", "spawn(\"sh\"", "spawn(glowBin()", "spawn(bin()"].sort())
  assert.ok(source.includes("const executable = bin()"))
  assert.ok(source.includes('["-c", script, bin(), ...argv]'), "the confirmation terminal runs the resolved command")
  assert.ok(source.includes("missingExecutableMessage(executable)"), "a missing command gets a message that says how to fix it")
})

test("a project without a workspace is a first run: /dridh offers setup instead of showing an error", () => {
  assert.ok(source.includes('from "../dist/cli-result.js"'), "results are read by the shared parser")
  assert.ok(existsSync(new URL("../dist/cli-result.js", import.meta.url)), "npm run build produces dist/cli-result.js")
  assert.ok(source.includes("readCliResult(String(stdout"), "stdout and stderr are both read")
  assert.ok(!source.includes("JSON.parse(stdout)"), "no second, stdout-only parser")
  assert.ok(source.includes("=== WORKSPACE_NOT_FOUND"), "a missing workspace is recognised by its code")
  assert.match(source, /slash: \{ name: "dridh" \},\s*run: \(\) => void overview\(\)/, "/dridh goes through the setup check")
  assert.match(source, /if \(unset\(\)\) void setUp\(\)/)
  assert.ok(source.includes('dridhJson(["init", "--mode", mode], root())'), "setup runs dridh init with the chosen mode")
  assert.ok(source.includes('value: "new"') && source.includes('value: "existing"'), "the person chooses; the mode is never guessed")
  assert.ok(source.includes("dridh · not set up · type /dridh, or select Dridh/Coordinator and say anything"), "the status line explains how to start")
})

test("the TUI follows OpenCode to another folder (/cd) instead of keeping the one it started in", () => {
  assert.ok(source.includes("const root = () => ctx.location?.directory ?? process.cwd()"), "the folder is read every time")
  assert.doesNotMatch(source, /const root = ctx\.location/, "never kept from startup")
  assert.doesNotMatch(source, /[(,] *root *[,)]/, "every command gets the current folder, root(), not a saved value")
  assert.match(source, /if \(folder !== shownRoot\) \{[^}]*setState\(undefined\)[^}]*setUnset\(false\)/s, "a new folder clears what was shown")
  assert.ok(source.includes("if (folder !== root()) return"), "a result for a folder OpenCode has left is dropped")
  assert.match(source, /async function overview\(\)[^{]*\{\s*await refresh\(\)/, "/dridh reads the current folder before deciding")
})

test("setting up an existing codebase indexes it in the background, with progress in the status line", () => {
  assert.match(source, /if \(mode === "existing"\) startIndex\(\)/, "an existing codebase is indexed right after setup")
  assert.match(source, /const args = \["index", "--progress", "--json", "--project", folder,/, "dridh index runs beside OpenCode, not in the terminal")
  assert.match(source, /spawn\(bin\(\), args, \{ cwd: folder/)
  assert.ok(!/onTerminal\([^)]*"index"/.test(source), "indexing no longer takes over the terminal")
  assert.match(source, /event\?\.progress === "files" \|\| event\?\.progress === "embeddings"/, "progress lines feed the status line")
  assert.ok(source.includes('const what = job.phase === "files" ? "indexing" : "embedding"') && source.includes("${what}${count}"), "the status line shows how far indexing is")
  assert.match(source, /slash: \{ name: "dridh-index" \},\s*run: \(\) => startIndex\(\)/, "/dridh-index starts it by hand")
})

test("vectors from an older search model or text are rebuilt in the background, once per folder per session", () => {
  assert.match(source, /next\?\.code_index\?\.vectors_stale && !indexing\(\) && !reindexed\.has\(folder\)/, "only when stale, idle and not tried yet")
  assert.match(source, /reindexed\.add\(folder\)[\s\S]{0,300}startIndex\("upgrade"\)/, "remembered before starting, so a failure is not retried in a loop")
  assert.match(source, /Code search was improved\. Re-indexing the code in the background\./, "the user is told why indexing started")
  assert.match(source, /why === "upgrade" \? `Code search is up to date/, "and when it is done")
})

test("code changed outside Dridh is re-indexed in the background once the files hold still", () => {
  assert.match(source, /else if \(next\?\.code_index\?\.code_changed\)/, "after the upgrade check")
  assert.match(source, /if \(stillFor >= 8 && !indexing\(\) && failedFingerprint\.get\(folder\) !== fingerprint\) startIndex\("changes", fingerprint\)/,
    "only when no file changed for 8 s (reported by the same walk), nothing is indexing and that fingerprint did not already fail")
  assert.match(source, /why === "changes" \? \["--if-changed"\] : \[\]/, "it updates the folder the index was built from, and only when something changed")
  assert.match(source, /if \(why === "changes"\) return/, "a routine update shows the spinner, not a toast")
  assert.match(source, /if \(why === "changes"\) failedFingerprint\.set\(folder, fingerprint\)/, "a failure is not retried in a loop")
})

test("deviations from the approved use cases are approved by a person on the real terminal", () => {
  assert.match(source, /if \(a\.kind === "deviations"\) \{[\s\S]{0,500}onTerminal\([\s\S]{0,300}\["ledger", "approve", id, "--reviewer", name\]\)/)
  assert.match(source, /if \(a\.kind === "delivery_blocked"\) return ctx\.ui\.toast\.show/)
})

test("metrics are one key, one command and one tab away, as tables laid out by Python", () => {
  assert.match(source, /slash: \{ name: "dridh-metrics" \}, run: \(\) => show\(\{ name: "metrics" \}\)/, "/dridh-metrics and the palette open them")
  assert.match(source, /\["metrics", "Metrics"\]\]/, "a Metrics tab in the panel")
  assert.match(source, /m: "metrics"[^}]*\}\[key\.name/, "m switches to it from any panel tab")
  assert.match(source, /dridhJson\(\["ui", "metrics"\], root\(\)\)/, "the rows come from `dridh ui metrics`, the same tables as `dridh observe`")
  assert.match(source, /<For each=\{table\.lines\}>/, "each table is shown as its laid-out lines")
  assert.match(source, /<Show when=\{state\(\)\?\.metrics\}>[\s\S]{0,300}m all metrics/, "the overview shows the one-line summary")
  assert.match(source, /ctx\.ui\.router\.register\(\{ name: "metrics"/, "and a full page on the home screen")
})

test("the completion matrix is one key, one command and one tab away, and a waiting deviation is approved on the terminal", () => {
  assert.match(source, /slash: \{ name: "dridh-coverage" \}, run: \(\) => show\(\{ name: "coverage" \}\)/)
  assert.match(source, /\["coverage", "Coverage"\]/, "a Coverage tab in the panel")
  assert.match(source, /v: "coverage"[^}]*\}\[key\.name/, "v switches to it from any panel tab")
  assert.match(source, /dridhJson\(\["ui", "coverage"\], root\(\)\)/, "the matrix comes from `dridh ui coverage`, the same as `dridh coverage`")
  assert.match(source, /if \(key\.name === "a" && row\?\.detail\?\.awaiting\)[\s\S]{0,400}onTerminal\([\s\S]{0,300}\["ledger", "approve", row\.detail\.ledger, "--reviewer", name\]/,
    "only a deviation that awaits a decision, and only through the typed confirmation on the terminal")
  assert.match(source, /<Show when=\{state\(\)\?\.coverage\}>[\s\S]{0,300}v every flow/, "the overview shows the coverage line")
})

test("every document is one key, one command and one tab away, as a tree per feature folder", () => {
  assert.match(source, /slash: \{ name: "dridh-files" \}, run: \(\) => show\(\{ name: "files" \}\)/)
  assert.match(source, /\["files", "Files"\]/, "a Files tab in the panel")
  assert.match(source, /t: "files" \}\[key\.name/, "t switches to it from any panel tab")
  assert.match(source, /dridhJson\(\["ui", "documents"\], root\(\)\)/, "the tree comes from `dridh ui documents`, the same as `dridh documents tree`")
})

test("a coverage row leads to its story's lot (enter) and to its whole ledger entry (g)", () => {
  assert.match(source, /key\.name === "return" \|\| key\.name === "enter"\) && row\?\.detail\?\.lot\) return show\(\{ name: "lot", data: \{ run: row\.detail\.lot\.run, lot: row\.detail\.lot\.lot \} \}\)/)
  assert.match(source, /if \(key\.name === "g"\) \{\s*if \(row\?\.detail\?\.ledger_entry\) return setEntry/)
  assert.match(source, /selected\(\)\.detail\.ledger_entry\.justification/, "the entry shows why the flow deviates")
  assert.match(source, /code_source === "owned" \? "owns      "/, "before code is mapped the detail says which files the story owns")
})

test("degraded code search (the hashing fallback) is shown in the overview, never silent", () => {
  assert.match(source, /<Show when=\{state\(\)\?\.code_index\?\.search_degraded\}>[\s\S]{0,300}degraded: words only, no search model/)
})

test("the overview says which model the agents use; the Metrics tab has each agent", () => {
  assert.match(source, /<Show when=\{state\(\)\?\.models\}>[\s\S]{0,300}m per agent/)
})

test("before the first feature the TUI shows the setup steps and one next action", () => {
  assert.ok(source.includes("Setup · step"), "the overview shows which step setup is at")
  assert.match(source, /`dridh · \$\{step\} · /, "the status line shows the setup step")
  assert.ok(source.includes('const START_FEATURE = "Select Dridh/Coordinator (Shift+Tab), then describe a feature or ask for research."'))
  assert.ok(source.includes('agent === "dridh/coordinator" ? "describe a feature, or ask for research"'), "inside a Coordinator session it does not ask for Shift+Tab")
  assert.ok(source.includes("/dridh-research researches a question, with or without a feature."), "research is offered beside a feature")
  assert.ok(!source.includes("Press Shift+Tab for the Dridh Coordinator and tell it what you want to build"), "the long message is gone")
})

test("a spinner shows in the status line while Dridh is working, and only then", () => {
  assert.ok(source.includes('const SPINNER = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]'))
  assert.match(source, /if \(busy && !spinTimer\) spinTimer = setInterval/, "the timer runs only while busy")
  assert.match(source, /if \(!busy && spinTimer\) \{ clearInterval\(spinTimer\)/, "and stops when idle")
  assert.ok(source.includes('ctx.data.on("session.tool.called"') && source.includes('startsWith("dridh_")'), "agents' Dridh tool calls are shown")
  assert.ok(source.includes('busyWith("setting up"'), "panel actions are shown")
  assert.ok(source.includes('if (tool === "dridh_code")') && source.includes('"searching code"'), "the label says what Dridh is doing")
  assert.ok(source.includes("const WorkingLine = () =>") && (source.match(/<WorkingLine \/>/g) ?? []).length === 2,
    "the panel shows it too, below the setup steps and below the feature overview")
  assert.ok(source.includes('indexing the code · ${job.phase === "files" ? "reading files" : "embedding"} ${Math.floor((100 * job.done) / job.total)}%'), "indexing shows how far it is")
  assert.ok(source.includes("atEnd(() => { if (spinTimer) clearInterval(spinTimer) })"), "unloading stops the timer")
  assert.match(source, /for \(const stop of stopListening\.splice\(0\)\) stop\(\)\s*\n\s*helper\?\.warm\.close\(\)\s*\n\s*\}\s*\n\s*over\(end\)\s*\n\s*return end/,
    "unloading, or a new copy taking over, stops the listeners and the helper")
})

test("in the side panel, t in the research reader turns to the dossier and does not open the Files tab", () => {
  assert.match(source, /if \(key\.name === "t" && view\(\)\?\.report_text\) \{ setShowDossier/, "the reader turns between the report and the dossier on t")
  const guard = source.indexOf('if (key.name === "t" && panelView().name === "research" && panelView().data?.reader) return')
  assert.ok(guard > 0 && guard < source.indexOf('t: "files" }[key.name'), "the panel lets the reader keep t before its tab keys")
})

test("every view a key, command or shortcut can open has a render case inside a session (the status page was blank)", () => {
  const union = /type View = \{ name: ([^;]+?);/.exec(source)?.[1] ?? ""
  const views = [...union.matchAll(/"([a-z]+)"/g)].map((m) => m[1])
  assert.ok(views.length >= 8, "the view names were found")
  const tabKeys = /const tab = \{ ([^}]*)\}\[key\.name/.exec(source)?.[1] ?? ""
  const reachable = new Set([...tabKeys.matchAll(/: "([a-z]+)"/g)].map((m) => m[1]))  // the tab keys: o, e, s, d, h, l, m, v, t
  for (const match of source.matchAll(/show\(\{ name: "([a-z]+)"/g)) reachable.add(match[1])  // commands and shortcuts
  for (const [, name] of source.matchAll(/setPanelView\(\{ name: "([a-z]+)"/g)) reachable.add(name)
  assert.ok(reachable.has("status"), "the s key and /dridh-status reach the status view")
  for (const name of reachable) {
    assert.ok(views.includes(name), `${name} is a View`)
    assert.ok(new RegExp(`panelView\\(\\)\\.name === "${name}"`).test(source), `the in-session panel renders the "${name}" view`)
  }
  for (const name of views) assert.ok(new RegExp(`panelView\\(\\)\\.name === "${name}"`).test(source), `${name} has a case in the in-session panel`)
})

test("a decision that is a form in the chat says so before asking anything (no name or reason dialog in front of it)", () => {
  // The terminal smoke pressed a decision key and the name dialog hid the "form in your chat" notice: every handler whose
  // action has a chat form checks the route first.
  const handlers = [
    ["const decideNow", /inChat\(.*\["research", verb\]\)/],
    ["async function approveDocument", /inChat\(.*doc\.approve/],
    ["async function researchBudget", /inChat\(.*\["research", "budget"\]\)/],
    ["async function researchContinue", /inChat\(.*\["research", "continue"\]\)/],
    ['if (verb === "confirm")', /inChat\(.*\["research", "confirm"\]\)/],
    ["async function lotVerdict", /inChat\(.*\["execute", "review"\]\)/],
    ['if (a.kind === "execute")', /inChat\(.*\["execute", "start"\]\)/],
    ['if (a.kind === "complete")', /inChat\(.*\["feature", "complete"\]\)/],
    ['if (verb === "accept")', /inChat\(.*\["research", "accept"\]\)/],
    ['if (a.kind === "deviations")', /inChat\(.*\["ledger", "approve"\]\)/],
    ['const acceptFinding = async', /inChat\(.*\["quality", "accept"\]\)/],
  ]
  for (const [start, route] of handlers) {
    const at = source.indexOf(start)
    assert.ok(at >= 0, `handler not found: ${start}`)
    const body = source.slice(at, at + 2500)
    const routed = body.search(route)
    assert.ok(routed >= 0, `${start}: no chat-route check`)
    for (const ask of ["await reviewer()", "dialogs.prompt(", "onTerminal("]) {
      const asked = body.indexOf(ask)
      if (asked >= 0) assert.ok(routed < asked, `${start}: ${ask} comes before the chat-route check`)
    }
  }
})

test("every shell hand-off left in the terminal panel is a command OpenCode answers itself, so none suspends OpenCode", async () => {
  const { inOpenCodeRoute } = await import("../dist/in-opencode.js")
  const source = readFileSync(new URL("../tui/index.tsx", import.meta.url), "utf8")
  const calls = [...source.matchAll(/onTerminal\([^;]*?\[\s*"([a-z-]+)",\s*"([a-z-]+)"/gs)].map((m) => [m[1], m[2]])
  assert.ok(calls.length >= 10, `found ${calls.length} hand-offs`)
  for (const args of calls) assert.ok(inOpenCodeRoute(args), `${args.join(" ")} would open a shell`)
})

test("a run driven in the background, from the panel or a chat form, is told which OpenCode to drive its agents with", () => {
  const panel = readFileSync(new URL("../tui/index.tsx", import.meta.url), "utf8")
  assert.match(panel, /dridhJson\(\["execute", "resume", run\.id, "--background"\], root\(\), 60_000, opencodeEnv\(\)\)/)
  const server = readFileSync(new URL("../src/index.ts", import.meta.url), "utf8")
  assert.match(server, /env: \{ DRIDH_AGENT_SESSION: "1", \.\.\.serverOpencode\(\) \}/)  // the bridge, and the action runner it starts
})

test("a form Dridh posts shows in an open terminal: its event names no location, so the terminal is asked to read the forms", () => {
  assert.match(source, /ctx\.data\.session\.form\.sync\(sessionID\)[\s\S]{0,200}ctx\.data\.on\("form\.created"[\s\S]{0,200}showForms\(event\.data\.form\.sessionID\)/)
  assert.match(source, /lastKey \+ FORM_QUIET_MS - Date\.now\(\)/)  // never in the middle of typing: Enter would answer it
})

test("the reader tells Python the room a diagram has, in the panel and in the home screen's dialog", () => {
  assert.match(source, /\["ui", "document", props\.stage, \.\.\.drawingRoom\(width\)\]/)
  assert.match(source, /\["ui", "research-dossier", props\.session, \.\.\.drawingRoom\(textWidth\(\)\)\]/)
  assert.match(source, /Math\.min\(116, \(ctx\.renderer\.width \?\? 160\) - 2\) - 4/)  // the dialog never grows past 116 columns
  assert.doesNotMatch(source, /decision\.toLowerCase\(\)/)  // Jev's codes are said in words
})
