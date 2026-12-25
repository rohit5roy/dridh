// The compact status row both panels show (Jev, Search, Browse, Docker, Workspace), from the one
// Python payload (`dridh ui status`, also in `dridh ui state`). Python decides the states; this
// module only decides how they read: the row, each item's tone and text, and the first action.
// `tests/status-view.test.mjs` covers each state and the empty and partial cases.

/** What Jev said about a document, in words a person reads (Dridh's own record keeps the code). */
const JEV_WORDS: Record<string, string> = {
  READY_FOR_REVIEW: "says it is ready for review", REPAIR: "suggests changes", HUMAN_REQUIRED: "asks for your judgement",
  FALLBACK_DETERMINISTIC: "gave no advice", ADVICE_ONLY: "gave advice only",
}
export const jevSays = (decision?: string | null): string =>
  decision ? JEV_WORDS[decision] ?? String(decision).toLowerCase().replace(/_/g, " ") : "gave no advice"

export type StatusState = "ok" | "attention" | "off" | "unknown"

export interface StatusItem {
  id: string
  label: string
  state: StatusState
  reason: string
  action?: { label: string; command: string[] } | null
  checked_at?: string | null
  /** One line per other MCP server (Browse row): its own state, never the row's. */
  details?: { name: string; state: string; error?: string; note?: string }[]
}

export interface StatusPayload {
  items?: StatusItem[]
  summary?: string
  symbols?: Record<string, string>
  words?: Record<string, string>
  rule?: string
  legend?: { state: string; symbol: string; word: string; meaning: string }[]
}

const TONES: Record<string, string> = { ok: "success", attention: "attention", off: "muted", unknown: "muted" }
const FALLBACK: Record<string, string> = { ok: "●", attention: "▲", off: "○", unknown: "?" }

/** A state's tone name in the panel's palette (the symbol says it too, never colour alone). */
export function statusTone(state: string): string {
  return TONES[state] ?? "muted"
}

/** A state's symbol, from the payload's own map (one map for both panels). */
export function statusSymbol(state: string, symbols?: Record<string, string>): string {
  return (symbols ?? {})[state] ?? FALLBACK[state] ?? "?"
}

/** The one-line row, exactly as Python computed it (empty when nothing is set up to show). */
export function statusRow(payload?: StatusPayload | null): string {
  return payload?.summary ?? ""
}

/** The items as a panel reads them: known entries only, each with its symbol, tone and the text after it. */
export function statusEntries(payload?: StatusPayload | null): { id: string; label: string; state: string; symbol: string; tone: string; reason: string; action?: string; details?: string[] }[] {
  const words = payload?.words ?? {}
  return (payload?.items ?? [])
    .filter((item) => item && typeof item.id === "string" && item.state in TONES)
    .map((item) => ({
      id: item.id, label: item.label, state: item.state, symbol: statusSymbol(item.state, payload?.symbols),
      word: words[item.state] ?? item.state, tone: statusTone(item.state), reason: String(item.reason ?? ""),
      ...(item.action ? { action: item.action.label } : {}),
      details: (item.details ?? []).map((d) => String(d.note ?? `${d.name}: ${d.state}`)),
    }))
}

/** What needs a person: the attention items, in the order Python put them. */
export function statusAttention(payload?: StatusPayload | null): StatusItem[] {
  return (payload?.items ?? []).filter((item) => item?.state === "attention")
}

/** The first item that offers an action (the detail view runs it with Enter). */
export function firstAction(payload?: StatusPayload | null): { id: string; label: string; command: string[] } | undefined {
  const found = (payload?.items ?? []).find((item) => item?.action && Array.isArray(item.action.command))
  return found ? { id: found.id, label: found.action!.label, command: found.action!.command } : undefined
}

/** When Jev was last checked, in words (the payload keeps the time; the panels show it short). Empty when there is
 *  nothing to check yet (not configured): "not checked yet" after "Not configured" says nothing. */
export function checkedLine(item?: StatusItem | null): string {
  const at = item?.checked_at
  if (at) return `last checked ${String(at).slice(0, 16).replace("T", " ")}`
  return item?.state === "unknown" ? "not checked yet" : ""
}
