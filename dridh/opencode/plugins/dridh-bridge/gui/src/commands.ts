/**
 * Which Dridh commands the desktop panel may run, and the shape of every reply. Shared by the window and the desktop
 * app's main process; no Node or browser APIs here, so the tests run it directly.
 *
 * The main process refuses anything not listed, so even a bug in the window cannot reach another command. Decisions
 * (CONFIRM) only ever run with the person's typed confirmation; commands that agents run (generate, gate, import,
 * validate, ledger draft, ...) are not listed at all.
 */

/** Read-only views the panel shows. */
export const READ: readonly (readonly string[])[] = [
  ["ui", "state"],
  ["ui", "document"],
  ["ui", "documents"],
  ["ui", "repositories"],
  ["ui", "journeys"],
  ["ui", "jev"],
  ["ui", "health"],
  ["ui", "research-dossier"],
  ["ui", "research-view"],
  ["ui", "stamp"],
  ["jev", "models"],
  ["jev", "check"],
]

/** Records a person makes without a typed confirmation, as in the terminal panel: ticking a checklist item, and the
 *  repository list (adding a repository, or cloning a missing one into the folder the person confirmed in the dialog). */
export const RECORD: readonly (readonly string[])[] = [
  ["reviews", "checklist"],
  ["repo", "add"],
  ["repo", "clone"],
  ["repo", "move"],
  ["jev", "add"],
  ["jev", "use"],
  ["jev", "remove"],
  ["jev", "first-run"], // the first health check: saves a provider that already works, or says what was found
  ["searxng", "first-run"], // the first health check: starts the project's web search if needed and runs one real search
  ["feature", "create"],
  ["ideator", "start"],
  ["init", "--mode"],
  ["research", "start"],
  ["research", "stop"],
  ["research", "resume"],
  ["research", "close"],
  // The research brief: agree it, ask for changes, or cancel before anything is gathered (one action, not typed).
  ["research", "agree"],
  ["research", "change"],
  ["research", "cancel"],
  ["research", "owner"], // who owns a publisher's domain, as the person states it
  // A feature's execution run and its automation, paused and resumed as research is (the run's resume drives it in a
  // background process: permittedRecord insists on --background, so the panel never waits on a run).
  ["execute", "pause"],
  ["execute", "stop"],
  ["execute", "resume"],
  ["automation", "pause"],
  ["automation", "resume"],
  ["automation", "stop"],
]

/** A record the panel may make: listed above, and a run is resumed only in the background. */
export function permittedRecord(args: readonly string[]): boolean {
  if (!permitted(RECORD, args)) return false
  return !(args[0] === "execute" && args[1] === "resume") || args.includes("--background")
}

/** Records that may take long (a clone); every other command must answer within a minute. */
export const SLOW: readonly (readonly string[])[] = [
  ["repo", "add"],
  ["repo", "clone"],
  ["searxng", "first-run"], // the first web search can wait for the SearXNG image to download
]

/** Decisions. Each one asks for the typed confirmation Dridh shows; the person types it in the app's dialog. */
export const CONFIRM: readonly (readonly string[])[] = [
  ["ideator", "approve"],
  ["designer", "approve"],
  ["planner", "approve"],
  ["deliver", "merge"],
  ["research", "approve"],
  ["research", "reject"],
  ["research", "request-changes"],
  ["research", "confirm"], // the comparison: options, criteria, weights and assumptions together
  ["research", "accept"], // findings of an approved dossier, for a feature (needs a terminal: run in the helper's)
  ["research", "budget"], // raise a paused session's limits: a person's decision, typed in the helper's terminal
  ["research", "continue"], // continue the same session (resume within budget, then the Coordinator hands it back)
  ["quality", "accept"], // one engineering finding, with its reason, scope and expiry: the helper types the confirmation
  ["workspace", "recreate"], // the status row's fix for an old or corrupt workspace: backed up and moved aside, with the typed confirmation
  ["workspace", "relocate"], // the status row's fix for a project that moved
  ["jev", "key"], // a provider's key, typed into a password field and passed to Dridh through its terminal only
]

/** Options the panel never passes itself: the project comes from the session, and the output format is fixed. */
const RESERVED = /^--(project|workspace|json)(=|$)/

/** True when `args` starts with one of `allowed` and carries no option the runner sets itself. */
export function permitted(allowed: readonly (readonly string[])[], args: readonly string[]): boolean {
  if (!Array.isArray(args) || args.some((arg) => typeof arg !== "string" || RESERVED.test(arg))) return false
  return allowed.some((prefix) => prefix.length <= args.length && prefix.every((word, i) => args[i] === word))
}

export interface Failure {
  readonly message: string
  readonly code?: string
  readonly recovery?: string
}

/** Every reply from the main process: the command's data, or why it failed. Sent across as JSON text. */
export type Reply<T = unknown> = { readonly ok: true; readonly data: T } | { readonly ok: false; readonly error: Failure }

export const success = <T>(data: T): string => JSON.stringify({ ok: true, data } satisfies Reply<T>)

export const failure = (error: unknown): string => {
  const e = error as { message?: unknown; code?: unknown; recovery?: unknown }
  const message = typeof e?.message === "string" && e.message ? e.message : String(error)
  return JSON.stringify({
    ok: false,
    error: { message, ...(typeof e?.code === "string" ? { code: e.code } : {}), ...(typeof e?.recovery === "string" ? { recovery: e.recovery } : {}) },
  } satisfies Reply)
}

/** Reads a reply; a malformed one becomes a failure rather than an exception in the panel. */
export function readReply<T = unknown>(text: string): Reply<T> {
  try {
    const value = JSON.parse(text) as Reply<T>
    if (value && typeof value === "object" && typeof value.ok === "boolean") return value
  } catch { /* fall through */ }
  return { ok: false, error: { message: "Dridh returned an unreadable reply." } }
}

/** A decision waiting for the person's typed confirmation. */
export interface Challenge {
  readonly id: string
  /** What Dridh printed before asking: the document, its revision, the reviewer. */
  readonly summary: string
  /** The exact text Dridh asks the person to type (empty for a secret). */
  readonly expected: string
  /** Dridh asks for a secret (a provider's key): shown as a password field, never compared or stored by the app. */
  readonly secret?: boolean
}

/** The interpreter named on a script's first line (`#!/path/python3` or `#!/usr/bin/env python3`), if it is Python. */
export function pythonFromShebang(firstLine: string): string[] | undefined {
  if (!firstLine.startsWith("#!")) return undefined
  const words = firstLine.slice(2).trim().split(/\s+/).filter(Boolean)
  if (!words.length) return undefined
  const program = words[0].endsWith("/env") ? words.slice(1) : words
  return program.length && /python[0-9.]*$/.test(program[0]) ? program : undefined
}

/** The folder next to the anchor: where Dridh proposes to clone a repository. Only a proposal; the person edits it. */
export function besideAnchor(anchorPath: string, name: string): string {
  const separator = anchorPath.includes("\\") && !anchorPath.includes("/") ? "\\" : "/"
  const parent = anchorPath.replace(/[\\/]+$/, "").replace(/[\\/][^\\/]*$/, "")
  return `${parent || separator}${parent.endsWith(separator) ? "" : separator}${name}`
}

/** URLs Git clones from (https, ssh, file, or user@host:path), as opposed to a folder on this computer. */
export function isRepositoryUrl(text: string): boolean {
  return /^[a-z][a-z0-9+.-]*:\/\/\S+$/i.test(text.trim()) || /^[\w.-]+@[\w.-]+:\S+$/.test(text.trim())
}
