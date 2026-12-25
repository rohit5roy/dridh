/**
 * One running copy of a plugin part per process.
 *
 * When Dridh's files are replaced (an update, `/reload`), OpenCode's terminal app loads the new copy and leaves the old one
 * running: its timers go on, and each copy reads Dridh's state for itself. So the new copy ends the one before it. The way to
 * end it is kept on `globalThis`, which both copies share; a module's own variables would be new with each load.
 */
type End = () => void

/** Ends the previous copy called `name`, if one runs, and returns how this copy says what ending it takes. */
export function takeOver(name: string, scope: Record<symbol, unknown> = globalThis as unknown as Record<symbol, unknown>): (end: End) => void {
  const key = Symbol.for(name)
  const ends: End[] = []
  let ended = false
  const previous = scope[key]
  scope[key] = () => {
    if (ended) return
    ended = true
    for (const end of ends.splice(0)) try { end() } catch { /* the others still end */ }
  }
  if (typeof previous === "function") (previous as End)()
  return (end) => { if (ended) end(); else ends.push(end) }
}
