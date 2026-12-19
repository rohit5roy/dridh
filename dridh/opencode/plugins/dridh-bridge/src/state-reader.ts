/**
 * One reader of `dridh ui state` per workspace folder, shared by every panel, the desktop watcher and anything else that
 * wants the state. It exists so that an idle panel costs nothing:
 *
 * - at most one `ui state` runs at a time; every subscriber gets its result (a late subscriber gets the last one at once);
 * - it runs only when Dridh's stamp file changed, after an action (`refresh`), or on a slow fallback (30 s);
 * - the stamp is a small file Dridh writes whenever research or the workspace changes: it is read with the file system,
 *   never by starting Python;
 * - polling pauses when nothing is visible (no subscriber, or `visible()` is false) and resumes with a read;
 * - a failure backs off (2 s, 4 s ... 60 s) instead of retrying every tick;
 * - `dispose` clears every timer.
 *
 * No Node or browser API here: the clock, timers and both readers are given, so the tests drive it with fake timers.
 */

export interface Timers {
  setInterval(handler: () => void, ms: number): unknown
  clearInterval(handle: unknown): void
  setTimeout(handler: () => void, ms: number): unknown
  clearTimeout(handle: unknown): void
}

export interface StateReaderOptions<State> {
  /** Runs `dridh ui state` (for the folder this reader is for) and returns its data; throws on failure. */
  readState: () => Promise<State>
  /** The stamp file's current content, or undefined when there is none. A file read, never a process. */
  readStamp: () => Promise<string | undefined>
  /** False while no Dridh panel can be seen (the window is hidden, the session closed): polling pauses. */
  visible?: () => boolean
  timers?: Timers
  /** The clock in milliseconds (Date.now by default; the tests drive their own). */
  now?: () => number
  stampEveryMs?: number
  fallbackEveryMs?: number
  maxBackoffMs?: number
}

export interface StateSnapshot<State> { state?: State; error?: unknown; at?: number }

export interface StateReader<State> {
  subscribe(listener: (snapshot: StateSnapshot<State>) => void): () => void
  /** Read now (after an action), joining a read already in flight. */
  refresh(): Promise<StateSnapshot<State>>
  /** Poll or pause again after `visible()` changed. */
  wake(): void
  dispose(): void
  readonly stats: { stateReads: number; stampReads: number; subscribers: number; failures: number }
}

const REAL: Timers = {
  setInterval: (handler, ms) => setInterval(handler, ms),
  clearInterval: (handle) => clearInterval(handle as ReturnType<typeof setInterval>),
  setTimeout: (handler, ms) => setTimeout(handler, ms),
  clearTimeout: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
}

export function createStateReader<State>(options: StateReaderOptions<State>): StateReader<State> {
  const timers = options.timers ?? REAL
  const stampEvery = options.stampEveryMs ?? 1500
  const fallbackEvery = options.fallbackEveryMs ?? 30_000
  const maxBackoff = options.maxBackoffMs ?? 60_000
  const listeners = new Set<(snapshot: StateSnapshot<State>) => void>()
  const stats = { stateReads: 0, stampReads: 0, subscribers: 0, failures: 0 }
  let snapshot: StateSnapshot<State> = {}
  let inFlight: Promise<StateSnapshot<State>> | undefined
  let lastStamp: string | undefined
  let lastRead = 0
  let failures = 0
  let retryAt = 0
  let stampTimer: unknown
  let disposed = false
  const now = options.now ?? (() => Date.now())

  const active = () => !disposed && listeners.size > 0 && (options.visible ? options.visible() : true)

  const read = (): Promise<StateSnapshot<State>> => {
    if (inFlight) return inFlight
    stats.stateReads++
    inFlight = options.readState().then(
      (state) => { failures = 0; retryAt = 0; snapshot = { state, at: now() }; return snapshot },
      (error) => {
        stats.failures++
        failures++
        retryAt = now() + Math.min(maxBackoff, 1000 * 2 ** failures)
        snapshot = { state: snapshot.state, error, at: now() }
        return snapshot
      },
    ).then((result) => {
      inFlight = undefined
      lastRead = now()
      for (const listener of [...listeners]) listener(result)
      return result
    })
    return inFlight
  }

  const tick = async () => {
    if (!active()) return
    stats.stampReads++
    let stamp: string | undefined
    try { stamp = await options.readStamp() } catch { stamp = undefined }
    if (!active() || now() < retryAt) return
    const changed = stamp !== undefined && stamp !== lastStamp
    const stale = now() - lastRead >= fallbackEvery
    if (stamp !== undefined) lastStamp = stamp
    if (changed || stale) await read()
  }

  const start = () => {
    if (stampTimer === undefined && !disposed) stampTimer = timers.setInterval(() => void tick(), stampEvery)
  }
  const stop = () => {
    if (stampTimer !== undefined) { timers.clearInterval(stampTimer); stampTimer = undefined }
  }

  return {
    subscribe(listener) {
      listeners.add(listener)
      stats.subscribers = listeners.size
      start()
      if (snapshot.at !== undefined) listener(snapshot)
      else void read()
      return () => {
        listeners.delete(listener)
        stats.subscribers = listeners.size
        if (listeners.size === 0) stop()
      }
    },
    refresh() { retryAt = 0; return read() },
    wake() { if (active()) { start(); if (now() - lastRead >= fallbackEvery) void read() } else stop() },
    dispose() { disposed = true; listeners.clear(); stats.subscribers = 0; stop() },
    stats,
  }
}

/** One shared reader per workspace folder, with each caller counted: the last to let go disposes it. */
export function readerRegistry<State>(make: (folder: string) => StateReader<State>) {
  const readers = new Map<string, { reader: StateReader<State>; holders: number }>()
  return {
    acquire(folder: string): { reader: StateReader<State>; release: () => void } {
      let entry = readers.get(folder)
      if (!entry) { entry = { reader: make(folder), holders: 0 }; readers.set(folder, entry) }
      entry.holders++
      const held = entry
      let released = false
      return { reader: held.reader, release() {
        if (released) return
        released = true
        if (--held.holders <= 0) { held.reader.dispose(); readers.delete(folder) }
      } }
    },
    size: () => readers.size,
    disposeAll() { for (const { reader } of readers.values()) reader.dispose(); readers.clear() },
  }
}
