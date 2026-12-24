/**
 * What the plugin tells Dridh about Researcher conversations (RESEARCH.md §3.2).
 *
 * - One cursor per bound OpenCode session, advanced by EVERY durable event whose aggregate ID is that session (steps,
 *   tool calls, compactions, executions), never by another conversation's events or events with no durable envelope.
 *   A gap is a skipped number in that cursor, never a jump between execution events.
 * - `continuousFrom` is the lowest sequence number since which the cursor saw every event: Dridh pairs a terminal event
 *   with its execution only when the history since the execution's start is continuous.
 * - Execution events are forwarded with their sequence number, event ID and `continuousFrom`; a gap asks for
 *   reconciliation.
 * - `time.idle` observations are reported in three explicit states, never as a bare missing value.
 */

export const EXECUTION_EVENTS = ["session.execution.started", "session.execution.succeeded", "session.execution.failed",
  "session.execution.interrupted"] as const
/** A model step's end, with the tokens and cost OpenCode reports for it: Dridh counts them against the research budget. */
export const USAGE_EVENTS = ["session.step.ended"] as const
export const MIN_SUPPORTED_OPENCODE = "2.6.0"

export type Forward = {
  sessionID: string
  type: string
  seq: number
  eventID: string
  continuousFrom: number
  data: Record<string, unknown>
}

export type IdleObservation = { state: "value"; value: number } | { state: "unset" } | { state: "unavailable" }

type Cursor = { last: number; continuousFrom: number }

type DurableEvent = {
  id?: unknown
  type?: unknown
  durable?: { aggregateID?: unknown; seq?: unknown }
  data?: unknown
}

export class ResearchEvents {
  private readonly cursors = new Map<string, Cursor>()
  private readonly sawIdleValue = new Set<string>()
  readonly bound = new Set<string>()

  bind(sessionID: string): void {
    this.bound.add(sessionID)
  }

  cursor(sessionID: string): Cursor | undefined {
    return this.cursors.get(sessionID)
  }

  /** Every re-subscription is a possible loss: the next event of each bound session starts a new continuous run. */
  resubscribed(): void {
    for (const cursor of this.cursors.values()) cursor.continuousFrom = Number.POSITIVE_INFINITY
  }

  /** Apply one event of the global stream. Returns what to forward and whether a gap needs reconciliation. */
  onEvent(raw: unknown): { forward?: Forward; gap?: string } {
    const event = raw as DurableEvent
    const aggregate = event?.durable?.aggregateID
    const seq = event?.durable?.seq
    if (typeof aggregate !== "string" || typeof seq !== "number" || !Number.isInteger(seq) || !this.bound.has(aggregate)) return {}
    const cursor = this.cursors.get(aggregate)
    let gap: string | undefined
    if (cursor === undefined) {
      this.cursors.set(aggregate, { last: seq, continuousFrom: seq })
    } else if (seq <= cursor.last) {
      return {} // a duplicate or an older event: nothing new
    } else {
      if (seq !== cursor.last + 1 || cursor.continuousFrom === Number.POSITIVE_INFINITY) {
        cursor.continuousFrom = seq
        if (seq !== cursor.last + 1) gap = aggregate
      }
      cursor.last = seq
    }
    const type = typeof event.type === "string" ? event.type : ""
    if (!(EXECUTION_EVENTS as readonly string[]).includes(type) && !(USAGE_EVENTS as readonly string[]).includes(type)) return gap ? { gap } : {}
    const current = this.cursors.get(aggregate)!
    const data = (event.data && typeof event.data === "object" ? event.data : {}) as Record<string, unknown>
    return {
      forward: { sessionID: aggregate, type, seq, eventID: typeof event.id === "string" ? event.id : `seq-${seq}`,
        continuousFrom: current.continuousFrom, data: pick(type, data) },
      ...(gap ? { gap } : {}),
    }
  }

  /** Classify a `session.get` response for `time.idle` (the observation contract). */
  classify(sessionID: string, read: { ok: boolean; version?: string; info?: unknown }): IdleObservation {
    const unavailable: IdleObservation = { state: "unavailable" }
    if (!read.ok || !supported(read.version)) return unavailable
    const info = read.info as { id?: unknown; time?: unknown } | undefined
    if (!info || typeof info !== "object" || typeof info.id !== "string") return unavailable
    const time = info.time as { created?: unknown; updated?: unknown; idle?: unknown } | undefined
    if (!time || typeof time !== "object" || typeof time.created !== "number" || typeof time.updated !== "number") return unavailable
    if (!("idle" in time) || time.idle === undefined) {
      return this.sawIdleValue.has(sessionID) ? unavailable : { state: "unset" } // never "reset" to unset
    }
    const idle = time.idle
    if (typeof idle !== "number" || !Number.isInteger(idle) || idle < 0) return unavailable
    this.sawIdleValue.add(sessionID)
    return { state: "value", value: idle }
  }
}

/** The conversation's whole usage as OpenCode keeps it (`session.get`), or undefined when it does not say. */
export function usageTotals(info: unknown): Record<string, unknown> | undefined {
  const found = info as { tokens?: unknown; cost?: unknown } | undefined
  if (!found || typeof found.tokens !== "object" || !found.tokens || typeof found.cost !== "number") return undefined
  return pick("session.step.ended", { tokens: found.tokens, cost: found.cost })
}

/** OpenCode's record of the conversation's latest execution: its start, the last end, and how that ended. */
export function turnOf(info: unknown): { busy?: number; idle?: number; outcome?: string } {
  const found = info as { time?: { busy?: unknown; idle?: unknown }; outcome?: unknown } | undefined
  const { busy, idle } = found?.time ?? {}
  return { ...(typeof busy === "number" ? { busy } : {}), ...(typeof idle === "number" ? { idle } : {}),
    ...(typeof found?.outcome === "string" ? { outcome: found.outcome } : {}) }
}

function pick(type: string, data: Record<string, unknown>): Record<string, unknown> {
  if (type === "session.step.ended") { // only the figures: never the model's text, files or snapshot
    const tokens = (data.tokens && typeof data.tokens === "object" ? data.tokens : {}) as Record<string, unknown>
    const cache = (tokens.cache && typeof tokens.cache === "object" ? tokens.cache : {}) as Record<string, unknown>
    const n = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : undefined)
    return { tokens: { input: n(tokens.input), output: n(tokens.output), reasoning: n(tokens.reasoning), cache: { read: n(cache.read), write: n(cache.write) } },
      cost: n(data.cost) }
  }
  if (type === "session.execution.interrupted") return { reason: data.reason }
  if (type === "session.execution.failed") {
    const error = (data.error && typeof data.error === "object" ? data.error : {}) as Record<string, unknown>
    return { error: { type: String(error.type ?? ""), message: String(error.message ?? "").slice(0, 500) } }
  }
  return {}
}

export function supported(version: string | undefined): boolean {
  if (!version) return false
  const parse = (v: string) => v.replace(/^v/, "").split(/[.-]/).slice(0, 3).map((part) => Number.parseInt(part, 10))
  const [a, b] = [parse(version), parse(MIN_SUPPORTED_OPENCODE)]
  if (a.some(Number.isNaN)) return false
  for (let i = 0; i < 3; i++) if ((a[i] ?? 0) !== (b[i] ?? 0)) return (a[i] ?? 0) > (b[i] ?? 0)
  return true
}

/** Growing delays for re-subscribing to the event stream: 1 s, 2 s, 4 s ... capped at 60 s. */
export function backoff(attempt: number): number {
  return Math.min(60_000, 1000 * 2 ** Math.max(0, attempt))
}

/**
 * The plugin's event subscription (RESEARCH.md §3.2). The plugin owns it: it never waits for `server.connected`. At the
 * start and after every re-subscription it reconciles each bound Researcher conversation (the stream may have lost
 * events in between); when the stream ends or fails it re-subscribes with a growing delay, telling the cursors so.
 */
export async function subscriptionLoop(options: {
  subscribe: () => AsyncIterable<unknown>
  research: ResearchEvents
  reconcile: (sessionID: string) => void
  onEvent: (event: unknown) => void
  signal: AbortSignal
  delay?: (ms: number) => Promise<void>
  later?: (check: () => void) => void
}): Promise<void> {
  const wait = options.delay ?? ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)))
  const later = options.later ?? ((run: () => void) => { setTimeout(run, 2000).unref() })
  const check = () => { for (const sessionID of options.research.bound) options.reconcile(sessionID) }
  // OpenCode cuts a subscriber off that falls behind in a busy moment, and what happens until it is back is missed: a
  // stream that worked is taken up again at once. The growing delay is for one that cannot be opened.
  for (let failures = 0, first = true; !options.signal.aborted; first = false) {
    if (!first) {
      options.research.resubscribed()
      await wait(failures === 0 ? 50 : backoff(failures - 1))
      if (options.signal.aborted) break
      later(() => { if (!options.signal.aborted) check() })  // an end that fell in between is read, not awaited
    }
    check()
    failures += 1
    try {
      for await (const event of options.subscribe()) { failures = 0; options.onEvent(event) }
    } catch {
      // the stream failed: re-subscribe
    }
  }
}
