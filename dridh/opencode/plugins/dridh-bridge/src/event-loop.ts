/** The plugin's own subscription to OpenCode's events, and the oldest OpenCode Dridh works with. */

export const MIN_SUPPORTED_OPENCODE = "2.6.0"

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
 * The plugin owns its subscription: it never waits for `server.connected`. When the stream ends or fails it subscribes again, with a growing
 * delay when it cannot be opened. Events may have been missed until then, so `again` lets Dridh look at its records after every (re)subscription.
 */
export async function subscriptionLoop(options: {
  subscribe: () => AsyncIterable<unknown>
  again: () => void
  onEvent: (event: unknown) => void
  signal: AbortSignal
  delay?: (ms: number) => Promise<void>
}): Promise<void> {
  const wait = options.delay ?? ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)))
  for (let failures = 0, first = true; !options.signal.aborted; first = false) {
    if (!first) {
      await wait(failures === 0 ? 50 : backoff(failures - 1))
      if (options.signal.aborted) break
    }
    options.again()
    failures += 1
    try {
      for await (const event of options.subscribe()) { failures = 0; options.onEvent(event) }
    } catch {
      // the stream failed: subscribe again
    }
  }
}
