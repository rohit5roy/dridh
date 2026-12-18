/**
 * The desktop app's main process side of Dridh: runs the dridh command for the app's windows.
 *
 * - read and record run a listed command with --json and return its data.
 * - begin starts a decision in a pseudo-terminal of its own (confirm.py) and returns what Dridh asks the person to
 *   type; finish passes the person's typed text through unchanged. Dridh itself checks it, exactly as on a terminal.
 *
 * Agents never reach this: OpenCode gives them tools on the server, and this runs only in the desktop app, for the
 * app's own windows.
 */
import { execFile, spawn, type ChildProcessWithoutNullStreams } from "node:child_process"
import { randomUUID } from "node:crypto"
import { readFileSync } from "node:fs"
import { readFile, stat } from "node:fs/promises"
import { homedir } from "node:os"
import { isAbsolute, join } from "node:path"
import type { MainContext } from "@opencode/plugin/gui/main"
import { missingExecutableMessage, panelOpencode, resolveDridhExecutable } from "../../src/executable.ts"
import { readCliResult } from "../../src/cli-result.ts"
import { CONFIRM, failure, permitted, permittedRecord, pythonFromShebang, READ, SLOW, success, type Challenge } from "./commands.ts"
import { takesProject } from "../../src/terminal-commands.ts"
import { createStateReader, type StateReader } from "../../src/state-reader.ts"
import { DridhDesktop } from "./contract.ts"
import HELPER from "./confirm.py?raw"

/** The installed plugin directory, where the installer records the dridh command (dridh-bin). */
function pluginDirectory(): string {
  // OpenCode's own rule, as the installer's: OPENCODE_CONFIG_DIR, else $XDG_CONFIG_HOME/opencode, else ~/.config/opencode
  const configured = process.env.OPENCODE_CONFIG_DIR?.trim()
  const xdg = process.env.XDG_CONFIG_HOME?.trim()
  const base = configured && isAbsolute(configured) ? configured : xdg && isAbsolute(xdg) ? join(xdg, "opencode") : join(homedir(), ".config", "opencode")
  return join(base, "dridh", "plugin", "dridh-bridge")
}

const executable = () => resolveDridhExecutable({ pluginDirectory: pluginDirectory() })

/** The app's own OpenCode (resources/opencode-cli), for commands that run agents: the app does not put it on PATH. */
const bundledOpencode = () => {
  const resources = (process as NodeJS.Process & { resourcesPath?: string }).resourcesPath
  const here = panelOpencode(process.env, [resources ? join(resources, "opencode-cli") : undefined])
  return here ? { DRIDH_OPENCODE_BIN: here } : {}
}

const environment = () => ({ ...process.env, ...bundledOpencode(), DRIDH_OUTPUT: "json", NO_COLOR: "1", DRIDH_DECISION_SOURCE: "DESKTOP" })

/** Runs a listed command with --json and returns its data, or throws Dridh's own error. */
function runJson(project: string, args: readonly string[]): Promise<unknown> {
  const bin = executable()
  const timeout = permitted(SLOW, args) ? 30 * 60_000 : 60_000 // a clone can take a while
  return new Promise((resolve, reject) => {
    execFile(bin, [...args, "--json", "--project", project], { cwd: project, timeout, maxBuffer: 8 << 20, env: environment() },
      (error, stdout, stderr) => {
        if ((error as NodeJS.ErrnoException | null)?.code === "ENOENT") return reject(new Error(missingExecutableMessage(bin)))
        try {
          resolve(readCliResult(String(stdout ?? ""), String(stderr ?? ""), Boolean(error), error?.message))
        } catch (problem) {
          reject(problem)
        }
      })
  })
}

/** The Python that runs the dridh command (from its first line), else python3: confirm.py needs only the standard library. */
function python(bin: string): string[] {
  try {
    const first = readFileSync(bin, "utf8").split("\n", 1)[0] ?? ""
    return pythonFromShebang(first) ?? ["python3"]
  } catch {
    return ["python3"]
  }
}

type HelperEvent =
  | { event: "prompt"; summary: string; expected: string; secret?: boolean }
  | { event: "exit"; code: number; stdout: string; tty: string }

interface Pending {
  readonly child: ChildProcessWithoutNullStreams
  readonly next: () => Promise<HelperEvent>
  readonly timer: ReturnType<typeof setTimeout>
}

const pending = new Map<string, Pending>()

/** Starts confirm.py for `args` and returns a reader of its JSON events. */
function startDecision(project: string, args: readonly string[]) {
  if (process.platform === "win32") throw new Error("Decisions from the desktop panel need macOS or Linux. Use the terminal panel instead.")
  const bin = executable()
  const [interpreter, ...options] = python(bin)
  // `--project` only for commands that take it (jev key is about the person, not a project): the same table as the terminal panel.
  const projectArgs = takesProject(args) ? ["--project", project] : []
  const child = spawn(interpreter, [...options, "-I", "-c", HELPER, JSON.stringify([bin, ...args, "--json", ...projectArgs])],
    { cwd: project, env: environment(), stdio: ["pipe", "pipe", "pipe"] })
  const events: HelperEvent[] = []
  const waiting: ((event: HelperEvent) => void)[] = []
  let buffered = ""
  let errors = ""
  let exited = false
  const deliver = (event: HelperEvent) => {
    if (exited) return
    if (event.event === "exit") exited = true
    if (waiting.length) waiting.shift()!(event)
    else events.push(event)
  }
  child.stdout.setEncoding("utf8")
  child.stdout.on("data", (chunk: string) => {
    buffered += chunk
    let newline: number
    while ((newline = buffered.indexOf("\n")) >= 0) {
      const line = buffered.slice(0, newline)
      buffered = buffered.slice(newline + 1)
      try { deliver(JSON.parse(line) as HelperEvent) } catch { /* not an event */ }
    }
  })
  child.stderr.on("data", (chunk) => { errors += String(chunk) })
  const ended = (detail: string) => deliver({ event: "exit", code: -1, stdout: "", tty: detail })
  child.on("error", (error) => ended(`Cannot start ${interpreter}: ${error.message}`))
  child.on("close", () => ended(errors.trim() || "The confirmation helper stopped before Dridh answered."))
  const next = () => new Promise<HelperEvent>((resolve) => (events.length ? resolve(events.shift()!) : waiting.push(resolve)))
  return { child, next }
}

function result(event: HelperEvent): unknown {
  if (event.event !== "exit") throw new Error("Dridh asked for a second confirmation.")
  return readCliResult(event.stdout, event.tty, event.code !== 0, event.tty.trim().split("\n").at(-1))
}

function abandon(id: string) {
  const entry = pending.get(id)
  if (!entry) return
  pending.delete(id)
  clearTimeout(entry.timer)
  entry.child.stdin.end() // confirm.py stops the command when no text arrives; nothing is recorded
}

/** The shared `ui state` reader of each folder the panels ask about (see state-reader.ts). It polls only while a panel
 *  asked within the last ASKED_WITHIN_MS (a hidden panel or a closed session stops asking), and goes away after IDLE_DROP_MS. */
const ASKED_WITHIN_MS = 10_000
const IDLE_DROP_MS = 60_000
interface SharedState { reader: StateReader<unknown>; stop?: () => void; asked: number; latest: { state?: unknown; error?: unknown } }
const shared = new Map<string, SharedState>()

/** The stamp file Dridh writes when research or the workspace changes, plus the live-MCP file's time: file reads only. */
async function readStamp(project: string): Promise<string | undefined> {
  const dir = join(project, ".opencode", "dridh")
  const when = (path: string) => stat(path).then((s) => `${s.mtimeMs}:${s.size}`, () => "")
  // The stamp file says research or the ledger changed; the database's own write time (its WAL grows on any write, a read never
  // touches it) catches a write that did not go through the stamp, so the panel is never stale by more than a poll.
  const [stamp, live, database, wal] = await Promise.all([readFile(join(dir, "stamp"), "utf8").catch(() => ""), when(join(dir, "mcp-live.json")),
    when(join(dir, "state", "dridh.sqlite")), when(join(dir, "state", "dridh.sqlite-wal"))])
  const composite = `${stamp.trim()}|${live}|${database}|${wal}`
  return composite === "|||" ? undefined : composite
}

function sharedState(project: string): SharedState {
  let entry = shared.get(project)
  if (!entry) {
    const created: SharedState = { asked: Date.now(), latest: {},
      reader: createStateReader<unknown>({ readState: () => runJson(project, ["ui", "state"]), readStamp: () => readStamp(project),
        visible: () => Date.now() - created.asked < ASKED_WITHIN_MS }) }
    created.stop = created.reader.subscribe((snapshot) => { created.latest = snapshot })
    shared.set(project, created)
    entry = created
  }
  entry.asked = Date.now()
  entry.reader.wake()
  return entry
}

/** The state for a panel: the shared reader's latest result (waiting for the first one), never a new process per call. */
async function stateReply(project: string): Promise<string> {
  const entry = sharedState(project)
  if (entry.latest.state === undefined && entry.latest.error === undefined) await entry.reader.refresh()
  if (entry.latest.state !== undefined) return success(entry.latest.state)
  return failure(entry.latest.error)
}

/** After an action (a record, a decision) the state is read again now. */
async function refreshAfterAction(project: string): Promise<void> {
  const entry = shared.get(project)
  if (entry) await entry.reader.refresh()  // the window asks for the state right after: it must not get the one from before the action
}

export function main(ctx: MainContext) {
  const sweeper = setInterval(() => {
    for (const [project, entry] of shared) {
      if (Date.now() - entry.asked > IDLE_DROP_MS) { entry.stop?.(); entry.reader.dispose(); shared.delete(project) }
    }
  }, 5000)
  ctx.provide(DridhDesktop, {
    async read({ project, args }) {
      if (!permitted(READ, args)) return failure(new Error(`Not a view the panel may read: ${args.join(" ")}`))
      if (args.length === 2 && args[0] === "ui" && args[1] === "state") return stateReply(project)
      try { return success(await runJson(project, args)) } catch (e) { return failure(e) }
    },
    async record({ project, args }) {
      if (!permittedRecord(args)) return failure(new Error(`Not a record the panel may make: ${args.join(" ")}`))
      try { return success(await runJson(project, args)) } catch (e) { return failure(e) } finally { await refreshAfterAction(project) }
    },
    async begin({ project, args }) {
      if (!permitted(CONFIRM, args)) return failure(new Error(`Not a decision the panel may start: ${args.join(" ")}`))
      try {
        const { child, next } = startDecision(project, args)
        const first = await next()
        if (first.event === "exit") return success({ done: true, result: result(first) })
        const id = randomUUID()
        pending.set(id, { child, next, timer: setTimeout(() => abandon(id), 10 * 60_000) })
        return success({ id, summary: first.summary, expected: first.expected, ...(first.secret ? { secret: true } : {}) } satisfies Challenge)
      } catch (e) {
        return failure(e)
      }
    },
    async finish({ id, typed }) {
      const entry = pending.get(id)
      if (!entry) return failure(new Error("This confirmation has expired. Start again."))
      pending.delete(id)
      clearTimeout(entry.timer)
      try {
        entry.child.stdin.write(typed.replace(/[\r\n]+/g, " ") + "\n")
        return success(result(await entry.next()))
      } catch (e) {
        return failure(e)
      } finally {
        await Promise.all([...shared.keys()].map((project) => refreshAfterAction(project)))
      }
    },
    cancel(id) {
      abandon(id)
    },
  })
  return () => {
    clearInterval(sweeper)
    for (const entry of shared.values()) { entry.stop?.(); entry.reader.dispose() }
    shared.clear()
    for (const id of [...pending.keys()]) abandon(id)
  }
}
