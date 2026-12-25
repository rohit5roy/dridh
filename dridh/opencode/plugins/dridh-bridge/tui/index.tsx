/** @jsxImportSource @opentui/solid */
/**
 * Dridh inside OpenCode's terminal UI. OpenCode loads this from the plugin package's `./tui` export; OpenCode itself is
 * not modified.
 *
 * Inside a session the Dridh views open in OpenCode's session panel next to the conversation, and the sidebar carries a
 * Dridh section (stages, documents, the open checklist, the next step, actions). On the home screen they are full pages.
 * Documents render through glow when it is installed, with Mermaid diagrams drawn as text; nothing leaves OpenCode.
 *
 * What it shows comes from `dridh ui …` (read-only JSON). What it changes goes through the existing Dridh CLI:
 * - Ticking a checklist item runs `dridh reviews checklist`, the same human record the CLI keeps.
 * - Approvals, lot verdicts, starting a run and completing a feature are typed confirmations. For those the plugin
 *   suspends OpenCode's screen, the way OpenCode opens $EDITOR, and hands the real terminal to the Dridh command. The
 *   person types the confirmation into Dridh's own prompt; the plugin never sees or forwards it. Agents have no tool
 *   that reaches any of this.
 */
import { Plugin } from "@opencode/plugin/tui"
import { useKeyboard as useKeyboardAlways } from "@opentui/solid"
import { createEffect, createMemo, createSignal, For, on, onCleanup, Show } from "solid-js"
import { execFile, spawn } from "node:child_process"
import { readFile, stat } from "node:fs/promises"
import { join } from "node:path"
import { createStateReader } from "../dist/state-reader.js"
import { takeOver } from "../dist/instance.js"
import { WarmBridge } from "../dist/warm-bridge.js"
// Shared with the server bridge; the installer places dist/ beside tui/ (see src/executable.ts).
import { GROUP_ORDER, blockingFirst, checkLabel, emptyState, groupSummary, shownFindings } from "../dist/engineering-view.js"
import { terminalArgs } from "../dist/terminal-commands.js"
import { actionFor, inOpenCodeRoute, isKey } from "../dist/in-opencode.js"
import { inboxText, offerFor } from "../dist/research-offer.js"
import { findForm } from "../dist/decision-forms.js"
import { nowLine, priceLabel, untestedChoices } from "../dist/now.js"
import { checkedLine, firstAction, jevSays, statusAttention, statusEntries, statusRow, statusSymbol, statusTone } from "../dist/status-view.js"
import { missingExecutableMessage, panelOpencode, resolveDridhExecutable, resolveGlow } from "../dist/executable.js"
import { readCliResult, WORKSPACE_NOT_FOUND } from "../dist/cli-result.js"

type Json = any

/** The OpenCode this panel runs in, for commands that run agents (starting or resuming a run): it need not be on PATH. */
const opencodeEnv = (): Record<string, string> => {
  const here = panelOpencode(process.env, [/^opencode(\.exe)?$/i.test(String(process.execPath).split(/[\\/]/).pop() ?? "") ? process.execPath : undefined])
  return here ? { DRIDH_OPENCODE_BIN: here } : {}
}

/** The dridh command, found the same way as the server bridge finds it: DRIDH_BIN, the installer record, PATH. */
const bin = () => resolveDridhExecutable()

/** Run a read-only or record-only Dridh command and parse its JSON. */
function dridhJson(args: string[], cwd: string, timeout = 60_000, extraEnv: Record<string, string> = {}): Promise<Json> {
  return new Promise((resolve, reject) => {
    const executable = bin()
    execFile(executable, [...args, "--json", "--project", cwd], { cwd, timeout, maxBuffer: 8 << 20, env: { ...process.env, ...extraEnv, DRIDH_OUTPUT: "json" } },
      (error, stdout, stderr) => {
        if ((error as NodeJS.ErrnoException | null)?.code === "ENOENT") return reject(new Error(missingExecutableMessage(executable)))
        try {
          resolve(readCliResult(String(stdout ?? ""), String(stderr ?? ""), Boolean(error), error?.message))
        } catch (failure) {
          reject(failure)
        }
      })
  })
}

// ------------------------------------------------------------------ glow and ANSI colour codes

/** Glow (https://github.com/charmbracelet/glow) renders markdown: DRIDH_GLOW, the path `dridh install` recorded
 *  (it installs glow when missing), or PATH. */
const glowBin = () => resolveGlow()

/** Python draws a document's diagrams as text, so it is told the columns there are: glow's margins take six. */
const drawingRoom = (width: number): string[] => ["--width", String(width - 6)]

/** Runs `read` with the width now, and again when the window was resized and holds still. */
function whenWidthSettles(width: () => number, read: (width: number) => void): void {
  let first = true
  createEffect(on(createMemo(width), (now) => {
    if (first) { first = false; return read(now) }
    const wait = setTimeout(() => read(now), 300)
    onCleanup(() => clearTimeout(wait))
  }))
}

function runGlow(markdown: string, width: number, mode: "dark" | "light"): Promise<string> {
  return new Promise((resolve, reject) => {
    // OpenCode's process may carry NO_COLOR, which glow honours over CLICOLOR_FORCE; colour is wanted here because
    // the plugin turns the codes into styled spans itself.
    const { NO_COLOR: _ignored, ...env } = process.env
    const child = spawn(glowBin(), ["-s", mode, "-w", String(width), "-"], { env: { ...env, CLICOLOR_FORCE: "1", COLORTERM: "truecolor" } })
    let out = ""
    child.stdout.setEncoding("utf8") // a character can arrive in two halves
    child.stdout.on("data", (chunk) => (out += chunk))
    child.on("error", reject)
    child.on("exit", (code) => (code === 0 ? resolve(out) : reject(new Error(`glow exited ${code}`))))
    child.stdin.end(markdown)
  })
}

type Seg = { text: string; fg?: string; bg?: string; bold?: boolean; italic?: boolean; underline?: boolean }

const BASE16 = ["#000000", "#cd3131", "#0dbc79", "#e5e510", "#2472c8", "#bc3fbc", "#11a8cd", "#e5e5e5",
  "#666666", "#f14c4c", "#23d18b", "#f5f543", "#3b8eea", "#d670d6", "#29b8db", "#ffffff"]
function xterm256(n: number): string {
  if (n < 16) return BASE16[n]
  if (n >= 232) { const v = 8 + (n - 232) * 10; return "#" + v.toString(16).padStart(2, "0").repeat(3) }
  const i = n - 16, steps = [0, 95, 135, 175, 215, 255]
  return "#" + [Math.floor(i / 36), Math.floor(i / 6) % 6, i % 6].map((k) => steps[k].toString(16).padStart(2, "0")).join("")
}

/** Split terminal output into lines of styled segments (SGR colour and weight codes only). */
function parseAnsi(text: string): Seg[][] {
  const lines: Seg[][] = []
  let style: Omit<Seg, "text"> = {}
  for (const raw of text.replace(/\r/g, "").split("\n")) {
    const line: Seg[] = []
    const parts = raw.split(/\x1b\[([0-9;]*)m/)
    for (let i = 0; i < parts.length; i++) {
      if (i % 2 === 0) {
        const chunk = parts[i].replace(/\x1b\[[0-9;?]*[A-Za-z]/g, "")
        if (!chunk) continue
        const last = line.at(-1)
        if (last && last.fg === style.fg && last.bg === style.bg && last.bold === style.bold && last.italic === style.italic && last.underline === style.underline) last.text += chunk
        else line.push({ text: chunk, ...style })
        continue
      }
      const codes = parts[i] === "" ? [0] : parts[i].split(";").map((x) => (x === "" ? 0 : Number(x)))
      for (let k = 0; k < codes.length; k++) {
        const code = codes[k]
        if (code === 0) style = {}
        else if (code === 1) style = { ...style, bold: true }
        else if (code === 3) style = { ...style, italic: true }
        else if (code === 4) style = { ...style, underline: true }
        else if (code === 22) style = { ...style, bold: false }
        else if (code === 23) style = { ...style, italic: false }
        else if (code === 24) style = { ...style, underline: false }
        else if (code >= 30 && code <= 37) style = { ...style, fg: BASE16[code - 30] }
        else if (code >= 90 && code <= 97) style = { ...style, fg: BASE16[code - 82] }
        else if (code >= 40 && code <= 47) style = { ...style, bg: BASE16[code - 40] }
        else if (code >= 100 && code <= 107) style = { ...style, bg: BASE16[code - 92] }
        else if (code === 39) style = { ...style, fg: undefined }
        else if (code === 49) style = { ...style, bg: undefined }
        else if ((code === 38 || code === 48) && codes[k + 1] === 5) {
          style = { ...style, [code === 38 ? "fg" : "bg"]: xterm256(codes[k + 2]) }; k += 2
        } else if ((code === 38 || code === 48) && codes[k + 1] === 2) {
          style = { ...style, [code === 38 ? "fg" : "bg"]: "#" + codes.slice(k + 2, k + 5).map((v) => v.toString(16).padStart(2, "0")).join("") }; k += 4
        }
      }
    }
    lines.push(line)
  }
  while (lines.length && lines.at(-1)!.every((seg) => !seg.text.trim())) lines.pop()
  return lines
}

function palette(mode: "dark" | "light") {
  return mode === "light"
    ? { accent: "#0f766e", muted: "#59616e", text: "#1c2128", ok: "#1f7a3a", warn: "#9a5b00", bad: "#b42318", add: "#1f7a3a", del: "#b42318", dim: "#8b93a1", border: "#c9ced6", heading: "#0f5f58" }
    : { accent: "#5ec4b6", muted: "#8b93a1", text: "#d6dae1", ok: "#7fc98a", warn: "#e0b25a", bad: "#ef8f8c", add: "#7fc98a", del: "#ef8f8c", dim: "#4a5160", border: "#2a303b", heading: "#8fe0d4" }
}

const REPO_STATE: Record<string, string> = { ready: "ready", missing: "not on this computer", not_git: "not a Git repository", different_remote: "different remote" }
const MARK = { done: "✓", current: "●", todo: "○" } as const
/** The kinds of research (RESEARCH.md §4), named as people say them. */
const RESEARCH_MODES: Record<string, string> = {
  codebase: "Codebase investigation", problem: "Problem investigation", comparison: "Comparison", technology: "Technology assessment",
  feasibility: "Feasibility study", build_vs_buy: "Build versus buy", market: "Market research", competitive: "Competitive analysis",
}
// Short enough to fit beside the name in the picker (from the UX review: "what a technology can and cann…").
const RESEARCH_MODE_HELP: Record<string, string> = {
  codebase: "how this code behaves", problem: "why something goes wrong here", comparison: "options against your criteria",
  technology: "what a technology can do", feasibility: "can it be done here?",
  build_vs_buy: "build it or buy it", market: "a market, from the web", competitive: "competitors, from the web",
}

export default Plugin.define({
  id: "dridh",
  setup(ctx) {
    // OpenCode loads a replaced plugin without ending the copy before it: this one ends it, or both would go on reading.
    const over = takeOver("dridh.tui")
    let gone = false
    const atEnd = (end: () => void): void => { onCleanup(end); over(end) }
    atEnd(() => { gone = true })
    /** The next step once Dridh is set up. Works whether or not the Coordinator is already selected. */
    const START_FEATURE = "Select Dridh/Coordinator (Shift+Tab), then describe a feature or ask for research."
    /** The folder OpenCode is in now. It changes with /cd, so it is read every time, never kept from startup. */
    const root = () => ctx.location?.directory ?? process.cwd()
    let shownRoot: string | undefined
    const c = palette(ctx.themeMode)
    const [state, setState] = createSignal<Json>(undefined)
    const [error, setError] = createSignal<string | undefined>(undefined)
    /** True when this project has no Dridh workspace yet: a first run, not an error. /dridh offers to set it up. */
    const [unset, setUnset] = createSignal(false)
    const [settings, setSettings] = ctx.storage.store("dridh.tui", { initial: { reviewer: "" } })
    /** The refresh in progress, shared: a second caller waits for it instead of starting another. */
    let inflight: Promise<void> | undefined
    let quietUntil = 0
    /** The next state change comes from something the person just did here; do not notify them about it. */
    const quiet = () => { quietUntil = Date.now() + 15_000 }
    let lastAction: string | undefined

    /** One shared reader per folder: `ui state` runs when Dridh's stamp file changed, after an action (refresh), or every minute;
     *  the stamp is a file read, never a process. OpenCode's live MCP state (is Browse connected?) rides along. */
    const readers = new Map<string, ReturnType<typeof createStateReader<Json>>>()
    const stampOf = async (folder: string) => {
      const dir = join(folder, ".opencode", "dridh")
      const when = (path: string) => stat(path).then((f) => `${f.mtimeMs}:${f.size}`, () => "")
      // Never the database or its WAL: reading the state opens them, so each read would look like a change and start the next.
      // Python writes the stamp after every change of the database (state/store.py).
      const [stamp, live, now] = await Promise.all([readFile(join(dir, "stamp"), "utf8").catch(() => ""), when(join(dir, "mcp-live.json")),
        when(join(dir, "state", "now.json"))])
      const composite = `${stamp.trim()}|${live}|${now}`
      return composite === "||" ? undefined : composite
    }
    const mcpArgs = (): string[] => {
      try {
        const live = (ctx.data as Json).mcp?.server?.list?.()  // OpenCode's McpServer[] (data.mcp.server)
        return Array.isArray(live) ? ["--mcp-live", JSON.stringify(live.map((server: Json) => ({ name: server.name, status: server.status })))] : []
      } catch { return [] }
    }
    // While work goes on the state changes every few seconds: one helper answers, and ends when it is quiet again.
    let helper: { folder: string; warm: WarmBridge } | undefined
    const stateOf = async (folder: string): Promise<Json> => {
      const live = mcpArgs()
      if (helper?.folder !== folder) {
        helper?.warm.close()
        helper = { folder, warm: new WarmBridge({ executable: bin(), cwd: folder, env: { DRIDH_OUTPUT: "json" }, idleMs: 15_000, maxOutputBytes: 8 << 20 }) }
      }
      const answer = await helper.warm.ask(JSON.stringify({ ui_state: { project: folder, ...(live[1] ? { mcp_live: live[1] } : {}) } }), 60_000).catch(() => undefined)
      try {
        const said = JSON.parse(answer?.line ?? "") as Json
        if (said?.state) return said.state
      } catch { /* the command itself says what is wrong */ }
      return dridhJson(["ui", "state", ...live], folder)
    }
    const readerFor = (folder: string) => {
      let reader = readers.get(folder)
      if (!reader) {
        reader = createStateReader<Json>({ readState: () => stateOf(folder), readStamp: () => stampOf(folder), fallbackEveryMs: 60_000 })
        readers.set(folder, reader)
      }
      return reader
    }
    const refresh = (): Promise<void> => (inflight ??= load().finally(() => { inflight = undefined }))
    const load = async (given?: { state?: Json; error?: unknown }) => {
      const folder = root()
      if (folder !== shownRoot) {
        // OpenCode moved to another folder (/cd): forget everything shown for the previous one.
        shownRoot = folder
        lastAction = undefined
        setState(undefined)
        setUnset(false)
        setError(undefined)
      }
      try {
        const snapshot = given ?? await readerFor(folder).refresh()  // a result the reader just pushed, or one shared read (joins one already running)
        if (snapshot.state === undefined && snapshot.error !== undefined) throw snapshot.error
        const next = snapshot.state
        if (folder !== root()) return  // moved again while reading: the next refresh reads the new folder
        if (next?.workspace_problem?.error) {  // the workspace cannot be opened: Dridh's own message on the status line, and the verdict with its fix in the Workspace item
          setState(next); setUnset(false); setError(next.workspace_problem.error.message)
          return
        }
        const action = next?.human_action ? `${next.feature?.slug}:${next.human_action.kind}:${next.human_action.text}` : undefined
        if (lastAction !== undefined && action && action !== lastAction && next.human_action.kind !== "wait" && Date.now() > quietUntil) {
          ctx.ui.toast.show({ title: "Dridh needs you", message: next.human_action.text, variant: "warning", duration: 8000 })
          void ctx.attention.notify({ title: "Dridh", message: next.human_action.text, notification: { when: "blurred" }, sound: { name: "question", when: "blurred" } })
        }
        lastAction = action ?? ""
        if (next?.health) {  // announce a problem only when it is new: one that goes away brings no notification
          // known by the check that raised it, not its wording (details such as file counts change as work goes on)
          const problems: Json[] = (next.health.checks ?? []).filter((c: Json) => c.state === "warn" || c.state === "fail")
          // The first look at a folder raises only failures: its warnings are listed in the overview already, and a toast
          // for each would cover the panel (from the UX review). A problem that appears later is announced once.
          const first = !healthSeen.has(folder)
          const seen = healthSeen.get(folder) ?? new Set<string>()
          const fresh = problems.filter((c) => !seen.has(`${c.id}:${c.state}`) && (!first || c.state === "fail"))
          healthSeen.set(folder, new Set(problems.map((c) => `${c.id}:${c.state}`)))
          if (fresh.length) {
            ctx.ui.toast.show({ title: `Dridh: ${next.health.summary}`, message: `${`${fresh[0].label}: ${fresh[0].detail}`.slice(0, 140)}${fresh.length > 1 ? ` (and ${fresh.length - 1} more)` : ""}  /dridh-health shows all.`, variant: "warning", duration: 9000 })
          }
          if (first) void firstRunJev(folder)
        }
        setState(next)
        setUnset(false)
        setError(undefined)
        // After an upgrade the index's vectors can come from an older search model or text: semantic search finds
        // nothing until the code is embedded again, so do that in the background, once per folder per session.
        if (next?.code_index?.vectors_stale && !indexing() && !reindexed.has(folder)) {
          reindexed.add(folder)
          ctx.ui.toast.show({ title: "Dridh", message: "Code search was improved. Re-indexing the code in the background.", variant: "info", duration: 6000 })
          startIndex("upgrade")
        } else if (next?.code_index?.code_changed) {
          // Code changed outside Dridh (an editor, git pull, another tool). Once the files hold still (the same fingerprint
          // computed twice, at different times: Dridh recomputes it at most once a minute), update the index in the
          // background; only changed files are re-read. A fingerprint whose update failed is not retried until the files change.
          const fingerprint = String(next.code_index.fingerprint ?? "")
          // "Holds still": no file changed for the last 8 s (Python reports it from the same walk), so a save in progress waits.
          const stillFor = Number(next.code_index.quiet_seconds ?? 0)
          if (stillFor >= 8 && !indexing() && failedFingerprint.get(folder) !== fingerprint) startIndex("changes", fingerprint)
        }
      } catch (e) {
        if (folder !== root()) return
        if ((e as { code?: string }).code === WORKSPACE_NOT_FOUND) {
          setState(undefined)
          setUnset(true)
          setError(undefined)
        } else {
          setError((e as Error).message)
        }
      }
    }
    void refresh()
    // The reader polls Dridh's stamp FILE (no process) and re-reads state only when it moved or every minute; each result
    // is applied here. It follows OpenCode when it moves to another folder (/cd).
    let unsubscribe: (() => void) | undefined
    let subscribedTo: string | undefined
    const follow = () => {
      const folder = root()
      if (subscribedTo === folder) return
      unsubscribe?.()
      subscribedTo = folder
      // Results reach the panel at most every 2.5 s (the old refresh took 5 s): a state that changes with every event of a run
      // must not redraw the panel under the person's hands. The newest result waits its turn.
      let appliedAt = 0
      let waiting: { state?: Json; error?: unknown } | undefined
      let waitTimer: ReturnType<typeof setTimeout> | undefined
      const apply = (snapshot: { state?: Json; error?: unknown }) => { appliedAt = Date.now(); void load(snapshot) }
      const stop = readerFor(folder).subscribe((snapshot) => {
        if (folder !== root()) return
        const wait = 2500 - (Date.now() - appliedAt)
        if (wait <= 0) return apply(snapshot)
        waiting = snapshot
        waitTimer ??= setTimeout(() => { waitTimer = undefined; const next = waiting; waiting = undefined; if (next && folder === root()) apply(next) }, wait)
      })
      unsubscribe = () => { stop(); if (waitTimer) clearTimeout(waitTimer); waitTimer = undefined }
    }
    follow()
    const followTimer = setInterval(follow, 3000)  // a file-free check of the folder name, nothing else
    atEnd(() => { clearInterval(followTimer); unsubscribe?.(); for (const reader of readers.values()) reader.dispose(); readers.clear() })
    const [researchStamp] = createSignal("")
    void researchStamp
    // A form a server plugin posts comes with an event that names no location, and OpenCode's terminal drops such an event: the
    // form would show only after the session is opened again. So the terminal is asked to read that session's forms.
    // An open form takes the keyboard, and Enter chooses its first answer: one that came up in the middle of a word or a command
    // would be answered by it. So a form is shown once the person has not typed for FORM_QUIET_MS; one that follows their own
    // answer (the next page, a reason) comes at once.
    const FORM_QUIET_MS = 2000
    let lastKey = 0
    const formWaits = new Map<string, ReturnType<typeof setTimeout>>()
    const typed = (): void => { lastKey = Date.now() }
    ctx.renderer.keyInput.on("keypress", typed)  // not useKeyboard: this runs while the plugin starts, outside any view
    atEnd(() => ctx.renderer.keyInput.off("keypress", typed))
    const showForms = (sessionID: string): void => {
      clearTimeout(formWaits.get(sessionID))
      formWaits.delete(sessionID)
      const left = lastKey + FORM_QUIET_MS - Date.now()
      if (left > 0) { formWaits.set(sessionID, setTimeout(() => showForms(sessionID), left)); return }
      ctx.data.session.form.invalidate(sessionID)
      void ctx.data.session.form.sync(sessionID).catch(() => undefined)
    }
    atEnd(ctx.data.on("form.created", (event) => {
      if (!(event as { location?: unknown }).location) showForms(event.data.form.sessionID)
    }))
    atEnd(ctx.data.on("form.replied", () => { lastKey = 0 }))
    atEnd(() => { for (const timer of formWaits.values()) clearTimeout(timer) })
    // What waits for the person, a progress note and a ready dossier are announced once each, in either panel's words.
    const announced = new Map<string, string>()
    createEffect(on(() => state()?.research?.sessions, (sessions?: Json[]) => {
      for (const r of sessions ?? []) {
        const need = (r.needs_you ?? [])[0]
        const key = need ? `${need.kind}:${r.brief?.revision ?? ""}:${r.dossier?.revision ?? ""}` : ""
        const seen = announced.get(r.session_id)
        if (seen !== undefined && key && key !== seen) {
          ctx.ui.toast.show({ title: `Research ${r.session_id}`, message: `${need.title}: the form is in the chat.`, variant: "warning", duration: 8000 })
        }
        announced.set(r.session_id, key)
        const note = r.checkpoint?.at ? `note:${r.checkpoint.at}` : ""
        const seenNote = announced.get(`${r.session_id}:note`)
        if (seenNote !== undefined && note && note !== seenNote) {
          ctx.ui.toast.show({ title: `Research ${r.session_id}: progress`, message: String(r.checkpoint.found).slice(0, 160), variant: "info", duration: 6000 })
        }
        announced.set(`${r.session_id}:note`, note)
      }
    }))

    const feature = () => state()?.feature
    const action = () => state()?.human_action

    // ------------------------------------------------------------------ human acts on the real terminal

    /** A dialog opened by a key press (a, c, x, or the Enter that closed the previous dialog) waits for that press to
     *  finish; otherwise the same key lands in the new dialog too (a letter typed into it, or an Enter that submits it). */
    const keySettled = () => new Promise((resolve) => setTimeout(resolve, 50))

    /** OpenCode keeps the panel focused while a dialog is open, so the panel's shortcuts (its tabs; a, c, x in the
     *  reader) would also receive what is typed into the dialog: a reason such as "Cite the webhook caller" pressed c
     *  (request changes) again and o (Overview). Dridh's dialogs are counted while open, and no key reaches a panel
     *  shortcut meanwhile. */
    let openDialogs = 0
    const track = async <T,>(shown: Promise<T>): Promise<T> => {
      openDialogs++
      try { return await shown } finally { openDialogs-- }
    }
    const dialogs = {
      alert: ((options: Json) => track(ctx.ui.dialog.alert(options))) as typeof ctx.ui.dialog.alert,
      confirm: ((options: Json) => track(ctx.ui.dialog.confirm(options))) as typeof ctx.ui.dialog.confirm,
      prompt: ((options: Json) => track(ctx.ui.dialog.prompt(options))) as typeof ctx.ui.dialog.prompt,
      select: ((options: Json) => track(ctx.ui.dialog.select(options))) as typeof ctx.ui.dialog.select,
    }
    const useKeyboard: typeof useKeyboardAlways = ((handler: (key: Json) => void) =>
      useKeyboardAlways((key: Json) => { if (openDialogs === 0) handler(key) })) as typeof useKeyboardAlways

    async function reviewer(): Promise<string | undefined> {
      await keySettled()
      // The remembered name is the default, shown as "Deciding as <name> (change)": asked at most once.
      const known = settings.reviewer?.trim() || String(state()?.person?.name ?? "").trim()
      const name = await dialogs.prompt({ title: known ? `Deciding as ${known} (change)` : "Reviewer",
        description: "Recorded with the decision as attribution. Use your own name.", placeholder: "Your name", value: known })
      if (!name?.trim()) return undefined
      await setSettings((draft) => { draft.reviewer = name.trim() })
      return name.trim()
    }

    /** First run in a project: ask whether it is a new or an existing codebase (never guessed), then create the workspace. */
    async function setUp(): Promise<void> {
      const mode = await dialogs.select<"new" | "existing">({
        title: "Set up Dridh",
        options: [
          { title: "New codebase", value: "new", description: "Start from an idea" },
          { title: "Existing codebase", value: "existing", description: "Index it first, then add to it" },
        ],
      })
      if (!mode) return
      try {
        await busyWith("setting up", () => dridhJson(["init", "--mode", mode], root()))
        quiet()
        await refresh()
        if (mode === "existing") startIndex()  // in the background: the status line shows the progress
        else ctx.ui.toast.show({ title: "Dridh is set up", message: START_FEATURE, variant: "success" })
        show({ name: "overview" })
      } catch (e) {
        ctx.ui.toast.show({ title: "Dridh setup failed", message: (e as Error).message, variant: "error" })
      }
    }

    // ------------------------------------------------------------------ indexing in the background

    type Indexing = { folder: string; phase: "files" | "embeddings"; done: number; total: number }
    /** Folders re-indexed this session because their vectors were stale (never retried in a loop). */
    const reindexed = new Set<string>()
    const healthSeen = new Map<string, Set<string>>()  // the problems already announced per folder, so a toast is not repeated

    /** Jev at the first health check (`dridh jev first-run`): what already works here is saved and announced; when none
     *  does, a notice says what was found and how to choose. Asked once per project; no dialog over the conversation. */
    async function firstRunJev(folder: string) {
      // OpenCode shows one notice at a time: a project being indexed says when it is done first, and these follow it
      let waited = false
      for (let i = 0; i < 600 && indexing() && !gone; i++) {
        waited = true
        await new Promise((done) => setTimeout(done, 1000))
      }
      if (waited) await new Promise((done) => setTimeout(done, 10_000))
      if (gone || folder !== root()) return
      const result = await dridhJson(["jev", "first-run"], folder).catch(() => undefined)
      if (!result || folder !== root()) return
      if (result.status === "set_up") {
        ctx.ui.toast.show({ title: "Dridh: Jev is set up", message: result.detail, variant: "success", duration: 8000 })
      } else if (result.status === "needs_choice") {
        const found = (result.found ?? []).map((f: Json) => `${f.label} (${f.why})`).join("; ")
        ctx.ui.toast.show({ title: "Dridh: set up Jev, the evaluator",
          message: `${found ? `Found: ${found}. ` : "No evaluator was found here. "}Choose one with /dridh-evaluator. Until then reviews use the fixed fallback.`,
          variant: "warning", duration: 15000 })
      }
      // and web search: Dridh's own SearXNG (or the listed provider) is started if needed and asked one real search
      const web = await dridhJson(["searxng", "first-run"], folder, 180_000).catch(() => undefined)
      if (!web || folder !== root()) return
      if (web.status === "ready") ctx.ui.toast.show({ title: "Dridh: web search is ready", message: web.detail, variant: "success", duration: 8000 })
      if (web.status === "failed") ctx.ui.toast.show({ title: "Dridh: web search is not working", message: `${web.detail} ${web.fix ?? ""}`.trim(), variant: "warning", duration: 15000 })
    }
    /** The change fingerprint seen at the previous refresh (re-index once it holds still), and one whose update failed. */
    const changeSeen = new Map<string, string>()
    const failedFingerprint = new Map<string, string>()
    const [indexing, setIndexing] = createSignal<Indexing | undefined>(undefined)
    /** The index job for the folder OpenCode is in now, if one is running. */
    const indexingHere = () => (indexing()?.folder === root() ? indexing() : undefined)

    // ------------------------------------------------------------------ "Dridh is working" (spinner)

    /** What Dridh is doing right now: a panel action, or a Dridh tool an agent called (by tool call ID). */
    const [panelWork, setPanelWork] = createSignal<string | undefined>(undefined)
    const [agentWork, setAgentWork] = createSignal<ReadonlyArray<{ id: string; label: string }>>([])
    const toolNames = new Map<string, string>()
    /** The label shown beside the spinner; undefined when Dridh is idle. Indexing has its own progress text. */
    const working = (): string | undefined => panelWork() ?? agentWork().at(-1)?.label ?? (indexingHere() ? "indexing" : undefined)
    const SPINNER = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
    const [frame, setFrame] = createSignal(0)
    let spinTimer: ReturnType<typeof setInterval> | undefined
    createEffect(() => {
      const busy = working() !== undefined || indexing() !== undefined
      if (busy && !spinTimer) spinTimer = setInterval(() => setFrame((f) => (f + 1) % SPINNER.length), 100)
      if (!busy && spinTimer) { clearInterval(spinTimer); spinTimer = undefined }
    })
    atEnd(() => { if (spinTimer) clearInterval(spinTimer) })
    // What Dridh is doing now, in Dridh's own words (the desktop panel and /dridh-status say the same), with the minutes passed.
    const [minute, setMinute] = createSignal(Date.now())
    const minuteTimer = setInterval(() => setMinute(Date.now()), 30_000)
    atEnd(() => clearInterval(minuteTimer))
    const doing = () => nowLine(state()?.now, minute()) || working() || ""
    const spin = () => (working() !== undefined ? `${SPINNER[frame()]} ` : "")

    /** The panel's working line: the spinner and what Dridh is doing, below the list; indexing shows how far it is. */
    const panelWorkText = (): string | undefined => {
      const label = panelWork() ?? agentWork().at(-1)?.label
      if (label) return label
      const job = indexingHere()
      if (!job) return undefined
      return job.total ? `indexing the code · ${job.phase === "files" ? "reading files" : "embedding"} ${Math.floor((100 * job.done) / job.total)}%` : "indexing the code"
    }
    const WorkingLine = () => (
      <Show when={panelWorkText()}><text fg={c.warn}>{`${SPINNER[frame()]} ${panelWorkText()}…`}</text></Show>
    )

    /** A status state's colour: ok, attention, off (optional) and unknown each have their own. */
    const statusColour = (state: string) => state === "ok" ? c.ok : state === "attention" ? c.warn : state === "off" ? c.muted : c.dim

    /** Runs a panel action with the spinner and LABEL showing until it settles. */
    async function busyWith<T>(label: string, work: () => Promise<T>): Promise<T> {
      setPanelWork(label)
      try { return await work() } finally { setPanelWork(undefined) }
    }

    /** A short label for a Dridh tool call, from the tool and its operation. */
    function workLabel(tool: string, operation: unknown): string {
      const op = typeof operation === "string" ? operation : ""
      if (tool === "dridh_code") return ({ symbol: "looking up a symbol", dependencies: "following calls", code_for: "mapping code", owners: "mapping code", index_status: "checking the index" } as Record<string, string>)[op] ?? "searching code"
      if (tool === "dridh_jev_decide") return "asking Jev"
      if (op === "code_reacher.index") return "indexing"
      if (op.startsWith("code_reacher.")) return "searching code"
      if (op === "ideator.generate") return "writing use cases"
      if (op === "designer.generate") return "writing the technical design"
      if (op === "planner.generate") return "writing the plan"
      if (op.startsWith("ideator.")) return "use cases"
      if (op.startsWith("designer.")) return "technical design"
      if (op.startsWith("planner.")) return "planning"
      if (op.startsWith("coordinator.")) return "updating the feature"
      return "working"
    }
    const forget = (id: string) => { toolNames.delete(id); setAgentWork((list) => list.filter((w) => w.id !== id)) }
    const stopListening = [
      ctx.data.on("session.tool.input.started", (event: Json) => { if (String(event?.data?.name ?? "").startsWith("dridh_")) toolNames.set(event.data.id, event.data.name) }),
      ctx.data.on("session.tool.called", (event: Json) => {
        const tool = toolNames.get(event?.data?.id)
        if (tool) setAgentWork((list) => [...list.filter((w) => w.id !== event.data.id), { id: event.data.id, label: workLabel(tool, event.data.input?.operation) }])
      }),
      ctx.data.on("session.tool.success", (event: Json) => forget(event?.data?.id)),
      ctx.data.on("session.tool.failed", (event: Json) => forget(event?.data?.id)),
      // The "Start research on this?" offer (src/research-offer.ts): after the Coordinator answers a message that
      // explicitly asked for research and none ran, one dialog, once per message. Nothing starts without the click.
      ctx.data.on("session.inbox.enqueued", (event: Json) => {
        const sessionID = String(event?.data?.sessionID ?? "")
        const text = inboxText(event?.data?.item)
        if (sessionID && text) {
          offerState.set(sessionID, { text, researchCalled: false, offered: false, agent: offerState.get(sessionID)?.agent })
          setResearchOffer(undefined)
        }
      }),
      ctx.data.on("session.agent.selected", (event: Json) => {
        const sessionID = String(event?.data?.sessionID ?? "")
        const agent = String(event?.data?.agent ?? event?.data?.agentID ?? "")
        if (sessionID && agent) offerState.set(sessionID, { ...(offerState.get(sessionID) ?? { text: "", researchCalled: false, offered: false }), agent })
      }),
      ctx.data.on("session.tool.called", (event: Json) => {
        const turn = offerState.get(String(event?.data?.sessionID ?? ""))
        const tool = toolNames.get(event?.data?.id) ?? ""
        if (turn && (tool.startsWith("dridh_research") || String(event?.data?.input?.operation ?? "").startsWith("research."))) turn.researchCalled = true
      }),
      ctx.data.on("session.idle", (event: Json) => {
        const sessionID = String(event?.data?.sessionID ?? "")
        const turn = offerState.get(sessionID)
        if (!turn || turn.offered) return
        turn.offered = true
        // Non-modal: one line and a chat command, never a dialog over the conversation.
        if (!offerFor({ text: turn.text, researchCalled: turn.researchCalled, turnEnded: true, offered: false, agent: turn.agent })) return
        setResearchOffer(turn.text)
        ctx.ui.toast.show({ title: "Dridh", message: "Start research on this? /dridh-research-this", variant: "info", duration: 9000 })
      }),
    ]
    // Per session: the person's last message, whether a research operation ran since it, and what was already offered.
    const offerState = new Map<string, { text: string; researchCalled: boolean; offered: boolean; agent?: string }>()
    // The question the last offer was for: /dridh-research-this starts the existing flow with it, if the person asks.
    const [researchOffer, setResearchOffer] = createSignal<string | undefined>()

    /** Runs `dridh index` beside OpenCode; its progress (JSON lines on stderr) feeds the status line and the overview. */
    function startIndex(why: "setup" | "upgrade" | "changes" = "setup", fingerprint = ""): void {
      const folder = root()
      if (indexing()) return ctx.ui.toast.show({ message: "The code is already being indexed.", variant: "info" })
      setIndexing({ folder, phase: "files", done: 0, total: 0 })
      const args = ["index", "--progress", "--json", "--project", folder, ...(why === "changes" ? ["--if-changed"] : [])]
      const child = spawn(bin(), args, { cwd: folder, env: { ...process.env, DRIDH_OUTPUT: "json" } })
      let stdout = ""
      let stderr = ""
      let partial = ""
      child.stdout.setEncoding("utf8")
      child.stderr.setEncoding("utf8")
      child.stdout.on("data", (chunk) => { stdout += chunk })
      child.stderr.on("data", (chunk) => {
        partial += chunk
        const lines = partial.split("\n")
        partial = lines.pop() ?? ""
        for (const line of lines) {
          try {
            const event = JSON.parse(line)
            if (event?.progress === "files" || event?.progress === "embeddings") {
              setIndexing({ folder, phase: event.progress, done: Number(event.done) || 0, total: Number(event.total) || 0 })
              continue
            }
          } catch { /* not a progress line */ }
          stderr += line + "\n"
        }
      })
      child.on("error", () => {
        setIndexing(undefined)
        ctx.ui.toast.show({ title: "Indexing failed", message: missingExecutableMessage(bin()), variant: "error" })
      })
      child.on("close", (code) => {
        setIndexing(undefined)
        void refresh()
        try {
          const result = readCliResult(stdout, stderr + partial, code !== 0) as { files_seen?: number }
          if (why === "changes") return  // a routine update after outside edits: the spinner was enough
          const files = Number(result?.files_seen ?? 0)
          const counted = `${files} file${files === 1 ? "" : "s"}`
          const message = why === "upgrade" ? `Code search is up to date (${counted} re-indexed).` : `Code indexed (${counted}). ${START_FEATURE}`
          ctx.ui.toast.show({ title: "Dridh", message, variant: "success", duration: 8000 })
          void ctx.attention.notify({ title: "Dridh", message, notification: { when: "blurred" }, sound: { name: "done", when: "blurred" } })
        } catch (e) {
          if (why === "changes") failedFingerprint.set(folder, fingerprint)  // not retried until the files change again
          ctx.ui.toast.show({ title: "Indexing failed", message: (e as Error).message, variant: "error" })
        }
      })
    }

    /** /dridh: the overview, or the setup choice when the project has no workspace yet. Reads the current folder first. */
    async function overview(): Promise<void> {
      await refresh()
      if (shownRoot !== root()) await refresh()  // the refresh that was running had started in the previous folder
      if (unset()) void setUp()
      else show({ name: "overview" })
    }

    /** The in-OpenCode route for a command, or undefined when it has none yet (see src/in-opencode.ts). */
    const inOpenCodeInstead = inOpenCodeRoute

    /** The chat the person is looking at, or a new one when none is open (the home screen): a form lives in a chat. */
    async function chatForForm(title: string): Promise<string | undefined> {
      const at = ctx.ui.router.current() as { type?: string; sessionID?: string }
      if (at.type === "session" && at.sessionID) return at.sessionID
      const made = await (ctx.client as any).session.create({ title: `Dridh: ${title}`, location: { directory: root() } })
      const sessionID = String(made?.id ?? made?.data?.id ?? "")
      if (!sessionID) return undefined
      ctx.ui.router.navigate({ type: "session", sessionID })
      return sessionID
    }

    /** Before asking anything (a name, a reason, a number): when the action is a form in the chat, or the key's own screen, open
     *  that and stop. Nothing is asked twice, and nothing waits behind a dialog the chat makes unnecessary. */
    function inChat(title: string, args: string[]): boolean {
      const route = inOpenCodeInstead(args)
      if (!route) return false
      const say = (message: string, variant: "info" | "warning" = "info") => ctx.ui.toast.show({ title, message, variant, duration: 10000 })
      if (isKey(args)) {  // OpenCode's own list of services, with Dridh's evaluator in it
        ctx.keymap.dispatch("provider.connect")
        say(route)
        return true
      }
      const only = actionFor(args)
      void chatForForm(title).then(async (sessionID) => {
        if (!sessionID) return say(route, "warning")
        if (only === "update.run") {  // the chat's own command: it works in a folder where Dridh is not set up, too
          await (ctx.client as any).session.command({ sessionID, name: "dridh-update", text: "" })
          return
        }
        await dridhJson(["ui", "ask", "--session", sessionID, ...(only ? ["--only", only] : [])], root())
        say("The form opens in this chat.")
      }).catch(() => say(route, "warning"))
      return true
    }

    /** Suspend OpenCode's screen and let the human run a Dridh confirmation command on the real terminal. `--project`
     *  is passed only when the command takes it (src/terminal-commands.ts). Returns the command's exit code. */
    async function onTerminal(title: string, lines: string[], args: string[]): Promise<number | null> {
      // What a person can do inside OpenCode never leaves it: no shell. The decisions below are forms in the chat (the same on the
      // desktop, the web and the phone), and the key has OpenCode's own key screen. The rest of this function stays only for the
      // actions that have no form yet: src/approvals/registry.py lists them as `pending`, and a test keeps the two in step.
      if (inChat(title, args)) return null
      await keySettled()
      const go = await dialogs.confirm({
        title,
        message: [...lines, "", "OpenCode steps aside and Dridh asks for the typed confirmation in this terminal. You type it; nothing is typed for you."].join("\n"),
        label: { confirm: "Continue in terminal", cancel: "Cancel" },
      })
      if (!go) return null
      let argv: string[]
      try {
        argv = terminalArgs(args, root())
      } catch (error) {  // a command the table does not know: say so, never run it with guessed arguments
        ctx.ui.toast.show({ message: (error as Error).message, variant: "error" })
        return null
      }
      quiet()
      await ctx.renderer.suspend()
      let code: number | null = null
      try {
        // A clean screen for each decision: what an earlier command printed (a merge, another decision) is not this one's
        // (clear the screen and its scrollback, cursor home).
        process.stdout.write(`\x1b[2J\x1b[3J\x1b[H\x1b[1mDridh · ${title}\x1b[0m\n$ dridh ${args.join(" ")}\n\n`)
        code = await new Promise<number | null>((resolve) => {
          // Dridh asks on stderr; OpenCode's own stderr may go to a log file, so it is sent to the terminal the person sees.
          const script = '"$0" "$@" 2>&1; code=$?; printf "\\n[dridh exited %s] Press Enter to return to OpenCode " "$code"; read -r _; exit "$code"'
          const child = spawn("sh", ["-c", script, bin(), ...argv], { cwd: root(), stdio: "inherit", env: { ...process.env, ...opencodeEnv(), DRIDH_OUTPUT: "", DRIDH_DECISION_SOURCE: "TUI" } })
          child.on("error", () => resolve(null))
          child.on("exit", (exit) => resolve(exit))
        })
      } finally {
        await ctx.renderer.resume()
      }
      await refresh()
      ctx.ui.toast.show(code === 0
        ? { title, message: "Recorded by Dridh.", variant: "success" }
        : { title, message: "Nothing was changed. Dridh reported a problem in the terminal.", variant: "error" })
      return code
    }

    /** Merge the latest run's pull requests in dependency order: Dridh shows the order and asks for the typed confirmation. */
    async function mergeInOrder() {
      const d = state()?.delivery
      if (!d) return ctx.ui.toast.show({ message: "No delivered run to merge.", variant: "info" })
      if (!d.merge_enabled) return ctx.ui.toast.show({ message: "Merging is off. Set delivery.merge: true in .opencode/dridh/dridh.yaml.", variant: "warning" })
      if (!d.to_merge) return ctx.ui.toast.show({ message: "Every pull request of this run is merged.", variant: "info" })
      await onTerminal(`Merge ${d.to_merge} pull request(s) in order · run ${String(d.run_id).slice(0, 8)}`, [
        "Each one merges on GitHub after the ones it depends on, only with its checks green; the documents PR merges last.",
        "The first problem stops it. Nothing merged is reverted, nothing is force-pushed; run it again to continue.",
      ], ["deliver", "merge", d.run_id])
    }

    /** Clone a listed repository that is missing here, into the folder the person confirms (proposed: next to this project). */
    async function cloneRepository(name?: string) {
      quiet()
      const listed = await dridhJson(["ui", "repositories"], root()).catch((e) => { ctx.ui.toast.show({ message: (e as Error).message, variant: "error" }); return undefined })
      const missing = (listed?.repositories ?? []).filter((r: Json) => r.state === "missing" && r.can_clone && (!name || r.name === name))
      if (!missing.length) return ctx.ui.toast.show({ message: "Every listed repository is on this computer.", variant: "info" })
      const repo = missing.length === 1 ? missing[0] : await dialogs.select({ title: "Clone which repository?", options: missing.map((r: Json) => ({ title: r.name, value: r, description: r.url })) })
      if (!repo) return
      const folder = (await dialogs.prompt({ title: `Clone ${repo.name}`, description: `From ${repo.url}. Confirm the folder, or type another one.`, value: repo.proposed_location }))?.trim()
      if (!folder) return
      try {
        await busyWith(`cloning ${repo.name}`, () => dridhJson(["repo", "clone", repo.name, "--into", folder], root(), 30 * 60_000))
        await refresh()
        ctx.ui.toast.show({ title: "Dridh", message: `${repo.name} cloned into ${folder}.`, variant: "success" })
      } catch (e) { ctx.ui.toast.show({ message: (e as Error).message, variant: "error" }) }
    }

    /** The full health report with Jev tested: what is wrong and what to do about it. */
    async function showHealth() {
      quiet()
      try {
        const report = await busyWith("checking health", () => dridhJson(["ui", "health", "--live"], root(), 60_000))
        const mark: Record<string, string> = { ok: "✓", warn: "⚠", fail: "✗", info: "·" }
        const lines = (report.checks ?? []).map((x: Json) => `${mark[x.state] ?? "?"} ${x.label}: ${x.detail}${(x.state === "warn" || x.state === "fail") && x.fix ? `\n    → ${x.fix}` : ""}`)
        await dialogs.confirm({ title: `Dridh health: ${report.summary}`, message: lines.join("\n"), label: { confirm: "OK", cancel: "Close" } })
      } catch (e) { ctx.ui.toast.show({ message: (e as Error).message, variant: "error" }) }
    }

    /** Start a feature, or discovery for a feature that has none yet, on purpose: nothing starts by itself. */
    async function startFeature() {
      quiet()
      const start = state()?.trigger?.start
      if (!start?.available) return void ctx.ui.toast.show({ message: start?.blocked ?? "Dridh has nothing to start right now.", variant: "warning" })
      let slug: string | undefined = start.feature ?? undefined
      if (start.kind === "feature") {
        const name = (await dialogs.prompt({ title: "Start a feature", description: "Its name, a few words.", placeholder: "Order cancellation" }))?.trim()
        if (!name) return
        slug = await busyWith("creating the feature", () => dridhJson(["feature", "create", name], root())).then((r) => r.feature?.slug as string).catch((e) => { ctx.ui.toast.show({ message: (e as Error).message, variant: "error" }); return undefined })
        if (!slug) return
      }
      const objective = (await dialogs.prompt({ title: "What do you want to build?", description: "A sentence or two. The Coordinator then asks about the rest, one question at a time.", placeholder: "Let customers cancel an order before it ships" }))?.trim()
      if (!objective) return
      try {
        await busyWith("starting discovery", () => dridhJson(["ideator", "start", objective, "--feature", slug!], root()))
        await refresh()
        ctx.ui.toast.show({ title: "Dridh", message: "Discovery is ready. Say anything to the Dridh Coordinator (Shift+Tab selects it) and it asks the first question.", variant: "success", duration: 9000 })
      } catch (e) { ctx.ui.toast.show({ message: (e as Error).message, variant: "error" }) }
    }

    /** /dridh-research: open a research session on purpose, show what will receive the research before the Researcher
     *  runs, then the Coordinator continues it (no routing question). */
    async function startResearch(raw?: string) {
      quiet()
      const parsed = parseResearchArgs(String(raw ?? "").replace(/^\/?dridh-research\s*/, ""))
      let question = parsed.question
      if (!question) question = (await dialogs.prompt({ title: "Research", description: "The question to investigate, in a sentence.", placeholder: "Why do refunds sometimes post twice?" }))?.trim() ?? ""
      if (!question) return
      try {
        const caps = (await dridhJson(["research", "status"], root())).capabilities ?? {}
        const modes: Json[] = caps.modes ?? []
        let mode = parsed.mode
        if (!mode) {  // never a silent default: the person says what kind of research it is
          await keySettled()
          mode = await dialogs.select<string>({
            title: "What kind of research?",
            // what can run here first; the rest last, with a short reason (choosing one shows the full reason)
            options: [...modes].sort((a: Json, b: Json) => Number(!a.available) - Number(!b.available)).map((m: Json) => ({
              title: `${RESEARCH_MODES[m.mode] ?? m.mode}${m.available ? "" : " (not available)"}`, value: m.mode,
              description: m.available ? RESEARCH_MODE_HELP[m.mode] ?? "" : /search provider/.test(String(m.reason)) ? "needs web search" : "not set up here" })),
          }) ?? ""
          if (!mode) return
        }
        const chosen = modes.find((m: Json) => m.mode === mode)
        if (!chosen) return ctx.ui.toast.show({ message: `Unknown kind of research: ${mode}. One of: ${modes.map((m: Json) => m.mode).join(", ")}.`, variant: "warning" })
        if (!chosen.available) return ctx.ui.toast.show({ title: `${RESEARCH_MODES[mode] ?? mode} is not available here`, message: chosen.reason, variant: "warning", duration: 9000 })
        let sources = parsed.sources
        if (!sources.length && ["comparison", "technology", "feasibility"].includes(mode)) {
          await keySettled()
          const picked = await dialogs.select<string>({
            title: "Where will the evidence come from?",
            options: [
              { title: "Public web pages", value: "web", description: caps.web?.available ? "found with your web search provider" : "needs a web search provider in dridh.yaml" },
              { title: "Public web pages and this codebase", value: "web,code", description: caps.web?.available ? "" : "needs a web search provider in dridh.yaml" },
              { title: "This codebase", value: "code", description: "the code in this project" },
              { title: "Information I provide", value: "provided", description: "what you give the Researcher in the conversation" },
            ],
          })
          if (!picked) return
          sources = picked.split(",")
        }
        const args = ["research", "start", question, "--mode", mode, ...sources.flatMap((x) => ["--source", x])]
        const started = await busyWith("opening a research session", () => dridhJson(args, root()))
        if (!started.created) {
          const open = (started.open_sessions ?? []).map((s: Json) => `${s.session_id} (${String(s.state).toLowerCase()}): ${s.question}`).join("\n")
          const fresh = await dialogs.confirm({ title: "Research is already open", message: `${open}\n\nOpen another session for this question anyway?`, label: { confirm: "Open another", cancel: "Keep the open one" } })
          if (!fresh) return
          Object.assign(started, await busyWith("opening a research session", () => dridhJson([...args, "--new"], root())))
        }
        const lines = (started.disclosure?.recipients ?? []).map((r: Json) => `Researcher: ${r.model} via ${r.provider} · ${r.label}\n  receives ${r.evidence_scope}`)
        await dialogs.confirm({ title: `Research ${started.session_id} is open`, message: [...lines, "", started.disclosure?.leaves_the_machine ?? "", "",
          "Say anything to the Dridh Coordinator (Shift+Tab selects it): the Researcher first proposes a brief, and nothing is gathered until you agree it on the session page."].join("\n"), label: { confirm: "OK", cancel: "Close" } })
        await refresh()
      } catch (e) {
        const recovery = (e as { recovery?: string }).recovery
        if (!recovery) return ctx.ui.toast.show({ message: (e as Error).message, variant: "error" })
        await dialogs.confirm({ title: "Research was not started", message: `${(e as Error).message}\n\n${recovery}`, label: { confirm: "OK", cancel: "Close" } })
      }
    }

    /** `/dridh-research [--mode M] [--source web|code|provided ...] question` */
    function parseResearchArgs(text: string): { question: string; mode: string; sources: string[] } {
      const words = text.trim().split(/\s+/).filter(Boolean)
      let mode = ""
      const sources: string[] = []
      const rest: string[] = []
      for (let i = 0; i < words.length; i++) {
        const [flag, inline] = words[i].split("=", 2)
        if (flag === "--mode") { mode = inline ?? words[++i] ?? ""; continue }
        if (flag === "--source") { sources.push(...String(inline ?? words[++i] ?? "").split(",").filter(Boolean)); continue }
        rest.push(words[i])
      }
      return { question: rest.join(" "), mode, sources }
    }

    /** Set a provider's key (the first provider when there is one, else the built-in SystemOne): typed into Dridh's own hidden prompt
     *  on the real terminal, then checked. The same path as the evaluator dialog's "Set key…". */
    /** OpenCode's own key screen, at once. Dridh takes the key from there, saves it and checks it (src/index.ts, syncJevKey); it
     *  holds one key, for the provider Jev asks first. */
    function setJevKey(): void {
      quiet()
      inChat("Key for Jev", ["jev", "key"])
    }

    /** Choose where Jev's advice comes from: a provider, a model, a test, and whether it goes first. Saves only after a test the person has seen. */
    async function chooseEvaluator() {
      quiet()
      const fail = (e: unknown) => ctx.ui.toast.show({ message: (e as Error).message, variant: "error" })
      const view = await dridhJson(["ui", "jev"], root()).catch((e) => { fail(e); return undefined })
      if (!view) return
      const keyNote = (key: string, name?: string) => key === "found" ? "key found" : key === "missing" ? `key missing${name ? ` (${name})` : ""}`
        : key === "optional" ? "no key needed for this model" : key === "needs_key" ? "the service needs a key" : key === "refused" ? "key refused: a key itself in a file Git tracks" : "no key needed"
      const noteOf = (p: Json) => p.key_label ?? keyNote(p.key, p.key_env)  // the key's source in words ("key: saved in your Dridh settings"), never the key
      // The built-in default is listed only once the person chose it (its address is always known, but nothing is sent until then).
      const configured = (view.providers ?? []).filter((p: Json) => p.base_url && (!p.builtin || view.configured))
      const others = configured.slice(1)
      const first = configured[0]
      const choice = await dialogs.select<string>({
        title: "Jev evaluator",
        options: [
          ...(view.needs_choice ? [{ title: `${first.name} did not answer: choose another`, value: "add", description: view.reason ?? "" }] : []),
          ...others.map((p: Json) => ({ title: `Use ${p.name}`, value: `use:${p.name}`, description: `${p.model} · ${noteOf(p)}` })),
          ...(configured.length ? [] : [{ title: "OpenCode SystemOne, free model, no key", value: "free", description: "Requests go to opencode.ai. Needs no key. Your choice: nothing is sent until you pick it." }]),
          { title: "Add or change a provider…", value: "add", description: "OpenRouter, LiteLLM, a local server, or OpenCode SystemOne" },
          { title: "Test the current one", value: "check", description: first ? `${first.name} · ${first.model}` : "" },
          // "Set key…" for every provider that can take one, the built-in default too; only Remove is hidden for it
          ...configured.map((p: Json) => ({ title: `Set key… ${p.name}`, value: `key:${p.name}`, description: noteOf(p) })),
          ...configured.filter((p: Json) => !p.builtin).map((p: Json) => ({ title: `Remove ${p.name}`, value: `remove:${p.name}`, description: `${p.kind_label ?? p.kind} · ${p.model}` })),
        ].filter((o, i, all) => all.findIndex((x) => x.value === o.value) === i),
      })
      if (!choice) return
      const checkJev = async () => {
        try {
          const result = await busyWith("testing Jev", () => dridhJson(["jev", "check"], root()))
          // Two separate facts: the key (saved or not, and from where) and the check (passed, refused, unreachable). A failed check never says the key was not saved.
          const checked = (r: Json) => r.ok ? "passed" : r.status === "KEY_REFUSED" ? "refused" : r.status === "KEY_MISSING" ? "not run (needs a key)" : r.status === "UNAVAILABLE" || r.status === "TIMEOUT" ? "unreachable" : "failed"
          for (const r of result.results ?? []) ctx.ui.toast.show({ title: `${r.name} · ${r.model}`, message: `${r.key_hint ?? "no key"} · check: ${checked(r)}${r.ok ? ` (${(r.latency_ms / 1000).toFixed(1)} s)` : `. ${r.detail}`}`, variant: r.ok ? "success" : "warning" })
        } catch (e) { fail(e) }
      }
      if (choice === "check") {
        await checkJev()
        return
      }
      if (choice.startsWith("key:")) {
        // The key is typed into Dridh's own hidden prompt on the real terminal; it never appears here or in a command.
        const code = await onTerminal(`Key for ${choice.slice(4)}`, ["Dridh asks for the key without showing it and saves it in your own settings file", "(~/.config/dridh/dridh.yaml, readable only by you), for every project on this computer."], ["jev", "key", choice.slice(4)])
        if (code === 0) { ctx.ui.toast.show({ title: "Dridh", message: `Key saved in your Dridh settings for ${choice.slice(4)}.`, variant: "success" }); await checkJev() }  // saved is one fact; does it work (answered, refused, unreachable) is the next
        return void refresh()
      }
      if (choice === "free") {
        // The person's choice to use SystemOne's free model, which needs no key: tested with sample text, then saved as the first choice.
        const free = ["jev", "add", "--preset", "opencode", "--model", "jev-1.13-free", "--no-key-env"]
        try {
          const result = await busyWith("testing with sample text", () => dridhJson([...free, "--test-only"], root()))
          if (!result.passed) { ctx.ui.toast.show({ title: "OpenCode SystemOne", message: `Check: ${String(result.test?.detail ?? "no answer")}. Nothing was saved.`, variant: "warning" }); return }
          await busyWith("saving", () => dridhJson([...free, "--no-test"], root()))
          await refresh()
          ctx.ui.toast.show({ title: "Dridh", message: "Jev uses OpenCode SystemOne's free model, with no key. Check: passed.", variant: "success" })
          await checkJev()
        } catch (e) { fail(e) }
        return
      }
      if (choice.startsWith("remove:")) {
        await keySettled()
        if (!(await dialogs.confirm({ title: `Remove ${choice.slice(7)} from Jev's list?`, message: "Its saved key stays in your settings file until you clear it with dridh jev key NAME --clear." }))) return
        try { await busyWith("removing", () => dridhJson(["jev", "remove", choice.slice(7)], root())); await refresh() } catch (e) { fail(e) }
        return
      }
      if (choice.startsWith("use:")) {
        try {
          await busyWith("switching Jev", () => dridhJson(["jev", "use", choice.slice(4)], root()))
          await refresh()
          ctx.ui.toast.show({ title: "Dridh", message: `Jev now asks ${choice.slice(4)} first.`, variant: "success" })
        } catch (e) { fail(e) }
        return
      }
      const preset = await dialogs.select<Json>({
        title: "Where should Jev's advice come from?",
        options: (view.presets ?? []).map((p: Json) => ({ title: p.label, value: p, description: `${p.about} ${p.key_saved ? "key: saved in your Dridh settings" : keyNote(p.key, p.key_env)}.` })),
      })
      if (!preset) return
      // Every provider's address can be changed, prefilled with the usual one: a decision model is called at
      // /inference/systemone/v1/systemone under it, a chat model at /chat/completions.
      const calls = preset.kind === "systemone" ? "the decision path (next step)" : preset.kind === "auto" ? "the decision path (next step) first, and /chat/completions only if that does not answer," : "/chat/completions"
      const address = (await dialogs.prompt({ title: `${preset.label}: address`, description: `${preset.kind === "systemone" ? "A decision model." : preset.kind === "auto" ? "Tried as a decision model first, then as a chat model (advice only)." : "A chat model: advice only."} The base address; Dridh calls ${calls} under it.`, value: preset.base_url || "", placeholder: preset.kind === "systemone" ? "https://opencode.ai" : "https://gateway.example.com/v1" }))?.trim() ?? ""
      if (!address) return
      let kind: string | undefined
      if (preset.id === "custom") {
        kind = await dialogs.select<string>({ title: "What kind of model is it?", options: [
          { title: "Find out by testing", value: "auto", description: "Dridh tries the decision API first, then the chat endpoint" },
          { title: "A decision model", value: "decision", description: "Typed answers with real probabilities (like OpenCode SystemOne)" },
          { title: "A chat model", value: "chat", description: "Its answers are its own statement: advice only, no threshold" },
        ] })
        if (!kind) return
      }
      // A decision model (Jev, or another one) may answer at its own path under the address; SystemOne's by default.
      let pathArgs: string[] = []
      if (preset.kind === "systemone" || (preset.kind === "auto" && kind !== "chat")) {
        const defaultPath = preset.path ?? "/inference/systemone/v1/systemone"
        const path = (await dialogs.prompt({ title: `${preset.label}: decision path`, description: `Where the decision model answers under ${address.replace(/\/+$/, "")}. Keep ${defaultPath} for SystemOne; change it for a decision model served elsewhere.`, value: defaultPath, placeholder: defaultPath }))?.trim()
        if (path === undefined) return
        if (path && path.replace(/\/+$/, "") !== defaultPath) pathArgs = ["--path", path]
      }
      let keyEnv: string | undefined = preset.key_env ?? undefined
      // The environment variable is only used when the person chooses it; a typed key is saved by name, and "No key" sends none.
      const keySource = preset.key_saved ? "saved" : preset.id === "opencode" && preset.key === "found" ? "env" : await dialogs.select<string>({ title: "The key", options: [
        { title: "Type the key (saved for you)", value: "type", description: "Dridh asks for it without showing it and keeps it in your own settings file" },
        ...(keyEnv ? [{ title: `From the environment variable ${keyEnv}`, value: "env", description: process.env[keyEnv] ? "set in this terminal" : "not set in this terminal" }] : []),
        { title: "From another environment variable…", value: "named", description: "Its name, never the key" },
        { title: "No key", value: "none", description: preset.no_key_choice ? "OpenCode SystemOne's free model needs none (requests go to opencode.ai)" : "A local server usually needs none" },
      ] })
      if (!keySource) return
      if (keySource === "named") {
        const named = (await dialogs.prompt({ title: "Name of the environment variable (not the key)", description: "The NAME of the environment variable that holds the key, never the key. To type the key itself, go back and choose \"Type the key\".", value: keyEnv ?? "", placeholder: "MY_GATEWAY_KEY" }))?.trim()
        if (!named) return
        keyEnv = named
      }
      if (keySource === "type" || keySource === "none" || keySource === "saved") keyEnv = undefined
      if (keySource === "type") {
        const code = await onTerminal(`Key for ${preset.id}`, ["Dridh asks for the key without showing it and saves it in your own settings file", "(~/.config/dridh/dridh.yaml, readable only by you), for every project on this computer."], ["jev", "key", preset.id])
        if (code === 0) { ctx.ui.toast.show({ title: "Dridh", message: `Key saved in your Dridh settings for ${preset.id}.`, variant: "success" }); await checkJev() }
      }
      if (keyEnv && !process.env[keyEnv]) ctx.ui.toast.show({ title: "Dridh", message: `${keyEnv} is not set in this terminal. Export it and restart OpenCode, or set the key from /dridh-evaluator.`, variant: "warning" })
      const base = ["--preset", preset.id, "--base-url", address, ...(keyEnv ? ["--key-env", keyEnv] : ["--no-key-env"]), ...(kind ? ["--kind", kind] : [])]
      let model: string | undefined = preset.model ?? undefined
      let listed: Json | undefined
      try { listed = await busyWith("loading models", () => dridhJson(["jev", "models", ...base], root())) } catch (e) { fail(e) }
      if (listed?.listed && (listed.models ?? []).length) {
        model = await dialogs.select<string>({
          title: `Pick a model (${listed.models.length})`,
          options: listed.models.slice(0, 400).map((m: Json) => ({ title: m.id, value: m.id, description: [priceLabel(m), m.context ? `${Math.round(m.context / 1000)}k context` : "", m.limit ? `limit: ${m.limit}` : ""].filter(Boolean).join(" · ") })),
        })
      } else {
        model = (await dialogs.prompt({ title: `${preset.label}: model`, description: listed?.note ?? "The model name to ask.", value: model ?? "", placeholder: "model-name" }))?.trim()
      }
      if (!model) return
      const args = ["jev", "add", ...base, ...pathArgs, "--model", model]
      let tested = false
      let why = "It did not answer."
      try {
        const result = await busyWith("testing with sample text", () => dridhJson([...args, "--test-only"], root()))
        tested = Boolean(result.passed)
        why = String(result.test?.detail ?? why)
        if (result.test?.detected_kind) {
          const at = args.indexOf("--kind"); if (at >= 0) args.splice(at, 2); args.push("--kind", result.test.detected_kind === "systemone" ? "decision" : "chat")
          const pathAt = args.indexOf("--path"); if (result.test.detected_kind !== "systemone" && pathAt >= 0) args.splice(pathAt, 2)  // a chat model has no path
        }
        ctx.ui.toast.show({ title: `${preset.label} · ${model}`, message: tested ? `Answered in ${(result.test.latency_ms / 1000).toFixed(1)} s.${result.test.self_reported ? " A chat model: its answers are advice only." : " A decision model."}` : String(result.test?.detail ?? "No answer."), variant: tested ? "success" : "warning" })
      } catch (e) { fail(e) }
      if (!tested) {
        const keep = await dialogs.select<string>({ title: "The test did not pass", options: untestedChoices(why) })  // Enter saves nothing
        if (keep !== "save") return
        const kindAt = args.indexOf("--kind")
        if (kindAt >= 0 ? args[kindAt + 1] === "auto" : preset.kind === "auto") {  // untested, so say which kind it is
          const said = await dialogs.select<string>({ title: "Untested: what kind of model is it?", options: [{ title: "A decision model", value: "decision" }, { title: "A chat model", value: "chat" }] })
          if (!said) return
          if (kindAt >= 0) args.splice(kindAt + 1, 1, said); else args.push("--kind", said)
          if (said === "chat" && args.includes("--path")) args.splice(args.indexOf("--path"), 2)
        }
      }
      const position = await dialogs.select<string>({
        title: "How should it be used?",
        options: [
          { title: "Make it the first choice", value: "first", description: first ? `${first.name} becomes the fallback` : "" },
          { title: "Add it as a fallback only", value: "fallback", description: first ? `${first.name} stays first` : "" },
        ],
      })
      if (!position) return
      try {
        await busyWith("saving", () => dridhJson([...args, "--no-test", ...(position === "fallback" ? ["--fallback"] : [])], root()))
        await refresh()
        ctx.ui.toast.show({ title: "Dridh", message: `Saved. Jev ${position === "first" ? "asks" : "falls back to"} ${preset.label} · ${model}.`, variant: "success" })
      } catch (e) { fail(e) }
    }

    /** Add a repository by its folder, or by its URL and a folder to clone it into. */
    async function addRepository() {
      quiet()
      const name = (await dialogs.prompt({ title: "Add a repository", description: "Its short name, used in the design (lowercase letters, digits, hyphens).", placeholder: "payments" }))?.trim()
      if (!name) return
      const source = (await dialogs.prompt({ title: `Add ${name}`, description: "Its folder on this computer, or its URL to clone it.", placeholder: "/work/payments or git@github.com:acme/payments.git" }))?.trim()
      if (!source) return
      const url = /^[a-z][a-z0-9+.-]*:\/\/\S+$/i.test(source) || /^[\w.-]+@[\w.-]+:\S+$/.test(source)
      let into = ""
      if (url) {
        const proposed = `${root().replace(/[\\/]+$/, "").replace(/[\\/][^\\/]*$/, "")}/${name}`
        into = (await dialogs.prompt({ title: `Clone ${name}`, description: "Confirm the folder to clone into, or type another one.", value: proposed }))?.trim() ?? ""
        if (!into) return
      }
      try {
        await busyWith(url ? `cloning ${name}` : `adding ${name}`, () => dridhJson(["repo", "add", name, source, ...(into ? ["--into", into] : [])], root(), 30 * 60_000))
        await refresh()
        ctx.ui.toast.show({ title: "Dridh", message: `${name} added${into ? ` (cloned into ${into})` : ""}.`, variant: "success" })
      } catch (e) { ctx.ui.toast.show({ message: (e as Error).message, variant: "error" }) }
    }

    async function approveDocument(stageKey?: string) {
      const docs = state()?.documents ?? {}
      const key = stageKey || action()?.stage_key
      const doc = key ? docs[key] : undefined
      if (!doc) return ctx.ui.toast.show({ message: "Nothing is waiting for approval.", variant: "info" })
      const review = doc.review
      if (!review) return ctx.ui.toast.show({ message: `Open the ${doc.label.toLowerCase()} review first (/dridh-checklist).`, variant: "warning" })
      if (inChat(`Approve ${doc.label.toLowerCase()}`, [...(doc.approve ?? [])])) return
      if (review.ticked < review.total) return ctx.ui.toast.show({ message: `${review.total - review.ticked} checklist item(s) are still unticked.`, variant: "warning" })
      const name = await reviewer()
      if (!name) return
      await onTerminal(`Approve ${doc.label.toLowerCase()} · ${feature()?.slug}`, [
        `Document   ${doc.document}`,
        ...(doc.sha256 ? [`SHA-256    ${String(doc.sha256).slice(0, 16)}…`] : []),
        ...(doc.stories ? [`Stories    ${doc.stories}   Test phases ${doc.test_phases}`] : []),
        `Checklist  ${review.ticked}/${review.total} ticked`,
        ...(doc.jev ? [`Jev        ${jevSays(doc.jev.decision)} (advisory)`] : []),
        `Reviewer   ${name}`,
        "",
        "If the document changes after approval, the approval goes stale.",
      ], [...doc.approve, "--reviewer", name])
    }

    /** The checklist is a view (session panel or page); ticking runs `dridh reviews checklist` for the person. */
    function checklist(stageKey?: string) {
      const key = stageKey || openReviewKey() || action()?.stage_key
      if (!key || !state()?.documents?.[key]) return ctx.ui.toast.show({ message: "No review is open for this feature.", variant: "info" })
      show({ name: "checklist", data: { stage: key } })
    }

    async function lotVerdict(runId: string, lot: number, verdict: "approved" | "rework") {
      if (inChat(`${verdict === "approved" ? "Approve" : "Rework"} lot ${lot}`, ["execute", "review"])) return
      let notes = ""
      if (verdict === "rework") {
        notes = (await dialogs.prompt({ title: `Rework lot ${lot}`, description: "What must change. Every story in the lot goes back with these notes.", placeholder: "Notes for the Executor" }))?.trim() ?? ""
        if (!notes) return
      }
      const name = await reviewer()
      if (!name) return
      await onTerminal(`${verdict === "approved" ? "Approve" : "Rework"} lot ${lot} · run ${runId.slice(0, 8)}`,
        [`The verdict applies to the whole lot.`, `Reviewer   ${name}`, ...(notes ? [`Notes      ${notes}`] : [])],
        ["execute", "review", runId, String(lot), "--verdict", verdict, "--reviewer", name, ...(notes ? ["--notes", notes] : [])])
    }

    async function next() {
      const a = action()
      if (!a) return show({ name: "overview" })
      if (a.kind === "stale") return ctx.ui.toast.show({ title: "Dridh", message: a.text, variant: "warning", duration: 10000 })
      if (a.kind === "checklist" || a.kind === "open_review") return checklist(a.stage_key)
      if (a.kind === "approve") return approveDocument(a.stage_key)
      if (a.kind === "advance") {
        quiet()
        try {
          await busyWith("syncing the feature", () => dridhJson(["feature", "sync", feature().slug], root()))
          await refresh()
          return ctx.ui.toast.show({ title: "Dridh", message: `${feature().name} is now in ${feature().stage_label}.`, variant: "success" })
        } catch (e) { return ctx.ui.toast.show({ message: (e as Error).message, variant: "error" }) }
      }
      if (a.kind === "lot") return show({ name: "lot", data: { run: a.run_id, lot: a.lot } })
      if (a.kind === "execute") {
        if (inChat(`Start execution · ${feature()?.slug}`, ["execute", "start"])) return
        const name = await reviewer()
        if (!name) return
        return onTerminal(`Start execution · ${feature()?.slug}`, ["Executor agents edit only story worktrees; nothing is pushed.", "The run stops at each checkpoint lot for your verdict."],
          ["execute", "start", feature().slug, "--confirmed-by", name])
      }
      if (a.kind === "deviations") {
        // A deviation from the approved use cases is approved or rejected by a person: a form in the chat.
        if (inChat(`Deviation ${a.ledger_ids[0]}`, ["ledger", "approve"])) return
        const name = await reviewer()
        if (!name) return
        const id = a.ledger_ids[0]
        return onTerminal(`Approve deviation ${id} · ${feature()?.slug}`,
          [a.text, "Type the confirmation to approve. To reject instead: dridh ledger reject " + id + " --reviewer <name> --reason \"...\""],
          ["ledger", "approve", id, "--reviewer", name])
      }
      if (a.kind === "delivery_blocked") return ctx.ui.toast.show({ title: "Dridh", message: a.text, variant: "warning", duration: 10000 })
      if (a.kind === "automation") return ctx.ui.toast.show({ title: "Dridh", message: a.text, variant: "warning", duration: 10000 })
      if (a.kind === "complete") {
        if (inChat(`Complete feature · ${feature()?.slug}`, ["feature", "complete"])) return
        const name = await reviewer()
        if (!name) return
        return onTerminal(`Complete feature · ${feature()?.slug}`, ["Completion is recorded under your name and cannot be done by an agent."], ["feature", "complete", feature().slug, "--reviewer", name])
      }
      show({ name: "overview" })
    }

    // ------------------------------------------------------------------ where a view opens

    type View = { name: "overview" | "document" | "checklist" | "lot" | "metrics" | "coverage" | "files" | "research" | "status" | "config"; data?: Record<string, any> }
    const [panelView, setPanelView] = createSignal<View>({ name: "overview" })

    /**
     * Inside a session a view opens in OpenCode's session panel, so the conversation stays beside it; on the home
     * screen it opens as a full page. OpenCode shows either its sidebar or a panel on the right, never both: closing
     * the panel (esc) brings the sidebar, with its Dridh section, back.
     */
    function show(view: View) {
      if (ctx.ui.router.current().type === "session") {
        setPanelView(view)
        if (ctx.ui.panel.current()?.name === "dridh" || ctx.ui.panel.open("dridh", { presentation: "panel" })) return
      }
      // On the home screen the views open in a dialog, not as a page: leaving a page rebuilds the home screen in the folder
      // OpenCode started in, which undoes a /cd. Closing a dialog leaves OpenCode where it is.
      ctx.ui.dialog.show(() => homeView(view), () => {})
      ctx.ui.dialog.set({ size: "xlarge" })
    }

    // ------------------------------------------------------------------ small pieces

    const Timeline = () => (
      <box flexDirection="column">
        <For each={state()?.timeline ?? []}>
          {(step: Json) => (
            <text fg={step.state === "current" ? c.warn : step.state === "done" ? c.ok : c.muted}>
              {MARK[step.state as keyof typeof MARK]} <span style={{ fg: step.state === "todo" ? c.muted : c.text }}>{step.label}</span>
            </text>
          )}
        </For>
      </box>
    )

    const reviewText = (doc: Json) => {
      if (!doc) return "–"
      if (doc.stale) return "changed after approval"
      const r = doc.review
      if (r?.status === "APPROVED") return `approved${r.approved_by ? ` by ${r.approved_by}` : ""}`
      if (r) return `checklist ${r.ticked}/${r.total}`
      return String(doc.status ?? "").toLowerCase()
    }
    const reviewColour = (doc: Json) => (doc?.stale ? c.bad : doc?.review?.status === "APPROVED" ? c.ok : c.warn)
    const DOCS: [string, string][] = [["1", "use_cases"], ["2", "design"], ["3", "plan"]]
    /** The review a person is working through now: the next step's document, else the first open one. */
    const openReviewKey = () => {
      const docs = state()?.documents ?? {}
      const key = action()?.stage_key
      if (key && docs[key]?.review && docs[key].review.status !== "APPROVED") return key
      return ["use_cases", "design", "plan"].find((k) => docs[k]?.review && docs[k].review.status !== "APPROVED")
    }

    const ago = (seconds: number) => (seconds < 5 ? "just now" : seconds < 90 ? `${Math.round(seconds)} s ago` : seconds < 5400 ? `${Math.round(seconds / 60)} min ago` : `${Math.round(seconds / 3600)} h ago`)
    /** Is Dridh active, is it ready, where discovery stands, and when the Ideator starts. */
    const StatusBlock = () => (
      <Show when={state()?.health || state()?.activity}>
        <box flexDirection="column">
          <text fg={c.muted}>DRIDH</text>
          <Show when={state()?.activity && (state().activity.state === "working" || state().activity.state === "idle")}>
            <text><span style={{ fg: state().activity.state === "working" ? c.ok : c.muted }}>{state().activity.state === "working" ? "● working" : "○ idle"}</span>
              <span style={{ fg: c.muted }}>{`  ${state().activity.label ? state().activity.label + " · " : ""}${ago(state().activity.seconds_ago)}`}</span></text>
          </Show>
          <Show when={state()?.health}>
            <Show when={(state().health.problems ?? []).length} fallback={<text fg={c.ok}>✓ Dridh is ready</text>}>
              {/* Jev and Docker are in the status row under the tabs, with their fix: not repeated here. */}
              <For each={(state().health.checks ?? []).filter((x: Json) => (x.state === "warn" || x.state === "fail") && !["jev", "docker"].includes(x.id))}>
                {(x: Json) => <text><span style={{ fg: x.state === "fail" ? c.bad : c.warn }}>{`⚠ ${x.label}  `}</span>{String(x.detail).slice(0, 100)}<span style={{ fg: c.muted }}>{x.fix ? `  → ${String(x.fix).slice(0, 60)}` : ""}</span></text>}
              </For>
            </Show>
          </Show>
          <Show when={state()?.discovery}>
            <text>{`Discovery ${state().discovery.answered}/${state().discovery.total}  `}<span style={{ fg: c.ok }}>{"█".repeat(state().discovery.answered)}</span><span style={{ fg: c.muted }}>{"░".repeat(state().discovery.total - state().discovery.answered)}</span>
              <span style={{ fg: c.muted }}>{state().discovery.next_label ? `  next: ${state().discovery.next_label}` : ""}</span></text>
          </Show>
          <Show when={researchSummary()}><text fg={c.muted}>{researchSummary()}</text></Show>
          <Show when={state()?.trigger?.text}><text fg={c.muted}>{state().trigger.text}</text></Show>
          <Show when={state()?.trigger?.start?.available}><text fg={c.accent}>{state().trigger.start.kind === "feature" ? "/dridh-feature starts a feature now." : "/dridh-feature starts discovery now."}</text></Show>
          <Show when={!feature()}><text fg={c.accent}>/dridh-research researches a question, with or without a feature.</text></Show>
          <Show when={state()?.trigger?.start && !state().trigger.start.available && state().trigger.start.blocked}><text fg={c.warn}>{state().trigger.start.blocked}</text></Show>
        </box>
      </Show>
    )

    /** The overview's one line about research (revision 33): how many sessions, what waits for the person, and the tab. */
    const researchSummary = () => {
      const sessions: Json[] = state()?.research?.sessions ?? []
      if (!sessions.length) return ""
      const waiting = sessions.filter((s) => s.state === "IN_REVIEW").length
      const paused = sessions.filter((s) => s.state === "PAUSED").length
      const parts = [`${sessions.length} session${sessions.length === 1 ? "" : "s"}`, waiting ? `${waiting} dossier${waiting === 1 ? "" : "s"} waiting for you` : "", paused ? `${paused} paused` : ""]
      return `Research: ${parts.filter(Boolean).join(" · ")} · e opens the Research tab`
    }

    /** The Research tab (RESEARCH.md §8.4, revision 33): every research session with its state and next step, and every
     *  dossier with its document status, with or without a feature. 1-9 open a session's page (its dossier and report are behind r there). */
    function ResearchListBody(props: { active: () => boolean }) {
      const sessions = (): Json[] => state()?.research?.sessions ?? []
      useKeyboard((key) => {
        if (!props.active()) return
        const n = Number(key.name)
        if (Number.isInteger(n) && n >= 1 && n <= sessions().length) show({ name: "research", data: { session: sessions()[n - 1].session_id } })
      })
      return (
        <box flexDirection="column" gap={1}>
          <text><b>Research</b><span style={{ fg: c.muted }}>{"  evidence first, decisions second · its own lifecycle, not a stage of a feature"}</span></text>
          <Show when={sessions().length} fallback={<text fg={c.muted}>No research yet. /dridh-research with a question starts a session; the Coordinator can also suggest one.</text>}>
            <For each={sessions()}>
              {(r: Json, i) => <ResearchLines session={r} number={i() + 1} />}
            </For>
          </Show>
          <text fg={c.muted}>{`${sessions().length ? `${sessions().length > 1 ? `1-${Math.min(9, sessions().length)} open` : "1 opens"} a session · ` : ""}/dridh-research starts research · /dridh-files lists every document`}</text>
        </box>
      )
    }

    /** One research session in the Research tab (RESEARCH.md §8.4): state with its reason in plain words, step, budget,
     *  what to do next, and only the controls the state allows. */
    function ResearchLines(props: { session: Json; number?: number }) {
      const r = () => props.session
      const colour = () => (r().state === "PAUSED" ? (["failed", "outcome_unknown"].includes(r().pause_reason) ? c.bad : c.warn) : r().running ? c.ok : c.muted)
      const hint = () => [...(r().controls ?? []), ...(r().state === "PAUSED" ? ["budget"] : [])].map((x: string) => `/dridh-research-${x}`).join(" · ")
      // One header line (from the UX review: the state was said three times): number, session, badge, then the revision
      // or the step. Below it only what applies: the plain explanation, one line of what is established, then detail.
      return (
        <box flexDirection="column">
          <text><span style={{ fg: c.accent }}>{props.number ? `${props.number}. ` : ""}</span><span style={{ fg: colour() }}>{`${r().running ? "●" : r().state === "PAUSED" ? "⏸" : "○"} Research ${r().session_id}`}</span>
            <span style={{ fg: colour() === c.muted ? c.text : colour() }}>{`  ${r().badge ?? r().shown_as}`}</span>
            <span style={{ fg: c.muted }}>{`${r().step_shown ? ` · ${r().step_shown}` : ""}${r().dossier?.stale ? " · stale" : ""}`}</span></text>
          <text fg={c.muted}>{`  ${String(r().question).slice(0, 80)}`}</text>
          <Show when={r().explanation}><text fg={colour()}>{`  ${r().explanation}`}</text></Show>
          <Show when={r().disclosure && ["BRIEFING", "OPEN", "PAUSED"].includes(r().state)}><text fg={c.muted}>{`  ${String(r().disclosure).slice(0, 160)}`}</text></Show>
          <Show when={r().overview}><text fg={c.muted}>{`  ${r().overview}`}</text></Show>
          <Show when={r().review?.headline}><text fg={r().review.reviewed && r().review.counts?.concerns ? c.warn : c.muted}>{`  Jev review (advice only): ${r().review.headline}`}</text></Show>
          <Show when={r().budget_shown?.text}><text fg={c.muted}>{`  ${r().budget_shown.text}`}</text></Show>
          <For each={r().warnings ?? []}>{(w: string) => <text fg={c.warn}>{`  ⚠ ${w}`}</text>}</For>
          <Show when={r().detail}><text fg={c.dim}>{`  details: ${String(r().detail).slice(0, 120)}`}</text></Show>
          <Show when={r().next}><text fg={c.accent}>{`  ${r().next}`}</text></Show>
          <Show when={hint()}><text fg={c.muted}>{`  ${hint()}`}</text></Show>
        </box>
      )
    }

    /** Open the dossier of the named session, or of the first one waiting for a decision. */
    function readResearch(raw?: string) {
      const wanted = String(raw ?? "").replace(/^\/?dridh-research-read\s*/, "").trim().toUpperCase()
      const sessions: Json[] = state()?.research?.sessions ?? []
      const target = wanted ? sessions.find((s) => s.session_id === wanted) : sessions.find((s) => s.state === "IN_REVIEW")
      if (!target) return ctx.ui.toast.show({ message: wanted ? `No research session ${wanted}.` : "No dossier is waiting for a decision.", variant: "info" })
      show({ name: "research", data: { session: target.session_id, reader: true } })
    }

    /** Stop, resume or close a research session. Stop is stored first, then OpenCode is asked to interrupt the turn. */
    /** Pause, resume or stop the feature's latest execution run, as research is paused and resumed. Pause and stop are
     *  records (the process driving the run interrupts its agents within seconds); resume drives the run again, here,
     *  as starting one does. Stop is final, so it asks first. */
    async function runControl(action: "pause" | "resume" | "stop") {
      const run: Json | undefined = (state()?.runs ?? []).at(-1)
      if (!run || !(run.controls ?? []).includes(action)) {
        return ctx.ui.toast.show({ message: run ? `The latest run is ${String(run.badge ?? run.status).toLowerCase()}: it cannot be ${action === "pause" ? "paused" : action === "resume" ? "resumed" : "stopped"} now.` : "This feature has no execution run.", variant: "warning" })
      }
      if (action === "resume") {  // inside OpenCode: the run is driven in the background, as the desktop app does
        try {
          quiet()
          await busyWith(`resuming run ${run.id.slice(0, 8)}`, () => dridhJson(["execute", "resume", run.id, "--background"], root(), 60_000, opencodeEnv()))
          await refresh()
          return ctx.ui.toast.show({ message: `Run ${run.id.slice(0, 8)} resumed: it continues where it stopped; agents edit only story worktrees.`, variant: "success" })
        } catch (e) {
          return ctx.ui.toast.show({ message: (e as Error).message, variant: "error" })
        }
      }
      if (action === "stop") {
        await keySettled()
        const ok = await dialogs.confirm({ title: `Stop run ${run.id.slice(0, 8)} for good?`, message: "It cannot be resumed. Its story branches, worktrees and history are kept. To continue later instead, pause it." })
        if (!ok) return
      }
      try {
        quiet()
        await busyWith(`${action === "pause" ? "pausing" : "stopping"} run ${run.id.slice(0, 8)}`, () => dridhJson(["execute", action, run.id], root()))
        await refresh()
        ctx.ui.toast.show({ message: action === "pause" ? `Run ${run.id.slice(0, 8)} paused. Its agents stop within seconds; /dridh-run-resume continues it.` : `Run ${run.id.slice(0, 8)} stopped.`, variant: "success" })
      } catch (e) {
        ctx.ui.toast.show({ message: (e as Error).message, variant: "error" })
      }
    }

    /** Pause, resume or stop post-approval automation for this feature. */
    async function automationControl(action: "pause" | "resume" | "stop") {
      const control: Json | undefined = state()?.automation_control
      if (!control || !(control.controls ?? []).includes(action)) {
        return ctx.ui.toast.show({ message: control ? `${control.badge}: it cannot be ${action === "pause" ? "paused" : action === "resume" ? "resumed" : "stopped"} now.` : "Automation is not on (manual mode).", variant: "warning" })
      }
      if (action === "stop") {
        await keySettled()
        const ok = await dialogs.confirm({ title: "Stop automation for this feature for good?", message: "Its active run stops too. History and approvals are kept; you continue the feature by hand. To hold it for now, pause it." })
        if (!ok) return
      }
      try {
        quiet()
        await busyWith(`${action === "pause" ? "pausing" : action === "resume" ? "resuming" : "stopping"} automation`, () => dridhJson(["automation", action, feature().slug], root()))
        await refresh()
        ctx.ui.toast.show({ message: `Automation ${action === "pause" ? "paused" : action === "resume" ? "resumed" : "stopped"} for ${feature().slug}.`, variant: "success" })
      } catch (e) {
        ctx.ui.toast.show({ message: (e as Error).message, variant: "error" })
      }
    }

    async function researchControl(action: "stop" | "resume" | "close", raw?: string) {
      const wanted = String(raw ?? "").replace(/^\/?dridh-research-\w+\s*/, "").trim().toUpperCase()
      const sessions: Json[] = state()?.research?.sessions ?? []
      const target = (wanted ? sessions.find((s) => s.session_id === wanted) : sessions.find((s) => (s.controls ?? []).includes(action)))
      if (!target) {
        ctx.ui.toast.show({ message: wanted ? `No open research session ${wanted}.` : `No research session can be ${action === "stop" ? "stopped" : action === "resume" ? "resumed" : "closed"} now.`, variant: "warning" })
        return
      }
      if (!(target.controls ?? []).includes(action)) {
        ctx.ui.toast.show({ message: `${target.session_id} is ${String(target.shown_as).toLowerCase()}: it cannot be ${action === "stop" ? "stopped" : action === "resume" ? "resumed" : "closed"}.`, variant: "warning" })
        return
      }
      if (action === "close") {
        const ok = await dialogs.confirm({ title: `Close ${target.session_id}?`, message: "It becomes read-only and cannot be resumed. Its evidence, findings and any dossier are kept.", label: { confirm: "Close it", cancel: "Keep it" } })
        if (!ok) return
      }
      try {
        quiet()
        await busyWith(`${action === "stop" ? "stopping" : action === "resume" ? "resuming" : "closing"} ${target.session_id}`,
          () => dridhJson(["research", action, target.session_id, ...(action === "close" ? ["--yes"] : [])], root()))
        if (action === "stop" && target.conversation) {
          try { await (ctx.client as any).session.interrupt({ sessionID: target.conversation }) } catch { /* the stored stop already refuses every research call */ }
        }
        await refresh()
        ctx.ui.toast.show({ message: `${target.session_id} ${action === "stop" ? "stopped" : action === "resume" ? "resumed" : "closed"}.`, variant: "success" })
      } catch (e) {
        ctx.ui.toast.show({ message: (e as Error).message, variant: "error" })
      }
    }

    /** Raise a session's limits: it keeps the budget it was created with, so this is how a paused one continues.
     *  A person's decision, typed on the terminal; then resume it. */
    async function researchBudget(raw?: string) {
      const words = String(raw ?? "").replace(/^\/?dridh-research-budget\s*/, "").trim().split(/\s+/)
      const wanted = (words[0] ?? "").toUpperCase()
      const sessions: Json[] = state()?.research?.sessions ?? []
      const target = wanted ? sessions.find((s) => s.session_id === wanted) : sessions.find((s) => s.state === "PAUSED")
      if (!target) return ctx.ui.toast.show({ message: "No paused research session to raise.", variant: "info" })
      if (inChat(`Raise ${target.session_id}'s budget`, ["research", "budget"])) return
      const current = Number(target.budget?.total_tokens?.limit ?? 0)
      const given = words[1]
      const value = given ?? (await dialogs.prompt({
        title: `Raise ${target.session_id}'s token limit`,
        description: `It keeps the ${current || "budget"} it was created with unless you raise it (never lowered): editing dridh.yaml does not change an existing session.`,
        value: String(current || ""), placeholder: "8000000" }))?.trim()
      if (!value || !/^[0-9]+$/.test(value) || Number(value) <= current) {
        return ctx.ui.toast.show({ message: "The new limit is a whole number above the current one.", variant: "warning" })
      }
      await onTerminal(`Raise ${target.session_id}'s budget`, [`Token limit ${current} -> ${value}`,
        "Only a person can raise it; it is recorded under your name. Resume the session afterwards."],
        ["research", "budget", target.session_id, "--max-total-tokens", value])
      await refresh()
    }

    /** Continue the same session: it resumes within budget and the Coordinator hands it back to the Researcher. */
    async function researchContinue(raw?: string) {
      const wanted = String(raw ?? "").replace(/^\/?dridh-research-continue\s*/, "").trim().toUpperCase()
      const sessions: Json[] = state()?.research?.sessions ?? []
      const target = wanted ? sessions.find((s) => s.session_id === wanted)
        : sessions.find((s) => s.continue_requested || s.state === "PAUSED" || s.state === "OPEN")
      if (!target) return ctx.ui.toast.show({ message: "No open research session to continue.", variant: "info" })
      if (inChat(`Continue ${target.session_id}`, ["research", "continue"])) return
      await onTerminal(`Continue ${target.session_id}`,
        [`${target.session_id} is ${target.state} (${target.shown_as}).`,
         "It resumes if it is paused and within its budget; the Coordinator then hands it back to the Researcher, the same session."],
        ["research", "continue", target.session_id])
      await refresh()
    }

    /** Before the first feature: where setup stands, the step in progress and the one thing to do next. */
    const SetupSteps = () => (
      <Show when={!error() && !unset() && state()?.setup} fallback={<text fg={c.muted}>{error() ?? (unset() ? "Type /dridh to set up Dridh here." : "")}</text>}>
        <box flexDirection="column" gap={1}>
          <text><b>Setup · step {indexingHere() ? Math.min(2, state().setup.total) : state().setup.step} of {state().setup.total}</b></text>
          <box flexDirection="column">
            <For each={state().setup.steps}>
              {(step: Json, i) => {
                const running = () => step.id === "index" && indexingHere()
                const mark = () => (running() ? "●" : MARK[step.state as keyof typeof MARK])
                const colour = () => (running() || step.state === "current" ? c.warn : step.state === "done" ? c.ok : c.muted)
                const detail = () => {
                  const job = indexingHere()
                  if (!running() || !job) return ""
                  return job.total ? ` · ${job.phase === "files" ? "files" : "embeddings"} ${job.done} of ${job.total}` : " · starting"
                }
                return <text><span style={{ fg: colour() }}>{` ${mark()} ${i() + 1}  `}</span>{step.label}<span style={{ fg: c.muted }}>{detail()}</span></text>
              }}
            </For>
          </box>
          <StatusBlock />
          <WorkingLine />
          <Show when={!indexingHere()}>
            <text fg={c.accent}>{state()?.human_action?.kind === "index" ? "Next: /dridh-index to index the code." : `Next: ${START_FEATURE}`}</text>
          </Show>
        </box>
      </Show>
    )

    // ------------------------------------------------------------------ views (used by the session panel and the full pages)

    /** The status row's detail (Jev, Search, Browse, Docker, Workspace): each reason, its fix and its action. */
    function StatusBody(props: { active: () => boolean; sessionID?: string }) {
      const payload = () => state()?.status
      // Decisions waiting for you: a button answers the chat form through OpenCode (the server's handler records it,
      // with its secret, outdated and replay checks), or the terminal command is named when there is no form API.
      const [decisions, setDecisions] = createSignal<Json[]>([])
      const [waitingForms, setWaitingForms] = createSignal<Json[]>([])
      const formApi = (ctx.data.session as unknown as { form?: { list?: Function; sync?: Function; reply?: Function } }).form
      const hasForms = Boolean(formApi && typeof formApi.list === "function" && typeof formApi.reply === "function")
      const loadDecisions = async () => {
        try {
          const listed = await dridhJson(["approvals", "pending"], root())
          setDecisions(listed.decisions ?? [])
          if (hasForms && props.sessionID) {
            await formApi!.sync?.(props.sessionID)
            setWaitingForms(formApi!.list(props.sessionID) ?? [])
          }
        } catch { /* the status page still shows the health */ }
      }
      void loadDecisions()
      const choices = () => decisions().flatMap((decision: Json) => (decision.answers ?? []).map((answer: Json) => ({ decision, answer })))
      const answer = async (decision: Json, value: string) => {
        const form = findForm(waitingForms(), { kind: decision.kind, subject: decision.subject, title: decision.title, question: decision.question,
          answers: decision.answers, revision: decision.revision, sha256: decision.sha256 })
        if (!form || !props.sessionID || !hasForms) {
          return ctx.ui.toast.show({ message: `Answer it on the terminal: dridh approvals pending lists the command for ${decision.subject}.`, variant: "info" })
        }
        try {
          await formApi!.reply({ sessionID: props.sessionID, formID: form.id, answer: { answer: [value] } })
          ctx.ui.toast.show({ message: `${decision.subject}: answered.`, variant: "success" })
          await loadDecisions()
          await refresh()
        } catch (e) { ctx.ui.toast.show({ message: (e as Error).message, variant: "error" }) }
      }
      useKeyboard((key) => {
        if (!props.active()) return
        const number = Number(key.name)
        const picked = Number.isInteger(number) && number >= 1 ? choices()[number - 1] : undefined
        if (picked) void answer(picked.decision, picked.answer.value)
      })
      const entries = () => statusEntries(payload())
      const runnable = () => firstAction(payload())
      const checked = (id: string) => checkedLine((payload()?.items ?? []).find((item: Json) => item.id === id))
      const act = async () => {
        const action = runnable()
        if (!action) return
        if (action.command[0] === "jev") return void chooseEvaluator()  // the evaluator dialog asks for a key or a setup properly
        if (action.command[0] === "workspace") {  // rebuild or move the workspace: a decision, typed on the real terminal like an approval
          const move = action.command[1] === "relocate"
          const code = await onTerminal(move ? "Move the workspace here" : "Rebuild the workspace", move
            ? ["Dridh checks this is the same project, backs the workspace up, then updates where it lives."]
            : ["Dridh backs the workspace up outside the project, moves the old one aside (never deletes it) and creates a fresh one."], move ? ["workspace", "relocate"] : ["workspace", "recreate"])
          if (code === 0) await refresh()
          return
        }
        if (action.command[0] === "searxng") {
          // first-run: starts Dridh's SearXNG if needed and asks one real search; its result is what the person sees.
          try {
            const result = await busyWith("preparing search", () => dridhJson(action.command, root(), 20 * 60_000))
            await refresh()
            ctx.ui.toast.show({ title: "Dridh", message: String(result?.detail ?? "Web search is prepared.").slice(0, 180),
              variant: result?.status === "ready" || result?.status === "checked" ? "success" : "warning" })
          } catch (e) { ctx.ui.toast.show({ message: (e as Error).message, variant: "error" }) }
        }
      }
      useKeyboard((key) => {
        if (props.active() && key.name === "enter") return void act()
      })
      return (
        <box flexDirection="column" gap={1}>
          <text fg={c.muted}>{statusRow(payload())}</text>
          <text fg={c.dim}>{(payload()?.legend ?? []).map((entry: Json) => `${entry.symbol} ${entry.meaning}`).join("   ")}</text>
          <text fg={c.dim}>{payload()?.rule ?? ""}</text>
          <For each={entries()}>{(item: Json) => (
            <box flexDirection="column">
              <text><span style={{ fg: statusColour(item.state) }}>{`${item.label} ${item.symbol}`}</span>
                <span style={{ fg: c.muted }}>{`  ${item.reason}`}</span></text>
              <Show when={item.id === "jev" && checked(item.id)}><text fg={c.muted}>{`    ${checked(item.id)}`}</text></Show>
              <For each={item.details ?? []}>{(line: string) => <text fg={c.dim}>{`    ${line}`}</text>}</For>
              <Show when={item.action}><text fg={c.accent}>{`    → ${item.action}${item.id === runnable()?.id ? " · enter runs it" : ""}`}</text></Show>
            </box>
          )}</For>
          <Show when={statusAttention(payload()).length}>
            <text fg={c.warn}>{`${statusAttention(payload()).length} item(s) need attention. Each action hands the decision to Dridh; nothing changes without you.`}</text>
          </Show>
          <Show when={!statusAttention(payload()).length}>
            <text fg={c.muted}>Nothing needs attention. Each action hands the decision to Dridh; nothing changes without you.</text>
          </Show>
          <Show when={decisions().length}>
            <text fg={c.heading}>Decisions waiting for you</text>
            <For each={decisions()}>{(decision: Json) => (
              <box flexDirection="column">
                <text>{`${decision.subject} · ${decision.title}`}</text>
                <text fg={c.muted}>{`  ${String(decision.question).slice(0, 140)}`}</text>
              </box>
            )}</For>
            <For each={choices()}>{(pick: Json, at: () => number) => (
              <text><span style={{ fg: c.accent }}>{`[${at() + 1}] `}</span>{`${pick.answer.label} (${pick.decision.subject})`}</text>
            )}</For>
            <text fg={c.dim}>{hasForms ? "A number answers it here (the same record path as the chat)." : "No form API on this server: answer it on the terminal."}</text>
          </Show>
        </box>
      )
    }

    /** The settings in force, read-only, from `dridh config show`: each value, its source and allowed range, grouped by
     *  section; e edits the file on the terminal (the panels never write it). */
    function ConfigBody(props: { active: () => boolean }) {
      const [data, setData] = createSignal<Json>()
      const [problem, setProblem] = createSignal<string>()
      const load = () => dridhJson(["config", "show"], root()).then((v: Json) => { setData(v); setProblem(undefined) })
        .catch((e) => setProblem((e as Error).message))
      void load()
      useKeyboard((key) => { if (props.active() && key.name === "e") void onTerminal("Change a setting", [], ["config", "edit"]) })  // says: in the chat
      const grouped = createMemo(() => {
        const out = new Map<string, Json[]>()
        for (const value of data()?.values ?? []) {
          const group = String(value.area ?? String(value.key).split(".")[0])
          out.set(group, [...(out.get(group) ?? []), value])
        }
        return [...out.entries()]
      })
      const shownSetting = (value: unknown): string => value === true ? "On" : value === false ? "Off" : value === null || value === undefined || value === ""
        ? "not set" : Array.isArray(value) ? (value.join(", ") || "none") : String(value)
      const range = (v: Json) => [v.minimum !== undefined ? `>= ${v.minimum}` : "", v.maximum !== undefined ? `<= ${v.maximum}` : "", v.enum ? `one of ${v.enum.join(", ")}` : ""].filter(Boolean).join(" ")
      return (
        <box flexDirection="column" gap={1}>
          <Show when={problem()}><text fg={c.bad}>{problem()}</text></Show>
          <For each={grouped()}>{(group: [string, Json[]]) => (
            <box flexDirection="column">
              <text fg={c.heading}>{group[0]}</text>
              <For each={group[1]}>{(v: Json) => (
                <box flexDirection="column">
                  <text><span style={{ fg: c.text }}>{`  ${String(v.name ?? v.key).slice(0, 40).padEnd(42)}`}</span>
                    <span style={{ fg: c.accent }}>{shownSetting(v.value).slice(0, 34).padEnd(36)}</span>
                    <span style={{ fg: v.source === "project" ? c.ok : v.source === "user" ? c.warn : c.muted }}>{v.source === "default" ? "default" : v.source === "user" ? "all your projects" : "this project"}</span></text>
                  <Show when={v.purpose}><text fg={c.dim}>{`    ${v.purpose}`}</text></Show>
                </box>
              )}</For>
            </box>
          )}</For>
          <text fg={c.muted}>{`Project file: ${data()?.project_file ?? "?"} · user file: ${data()?.user_file ?? "?"}`}</text>
          <text fg={c.muted}>Read-only here. To change one: /dridh-actions in the chat, then Change a setting (e says the same).</text>
        </box>
      )
    }

    function OverviewBody(props: { active: () => boolean; narrow?: boolean }) {
      useKeyboard((key) => {
        if (!props.active()) return
        if (key.name === "n") return void next()
        if (key.name === "c") return void checklist()
        if (key.name === "a") return void approveDocument()
        if (key.name === "m") return show({ name: "metrics" })
        if (key.name === "v") return show({ name: "coverage" })
        if (key.name === "e") return show({ name: "research" })  // the summary line's key, also where no tab bar is shown (a full page)
        const doc = { "1": "use_cases", "2": "design", "3": "plan" }[key.name as "1"]
        if (doc && state()?.documents?.[doc]) return show({ name: "document", data: { stage: doc } })
        if (key.name === "l") {
          const run = (state()?.runs ?? []).at(-1)
          if (run?.lots?.length) show({ name: "lot", data: { run: run.id, lot: run.lots.at(-1).ordinal } })
        }
      })
      return (
        <Show when={feature()} fallback={<SetupSteps />}>
          <Show when={state()?.reload_needed}><text fg={c.warn}>Dridh was updated, and this panel is still the old one: type /reload, or restart OpenCode.</text></Show>
          <box flexDirection={props.narrow ? "column" : "row"} gap={props.narrow ? 1 : 4} flexGrow={1}>
            <box flexDirection="column" width={props.narrow ? undefined : 30} flexShrink={0}>
              <text fg={c.muted}>STAGES</text>
              <Timeline />
            </box>
            <box flexDirection="column" flexGrow={1} gap={1}>
              {/* the sections scroll when they are taller than the screen; without it the layout squeezed each section and
                  dropped its last line unseen (OpenCode 2.2.6 cut the latest run's commands). The next step stays below. */}
              <scrollbox flexGrow={1} flexShrink={1} minHeight={0}>
                <box flexDirection="column" gap={1}>
                  <StatusBlock />
                  <box flexDirection="column">
                    <text fg={c.muted}>DOCUMENTS</text>
                    <For each={DOCS}>
                      {([n, key]) => {
                        const doc = () => state()?.documents?.[key]
                        return (
                          <Show when={doc()}>
                            <text><span style={{ fg: c.accent }}>{n}</span>{" " + doc().label.padEnd(18)}
                              <Show when={!props.narrow}><span style={{ fg: c.muted }}>{String(doc().document ?? "").split("/").at(-1).padEnd(25) + " "}</span></Show>
                              <span style={{ fg: reviewColour(doc()) }}>{reviewText(doc())}</span>
                              <Show when={doc().jev?.decision && !props.narrow}><span style={{ fg: c.muted }}>{` · Jev ${jevSays(doc().jev.decision)}`}</span></Show>
                            </text>
                          </Show>
                        )
                      }}
                    </For>
                  </box>
                  <Show when={(state()?.runs ?? []).length}>
                    <box flexDirection="column">
                      <text fg={c.muted}>EXECUTION RUNS</text>
                      <For each={state().runs}>
                        {(run: Json, i) => {
                          const latest = () => i() === state().runs.length - 1
                          const tone = () => (run.status === "COMPLETED" ? c.ok : run.status === "PAUSED" ? c.warn : run.status === "RUNNING" ? c.accent : c.muted)
                          return (
                            <box flexDirection="column">
                              <text>{`run ${run.id.slice(0, 8)}  `}<span style={{ fg: tone() }}>{String(run.badge ?? run.status).padEnd(16)}</span>
                                <span style={{ fg: c.muted }}>{run.lots.map((l: Json) => `lot ${l.ordinal} ${l.status.toLowerCase().replace("_", " ")}`).join(" · ")}</span>
                              </text>
                              {/* the latest run says what happened, what to do, and which commands apply (as research does) */}
                              <For each={latest() ? [
                                run.explanation ? { text: String(run.explanation).slice(0, 160), fg: tone() } : undefined,
                                run.next ? { text: String(run.next), fg: c.accent } : undefined,
                                (run.controls ?? []).length ? { text: run.controls.map((x: string) => `/dridh-run-${x}`).join(" · "), fg: c.muted } : undefined,
                              ].filter(Boolean) : []}>
                                {(line: Json) => <text fg={line.fg}>{`  ${line.text}`}</text>}
                              </For>
                            </box>
                          )
                        }}
                      </For>
                    </box>
                  </Show>
                  <Show when={state()?.automation_control}>
                    <box flexDirection="column">
                      <text fg={c.muted}>AUTOMATION</text>
                      <text fg={state().automation_control.state === "ACTIVE" ? c.ok : c.warn}>{state().automation_control.badge}<span style={{ fg: c.muted }}>{`  ${state().automation_control.explanation}`}</span></text>
                      <Show when={(state().automation_control.controls ?? []).length}><text fg={c.muted}>{`  ${state().automation_control.controls.map((x: string) => `/dridh-automation-${x}`).join(" · ")}`}</text></Show>
                    </box>
                  </Show>
                  <Show when={state()?.delivery}>
                    <box flexDirection="column">
                      <text fg={c.muted}>PULL REQUESTS</text>
                      <text>{`${state().delivery.merged} of ${state().delivery.pull_requests} merged`}
                        <span style={{ fg: c.muted }}>{state().delivery.merge_enabled ? (state().delivery.to_merge ? "   /dridh-merge merges them in order" : "") : "   merging is yours (delivery.merge: false)"}</span></text>
                    </box>
                  </Show>
                  <Show when={state()?.engineering?.delivery}>
                    <box flexDirection="column">
                      <text fg={c.muted}>ENGINEERING (feature-wide)</text>
                      <For each={blockingFirst(state().engineering.delivery.findings ?? [])}>
                        {(f: Json) => <text>{`${f.blocking ? "✗" : "•"} ${f.id} `}<span style={{ fg: f.blocking ? c.bad : c.warn }}>{String(f.rule)}</span><span style={{ fg: c.muted }}>{`  ${String(f.message).slice(0, 140)}`}</span></text>}
                      </For>
                      <text fg={c.muted}>{`${state().engineering.delivery.blocking} blocking · ${state().engineering.delivery.warnings} warnings · x in a story accepts a finding`}</text>
                      <text fg={c.muted}>{Object.entries(state().engineering.thresholds ?? {}).map(([k, v]: [string, Json]) => `${k} ${v.value} (${v.source})`).join(" · ")}</text>
                    </box>
                  </Show>
                  <Show when={state()?.automation && (state().automation.mode !== "manual" || state().automation.open > 0)}>
                    <box flexDirection="column">
                      <text fg={c.muted}>AUTOMATION</text>
                      <text fg={state().automation.qualified ? c.ok : c.warn}>{state().automation.summary}</text>
                      <For each={state().automation.notifications ?? []}>
                        {(n: Json) => <text>{`• ${n.title}`}<span style={{ fg: c.muted }}>{`  ${n.message}`.slice(0, 160)}</span></text>}
                      </For>
                      <Show when={(state().automation.decisions ?? []).length}>
                        <text fg={c.muted}>recent decisions</text>
                        <For each={state().automation.decisions}>
                          {(d: Json) => {
                            const who = d.actor === "HUMAN" ? `● ${String(d.by)}` : "🤖 Dridh"  // a person by name, or Dridh's own checks (the robot is two cells wide)
                            return <text><span style={{ fg: d.actor === "HUMAN" ? c.ok : c.accent }}>{(who.length > 22 ? who.slice(0, 21) + "…" : who).padEnd(23)}</span>{d.label}<span style={{ fg: c.muted }}>{`  ${d.subject}`.slice(0, 100)}</span></text>
                          }}
                        </For>
                      </Show>
                    </box>
                  </Show>
                  <Show when={(state()?.repositories ?? []).length}>
                    <box flexDirection="column">
                      <text fg={c.muted}>REPOSITORIES</text>
                      <For each={state().repositories}>
                        {(r: Json) => (
                          <text>{r.name.padEnd(18)}<span style={{ fg: r.state === "ready" ? c.ok : r.state === "missing" ? c.warn : c.bad }}>{(REPO_STATE[r.state] ?? r.state).padEnd(22)}</span>
                            <span style={{ fg: c.muted }}>{r.anchor ? "anchor, keeps the documents" : r.state === "missing" ? "/dridh-repo-clone" : `pull requests to ${r.base_branch}`}</span></text>
                        )}
                      </For>
                    </box>
                  </Show>
                  <Show when={state()?.jev}>{/* always: an evaluator that is not set up says so, and how to choose one */}
                    <box flexDirection="column">
                      <text fg={c.muted}>EVALUATOR (JEV)</text>
                      <Show when={!(state().jev.providers ?? []).some((p: Json) => p.base_url) && !state().jev.needs_choice}>
                        <text fg={c.muted}>{"See the Status row under the tabs (s): Jev, search, Browse, Docker and the workspace."}</text>
                      </Show>
                      <For each={state().jev.providers.filter((p: Json) => p.base_url)}>
                        {(p: Json) => (
                          <text>{`${p.priority}  `}{String(p.name).padEnd(14)}{String(p.model).slice(0, 26).padEnd(28)}
                            <span style={{ fg: p.unreachable ? c.bad : p.last === "HEALTHY" ? c.ok : p.key === "missing" ? c.warn : c.muted }}>{p.unreachable ? "not reachable" : p.last === "HEALTHY" ? "reachable" : p.key === "missing" ? "key missing" : "not used yet"}</span></text>
                        )}
                      </For>
                      <Show when={state().jev.needs_choice}><text fg={c.warn}>{`⚠ ${state().jev.reason} Choose another: /dridh-evaluator`}</text></Show>
                    </box>
                  </Show>
                  <Show when={state()?.coverage}>
                    <box flexDirection="column">
                      <text fg={c.muted}>COVERAGE</text>
                      <text>{state().coverage}<span style={{ fg: c.muted }}>{"   v every flow"}</span></text>
                    </box>
                  </Show>
                  <Show when={state()?.metrics}>
                    <box flexDirection="column">
                      <text fg={c.muted}>SO FAR</text>
                      <text>{state().metrics}<span style={{ fg: c.muted }}>{"   m all metrics"}</span></text>
                    </box>
                  </Show>
                  <Show when={state()?.code_index?.search_degraded}>
                    <box flexDirection="column">
                      <text fg={c.muted}>CODE SEARCH</text>
                      <text fg={c.warn}>degraded: words only, no search model<span style={{ fg: c.muted }}>{"   dridh doctor says how to install it"}</span></text>
                    </box>
                  </Show>
                  <Show when={state()?.models}>
                    <box flexDirection="column">
                      <text fg={c.muted}>MODELS</text>
                      <text>{String(state().models).replace(/^Models: /, "")}<span style={{ fg: c.muted }}>{"   m per agent"}</span></text>
                    </box>
                  </Show>
                  <Show when={feature().blockers?.length && feature().stage !== "COMPLETED"}>
                    <box flexDirection="column">
                      <text fg={c.muted}>BLOCKERS</text>
                      <For each={feature().blockers}>{(b: string) => <text fg={c.bad}>• {b}</text>}</For>
                    </box>
                  </Show>
                </box>
              </scrollbox>
              <box flexDirection="column" flexShrink={0} border borderColor={action() ? c.warn : c.border} paddingLeft={1} paddingRight={1}>
                <Show when={action()} fallback={<text fg={c.ok}>Nothing needs you right now{feature().stage === "COMPLETED" ? ": the feature is complete." : "."}</text>}>
                  <text fg={c.warn}><b>Next:</b><span style={{ fg: c.text }}>{" " + action().text}</span></text>
                  <text fg={c.muted}>n do it now · c checklist · a approve · l latest lot</text>
                </Show>
              </box>
              <WorkingLine />
            </box>
          </box>
        </Show>
      )
    }

    function ChecklistBody(props: { stage?: string; active: () => boolean }) {
      const key = () => props.stage || openReviewKey() || action()?.stage_key
      const doc = () => (key() ? state()?.documents?.[key()!] : undefined)
      const items = () => doc()?.review?.items ?? []
      const [cursor, setCursor] = createSignal(0)
      const [busyItem, setBusyItem] = createSignal<string>()
      const openIfNeeded = async () => {
        if (doc() && !doc().review && key() === "plan") {
          try { quiet(); await busyWith("opening the review", () => dridhJson(["planner", "review", doc().session_id], root())); await refresh() } catch (e) { ctx.ui.toast.show({ message: (e as Error).message, variant: "error" }) }
        }
      }
      void openIfNeeded()
      const toggle = async () => {
        const it = items()[cursor()]
        if (!it || busyItem()) return
        setBusyItem(it.item)
        try {
          quiet()
          await busyWith("updating the checklist", () => dridhJson(["reviews", "checklist", doc().review.id, it.item, it.checked ? "--unchecked" : "--checked"], root()))
          await refresh()
        } catch (e) { ctx.ui.toast.show({ message: (e as Error).message, variant: "error" }) } finally { setBusyItem(undefined) }
      }
      useKeyboard((k) => {
        if (!props.active()) return
        if (k.name === "down" || k.name === "j") return setCursor((i) => Math.min(i + 1, Math.max(0, items().length - 1)))
        if (k.name === "up" || k.name === "k") return setCursor((i) => Math.max(i - 1, 0))
        if (k.name === "space" || k.name === "x") return void toggle()
        if (k.name === "a") return void approveDocument(key())
        if (k.name === "d" && key()) return show({ name: "document", data: { stage: key() } })
      })
      return (
        <Show when={doc()?.review} fallback={<text fg={c.muted}>{doc() ? "Opening the review…" : "No review is open for this feature."}</text>}>
          <box flexDirection="column" gap={1} flexGrow={1}>
            <text><b>{doc().label} checklist</b><span style={{ fg: c.muted }}>{`  ${doc().review.ticked}/${doc().review.total} ticked · ${String(doc().document ?? "").split("/").at(-1)}`}</span></text>
            <box flexDirection="column">
              <For each={items()}>
                {(it: Json, i) => (
                  <box flexDirection="row" gap={1}>
                    <text fg={i() === cursor() ? c.accent : c.muted} flexShrink={0}>{i() === cursor() ? "▸" : " "}</text>
                    <text fg={it.checked ? c.ok : c.text} flexShrink={0}>{busyItem() === it.item ? "[…]" : it.checked ? "[x]" : "[ ]"}</text>
                    <text fg={i() === cursor() ? c.text : it.checked ? c.muted : c.text}>{it.item}</text>
                  </box>
                )}
              </For>
            </box>
            <Show when={items()[cursor()]?.checked}>
              <text fg={c.muted}>{`ticked by ${String(items()[cursor()].checked_by ?? "").replace(/^cli:/, "")}`}</text>
            </Show>
            <text fg={c.muted}>j/k move · space tick/untick · d read the document · a approve when all are ticked</text>
          </box>
        </Show>
      )
    }

    function DocumentBody(props: { stage: string; active: () => boolean; width: () => number; fullscreen?: () => void }) {
      const [view, setView] = createSignal<Json>(undefined)
      const [problem, setProblem] = createSignal<string>()
      let scroll: Json
      const [raw, setRaw] = createSignal(false)
      const [rendered, setRendered] = createSignal<Seg[][]>()
      const [renderNote, setRenderNote] = createSignal("raw source")
      const outline = () => props.width() >= 120
      const textWidth = () => Math.max(40, props.width() - (outline() ? 44 : 6))
      whenWidthSettles(textWidth, (width) => {
        dridhJson(["ui", "document", props.stage, ...drawingRoom(width)], root()).then(setView).catch((e) => setProblem((e as Error).message))
      })
      createEffect(() => {
        const v = view()
        const width = textWidth()
        if (!v) return
        runGlow(v.display ?? v.text, width, ctx.themeMode)
          .then((out) => { setRendered(parseAnsi(out)); setRenderNote("rendered by glow") })
          .catch(() => setRenderNote("raw source (glow not found)"))
      })
      const lines = createMemo(() => String(view()?.text ?? "").split("\n")) // raw: the document exactly as stored, Mermaid source included
      const showRendered = () => !raw() && rendered() !== undefined
      const plain = (line: Seg[]) => line.map((seg) => seg.text).join("")
      const [section, setSection] = createSignal(0)
      const jump = (heading: Json) => {
        if (!scroll) return
        if (!showRendered()) return scroll.scrollTo(Math.max(0, heading.line - 1))
        const at = rendered()!.findIndex((line) => plain(line).includes(heading.title))
        if (at >= 0) scroll.scrollTo(at)
      }
      useKeyboard((key) => {
        if (!props.active() || !scroll) return
        if (key.name === "down" || key.name === "j") return scroll.scrollBy(1)
        if (key.name === "up" || key.name === "k") return scroll.scrollBy(-1)
        if (key.name === "pagedown" || key.name === "space") return scroll.scrollBy(20)
        if (key.name === "pageup") return scroll.scrollBy(-20)
        const sections = view()?.sections ?? []
        if ((key.name === "]" || key.name === "tab") && sections.length) { const i = Math.min(section() + 1, sections.length - 1); setSection(i); return jump(sections[i]) }
        if (key.name === "[" && sections.length) { const i = Math.max(section() - 1, 0); setSection(i); return jump(sections[i]) }
        if (key.name === "r") return setRaw((v) => !v)
        if ((key.name === "f" || key.name === "g") && props.fullscreen) return props.fullscreen()
        if (key.name === "c") return show({ name: "checklist", data: { stage: props.stage } })
        if (key.name === "a") return void approveDocument(props.stage)
      })
      return (
        <Show when={view()} fallback={<text fg={problem() ? c.bad : c.muted}>{problem() ?? "Loading…"}</text>}>
          <box flexDirection="column" flexGrow={1}>
            <box flexDirection="row" justifyContent="space-between" flexShrink={0}>
              <text><b>{view().label}</b>{"  " + String(view().path).split("/").at(-1) + " "}<span style={{ fg: c.muted }}>{view().sha256 ? `· sha ${view().sha256.slice(0, 8)} ` : ""}</span><span style={{ fg: view().stale ? c.bad : c.muted }}>{view().stale ? "· changed after approval" : `· ${view().status.toLowerCase().replace(/_/g, " ")}`}</span></text>
              <text fg={c.muted}>{showRendered() ? "glow" : raw() ? "raw source" : renderNote()}</text>
            </box>
            <box flexDirection="row" flexGrow={1} gap={2}>
              <Show when={outline()}>
                <box flexDirection="column" width={38} flexShrink={0}>
                  <text fg={c.muted}>OUTLINE</text>
                  <For each={(view().sections ?? []).filter((s: Json) => s.level <= 2).slice(0, 18)}>
                    {(s: Json) => <text fg={view().sections[section()]?.line === s.line ? c.accent : c.text}>{s.level === 2 ? "  " : ""}{s.title.slice(0, 34)}</text>}
                  </For>
                  <text> </text>
                  <text fg={c.muted}>VALIDATION</text>
                  <text fg={view().validation.ok ? c.ok : view().validation.ok === false ? c.bad : c.warn}>
                    {view().validation.ok ? "passes" : `${view().validation.errors.length} error(s)`}<span style={{ fg: c.muted }}>{` · ${view().validation.warnings.length} warning(s)`}</span>
                  </text>
                  <Show when={view().jev}>
                    <text fg={c.muted}>JEV (advisory)</text>
                    <text>{jevSays(view().jev.decision)}<span style={{ fg: c.muted }}>{` · ${String(view().jev.detail ?? "").slice(0, 26)}`}</span></text>
                  </Show>
                  <Show when={view().concerns.length}>
                    <text fg={c.muted}>CONCERNS ({view().concerns.length})</text>
                    <For each={view().concerns.slice(0, 3)}>{(x: string) => <text fg={c.warn}>• {x.slice(0, 34)}…</text>}</For>
                  </Show>
                  <Show when={view().diagrams?.drawn || view().diagrams?.source_only}>
                    <text fg={c.muted}>DIAGRAMS</text>
                    <text>{view().diagrams.drawn} drawn as text<span style={{ fg: c.muted }}>{view().diagrams.source_only ? ` · ${view().diagrams.source_only} shown as source` : ""}</span></text>
                  </Show>
                  <Show when={view().review}>
                    <text fg={c.muted}>REVIEW</text>
                    <text fg={view().review.status === "APPROVED" ? c.ok : c.warn}>{view().review.status.toLowerCase()} · {view().review.ticked}/{view().review.total}</text>
                  </Show>
                </box>
              </Show>
              <scrollbox ref={(r: Json) => (scroll = r)} flexGrow={1} border borderColor={c.border} paddingLeft={1}>
                <box flexDirection="column">
                  <Show when={showRendered()} fallback={<For each={lines()}>{(line: string) => <text fg={/^#{1,3}\s/.test(line) ? c.heading : c.text}>{line || " "}</text>}</For>}>
                    <For each={rendered()}>
                      {(line: Seg[]) => (
                        <text>
                          <Show when={line.length} fallback={" "}>
                            {/* spans are styled through `style`, as OpenCode's own are; TextAttributes bits: bold 1, italic 4, underline 8 */}
                            <For each={line}>{(seg: Seg) => <span style={{ fg: seg.fg, bg: seg.bg, attributes: (seg.bold ? 1 : 0) | (seg.italic ? 4 : 0) | (seg.underline ? 8 : 0) }}>{seg.text}</span>}</For>
                          </Show>
                        </text>
                      )}
                    </For>
                  </Show>
                </box>
              </scrollbox>
            </box>
            <text fg={c.muted} flexShrink={0}>{`j/k scroll · ]/[ section · r ${raw() ? "rendered" : "raw"}${props.fullscreen ? " · f full screen" : ""} · c checklist · a approve`}</text>
          </box>
        </Show>
      )
    }

    function LotBody(props: { run: string; lot: number; active: () => boolean; narrow?: boolean }) {
      const [view, setView] = createSignal<Json>(undefined)
      const [problem, setProblem] = createSignal<string>()
      const [index, setIndex] = createSignal(0)
      const load = () => dridhJson(["ui", "lot", props.run, String(props.lot)], root()).then(setView).catch((e) => setProblem((e as Error).message))
      void load()
      let scroll: Json
      const story = () => view()?.stories?.[index()]
      const awaiting = () => view()?.lot?.status === "AWAITING_REVIEW" && view()?.run?.status === "PAUSED"
      // Accept one blocking finding: the panel collects the fields and hands over to the CLI's typed confirmation.
      // The panel never records the decision itself, and the Executor can never accept anything.
      const acceptFinding = async () => {
        const findings = (story()?.engineering?.groups?.enforced ?? []).flatMap((item: Json) => item.findings ?? [])
          .map(String).filter((text: string) => /^ENG-[0-9a-f]{10}\b/.test(text))
        if (!findings.length) {
          return ctx.ui.toast.show({ title: "Dridh", message: "No blocking finding is recorded for this story.", variant: "default" })
        }
        if (inChat(`Accept ${findings[0].slice(0, 14)}`, ["quality", "accept"])) return
        const id = findings[0].slice(0, 14)
        const reviewer = (await dialogs.prompt({ title: `Accept ${id}: reviewer`, description: "Recorded as attribution, not an authenticated identity.", placeholder: "Your name", value: settings.reviewer }))?.trim()
        if (!reviewer) return
        const reason = (await dialogs.prompt({ title: `Accept ${id}: reason`, description: "Why it is accepted; it shows on the finding, with your name and the expiry." }))?.trim()
        if (!reason) return
        const scope = await dialogs.select<string>({ title: `Accept ${id}: scope`, options: [
          { title: "feature", value: "feature", description: "Any story of the feature" },
          { title: "story", value: "story", description: "This story only" }] })
        if (!scope) return
        const expires = (await dialogs.prompt({ title: `Accept ${id}: expiry`, description: "A date (YYYY-MM-DD). After it, the finding fails again.", placeholder: "2027-01-31" }))?.trim()
        if (!expires) return
        await onTerminal(`Accept ${id}`, [`Finding: ${findings[0].slice(0, 220)}`, `Scope ${scope} · expires ${expires}`, `Reason: ${reason}`],
          ["quality", "accept", id, "--reviewer", reviewer, "--reason", reason, "--scope", scope, "--expires", expires])
        await load()  // the card shows the exception once Dridh recorded it
      }
      useKeyboard((key) => {
        if (!props.active()) return
        const lots = (state()?.runs ?? []).find((r: Json) => r.id === props.run)?.lots ?? []
        const at = lots.findIndex((l: Json) => l.ordinal === props.lot)
        if ((key.name === "]" && at < lots.length - 1) || (key.name === "[" && at > 0)) {
          return show({ name: "lot", data: { run: props.run, lot: lots[at + (key.name === "]" ? 1 : -1)].ordinal } })
        }
        if (key.name === "tab") return setIndex((i) => (i + 1) % Math.max(1, view()?.stories?.length ?? 1))
        if (scroll && (key.name === "down" || key.name === "j")) return scroll.scrollBy(1)
        if (scroll && (key.name === "up" || key.name === "k")) return scroll.scrollBy(-1)
        if (scroll && (key.name === "pagedown" || key.name === "space")) return scroll.scrollBy(20)
        if (scroll && key.name === "pageup") return scroll.scrollBy(-20)
        if (awaiting() && key.name === "a") return void lotVerdict(props.run, props.lot, "approved").then(load)
        if (awaiting() && key.name === "w") return void lotVerdict(props.run, props.lot, "rework").then(load)
        if (key.name === "x") return void acceptFinding()
      })
      const diffColour = (line: string) => line.startsWith("+++") || line.startsWith("---") ? c.muted : line.startsWith("+") ? c.add : line.startsWith("-") ? c.del : line.startsWith("@@") ? c.accent : c.text
      const Evidence = () => (
        <Show when={story()}>
          <text fg={c.muted}>STORY {story().story_id}</text>
          <text>attempt {story().attempts} · {String(story().kind ?? "").toLowerCase()} · commit <span style={{ fg: c.accent }}>{String(story().commit ?? "–").slice(0, 8)}</span></text>
          <text>tests <span style={{ fg: story().tests.exit_code === 0 ? c.ok : c.bad }}>{story().tests.exit_code === 0 ? "passed" : story().tests.exit_code == null ? "not run" : `exit ${story().tests.exit_code}`}</span>
            {" · new mocks "}<span style={{ fg: story().new_mocks.length ? c.bad : c.ok }}>{String(story().new_mocks.length)}</span>{` · files ${story().changed_files.length}`}</text>
          <Show when={story().findings.length}><text fg={c.warn}>findings {story().findings.length}</text></Show>
          <Show when={story().summary}><text fg={c.muted}>{String(story().summary).slice(0, 200)}</text></Show>
          <Show when={story().reuse}>{(reuse: () => Json) => (
            <text>reuse <span style={{ fg: reuse().decision === "create" && reuse().symbol ? c.warn : c.accent }}>{String(reuse().decision)}</span>
              {reuse().symbol ? ` · ${String(reuse().symbol).slice(0, 60)}${reuse().location ? ` at ${String(reuse().location).slice(0, 60)}` : ""}` : ""}
              {reuse().reason ? <span style={{ fg: c.muted }}>{` · ${String(reuse().reason).slice(0, 100)}`}</span> : null}</text>
          )}</Show>
          <Show when={story().engineering?.defined}>
            <For each={[...GROUP_ORDER]}>{(group: string) => (
              <>
                <text fg={c.muted}>{groupSummary({ [group]: story().engineering.counts[group] ?? "" })}</text>
                <For each={story().engineering.groups[group]}>{(item: Json) => (
                  <>
                    <text>{`  ${item.check} `}<span style={{ fg: item.state === "failed" ? c.bad : item.state === "warning" ? c.warn : item.state === "passed" ? c.ok : c.muted }}>{checkLabel(String(item.state))}</span>{item.reason ? <span style={{ fg: c.muted }}>{` · ${String(item.reason).slice(0, 110)}`}</span> : null}</text>
                    <For each={shownFindings(item.findings ?? []).shown}>{(finding: string) => <text fg={c.muted}>{`    ${String(finding).slice(0, 130)}`}</text>}</For>
                    <Show when={shownFindings(item.findings ?? []).more}>{(more: () => number) => <text fg={c.muted}>{`    ${more()} more in the detail`}</text>}</Show>
                    <For each={item.accepted ?? []}>{(a: Json) => <text fg={c.ok}>{`    ${a.id} ${String(a.line).slice(0, 110)}`}</text>}</For>
                  </>
                )}</For>
              </>
            )}</For>
          </Show>
          <Show when={story().engineering && !story().engineering.defined}><text fg={c.muted}>{emptyState({ defined: false })}</text></Show>
          <Show when={story().engineering_rules?.defined}>
            <text fg={c.muted}>rules: {`layer ${story().engineering_rules.layer ?? "?"} · context ${story().engineering_rules.context ?? "?"}`}
              {` · allowed ${story().engineering_rules.allowed.length} · forbidden ${story().engineering_rules.forbidden.length}`}</text>
            <text fg={c.muted}>{Object.entries(story().engineering_rules.thresholds ?? {}).map(([k, v]: [string, Json]) => `${k} ${v.value} (${v.source})`).join(" · ")}</text>
          </Show>
        </Show>
      )
      return (
        <Show when={view()} fallback={<text fg={problem() ? c.bad : c.muted}>{problem() ?? "Loading…"}</text>}>
          <box flexDirection="column" flexGrow={1}>
            <box flexDirection="row" justifyContent="space-between" flexShrink={0}>
              <text><b>{`Run ${view().run.id.slice(0, 8)} · lot ${view().lot.ordinal} ${view().lot.kind.toLowerCase()}`}</b><span style={{ fg: c.muted }}>{" · " + view().stories.map((s: Json) => s.story_id).join(", ")}</span></text>
              <text fg={awaiting() ? c.warn : view().lot.status === "APPROVED" ? c.ok : c.muted}>{awaiting() ? "awaits your verdict" : view().lot.status.toLowerCase().replace("_", " ")}</text>
            </box>
            <box flexDirection={props.narrow ? "column" : "row"} flexGrow={1} gap={props.narrow ? 0 : 2}>
              <box flexDirection="column" width={props.narrow ? undefined : 44} flexShrink={0}>
                <For each={view().stories}>
                  {(s: Json, i) => <text fg={i() === index() ? c.accent : c.text}>{i() === index() ? "▸" : " "} {s.story_id} <Show when={s.repository}><span style={{ fg: c.muted }}>{`${s.repository} `}</span></Show><span style={{ fg: s.status === "PASSED" ? c.ok : c.warn }}>{String(s.status ?? "–").toLowerCase()}</span></text>}
                </For>
                <Evidence />
              </box>
              <scrollbox ref={(r: Json) => (scroll = r)} flexGrow={1} border borderColor={c.border} paddingLeft={1}>
                <box flexDirection="column">
                  <For each={String(story()?.diff || "No commit recorded for this story.").split("\n")}>{(line: string) => <text fg={diffColour(line)}>{line || " "}</text>}</For>
                </box>
              </scrollbox>
            </box>
            <box flexDirection="row" justifyContent="space-between" flexShrink={0}>
              <text fg={c.muted}>tab story · ]/[ lot · j/k scroll · x accept finding</text>
              <Show when={awaiting()} fallback={<text fg={c.muted}>no verdict needed</text>}>
                <text><span style={{ fg: c.text }}>{"w rework…   "}</span><span style={{ fg: c.accent }}><b>a approve lot…</b></span></text>
              </Show>
            </box>
          </box>
        </Show>
      )
    }

    // ------------------------------------------------------------------ sidebar and status line

    /** One clickable sidebar line: a mouse click or the named command does the same thing. */
    const Action = (props: { label: string; hint: string; run: () => void; colour?: string }) => (
      <box flexDirection="row" justifyContent="space-between" onMouseUp={() => props.run()}>
        <text fg={props.colour ?? c.text}>{"› " + props.label}</text>
        <text fg={c.muted}>{props.hint}</text>
      </box>
    )

    ctx.ui.slot({
      append: "sidebar.content",
      render: () => (
        <Show when={feature()}>
          <box flexDirection="column" paddingTop={1} gap={1}>
            <box flexDirection="column">
              <text fg={c.accent}><b>DRIDH</b><span style={{ fg: c.muted }}>{state().mode === "existing" ? "  existing codebase" : "  new codebase"}</span></text>
              <text><b>{feature().name}</b></text>
              <text fg={c.muted}>{feature().stage_label}{feature().status === "BLOCKED" ? " · blocked" : ""}</text>
            </box>
            <box flexDirection="column">
              <text fg={c.muted}>{`STAGE ${Math.max(1, (state()?.timeline ?? []).findIndex((s: Json) => s.state === "current") + 1 || (state()?.timeline ?? []).length)} OF ${(state()?.timeline ?? []).length}`}</text>
              <text>
                <For each={state()?.timeline ?? []}>{(step: Json) => <span style={{ fg: step.state === "current" ? c.warn : step.state === "done" ? c.ok : c.muted }}>{MARK[step.state as keyof typeof MARK]}</span>}</For>
              </text>
            </box>
            <box flexDirection="column">
              <text fg={c.muted}>DOCUMENTS</text>
              <For each={DOCS}>
                {([, key]) => {
                  const doc = () => state()?.documents?.[key]
                  return (
                    <Show when={doc()}>
                      <box flexDirection="row" justifyContent="space-between" onMouseUp={() => show({ name: "document", data: { stage: key } })}>
                        <text>{doc().label}</text>
                        <text fg={reviewColour(doc())}>{doc().stale ? "changed" : doc().review?.status === "APPROVED" ? "✓" : doc().review ? `${doc().review.ticked}/${doc().review.total}` : "–"}</text>
                      </box>
                    </Show>
                  )
                }}
              </For>
            </box>
            <Show when={openReviewKey()}>
              {(() => {
                const doc = () => state().documents[openReviewKey()!]
                return (
                  <box flexDirection="column">
                    <text fg={c.muted}>{`CHECKLIST · ${doc().label.toUpperCase()} ${doc().review.ticked}/${doc().review.total}`}</text>
                    <For each={doc().review.items.slice(0, 12)}>
                      {(it: Json) => <text fg={it.checked ? c.muted : c.text}><span style={{ fg: it.checked ? c.ok : c.warn }}>{it.checked ? "✓ " : "○ "}</span>{it.item.length > 34 ? it.item.slice(0, 33) + "…" : it.item}</text>}
                    </For>
                  </box>
                )
              })()}
            </Show>
            <Show when={action()}>
              <box flexDirection="column">
                <text fg={action().kind === "stale" ? c.bad : c.warn}><b>Next</b></text>
                <text>{action().text}</text>
              </box>
            </Show>
            <box flexDirection="column">
              <text fg={c.muted}>ACTIONS</text>
              <Show when={action() && !["wait", "stale"].includes(action().kind)}><Action label="Do the next step" hint="/dridh-next" colour={c.warn} run={() => void next()} /></Show>
              <Action label="Overview" hint="/dridh" run={() => show({ name: "overview" })} />
              <Show when={openReviewKey()}><Action label="Checklist" hint="" run={() => show({ name: "checklist" })} /></Show>
              <Action label="Read a document" hint="" run={() => show({ name: "document", data: { stage: openReviewKey() ?? action()?.stage_key ?? "design" } })} />
              <Show when={(state()?.runs ?? []).length}><Action label="Execution lots" hint="" run={() => openLot()} /></Show>
            </box>
          </box>
        </Show>
      ),
    })

    /** The status line before the first feature: setup step, indexing progress and the next action, shortest first. */
    const setupLine = (sessionID?: string) => {
      const setup = state()?.setup
      const job = indexingHere()
      const sessions: any[] = state()?.research?.sessions ?? []
      const underWay = sessions.find((item) => ["OPEN", "BRIEFING", "PAUSED"].includes(item.state))
      const step = underWay ? underWay.session_id : setup ? `setup ${job ? Math.min(2, setup.total) : setup.step}/${setup.total}` : "ready"
      if (job) {
        const what = job.phase === "files" ? "indexing" : "embedding"
        const count = job.total ? ` ${job.done}/${job.total}` : ""
        return `${spin()}dridh · ${step} · ${what}${count}${job.phase === "files" && job.total ? " files" : ""}`
      }
      if (working()) return `${spin()}dridh · ${step} · ${working()}`
      if (state()?.human_action?.kind === "index") return `dridh · ${step} · /dridh-index to index the code`
      if (underWay) {
        const changing = underWay.state === "BRIEFING" && underWay.brief?.decision?.decision === "CHANGES_ASKED" && underWay.brief.decision.revision === underWay.brief.revision
        return `dridh · ${step} · ${underWay.state === "BRIEFING" ? (changing ? "the plan is being changed" : underWay.brief ? "the plan waits for you in the chat" : "the plan is being written")
          : underWay.state === "PAUSED" ? "paused" : underWay.running ? "research under way"
          : underWay.continue_requested ? "waiting for the Coordinator to continue" : "nobody is working on it; /dridh-actions continues it"}`
      }
      const agent = sessionID ? (ctx.data.session.get(sessionID) as { agent?: string } | undefined)?.agent : undefined
      return `dridh · ${step} · ${agent === "dridh/coordinator" ? "describe a feature, or ask for research" : "Shift+Tab: Dridh/Coordinator, for a feature or research"}`
    }
    const statusLine = (short = false, sessionID?: string) => (
      <Show when={feature()} fallback={
        <Show when={!error()} fallback={<text fg={c.bad}>dridh · {error()!.slice(0, 72)}</text>}>
          <Show when={unset()} fallback={<Show when={state()} fallback={<Show when={working()}><text fg={c.muted}>{spin()}dridh · {working()}</text></Show>}><text fg={c.muted}>{setupLine(sessionID)}</text></Show>}>
            <text fg={c.muted}>{working() ? `${spin()}dridh · ${working()}` : short ? "dridh · not set up · /dridh, or ask Dridh/Coordinator" : "dridh · not set up · type /dridh, or select Dridh/Coordinator and say anything"}</text>
          </Show>
        </Show>}>
        <text fg={c.accent}>{spin()}dridh <span style={{ fg: c.muted }}>·</span> {feature().slug} <span style={{ fg: c.muted }}>·</span> {feature().stage_label}
          <Show when={panelWork()} fallback={<Show when={doing()}><span style={{ fg: state().now.kind === "needs_you" ? c.warn : c.muted }}>{state().now.kind === "needs_you" ? (short ? " · ⚑ needs you" : ` · ⚑ ${doing()}`) : ` · ${doing()}`}</span></Show>}>
            <span style={{ fg: c.muted }}>{` · ${panelWork()}`}</span>
          </Show>
        </text>
      </Show>
    )
    ctx.ui.slot({ append: "home.footer.status", render: () => statusLine() })
    ctx.ui.slot({ append: "prompt.footer.status", render: (input) => <Show when={input.sessionID}>{statusLine(true, input.sessionID)}</Show> })

    // ------------------------------------------------------------------ metrics (observability)

    /** The observability report as tables: features, execution, model usage and cost, reviews and deviations, system.
     *  The rows are laid out by Python (`dridh ui metrics`), so the panel and `dridh observe` always agree. */
    function MetricsBody(props: { active: () => boolean }) {
      const [view, setView] = createSignal<Json>(undefined)
      const [problem, setProblem] = createSignal<string>()
      const load = () => busyWith("reading metrics", () => dridhJson(["ui", "metrics"], root())).then((v) => { setView(v); setProblem(undefined) })
        .catch((e) => setProblem((e as Error).message))
      void load()
      let scroll: Json
      useKeyboard((key) => {
        if (!props.active()) return
        if (key.name === "r") return void load()
        if (scroll && (key.name === "down" || key.name === "j")) return scroll.scrollBy(1)
        if (scroll && (key.name === "up" || key.name === "k")) return scroll.scrollBy(-1)
        if (scroll && (key.name === "pagedown" || key.name === "space")) return scroll.scrollBy(20)
        if (scroll && key.name === "pageup") return scroll.scrollBy(-20)
      })
      return (
        <Show when={view()} fallback={<text fg={problem() ? c.bad : c.muted}>{problem() ?? "Loading…"}</text>}>
          <box flexDirection="column" flexGrow={1}>
            <Show when={view().summary}><text><b>{view().summary}</b></text></Show>
            <scrollbox ref={(r: Json) => (scroll = r)} flexGrow={1}>
              <box flexDirection="column" gap={1}>
                <For each={view().tables}>
                  {(table: Json) => (
                    <box flexDirection="column">
                      <text fg={c.accent}><b>{table.title}</b></text>
                      <For each={table.lines}>{(line: string, i) => <text fg={i() < 2 ? c.muted : c.text}>{line || " "}</text>}</For>
                      <Show when={table.note}><text fg={c.muted}>{table.note}</text></Show>
                    </box>
                  )}
                </For>
              </box>
            </scrollbox>
            <text fg={c.muted}>j/k scroll · r refresh · same report: dridh observe</text>
          </box>
        </Show>
      )
    }

    // ------------------------------------------------------------------ coverage (the completion matrix)

    /** Every approved flow with its story, state, proof or deviation and code, grouped by use case (`dridh ui coverage`).
     *  j/k selects a flow and shows its detail; a deviation that awaits a decision is approved on the real terminal. */
    function CoverageBody(props: { active: () => boolean; narrow?: boolean }) {
      const [view, setView] = createSignal<Json>(undefined)
      const [problem, setProblem] = createSignal<string>()
      const [index, setIndex] = createSignal(0)
      const [entry, setEntry] = createSignal(false)  // g: the detail pane shows the row's whole ledger entry
      const load = () => busyWith("reading coverage", () => dridhJson(["ui", "coverage"], root())).then((v) => { setView(v); setProblem(undefined) })
        .catch((e) => setProblem((e as Error).message))
      void load()
      const rows = () => (view()?.use_cases ?? []).flatMap((g: Json) => g.rows)
      const selected = () => rows()[Math.min(index(), Math.max(0, rows().length - 1))]
      const tone = (t: string) => ({ ok: c.ok, warn: c.warn, bad: c.bad } as Record<string, string>)[t] ?? c.muted
      const cols = () => (props.narrow ? 5 : 6)
      const cell = (value: string, i: number) => String(value ?? "").padEnd(view()?.widths?.[i] ?? 0)
      const line = (r: Json) => [r.flow, r.type, r.story, r.label, r.proof, r.code].slice(0, cols())
      const hints = () => {
        const d = selected()?.detail ?? {}
        return ["j/k flow", d.lot ? `enter lot ${d.lot.lot} (diff)` : "", d.ledger_entry ? `g ${entry() ? "back" : d.ledger}` : "",
          d.awaiting ? `a approve ${d.ledger}…` : "", "r refresh", "same matrix: dridh coverage"].filter(Boolean).join(" · ")
      }
      useKeyboard((key) => {
        if (!props.active()) return
        if (key.name === "r") return void load()
        if (key.name === "down" || key.name === "j") return setIndex((i) => Math.min(rows().length - 1, i + 1))
        if (key.name === "up" || key.name === "k") return setIndex((i) => Math.max(0, i - 1))
        const row = selected()
        if ((key.name === "return" || key.name === "enter") && row?.detail?.lot) return show({ name: "lot", data: { run: row.detail.lot.run, lot: row.detail.lot.lot } })
        if (key.name === "g") {
          if (row?.detail?.ledger_entry) return setEntry((v) => !v)
          return ctx.ui.toast.show({ message: `${row?.flow ?? "This flow"} has no ledger entry.`, variant: "info" })
        }
        if (key.name === "a" && row?.detail?.awaiting) {
          return void (async () => {
            if (inChat(`Deviation ${row.detail.ledger}`, ["ledger", "approve"])) return
            const name = await reviewer()
            if (!name) return
            await onTerminal(`Approve deviation ${row.detail.ledger}`, [`${row.flow}: ${row.proof}`, "Type the confirmation to approve. To reject: dridh ledger reject " + row.detail.ledger + " --reviewer <name> --reason \"...\""],
              ["ledger", "approve", row.detail.ledger, "--reviewer", name])
            void load()
          })()
        }
      })
      return (
        <Show when={view()} fallback={<text fg={problem() ? c.bad : c.muted}>{problem() ?? "Loading…"}</text>}>
          <Show when={view().total} fallback={<text fg={c.muted}>No approved flows yet: coverage starts once the use cases are approved.</text>}>
            <box flexDirection="column" flexGrow={1}>
              <box flexShrink={0}><text><b>{view().summary}</b></text></box>
              <box flexShrink={0}><text fg={c.muted}>{hints()}</text></box>
              <Show when={selected()}>
                <box flexDirection="column" border borderColor={c.border} paddingLeft={1} paddingRight={1} flexShrink={0}>
                  <text><b>{selected().flow}</b><span style={{ fg: c.muted }}>{` ${selected().type} · ${selected().story} (${selected().story_status})`}</span></text>
                  <text>{selected().detail.text}</text>
                  <Show when={selected().detail.contract.length}><text fg={c.muted}>contract  <span style={{ fg: c.text }}>{selected().detail.contract.join("; ")}</span></text></Show>
                  <text fg={c.muted}>tests     <span style={{ fg: c.text }}>{selected().detail.tests.length ? selected().detail.tests.slice(0, 3).join(", ") : "–"}</span></text>
                  <text fg={c.muted}>{selected().detail.code_source === "owned" ? "owns      " : "code      "}<span style={{ fg: c.text }}>{selected().detail.code.length ? selected().detail.code.slice(0, 4).join(", ") : "–"}</span>{selected().detail.code_source === "owned" ? "  (planned: no code mapped yet)" : ""}</text>
                  <Show when={selected().detail.lot}><text fg={c.muted}>lot       <span style={{ fg: c.text }}>{`lot ${selected().detail.lot.lot} of run ${String(selected().detail.lot.run).slice(0, 8)} · ${String(selected().detail.lot.status).toLowerCase().replace(/_/g, " ")}`}</span></text></Show>
                  <Show when={selected().detail.ledger}><text fg={c.muted}>ledger    <span style={{ fg: tone(selected().tone) }}>{selected().proof}</span>{selected().detail.note ? `  "${selected().detail.note}"` : ""}</text></Show>
                  <Show when={entry() && selected().detail.ledger_entry}>
                    <box flexDirection="column" paddingTop={1}>
                      <text><b>{`${selected().detail.ledger} ${selected().detail.ledger_entry.title}`}</b></text>
                      <text fg={c.muted}>required  <span style={{ fg: c.text }}>{selected().detail.ledger_entry.original_requirement}</span></text>
                      <text fg={c.muted}>actual    <span style={{ fg: c.text }}>{selected().detail.ledger_entry.actual_behavior}</span></text>
                      <text fg={c.muted}>why       <span style={{ fg: c.text }}>{selected().detail.ledger_entry.justification}</span></text>
                      <text fg={c.muted}>decision  <span style={{ fg: c.text }}>{selected().detail.ledger_entry.decision ? `${selected().detail.ledger_entry.decision.decision} by ${selected().detail.ledger_entry.decision.reviewer} (${selected().detail.ledger_entry.decision.decided_at})` : "none yet"}</span></text>
                    </box>
                  </Show>
                </box>
              </Show>
              <box flexDirection="column" flexGrow={1} flexShrink={1} minHeight={4}>
              <scrollbox flexGrow={1}>
                <box flexDirection="column" gap={1}>
                  <For each={view().use_cases}>
                    {(group: Json) => (
                      <box flexDirection="column">
                        <text fg={c.accent}><b>{`${group.use_case} ${group.title}`}</b><span style={{ fg: c.muted }}>{`  ·  ${group.done} of ${group.total} done`}</span></text>
                        <text fg={c.muted}>{"  " + ["Flow", "Type", "Story", "Status", "Proof or deviation", "Code"].slice(0, cols()).map(cell).join("  ")}</text>
                        <For each={group.rows}>
                          {(r: Json) => {
                            const mine = () => selected() === r
                            const parts = () => line(r).map(cell)
                            return (
                              <text fg={mine() ? c.accent : c.text}>{(mine() ? "▸ " : "  ") + parts().slice(0, 3).join("  ") + "  "}
                                <span style={{ fg: tone(r.tone) }}>{parts()[3]}</span>{"  " + parts().slice(4).join("  ")}</text>
                            )
                          }}
                        </For>
                      </box>
                    )}
                  </For>
                </box>
              </scrollbox>
              </box>
            </box>
          </Show>
        </Show>
      )
    }

    // ------------------------------------------------------------------ files (every document, as a tree)

    /** Every document Dridh wrote, per feature folder (`dridh ui documents`), with its status. j/k moves; enter opens a
     *  reviewable document (use cases, design, plan) in the document view. */
    function FilesBody(props: { active: () => boolean }) {
      const [view, setView] = createSignal<Json>(undefined)
      const [problem, setProblem] = createSignal<string>()
      const [index, setIndex] = createSignal(0)
      const load = () => dridhJson(["ui", "documents"], root()).then((v) => { setView(v); setProblem(undefined) }).catch((e) => setProblem((e as Error).message))
      void load()
      type Line = { text: string; label?: string; status?: string; path?: string; heading?: boolean }
      const lines = createMemo((): Line[] => {
        const out: Line[] = []
        const walk = (nodes: Json[], prefix: string) => nodes.forEach((node, i) => {
          const last = i === nodes.length - 1
          const branch = prefix + (last ? "└── " : "├── ")
          if (node.type === "folder") {
            out.push({ text: `${branch}${node.name}/` })
            walk(node.children, prefix + (last ? "    " : "│   "))
          } else out.push({ text: `${branch}${node.name}`, label: node.label, status: node.status, path: node.path })
        })
        for (const f of (view()?.features ?? []).filter((x: Json) => x.folder)) {
          out.push({ text: `${f.folder}/`, label: `${f.name} · ${f.stage_label}`, heading: true })
          if (f.tree.length) walk(f.tree, "")
          else out.push({ text: "└── (no documents yet)" })
        }
        for (const r of view()?.research ?? []) {
          const status = r.dossier ? `${String(r.dossier.status).replace("_", " ").toLowerCase()}${r.dossier.stale ? " · stale" : ""}` : "no dossier yet"
          out.push({ text: `${r.folder}/`, label: `Research ${r.session_id} · ${status}`, heading: true })
          if (r.tree.length) walk(r.tree.map((n: Json) => ({ ...n, session: r.session_id })), "")
          else out.push({ text: "└── (no dossier yet)" })
        }
        if (view()?.other?.length) {
          out.push({ text: "Older documents (before feature folders)", heading: true })
          walk(view().other, "")
        }
        return out
      })
      const files = () => lines().filter((l) => l.path)
      const selected = () => files()[Math.min(index(), Math.max(0, files().length - 1))]
      const tone = (status?: string) => status === "approved" ? c.ok : status === "changes_requested" || status === "missing" ? c.bad
        : status === "rejected" ? c.bad
        : status === "in_review" || status === "stale" || status === "edited" || status === "evidence_stale" ? c.warn : c.muted
      const stageOf = (path?: string) => Object.entries(state()?.documents ?? {}).find(([, d]: [string, Json]) => d.document === path)?.[0]
      useKeyboard((key) => {
        if (!props.active()) return
        if (key.name === "r") return void load()
        if (key.name === "down" || key.name === "j") return setIndex((i) => Math.min(files().length - 1, i + 1))
        if (key.name === "up" || key.name === "k") return setIndex((i) => Math.max(0, i - 1))
        if (key.name === "return" || key.name === "enter") {
          const research = (view()?.research ?? []).find((r: Json) => selected()?.path?.startsWith(r.folder + "/"))
          if (research) return show({ name: "research", data: { session: research.session_id, reader: true } })
          const stage = stageOf(selected()?.path)
          if (stage) return show({ name: "document", data: { stage } })
          return ctx.ui.toast.show({ message: selected()?.path ?? "No document selected.", variant: "info" })
        }
      })
      const width = () => Math.max(24, ...lines().map((l) => l.text.length)) + 2
      return (
        <Show when={view()} fallback={<text fg={problem() ? c.bad : c.muted}>{problem() ?? "Loading…"}</text>}>
          <Show when={lines().length} fallback={<text fg={c.muted}>No documents yet. They appear here as the agents write them.</text>}>
            <box flexDirection="column">
              <For each={lines()}>
                {(line) => (
                  <text fg={line.heading ? c.heading : line.path && line.path === selected()?.path ? c.accent : c.text}>
                    {line.heading ? <b>{line.text}</b> : (line.path === selected()?.path ? "▸ " : "  ") + line.text.padEnd(width())}
                    <span style={{ fg: line.heading ? c.muted : tone(line.status) }}>{line.heading ? `   ${line.label}` : line.label ?? ""}</span>
                  </text>
                )}
              </For>
            </box>
            <text fg={c.muted}>j/k move · enter open a reviewable document · r refresh · same tree: dridh documents tree</text>
          </Show>
        </Show>
      )
    }

    /** One research session as it happens (RESEARCH-GAPS.md items 6, 11, 12, 15): what needs the person first, with the
     *  one action that answers it (the same action the desktop app shows), what the Researcher is doing now, then one
     *  section at a time: progress by sub-question, findings with their excerpts, sources, budget and activity, files.
     *  The page reloads when Dridh's stamp changes. Keys: a agree the brief, g change it, x cancel it, f confirm the
     *  comparison, u resume, p stop, r read the dossier, Tab next section, j/k scroll, b back. */
    function ResearchSessionBody(props: { session: string; active: () => boolean }) {
      const SECTIONS = ["Progress", "Findings", "Sources", "Budget and activity", "Files"] as const
      const [view, setView] = createSignal<Json>(undefined)
      const [problem, setProblem] = createSignal<string>()
      const [section, setSection] = createSignal(0)
      let scroll: Json
      const load = () => dridhJson(["ui", "research-view", props.session], root()).then((v) => { setView(v); setProblem(undefined) })
        .catch((e) => setProblem((e as Error).message))
      void load()
      createEffect(on(researchStamp, () => void load(), { defer: true }))
      const needs = (): Json[] => view()?.needs_you ?? []
      const has = (verb: string) => needs().some((n) => n.action?.verb === verb || (n.also ?? []).some((a: Json) => a.verb === verb))
      let acting = false
      const act = async (verb: string) => {
        if (acting) return
        acting = true
        try { await actNow(verb) } finally { acting = false }
      }
      const actNow = async (verb: string) => {
        const v = view()
        if (!v) return
        if (verb === "agree" || verb === "change" || verb === "cancel") {
          if (!has(verb) && !(verb === "change" && (v.controls ?? []).includes("change"))) {
            return ctx.ui.toast.show({ message: verb === "agree" ? "There is no brief waiting for your agreement." : `The brief cannot be ${verb === "cancel" ? "cancelled" : "changed"} now.`, variant: "info" })
          }
          const name = await reviewer()
          if (!name) return
          let note: string | undefined
          if (verb === "change") {
            await keySettled()
            note = (await dialogs.prompt({ title: "Change the brief", description: "What should the Researcher change? Add, drop or reorder sub-questions, change the scope or the sources.", placeholder: "Also check who calls refund" }))?.trim()
            if (!note) return
          }
          if (verb === "cancel") {
            await keySettled()
            if (!(await dialogs.confirm({ title: `Cancel research ${props.session}?`, message: "The session closes. Nothing was gathered yet." }))) return
          }
          const revision = v.brief?.revision ? ["--revision", String(v.brief.revision)] : []
          try {
            await busyWith(verb === "agree" ? "starting the research" : verb === "change" ? "asking for changes" : "cancelling", () =>
              dridhJson(["research", verb, props.session, ...(verb === "cancel" ? [] : revision), "--by", name, "--from", "TUI", ...(note ? ["--note", note] : [])], root()))
            ctx.ui.toast.show({ message: verb === "agree" ? `Brief agreed. Tell the Dridh Coordinator "go on": it hands ${props.session} to the Researcher, which starts gathering evidence.` : verb === "change" ? "Asked for changes. Tell the Dridh Coordinator \"go on\": the Researcher revises the brief." : `Research ${props.session} cancelled.`, variant: "success" })
            await Promise.all([load(), refresh()])
          } catch (e) {
            ctx.ui.toast.show({ message: (e as Error).message, variant: "error" })
          }
          return
        }
        if (verb === "confirm") {
          if (!has("confirm")) return ctx.ui.toast.show({ message: "No comparison is waiting for your confirmation.", variant: "info" })
          if (inChat(`Confirm the comparison of research ${props.session}`, ["research", "confirm"])) return
          const name = await reviewer()
          if (!name) return
          await onTerminal(`Confirm the comparison of research ${props.session}`, ["Dridh shows the options, criteria, weights and assumptions, then asks you to type the confirmation.", "Nothing is scored until you confirm: the weights are yours, not the model's."], ["research", "confirm", props.session, "--reviewer", name])
          ctx.ui.toast.show({ message: `When the comparison is confirmed, tell the Dridh Coordinator "go on": the Researcher maps and scores it.`, variant: "info" })
          return void load()
        }
        if (verb === "owner") {
          const unknown = (v.sources ?? []).filter((x: Json) => x.kind === "web" && !x.owner && x.domain).map((x: Json) => x.domain)
          if (!unknown.length) return ctx.ui.toast.show({ message: "Every captured web source has a known owner.", variant: "info" })
          await keySettled()
          const domain = unknown.length === 1 ? unknown[0] : (await dialogs.select({ title: "Which site?", options: [...new Set(unknown)].map((d) => ({ title: String(d), value: d })) })) as string | undefined
          if (!domain) return
          const owner = (await dialogs.prompt({ title: `Who owns ${domain}?`, description: "Recorded as your statement. Two web sources count as independent only when different organisations own them.", placeholder: "The company that owns the site" }))?.trim()
          if (!owner) return
          try {
            await busyWith("recording the owner", () => dridhJson(["research", "owner", domain, owner, "--basis", "person"], root()))
            return void load()
          } catch (e) { return ctx.ui.toast.show({ message: (e as Error).message, variant: "error" }) }
        }
        if (verb === "accept") {
          if (v.dossier?.status !== "APPROVED") return ctx.ui.toast.show({ message: "Findings can be accepted for a feature once the dossier is approved.", variant: "info" })
          if (inChat(`Accept findings of research ${props.session}`, ["research", "accept"])) return
          const name = await reviewer()
          if (!name) return
          await keySettled()
          const ids = (await dialogs.prompt({ title: "Accept findings for a feature", description: "The finding IDs, separated by spaces (for example F-001 F-003).", placeholder: "F-001 F-003" }))?.trim().split(/[\s,]+/).filter(Boolean)
          if (!ids?.length) return
          await onTerminal(`Accept findings of research ${props.session}`, ["Accepted findings become proposed context for a feature; you still confirm each answer there."], ["research", "accept", props.session, ...ids, "--reviewer", name])
          return void load()
        }
        if (verb === "resume" || verb === "stop") {
          if (!(v.controls ?? []).includes(verb)) return ctx.ui.toast.show({ message: `This session cannot be ${verb === "stop" ? "stopped" : "resumed"} now.`, variant: "info" })
          try {
            await busyWith(verb === "stop" ? "stopping" : "resuming", () => dridhJson(["research", verb, props.session], root()))
            await Promise.all([load(), refresh()])
          } catch (e) { ctx.ui.toast.show({ message: (e as Error).message, variant: "error" }) }
        }
      }
      useKeyboard((key) => {
        if (!props.active() || acting) return
        if (scroll && (key.name === "down" || key.name === "j")) return scroll.scrollBy(1)
        if (scroll && (key.name === "up" || key.name === "k")) return scroll.scrollBy(-1)
        if (scroll && key.name === "pagedown") return scroll.scrollBy(20)
        if (scroll && key.name === "pageup") return scroll.scrollBy(-20)
        if (key.name === "tab") { setSection((section() + (key.shift ? SECTIONS.length - 1 : 1)) % SECTIONS.length); return scroll?.scrollTo?.(0) }
        if (key.name === "a") return void act("agree")
        if (key.name === "g") return void act("change")
        if (key.name === "x") return void act("cancel")
        if (key.name === "f") return void act("confirm")
        if (key.name === "u") return void act("resume")
        if (key.name === "p") return void act("stop")
        if (key.name === "w") return void act("owner")
        if (key.name === "y") return void act("accept")
        if (key.name === "r") return view()?.dossier ? show({ name: "research", data: { session: props.session, reader: true } }) : ctx.ui.toast.show({ message: "No dossier yet: it is written when the research is done.", variant: "info" })
        if (key.name === "b") return show({ name: "research" })
      })
      const tone = (t?: string) => (t === "danger" ? c.bad : t === "attention" ? c.warn : c.muted)
      const bar = (share?: number) => (share == null ? "" : `${"█".repeat(Math.round(share * 20))}${"░".repeat(20 - Math.round(share * 20))} `)
      const keys = () => [has("agree") ? "a start research" : "", has("change") || (view()?.controls ?? []).includes("change") ? "g change the brief" : "", has("cancel") ? "x cancel" : "",
        has("confirm") ? "f confirm the comparison" : "", (view()?.controls ?? []).includes("resume") ? "u resume" : "", (view()?.controls ?? []).includes("stop") ? "p stop" : "",
        view()?.dossier ? "r read the dossier" : "", view()?.dossier?.status === "APPROVED" ? "y accept findings" : "",
        (view()?.sources ?? []).some((x: Json) => x.kind === "web" && !x.owner) ? "w who owns a site" : "", "Tab next section", "j/k scroll", "b back"].filter(Boolean).join(" · ")
      return (
        <Show when={view()} fallback={<text fg={problem() ? c.bad : c.muted}>{problem() ?? "Loading…"}</text>}>
          <box flexDirection="column" flexGrow={1} flexShrink={1} minHeight={0}>
            <text flexShrink={0}><span style={{ fg: c.heading }}><b>{`${view().title}`}</b></span><span style={{ fg: c.muted }}>{`  ${props.session} · ${view().mode} · ${view().shown_as ?? view().state}${view().stage ? ` · ${view().stage}` : ""}`}</span></text>
            <For each={needs()}>{(n: Json) => <text flexShrink={0} fg={c.warn}>{`▶ ${n.title}${n.detail ? `: ${n.detail}` : ""}`}</text>}</For>
            <text flexShrink={0} fg={view().running ? c.ok : c.text}>{`Now: ${view().now}`}</text>
            <Show when={view().checkpoint}><text flexShrink={0} fg={c.muted}>{`Latest note: ${view().checkpoint.found} Left: ${view().checkpoint.left}`}</text></Show>
            <text flexShrink={0}><For each={[...SECTIONS]}>{(name, i) => <span style={{ fg: i() === section() ? c.accent : c.dim }}>{`${i() === section() ? "[" : " "}${name}${i() === section() ? "]" : " "} `}</span>}</For></text>
            <scrollbox ref={(r: Json) => (scroll = r)} flexGrow={1} flexShrink={1} minHeight={0} border borderColor={c.border} paddingLeft={1}>
              <box flexDirection="column">
                <Show when={section() === 0}>
                  <Show when={view().brief} fallback={<text fg={c.muted}>The Researcher has not proposed a brief yet.</text>}>
                    <text fg={c.muted}>{`Brief revision ${view().brief.revision}: ${view().brief.restated}`}</text>
                    <Show when={(view().brief.scope?.out ?? []).length}><text fg={c.muted}>{`Out of scope: ${view().brief.scope.out.join("; ")}`}</text></Show>
                    <text fg={c.muted}>{`Sources: ${(view().brief.sources ?? []).map((s: Json) => `${s.kind}${s.name ? ` (${s.name})` : ""}`).join(", ")} · Produces: ${(view().brief.deliverables ?? []).join("; ")}`}</text>
                  </Show>
                  <For each={view().progress ?? []}>{(p: Json) => <text><span style={{ fg: p.state === "answered" ? c.ok : p.state === "in progress" ? c.warn : p.state === "not started" ? c.muted : c.bad }}>{`${p.symbol} ${p.id} `}</span><span style={{ fg: c.text }}>{p.text}</span><span style={{ fg: c.muted }}>{`  ${p.state}${p.findings ? ` · ${p.findings} finding${p.findings === 1 ? "" : "s"}` : ""}`}</span></text>}</For>
                </Show>
                <Show when={section() === 1}>
                  <Show when={(view().findings ?? []).some((g: Json) => g.findings.length)} fallback={<text fg={c.muted}>No findings yet.</text>}>
                    <For each={view().findings ?? []}>{(g: Json) => <Show when={g.findings.length}>
                      <text fg={c.heading}>{`${g.question.id ? `${g.question.id} ` : ""}${g.question.text}`}</text>
                      <For each={g.findings}>{(f: Json) => <box flexDirection="column" paddingLeft={2}>
                        <text><span style={{ fg: c.accent }}>{`${f.finding_id} `}</span><span style={{ fg: c.text }}>{f.claim}</span><span style={{ fg: c.muted }}>{`  (${f.sure})`}</span></text>
                        <For each={f.cited}>{(e: Json) => <text fg={c.dim}>{`   “${String(e.text ?? "").replace(/\s+/g, " ").slice(0, 200)}” — ${e.title ?? e.ref}`}</text>}</For>
                      </box>}</For>
                    </Show>}</For>
                  </Show>
                </Show>
                <Show when={section() === 2}>
                  <Show when={(view().sources ?? []).length || (view().searches ?? []).length} fallback={<text fg={c.muted}>Nothing captured yet.</text>}>
                    <For each={view().sources ?? []}>{(src: Json) => <box flexDirection="column">
                      <text><span style={{ fg: c.accent }}>{`${src.evidence_id} `}</span><span style={{ fg: c.text }}>{src.title}</span><span style={{ fg: c.muted }}>{`  ${src.where}${src.owner ? ` · ${src.owner}` : ""}${src.private ? " · private (your login)" : ""} · ${String(src.captured_at ?? "").slice(0, 16)}`}</span></text>
                      <For each={src.excerpts}>{(e: Json) => <text fg={c.dim}>{`   ${e.id} “${String(e.text).replace(/\s+/g, " ").slice(0, 160)}”`}</text>}</For>
                    </box>}</For>
                    <For each={view().searches ?? []}>{(q: Json) => <text fg={c.muted}>{`${q.discovery_id} searched “${q.query}” · ${q.results} results${q.warning ? ` · ${q.warning}` : ""}`}</text>}</For>
                  </Show>
                </Show>
                <Show when={section() === 3}>
                  <For each={view().budget ?? []}>{(b: Json) => b.text ? <text fg={c.muted}>{`  ${b.text}`}</text> : <text><span style={{ fg: tone(b.tone) }}>{bar(b.share)}</span><span style={{ fg: c.text }}>{`${b.used}${b.limit != null ? ` of ${b.limit}` : ""} ${b.label}`}</span></text>}</For>
                  <text fg={c.heading}>Recent activity</text>
                  <For each={view().activity ?? []}>{(a: Json) => <text><span style={{ fg: c.dim }}>{`${String(a.at).slice(11, 16)} `}</span><span style={{ fg: c.text }}>{a.text}</span></text>}</For>
                </Show>
                <Show when={section() === 4}>
                  <Show when={(view().files ?? []).length} fallback={<text fg={c.muted}>No files yet. The dossier and the report appear here when written; r opens the dossier.</text>}>
                    <For each={view().files ?? []}>{(f: Json) => <text><span style={{ fg: f.kind === "file" ? c.text : c.accent }}>{`${f.kind === "report" ? "Report" : f.kind === "dossier" ? "Dossier" : "File"}  `}</span><span style={{ fg: c.muted }}>{f.path}</span></text>}</For>
                  </Show>
                </Show>
              </box>
            </scrollbox>
            <text flexShrink={0} fg={c.muted}>{keys()}</text>
          </box>
        </Show>
      )
    }

    /** A Research Dossier in the reader (RESEARCH.md §8.4): rendered text, status, staleness, and the decisions, each
     *  made on the real terminal with Dridh's typed confirmation naming the revision and its hash. */
    function ResearchBody(props: { session: string; active: () => boolean; width: () => number }) {
      const [view, setView] = createSignal<Json>(undefined)
      const [problem, setProblem] = createSignal<string>()
      const [rendered, setRendered] = createSignal<Seg[][]>()
      // While glow renders, the reader says so; the stored Markdown is shown only when glow could not render it.
      const [glowFailed, setGlowFailed] = createSignal(false)
      const mode = () => (rendered() ? "glow" : glowFailed() ? "raw source: glow unavailable (run dridh install)" : "rendering…")
      let scroll: Json
      const textWidth = () => Math.max(40, props.width() - 6)
      const load = () => dridhJson(["ui", "research-dossier", props.session, ...drawingRoom(textWidth())], root()).then((v) => { setView(v); setProblem(undefined) })
        .catch((e) => setProblem((e as Error).message))
      whenWidthSettles(textWidth, () => void load())
      // The readable report first, when it was written; t shows the dossier (the record) instead, and back.
      const [showDossier, setShowDossier] = createSignal(false)
      const reading = () => (view()?.report_text && !showDossier() ? "report" : "dossier")
      const shownText = () => (reading() === "report" ? view()?.report_text : view()?.text)
      createEffect(() => {
        const v = view()
        if (!v?.text) return
        const source = reading() === "report" ? (v.report_display || v.report_text) : (v.display ?? v.text)
        setRendered(undefined)
        runGlow(source, textWidth(), ctx.themeMode).then((out) => { setGlowFailed(false); setRendered(parseAnsi(out)) })
          .catch(() => { setRendered(undefined); setGlowFailed(true) })
      })
      const inReview = () => view()?.dossier?.status === "IN_REVIEW"
      // While a decision's dialogs are open, the keys typed into them (a reviewer's name, a reason) must not reach this
      // reader: "Cite the webhook…" would press c (request changes) again and open a second Reviewer dialog.
      let deciding = false
      const decide = async (verb: "approve" | "reject" | "request-changes") => {
        if (deciding) return
        deciding = true
        try { await decideNow(verb) } finally { deciding = false }
      }
      const decideNow = async (verb: "approve" | "reject" | "request-changes") => {
        if (!inReview()) return ctx.ui.toast.show({ message: "This dossier revision is not waiting for a decision.", variant: "info" })
        if (verb === "approve" && view().dossier.stale) {
          return ctx.ui.toast.show({ message: "Approval is blocked while cited evidence is stale. Request changes (c) or reject (x).", variant: "warning" })
        }
        if (inChat(`${verb === "approve" ? "Approve" : verb === "reject" ? "Reject" : "Request changes to"} research ${props.session}`, ["research", verb])) return
        const name = await reviewer()
        if (!name) return
        let reason: string | undefined
        if (verb !== "approve") {
          await keySettled()
          reason = await dialogs.prompt({ title: verb === "reject" ? "Why reject it?" : "What should change?", description: "Recorded with the decision.", placeholder: "Reason" })
          if (!reason?.trim()) return
        }
        const d = view().dossier
        await onTerminal(`${verb === "approve" ? "Approve" : verb === "reject" ? "Reject" : "Request changes to"} research ${props.session}`, [
          `Dossier    ${d.path}`, `Revision   ${d.revision}`, `SHA-256    ${String(d.markdown_sha256).slice(0, 16)}…`,
          ...(d.stale ? [`Stale      ${(d.stale_reasons ?? []).join("; ").slice(0, 120)}`] : []), `Reviewer   ${name}`,
          "", "Approval never makes research an approved requirement or design; a feature is started separately.",
        ], ["research", verb, props.session, "--reviewer", name, ...(reason ? ["--reason", reason.trim()] : [])])
        await load()
      }
      useKeyboard((key) => {
        if (!props.active() || deciding) return
        if (scroll && (key.name === "down" || key.name === "j")) return scroll.scrollBy(1)
        if (scroll && (key.name === "up" || key.name === "k")) return scroll.scrollBy(-1)
        if (scroll && (key.name === "pagedown" || key.name === "space")) return scroll.scrollBy(20)
        if (scroll && key.name === "pageup") return scroll.scrollBy(-20)
        if (key.name === "a") return void decide("approve")
        if (key.name === "x") return void decide("reject")
        if (key.name === "c") return void decide("request-changes")
        if (key.name === "r") return void load()
        if (key.name === "t" && view()?.report_text) { setShowDossier(!showDossier()); return scroll?.scrollTo?.(0) }
        if (key.name === "b") return show({ name: "research", data: { session: props.session } })
      })
      return (
        <Show when={view()} fallback={<text fg={problem() ? c.bad : c.muted}>{problem() ?? "Loading…"}</text>}>
          <Show when={view().dossier} fallback={<text fg={c.muted}>{`${props.session} has no dossier yet. ${view().session?.shown_as ?? ""} · ${view().session?.step ?? ""}`}</text>}>
            <box flexDirection="column" flexGrow={1} flexShrink={1} minHeight={0}>
              <text flexShrink={0}><span style={{ fg: c.heading }}><b>{`Research ${props.session} · ${reading() === "report" ? `report, from dossier revision ${view().dossier.revision}` : `dossier revision ${view().dossier.revision}`}`}</b></span>
                <span style={{ fg: view().dossier.status === "APPROVED" ? c.ok : view().dossier.status === "REJECTED" ? c.bad : c.warn }}>{`  ${String(view().dossier.status).replace("_", " ").toLowerCase()}`}</span>
                <span style={{ fg: c.warn }}>{view().dossier.stale ? "  · stale: its evidence changed" : ""}</span></text>
              <text fg={c.muted} flexShrink={0}>{`j/k scroll · ${view().report_text ? (reading() === "report" ? "t the dossier · " : "t the report · ") : ""}r refresh · b back to the session${inReview() ? `${view().dossier.stale ? "" : " · a approve…"} · c request changes… · x reject…` : ""} · ${mode()}`}</text>
              <Show when={inReview() && view().dossier.stale}><text fg={c.warn} flexShrink={0}>Approval is blocked while cited evidence is stale; request changes or reject.</text></Show>
              <Show when={view().report_note}><text fg={c.muted} flexShrink={0}>{view().report_note}</text></Show>
              {/* fills the space left and scrolls inside it; without shrinking it grows to the dossier's height and cannot scroll */}
              <scrollbox ref={(r: Json) => (scroll = r)} flexGrow={1} flexShrink={1} minHeight={0} border borderColor={c.border} paddingLeft={1}>
                <box flexDirection="column">
                  <Show when={rendered()} fallback={<Show when={glowFailed()} fallback={<text fg={c.muted}>Rendering the dossier…</text>}>
                    <For each={String(shownText() ?? "").split("\n")}>{(line: string) => <text fg={/^#{1,3}\s/.test(line) ? c.heading : c.text}>{line || " "}</text>}</For></Show>}>
                    <For each={rendered()}>
                      {(line: Seg[]) => (
                        <text>
                          <Show when={line.length} fallback={" "}>
                            <For each={line}>{(seg: Seg) => <span style={{ fg: seg.fg, bg: seg.bg, attributes: (seg.bold ? 1 : 0) | (seg.italic ? 4 : 0) | (seg.underline ? 8 : 0) }}>{seg.text}</span>}</For>
                          </Show>
                        </text>
                      )}
                    </For>
                  </Show>
                </box>
              </scrollbox>
            </box>
          </Show>
        </Show>
      )
    }

    // ------------------------------------------------------------------ the session panel

    const TABS: [View["name"], string][] = [["overview", "Overview"], ["status", "Status"], ["research", "Research"], ["document", "Document"], ["checklist", "Checklist"], ["lot", "Lots"], ["coverage", "Coverage"], ["files", "Files"], ["metrics", "Metrics"]]

    ctx.ui.slot({
      append: "session.panel",
      render: (input) => (
        <Show when={input.name === "dridh"}>
          {(() => {
            const active = () => input.focused
            useKeyboard((key) => {
              if (!input.focused) return
              if (key.name === "escape") return input.close()
              // the research reader keeps t for itself: it turns between the report and the dossier
              if (key.name === "t" && panelView().name === "research" && panelView().data?.reader) return
              const tab = { o: "overview", e: "research", s: "status", ...(panelView().name === "document" ? {} : { d: "document" }), h: "checklist", ...(panelView().name === "lot" ? {} : { l: "lot" }), m: "metrics", v: "coverage", t: "files" }[key.name as "o"] as View["name"] | undefined
              if (tab && tab !== panelView().name) {
                if (tab === "lot") return openLot()
                if (tab === "document") return show({ name: "document", data: { stage: openReviewKey() ?? action()?.stage_key ?? "design" } })
                return show({ name: tab })
              }
              if (key.name === "f" && panelView().name !== "document") return input.toggleFullscreen()
            })
            return (
              <box flexDirection="column" flexGrow={1} paddingLeft={1} paddingRight={1} gap={1}>
                <box flexDirection="column" flexShrink={0}>
                <box flexDirection="row" justifyContent="space-between">
                  <text>
                    <span style={{ fg: c.accent, attributes: 1 }}>{"Dridh  "}</span>
                    <For each={TABS}>{([name, label]) => <span style={{ fg: panelView().name === name ? c.accent : c.muted, attributes: panelView().name === name ? 1 : 0 }}>{` ${label} `}</span>}</For>
                  </text>
                  <text fg={c.muted}>{`alt+s status · click the message box to type · ${input.presentation === "fullscreen" ? "f panel" : "f full screen"} · esc close`}</text>
                </box>
                {/* One line under the tabs, across the panel: each item's state in its own colour and symbol
                    (off = optional and not used; attention = something a feature needs is missing; unknown = not
                    checked yet), with a short word when there is room. s opens the details and the key. */}
                <Show when={state()?.status}>{(status: () => Json) => (
                  <text>
                    <For each={statusEntries(status())}>{(entry: Json, at: () => number) => (
                      <span style={{ fg: statusColour(entry.state) }}>{(at() ? "  " : "") + `${entry.label} ${entry.symbol}${input.width >= 110 ? ` ${entry.word}` : ""}`}</span>
                    )}</For>
                    <span style={{ fg: c.dim }}>{"   s: details"}</span>
                  </text>
                )}</Show>
                </box>
                <Show when={panelView().name === "overview"}><OverviewBody active={active} narrow={input.width < 110} /></Show>
                <Show when={panelView().name === "status"}><StatusBody active={active} sessionID={(input as { sessionID?: string }).sessionID} /></Show>

                <Show when={panelView().name === "config"}><ConfigBody active={active} /></Show>
                <Show when={panelView().name === "checklist"}><ChecklistBody stage={panelView().data?.stage} active={active} /></Show>
                <Show when={panelView().name === "metrics"}><MetricsBody active={active} /></Show>
                <Show when={panelView().name === "coverage"}><CoverageBody active={active} narrow={input.width < 110} /></Show>
                <Show when={panelView().name === "files"}><FilesBody active={active} /></Show>
                <Show when={panelView().name === "research" && !panelView().data?.session}><ResearchListBody active={active} /></Show>
                <Show when={panelView().name === "research" && !panelView().data?.reader && panelView().data?.session} keyed>
                  {(session: string) => <ResearchSessionBody session={session} active={active} />}
                </Show>
                <Show when={panelView().name === "research" && panelView().data?.reader && panelView().data?.session} keyed>
                  {(session: string) => <ResearchBody session={session} active={active} width={() => input.width} />}
                </Show>
                <Show when={panelView().name === "document" && panelView().data?.stage} keyed>
                  {(stage: string) => <DocumentBody stage={stage} active={active} width={() => input.width} fullscreen={() => input.toggleFullscreen()} />}
                </Show>
                <Show when={panelView().name === "lot" && panelView().data ? `${panelView().data!.run}:${panelView().data!.lot}` : undefined} keyed>
                  {(ref: string) => <LotBody run={ref.split(":")[0]} lot={Number(ref.split(":")[1])} active={active} narrow={input.width < 110} />}
                </Show>
              </box>
            )
          })()}
        </Show>
      ),
    })

    // ------------------------------------------------------------------ full pages (home screen, no session)

    const Page = (props: { title: string; children: Json; close?: () => void }) => {
      useKeyboard((key) => {
        if (key.name !== "escape" && key.name !== "q") return
        if (props.close) props.close()
        else ctx.ui.router.navigate({ type: "home" })
      })
      return (
        <box flexDirection="column" flexGrow={1} height="100%" paddingLeft={2} paddingRight={2} paddingTop={1} gap={1}>
          <box flexDirection="row" justifyContent="space-between" flexShrink={0}>
            <text><span style={{ fg: c.accent, attributes: 1 }}>Dridh</span>{"   "}<b>{feature()?.name ?? ""}</b><span style={{ fg: c.muted }}>{feature() ? ` · ${feature().stage_label} · ${props.title}` : ""}</span></text>
            <text fg={c.muted}>esc back</text>
          </box>
          {props.children}
        </box>
      )
    }
    const always = () => true
    ctx.ui.router.register({ name: "overview", render: () => <Page title="overview"><OverviewBody active={always} /></Page> })
    ctx.ui.router.register({ name: "status", render: () => <Page title="status"><StatusBody active={always} /></Page> })
    ctx.ui.router.register({ name: "config", render: () => <Page title="config"><ConfigBody active={always} /></Page> })
    ctx.ui.router.register({ name: "checklist", render: (input) => <Page title="checklist"><ChecklistBody stage={input.data?.stage} active={always} /></Page> })
    ctx.ui.router.register({ name: "document", render: (input) => <Page title="document"><DocumentBody stage={input.data?.stage ?? "use_cases"} active={always} width={() => (ctx.renderer.width ?? 160) - 4} /></Page> })
    ctx.ui.router.register({ name: "lot", render: (input) => <Page title="execution"><LotBody run={input.data?.run} lot={input.data?.lot} active={always} /></Page> })
    ctx.ui.router.register({ name: "metrics", render: () => <Page title="metrics"><MetricsBody active={always} /></Page> })
    ctx.ui.router.register({ name: "coverage", render: () => <Page title="coverage"><CoverageBody active={always} /></Page> })
    ctx.ui.router.register({ name: "files", render: () => <Page title="documents"><FilesBody active={always} /></Page> })
    ctx.ui.router.register({ name: "research", render: (input) => <Page title="research">{input.data?.session ? (input.data?.reader ? <ResearchBody session={input.data.session} active={always} width={() => (ctx.renderer.width ?? 160) - 4} /> : <ResearchSessionBody session={input.data.session} active={always} />) : <ResearchListBody active={always} />}</Page> })

    /** A view in the home-screen dialog: the same bodies as the pages, closed with esc or q. */
    function homeView(view: View): Json {
      const close = () => ctx.ui.dialog.clear()
      // OpenCode's xlarge dialog is 116 columns at most, however wide the terminal is; the page's own margins take four
      const width = () => Math.max(60, Math.min(116, (ctx.renderer.width ?? 160) - 2) - 4)
      if (view.name === "checklist") return <Page title="checklist" close={close}><ChecklistBody stage={view.data?.stage} active={always} /></Page>
      if (view.name === "document") return <Page title="document" close={close}><DocumentBody stage={view.data?.stage ?? "use_cases"} active={always} width={width} /></Page>
      if (view.name === "lot") return <Page title="execution" close={close}><LotBody run={view.data?.run} lot={view.data?.lot} active={always} /></Page>
      if (view.name === "metrics") return <Page title="metrics" close={close}><MetricsBody active={always} /></Page>
      if (view.name === "coverage") return <Page title="coverage" close={close}><CoverageBody active={always} /></Page>
      if (view.name === "files") return <Page title="documents" close={close}><FilesBody active={always} /></Page>
      if (view.name === "research") return <Page title="research" close={close}>{view.data?.session ? (view.data?.reader ? <ResearchBody session={view.data.session} active={always} width={width} /> : <ResearchSessionBody session={view.data.session} active={always} />) : <ResearchListBody active={always} />}</Page>
      return <Page title="overview" close={close}><OverviewBody active={always} /></Page>
    }

    function openLot() {
      const a = action()
      const run = a?.kind === "lot" ? { id: a.run_id, lot: a.lot } : (() => { const r = (state()?.runs ?? []).at(-1); return r?.lots?.length ? { id: r.id, lot: r.lots.at(-1).ordinal } : undefined })()
      if (!run) return ctx.ui.toast.show({ message: "No execution run yet.", variant: "info" })
      show({ name: "lot", data: { run: run.id, lot: run.lot } })
    }

    // ------------------------------------------------------------------ commands (palette and slash)

    // Registered from a rendered slot in global mode, as OpenCode's own /btw command is.
    ctx.ui.slot({ append: "app", render: () => { ctx.keymap.layer(commands); return null } })
    function commands() { return {
      mode: "global",
      commands: [
        { id: "dridh.overview", title: "Dridh: overview", description: "Feature stages, documents, runs and what needs you", group: "Dridh", palette: true, slash: { name: "dridh" },
          run: () => void overview() },
        { id: "dridh.index", title: "Dridh: index the code", description: "Build or update the Code Reacher index in the background", group: "Dridh", palette: true, slash: { name: "dridh-index" },
          run: () => startIndex() },
        { id: "dridh.next", title: "Dridh: do the next human step", description: "Checklist, approval, lot review, start or complete", group: "Dridh", palette: true, slash: { name: "dridh-next" },
          run: () => void next() },
        { id: "dridh.review", title: "Dridh: read a document", description: "Use Cases, technical design or plan", group: "Dridh", palette: true,
          slash: { name: "dridh-review", arguments: true },
          run: (raw?: string) => {
            const word = String(raw ?? "").replace(/^\/?dridh-review\s*/, "").trim().toLowerCase()
            const stage = word.startsWith("use") || word === "uc" ? "use_cases" : word.startsWith("tdd") || word.startsWith("design") ? "design" : word.startsWith("plan") ? "plan"
              : openReviewKey() ?? action()?.stage_key ?? (["plan", "design", "use_cases"].find((k) => state()?.documents?.[k]) || "use_cases")
            show({ name: "document", data: { stage } })
          } },
        { id: "dridh.checklist", title: "Dridh: review checklist", group: "Dridh", palette: true, slash: { name: "dridh-checklist" }, run: () => void checklist() },
        { id: "dridh.approve", title: "Dridh: approve the document under review", group: "Dridh", palette: true, slash: { name: "dridh-approve" }, run: () => void approveDocument() },
        { id: "dridh.lot", title: "Dridh: execution lot review", group: "Dridh", palette: true, slash: { name: "dridh-lot" }, run: () => openLot() },
        // alt+s works wherever the keyboard is (the panel does not always keep focus), and never types a letter.
        { id: "dridh.config", title: "Dridh: settings", description: "Every setting in force, where it comes from and what it allows (read-only; e edits the file)",
          group: "Dridh", palette: true, slash: { name: "dridh-config" }, run: () => show({ name: "config" }) },
        { id: "dridh.status", title: "Dridh: status", description: "Jev, Search, Browse, Docker and Workspace, with each reason and fix",
          group: "Dridh", palette: true, bind: "alt+s", slash: { name: "dridh-status" }, run: () => show({ name: "status" }) },
        { id: "dridh.research.this", title: "Dridh: start research on this", description: "Research the last message that asked for it (you agree the brief next)",
          group: "Dridh", palette: true, slash: { name: "dridh-research-this" }, enabled: () => Boolean(researchOffer()),
          run: () => { const question = researchOffer(); setResearchOffer(undefined); if (question) void startResearch(question) } },
        { id: "dridh.coverage", title: "Dridh: coverage", description: "Every approved flow with its story, state, proof or deviation, and code",
          group: "Dridh", palette: true, slash: { name: "dridh-coverage" }, run: () => show({ name: "coverage" }) },
        { id: "dridh.files", title: "Dridh: all documents", description: "Every document Dridh wrote, as a tree per feature folder, with its status",
          group: "Dridh", palette: true, slash: { name: "dridh-files" }, run: () => show({ name: "files" }) },
        { id: "dridh.merge", title: "Dridh: merge the pull requests in order", description: "Dependency order across repositories, documents last; you type the confirmation",
          group: "Dridh", palette: true, slash: { name: "dridh-merge" }, run: () => void mergeInOrder() },
        { id: "dridh.repo.add", title: "Dridh: add a repository", description: "Another repository a feature may change, by folder or URL",
          group: "Dridh", palette: true, slash: { name: "dridh-repo-add" }, run: () => void addRepository() },
        { id: "dridh.health", title: "Dridh: health check", description: "Workspace, model credentials, Jev, the code index: what is wrong and how to fix it",
          group: "Dridh", palette: true, slash: { name: "dridh-health" }, run: () => void showHealth() },
        { id: "dridh.feature", title: "Dridh: start a feature", description: "Start discovery now, on purpose (nothing starts by itself)",
          group: "Dridh", palette: true, slash: { name: "dridh-feature" }, run: () => void startFeature() },
        { id: "dridh.jev", title: "Dridh: choose the Jev evaluator", description: "Which provider and model give Jev's advice: pick, test, save",
          group: "Dridh", palette: true, slash: { name: "dridh-evaluator" }, run: () => void chooseEvaluator() },
        { id: "dridh.jev.key", title: "Dridh: set the Jev key", description: "Paste the evaluator's key on OpenCode's key screen; Dridh saves and checks it",
          group: "Dridh", palette: true, slash: { name: "dridh-jev-key" }, run: () => void setJevKey() },
        { id: "dridh.repo.clone", title: "Dridh: clone a missing repository", description: "Into a folder you confirm",
          group: "Dridh", palette: true, slash: { name: "dridh-repo-clone" }, run: () => void cloneRepository() },
        { id: "dridh.research.start", title: "Dridh: start research", description: "Investigate a question with evidence before deciding what to build",
          group: "Dridh", palette: true, slash: { name: "dridh-research", arguments: true }, run: (raw?: string) => void startResearch(raw) },
        { id: "dridh.research.read", title: "Dridh: read a research dossier", description: "Open a session's dossier to read it and decide (a, c, x)",
          group: "Dridh", palette: true, slash: { name: "dridh-research-read", arguments: true }, run: (raw?: string) => readResearch(raw) },
        { id: "dridh.research.stop", title: "Dridh: stop research", description: "Stop a research session now; every research call is refused from this moment",
          group: "Dridh", palette: true, slash: { name: "dridh-research-stop", arguments: true }, run: (raw?: string) => void researchControl("stop", raw) },
        { id: "dridh.research.resume", title: "Dridh: resume research", description: "Reopen a paused research session where it stopped",
          group: "Dridh", palette: true, slash: { name: "dridh-research-resume", arguments: true }, run: (raw?: string) => void researchControl("resume", raw) },
        { id: "dridh.research.close", title: "Dridh: close research", description: "End a research session for good (asks first)",
          group: "Dridh", palette: true, slash: { name: "dridh-research-close", arguments: true }, run: (raw?: string) => void researchControl("close", raw) },
        { id: "dridh.update", title: "Dridh: update Dridh", description: "Update now, turn automatic updates on or off, or go back a version (a form in the chat)",
          group: "Dridh", palette: true, run: () => void onTerminal("Update Dridh", ["It checks for a newer release and installs it if it is safe for your projects.", "You can roll back with dridh update rollback."], ["update"]) },
        { id: "dridh.research.continue", title: "Dridh: continue a research session", description: "Resume it within budget and hand it back to the Researcher (the same session, never a new one)",
          group: "Dridh", palette: true, slash: { name: "dridh-research-continue" }, run: (raw?: string) => void researchContinue(raw) },
        { id: "dridh.research.budget", title: "Dridh: raise a research session's budget", description: "A session keeps its creation budget; raise it (a person's decision), then resume it",
          group: "Dridh", palette: true, slash: { name: "dridh-research-budget" }, run: (raw?: string) => void researchBudget(raw) },
        { id: "dridh.run.pause", title: "Dridh: pause the execution run", description: "Stop starting stories and interrupt the agents at work; their worktrees are kept and resume continues",
          group: "Dridh", palette: true, slash: { name: "dridh-run-pause" }, run: () => void runControl("pause") },
        { id: "dridh.run.resume", title: "Dridh: resume the execution run", description: "Continue a paused run where it stopped, here in the terminal",
          group: "Dridh", palette: true, slash: { name: "dridh-run-resume" }, run: () => void runControl("resume") },
        { id: "dridh.run.stop", title: "Dridh: stop the execution run", description: "End the run for good (asks first); branches and history are kept",
          group: "Dridh", palette: true, slash: { name: "dridh-run-stop" }, run: () => void runControl("stop") },
        { id: "dridh.automation.pause", title: "Dridh: pause automation", description: "No new automatic work starts for this feature; resume continues",
          group: "Dridh", palette: true, slash: { name: "dridh-automation-pause" }, run: () => void automationControl("pause") },
        { id: "dridh.automation.resume", title: "Dridh: resume automation", description: "Let Dridh carry on by itself after each approval again",
          group: "Dridh", palette: true, slash: { name: "dridh-automation-resume" }, run: () => void automationControl("resume") },
        { id: "dridh.automation.stop", title: "Dridh: stop automation", description: "Stop automation for this feature for good (asks first)",
          group: "Dridh", palette: true, slash: { name: "dridh-automation-stop" }, run: () => void automationControl("stop") },
        { id: "dridh.metrics", title: "Dridh: metrics", description: "Stories, repairs, model usage and cost, reviews, deviations and the code index, as tables",
          group: "Dridh", palette: true, slash: { name: "dridh-metrics" }, run: () => show({ name: "metrics" }) },
      ],
    } }

    const end = () => {
      for (const stop of stopListening.splice(0)) stop()
      helper?.warm.close()
    }
    over(end)
    return end
  },
})
