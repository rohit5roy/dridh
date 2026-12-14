// The "Start research on this?" offer: a deterministic second chance when the Coordinator answered a
// message that clearly asked for research without starting any (a free model guessed instead of
// offering it, in a real session). Conservative by design: only an explicit research request in the
// person's own words matches, only after the turn ended, only once per message, and nothing starts
// without the person's click.
//
// The Coordinator's prompt says the same (coordinator.md); this is the check that does not depend on
// the model following it. `tests/research-offer.test.mjs` covers the wording both ways.

export interface TurnState {
  /** The person's message. */
  text: string
  /** Whether any research operation ran during the turn. */
  researchCalled: boolean
  /** Whether the turn ended (only then is the offer shown). */
  turnEnded: boolean
  /** Whether this message was already offered. */
  offered: boolean
  /** The agent that answered, when known: the offer is for the Coordinator's turns. */
  agent?: string
}

const RESEARCH_WORDS = /\b(research|investigate|deep[- ]dive|market analysis|competitive analysis|compare vendors?|vendor comparison|feasibility|technology assessment)\b/i
const SOURCE_WORDS = /\b(browse|browser|web|internet|reddit|github|docs?|documentation|sources?|search)\b/i

/** An explicit research request, in the person's words: a research word, or browsing/sources asked for with a
 *  question that wants them gathered ("check Reddit for ...", "search the web for ..."). A plain question
 *  ("What is a message queue?") matches neither. */
export function isResearchRequest(text: string): boolean {
  const cleaned = String(text ?? "").replace(/\s+/g, " ").trim()
  if (!cleaned || cleaned.startsWith("/")) return false  // a slash command is the person running it themselves
  if (RESEARCH_WORDS.test(cleaned)) return true
  return SOURCE_WORDS.test(cleaned) && /\b(for|about|on|into|check|find|look|gather|collect)\b/i.test(cleaned)
}

/** The one line to show, or null: only after the Coordinator's turn ended, with no research run, once per message,
 *  and only for an explicit request. */
export function offerFor(turn: TurnState): string | null {
  if (turn.offered || turn.researchCalled || !turn.turnEnded) return null
  if (turn.agent !== undefined && turn.agent !== "dridh/coordinator") return null
  if (!isResearchRequest(turn.text)) return null
  const short = turn.text.replace(/\s+/g, " ").trim().slice(0, 120)
  return `Start research on this? "${short}${turn.text.trim().length > 120 ? "…" : ""}"`
}

/** The text of an inbox item, whichever shape the message part has (read defensively: the schema may add fields). */
export function inboxText(item: unknown): string {
  const value = item as { text?: unknown; prompt?: { text?: unknown }; parts?: { type?: unknown; text?: unknown }[] } | undefined
  if (typeof value?.text === "string") return value.text
  if (typeof value?.prompt?.text === "string") return value.prompt.text
  const parts = Array.isArray(value?.parts) ? value.parts : []
  return parts.filter((part) => part && (part.type === "text" || part.type === undefined) && typeof part.text === "string")
    .map((part) => String(part.text)).join("\n")
}
