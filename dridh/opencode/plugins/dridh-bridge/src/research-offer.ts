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

// Only an explicit request counts, in the person's own words. "Research X", "investigate Y", "deep dive into Z",
// "market analysis of W", "compare vendors" - or an explicit browsing request ("search the web for ...", "browse ...",
// "check Reddit", "use the Browse MCP"). A message that asks to build, add, create, fix, implement or change something
// is never offered research, even when it mentions research, search or the web: it is work, not research.
const RESEARCH_WORDS = /\b(research(?:ing)?|investigate|deep[- ]dive|market analysis|compare (?:the )?vendors?)\b/i
const BROWSING_PHRASES = /\b(search the web|web search|browse|browsing|check reddit|on reddit|use the browse mcp|browse mcp)\b/i
const BUILD_WORDS = /\b(add|build|create|fix|implement|change|update|remove|refactor|write|make|rename|move|delete|migrate|upgrade|install)\b/i

/** An explicit research or browsing request that is not a request to build or change something. A plain question
 *  ("What is a message queue?") and a build request ("Add a research tab") match neither. */
export function isResearchRequest(text: string): boolean {
  const cleaned = String(text ?? "").replace(/\s+/g, " ").trim()
  if (!cleaned || cleaned.startsWith("/")) return false  // a slash command is the person running it themselves
  if (BUILD_WORDS.test(cleaned)) return false
  return RESEARCH_WORDS.test(cleaned) || BROWSING_PHRASES.test(cleaned)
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
