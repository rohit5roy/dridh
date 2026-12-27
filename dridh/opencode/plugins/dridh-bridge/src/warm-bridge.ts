/**
 * One `dridh bridge --serve` for a burst of short questions.
 *
 * Starting Dridh takes a quarter of a second of processor time, and an agent at work asks something at every step. So the
 * questions that only read or note something in the project's database go, one at a time, to one process that stays for as long
 * as they keep coming. It ends when nothing was asked for `idleMs`, when OpenCode ends (its input closes), or with `close()`.
 * Whoever cancels a question gets its answer at once, but the helper goes on: others wait for it. Only a real hang ends it.
 * The hooks and the agents of a research have one helper each, so neither waits for the other.
 * Decisions, keys and anything that takes long or starts work of its own never come here: each has its own process.
 */
import { spawn, type ChildProcess } from "node:child_process"

export interface Answer { line: string; exitCode: number | null; timedOut: boolean; cancelled: boolean; spawnError?: string }

interface WarmOptions { executable: string; cwd: string; env?: Record<string, string>; idleMs?: number; maxOutputBytes?: number }

/** What the helper may be asked: short, about the database only, and never a person's decision or secret. */
export const WARM_OPERATIONS: ReadonlySet<string> = new Set(["hook.context", "hook.tool_call", "hook.session_event", "hook.model",
  "hook.research_next", "hook.research_began", "hook.research_ended", "hook.mcp_check", "hook.mcp_failed", "hook.mcp_capture", "approval.pending", "approval.job",
  "approval.card", "research.status", "coordinator.status"])

/** What the agents of a research ask at every step. Searching, opening a page, reading code, a review (it asks Jev) and the plan take long: not here. */
export const AGENT_OPERATIONS: ReadonlySet<string> = new Set(["dossier", "read", "finding", "withdraw", "disagree", "wrong", "note", "tip", "question", "candidate", "sort", "decide",
  "cell", "calculate", "tag", "link", "owner", "estimate", "phases", "events", "positions", "walkthrough", "done", "second", "report.context", "report.read",
  "report.write", "report.review"].map((name) => `research.${name}`))

const NO_SUCH_OPTION = 2 // an older dridh does not know --serve

export class WarmBridge {
  private child: ChildProcess | undefined
  private last: Promise<unknown> = Promise.resolve()
  private idle: ReturnType<typeof setTimeout> | undefined
  private waiting = 0
  private off = false
  /** How many helpers were started, for the tests. */
  starts = 0

  constructor(private readonly options: WarmOptions) {}

  /** The one-line answer to a one-line request, or undefined: ask it in a process of its own (nothing was done with it). */
  ask(request: string, timeoutMs: number, signal?: AbortSignal): Promise<Answer | undefined> {
    if (this.off) return Promise.resolve(undefined)
    const none: Answer = { line: "", exitCode: null, timedOut: false, cancelled: false }
    if (signal?.aborted) return Promise.resolve({ ...none, cancelled: true })
    this.waiting++
    clearTimeout(this.idle)
    const ends = Date.now() + timeoutMs
    return new Promise((resolve) => {
      let over = false
      const give = (answer: Answer | undefined) => {
        if (over) return
        over = true
        clearTimeout(late)
        signal?.removeEventListener("abort", stop)
        resolve(answer)
      }
      const stop = () => give({ ...none, cancelled: true }) // still waiting: it is never asked; at work: its answer is dropped
      const late = setTimeout(() => give({ ...none, timedOut: true }), timeoutMs)
      signal?.addEventListener("abort", stop, { once: true })
      this.last = this.last.then(() => (over ? undefined : this.exchange(request, ends).then(give)))
        .catch(() => give(undefined)).then(() => { if (--this.waiting === 0) this.rest() })
    })
  }

  /** Ends the helper. A request on its way is cancelled; later ones get a process of their own. */
  close(): void {
    this.off = true
    this.drop()
  }

  private rest(): void {
    if (!this.child) return
    this.hold(false)
    this.idle = setTimeout(() => { if (this.waiting === 0) this.drop() }, this.options.idleMs ?? 60_000)
    ;(this.idle as { unref?: () => void }).unref?.()
  }

  /** A resting helper must not keep a short `opencode run` from ending. */
  private hold(busy: boolean): void {
    for (const part of [this.child, this.child?.stdin, this.child?.stdout] as ({ ref?: () => void; unref?: () => void } | null | undefined)[]) {
      if (busy) part?.ref?.(); else part?.unref?.()
    }
  }

  private drop(kill = false): void {
    clearTimeout(this.idle)
    const child = this.child
    this.child = undefined
    if (!child) return
    child.stdin?.end() // it reads the end of its input and exits
    if (kill || this.off) child.kill("SIGTERM")
  }

  private start(): ChildProcess {
    this.starts++
    const child = spawn(this.options.executable, ["bridge", "--serve"], {
      cwd: this.options.cwd, env: { ...process.env, ...this.options.env }, stdio: ["pipe", "pipe", "ignore"], shell: false })
    child.stdout?.setEncoding("utf8") // a character can arrive in two halves
    child.stdin?.on("error", () => undefined) // it ended first; its exit says so
    child.on("error", () => undefined)
    child.on("exit", () => { if (this.child === child) this.child = undefined })
    return child
  }

  private exchange(request: string, ends: number): Promise<Answer | undefined> {
    if (this.off) return Promise.resolve(undefined)
    const none: Answer = { line: "", exitCode: null, timedOut: false, cancelled: false }
    if (Date.now() >= ends) return Promise.resolve({ ...none, timedOut: true })
    const child = (this.child ??= this.start())
    this.hold(true)
    return new Promise((resolve) => {
      let got = ""
      const done = (answer: Answer | undefined, end = false) => {
        clearTimeout(timer)
        child.stdout?.off("data", read)
        child.off("error", failed)
        child.off("close", closed)
        if (end && this.child === child) this.drop(true)
        resolve(answer)
      }
      const read = (chunk: string) => {
        got += chunk
        if (got.length > (this.options.maxOutputBytes ?? 1_000_000)) return done({ ...none, line: got.slice(0, 1000) }, true)
        if (!got.endsWith("\n")) return
        if (got === '{"stale":true}\n') return done(undefined, true) // Dridh was updated under it: it did nothing with the request
        if (got === '{"apart":true}\n') return done(undefined) // this one has to wait for a website: a process of its own does it
        done({ ...none, line: got.trimEnd(), exitCode: 0 })
      }
      const failed = (error: NodeJS.ErrnoException) => done({ ...none, spawnError: `${error.name}: ${error.message}` }, true)
      const closed = (exitCode: number | null) => {
        if (exitCode === NO_SUCH_OPTION && !got) { this.off = true; return done(undefined, true) }
        done(this.off ? { ...none, cancelled: true } : { ...none, line: got, exitCode })
      }
      const timer = setTimeout(() => done({ ...none, timedOut: true }, true), ends - Date.now())
      child.stdout?.on("data", read)
      child.on("error", failed)
      child.on("close", closed)
      child.stdin?.write(request + "\n")
    })
  }
}
