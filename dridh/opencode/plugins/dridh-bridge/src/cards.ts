// What the chat shows: one short card per thing, plain text, never a wide table.
//
// A card is the form's title and description (a form's reply starts no model turn; a synthetic message would
// start one, and a command can only show text through the same paths). A decision card says what it is, what
// the person agrees to, what each answer does and what can still be changed; a read-only card (status, a
// dossier section) is a form whose answers are OK / Show next section / Show sources.
// tests/cards.test.mjs holds the golden text for generic fixtures.

import type { PendingDecision } from "./decision-forms.js"

export const MAX_CARD_CHARS = 1600  // what the apps show whole; longer content is split into steps

export interface Card {
  readonly title: string
  readonly description: string
}

/** Cut text at a word boundary under the limit, saying that it was cut. */
export function fit(text: string, limit: number = MAX_CARD_CHARS): string {
  const value = String(text ?? "").trim()
  if (value.length <= limit) return value
  const cut = value.slice(0, limit - 1)
  return cut.slice(0, Math.max(cut.lastIndexOf(" "), cut.lastIndexOf("\n"))) + "…"
}

/** A decision card: what it is, exactly what is agreed, what each answer does, and what can change. */
export function decisionCard(decision: PendingDecision): Card {
  const answers = decision.answers.map((answer) => `- ${answer.label}`).join("\n")
  const lines = [
    decision.title,
    "",
    `What it is: ${decision.question}`,
    "",
    "What you agree to:",
    ...(decision.revision !== undefined || decision.sha256
      ? [`- ${decision.subject}${decision.revision !== undefined ? `, revision ${decision.revision}` : ""}${decision.sha256 ? ` (SHA-256 ${decision.sha256.slice(0, 12)}…)` : ""}`]
      : [`- ${decision.subject}`]),
    ...decisionDetails(decision),
    "",
    "What each answer does:",
    answers,
    "",
    decision.continues ? "After an answer that continues: Dridh hands the same work back to the Coordinator." : "Nothing else runs after the answer.",
    "You can still change your mind before you submit, and a changed object is never decided on an old card.",
  ]
  return { title: fit(decision.title, 120), description: fit(lines.join("\n")) }
}

/** The decision's own detail lines (the brief, the comparison, the limits), as the card lists them. */
function decisionDetails(decision: PendingDecision): string[] {
  const details = String((decision as { detail?: string }).detail ?? "").trim()
  return details ? details.split("\n").map((line) => `- ${line}`) : []
}

/** A read-only card (the status, a dossier section): a form with OK / Show next section / Show sources. */
export function readOnlyCard(title: string, body: string, options?: { next?: boolean; sources?: boolean }): Card {
  const answers = ["OK", ...(options?.next ? ["Show next section"] : []), ...(options?.sources ? ["Show sources"] : [])]
  return { title: fit(title, 120), description: fit([body.trim(), "", `Answers: ${answers.join(" / ")}`].join("\n")) }
}

/** The status card: what Dridh checked, the feature and its documents, research, and the one next step. */
export function statusCard(state: {
  status?: { summary?: string; items?: { label: string; state: string; reason?: string }[] }
  feature?: { name?: string; stage_label?: string } | null
  documents?: Record<string, { status?: string } | undefined>
  research?: { sessions?: { session_id: string; state: string; shown_as?: string }[] }
  human_action?: { text?: string }
}): Card {
  const lines: string[] = ["Environment:"]
  for (const item of state.status?.items ?? []) lines.push(`- ${item.label}: ${item.state}${item.reason ? ` - ${item.reason}` : ""}`)
  lines.push("", state.feature?.name ? `Feature: ${state.feature.name} (${state.feature.stage_label ?? ""})` : "Feature: none yet")
  const documents = Object.entries(state.documents ?? {}).filter(([, doc]) => doc)
  lines.push("Documents: " + (documents.length ? documents.map(([key, doc]) => `${key} ${String(doc?.status ?? "").toLowerCase()}`).join(", ") : "none"))
  const sessions = state.research?.sessions ?? []
  lines.push("Research: " + (sessions.length ? sessions.map((s) => `${s.session_id} ${s.shown_as ?? s.state}`).join(", ") : "none"))
  if (state.human_action?.text) lines.push("", `Next step: ${state.human_action.text}`)
  return readOnlyCard("Dridh status", lines.join("\n"))
}
