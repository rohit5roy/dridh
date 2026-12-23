// A pending decision as a chat form (OpenCode 2.6+ provides ctx.session.form; on older servers decisions stay
// in the panels and the CLI). Pure rules only, so they are tested without the host:
//
// * one form per decision, not per poll: its identity is the object, the revision and the hash;
// * the choice is a string field with options, OpenCode's own single choice (its question tool uses the same): alone in a
//   form, choosing it with Enter or a click answers the form. A multiselect capped at one only toggles, and leaves the
//   person looking for a Submit tab; it is kept for questions that really take several answers;
// * a form does not scroll in the terminal: what does not fit pushes the choices off the screen. So text is kept to
//   MAX_LINES, and the rest is read page by page;
// * the revision and hash ride in the form's metadata, so an outdated reply can be refused;
// * the Coordinator is woken only when the answer moves work on, with the same object ID.

export interface DecisionAnswer {
  readonly value: string
  readonly label: string
}

export interface PendingDecision {
  readonly kind: string          // research.plan, research.budget, document.design, ...
  readonly subject: string       // RS-900, the design path
  readonly title: string         // one line: what it is
  readonly question: string      // what the person is asked
  readonly answers: readonly DecisionAnswer[]
  readonly revision?: number | string | null
  readonly sha256?: string
  readonly continues?: string    // what the Coordinator should do after an affirmative answer
  readonly fields?: readonly string[]  // extra inputs this decision asks for (research.budget: "limit")
  readonly report?: { readonly exists: boolean; readonly revision?: number | null }  // a dossier decision: is its readable report written?
  readonly checklist?: readonly string[]  // a document in review: the checklist items still open
  readonly detail?: string       // what is being decided, written by Dridh from its records (paragraphs and bullets)
  readonly limit?: { readonly name?: string; readonly label?: string; readonly current: number; readonly suggested: number; readonly decimal?: boolean }  // research.budget: which limit, where it is, and a next one
  readonly inputs?: Record<string, readonly Record<string, unknown>[]>  // an action: what each answer still asks, in a follow-up form
  readonly offer?: boolean       // an action the person may choose at any time (/dridh-actions), not one that waits
  readonly long?: readonly string[]  // an action's answers that run for minutes: a progress card, then the result
}

/** Answers that show something and decide nothing: the plugin answers them with a card, then posts the decision again. */
export const SHOW_ANSWERS: readonly string[] = ["show-plan", "next-section", "show-sources", "write-report", "show-all"]

/** The answers that need a reason: Python refuses an empty one for these, and the form shows the field only for them. */
export const REASON_ANSWERS: readonly string[] = ["reject", "request-changes"]

/** The answer that is no decision: the person gives another name, and Dridh posts the same decision again with it. */
export const CHANGE_NAME = "change-name"
export const TICK = "tick-checklist"

/** How many rows of text stand above a decision's choices, and above a card's two: what leaves them on screen in a terminal
 *  of 80 by 24. A choice that is not seen can still be chosen by its number, so none may be pushed off. */
export const MAX_LINES = 11
export const PAGE_LINES = 12
const LINE_CHARS = 68

/** The rows a text takes when it is wrapped. */
export function rowsOf(text: string): number {
  return text.split("\n").reduce((rows, line) => rows + Math.max(1, Math.ceil(line.trimEnd().length / LINE_CHARS)), 0)
}

/** A text as pages that each fit above the choices. It breaks between lines, and inside one only when that line alone is
 *  more than a page. Nothing is left out. */
export function pagesOf(text: string, rows = PAGE_LINES): string[] {
  const pages: string[] = []
  let page: string[] = []
  const close = (): void => {
    const body = page.join("\n").replace(/^\n+|\s+$/g, "")
    if (body) pages.push(body)
    page = []
  }
  const pieces = text.split("\n").flatMap((line) => {
    if (rowsOf(line) <= rows) return [line]
    const parts = [""]
    for (const word of line.split(" ")) {
      const last = parts[parts.length - 1]
      if (last && last.length + word.length + 1 > rows * LINE_CHARS * 0.9) parts.push(word)
      else parts[parts.length - 1] = last ? `${last} ${word}` : word
    }
    return parts
  })
  for (const line of pieces) {
    if (page.length && rowsOf([...page, line].join("\n")) > rows) close()
    page.push(line)
  }
  close()
  return pages.length ? pages : [""]
}

/** Text without bold marks: the terminal's form shows them as they are written. */
export const plain = (text: string): string => text.replace(/\*\*(.+?)\*\*/g, "$1")

/** One choice of several: choosing it is the answer. */
export function choiceField(title: string, description: string | undefined, options: readonly { value: string; label: string }[]): Record<string, unknown> {
  return { key: "answer", type: "string", title, ...(description ? { description } : {}), required: true, options: [...options] }
}

/** Who is deciding, said where the person reads the question. */
export function decidingAs(reviewer: string): string {
  return `Deciding as ${reviewer}.`
}

/** The decision form's fields, in the shape the server takes (a non-empty list, each with its key). OpenCode's app turns
 *  every field into a page and ignores `when` when it pages, so a field that only some answers need would be a page for
 *  all of them. The decision form is therefore one field, the choice, and what only some answers need is asked in a
 *  short form of its own after it (see `followupFor`):
 *  - the name is known: the choice alone, with the question and "Deciding as <name>." as its text, and "Change my name" as
 *    one more choice. A decision is the choice and Send;
 *  - the name is not known: the choice and the name, on a page of its own, asked this once. */
export function formFields(decision: PendingDecision, reviewer = "", note = ""): Record<string, unknown>[] {
  const options = decision.answers.map((answer) => ({ value: answer.value, label: answer.label }))
  const detail = decision.detail ? pagesOf(plain(decision.detail), MAX_LINES) : []
  if (detail.length > 1 && !decision.answers.some((answer) => answer.value === "show-plan")) options.push({ value: "show-all", label: "Show all of it" })
  if (reviewer) options.push({ value: CHANGE_NAME, label: "Change my name" })
  const asked = /[.?!]$/.test(decision.question) ? decision.question : `${decision.question}.`
  // the app shows a field's description in place of its title: so it is the whole text, as paragraphs. A note (an answer that
  // was not recorded) comes first; then what is being decided; then who is deciding.
  const text = [note, decision.detail ? detail[0] + (detail.length > 1 ? "\n\u2026" : "") : asked, reviewer ? decidingAs(reviewer) : ""]
    .filter(Boolean).join("\n\n")
  const fields: Record<string, unknown>[] = [choiceField(decision.question, reviewer || decision.detail || note ? text : undefined, options)]
  if (!reviewer) fields.push({ key: "name", type: "string", title: "Your name (asked once, then remembered)", placeholder: "Deciding as ...", required: true })
  return fields
}

/** What an answer still needs from the person, asked in a short form of its own: a reason to reject or ask for changes
 *  (Python refuses an empty one), the new limit when raising it, or the new name. Null when the answer is complete. */
export type Followup = "reason" | "limit" | "name" | "show" | "ticks" | "input"
export function followupFor(decision: PendingDecision, answer: string): Followup | null {
  if (answer === CHANGE_NAME) return "name"
  if (answer === TICK) return "ticks"
  if (SHOW_ANSWERS.includes(answer)) return "show"
  if ((decision.inputs?.[answer] ?? []).length) return "input"  // an action's own follow-up (a story, a value, a reason)
  if (REASON_ANSWERS.includes(answer)) return "reason"
  if (answer === "raise" && (decision.fields ?? []).includes("limit")) return "limit"
  return null
}

/** The follow-up form's one field. */
export function followupFields(kind: Followup, decision: PendingDecision, answer: string): Record<string, unknown>[] {
  if (kind === "input") return (decision.inputs?.[answer] ?? []).map((field) => ({ ...field }))
  if (kind === "reason") {
    const ask = answer === "reject" ? "Why are you rejecting it?" : "What should change?"
    return [{ key: "reason", type: "string", title: `${ask} (a reason is needed)`, required: true }]
  }
  if (kind === "limit") {
    const { label = "token", current = 0, suggested = 0, decimal = false } = decision.limit ?? {}
    const say = (value: number) => value.toLocaleString("en-US")
    return [{ key: "limit", type: decimal ? "number" : "integer", title: current
        ? `New ${label} limit (now ${say(current)}; must be higher, e.g. ${say(suggested)})`
        : `New ${label} limit`, minimum: decimal ? current + 0.01 : current + 1, ...(suggested ? { default: suggested } : {}), required: true }]
  }
  if (kind === "ticks") {  // one page: the open items, as a multiselect
    return [{ key: "ticked", type: "multiselect", title: "Tick what you have read and checked", required: true, minItems: 1,
      maxItems: (decision.checklist ?? []).length || 1, options: (decision.checklist ?? []).map((item) => ({ value: item, label: item })) }]
  }
  return [{ key: "name", type: "string", title: "Your name", required: true }]
}

/** A follow-up form's metadata: the decision's own (object, revision, hash), which follow-up it is and the answer it
 *  belongs to, so an outdated follow-up is refused like an outdated form. */
export function followupMetadata(decision: PendingDecision, kind: Followup, answer: string): Record<string, string> {
  return { ...formMetadata(decision), followup: kind, answer }
}

/** The form's metadata: what is decided, for which revision and hash (an outdated reply is refused against it). */
export function formMetadata(decision: PendingDecision): Record<string, string> {
  return { kind: decision.kind, subject: decision.subject,
    ...(decision.revision !== undefined && decision.revision !== null ? { revision: String(decision.revision) } : {}),
    ...(decision.sha256 ? { sha256: decision.sha256 } : {}) }
}

/** One form per decision, not per poll: the same object, revision and hash is the same form. */
export function formKey(decision: PendingDecision): string {
  return [decision.kind, decision.subject, decision.revision ?? "-", decision.sha256 ?? "-"].join("|")
}

/** The chosen value from a form's reply ({ answer: ["start"] } under its answer field). */
export function answerFrom(reply: unknown): string | null {
  const answer = (reply as { answer?: { answer?: unknown } } | undefined)?.answer?.answer
  const first = Array.isArray(answer) ? answer[0] : answer
  return typeof first === "string" && first ? first : null
}

/** What the Coordinator is told after the reply, or null: only when the answer moves work on. It reads as
 *  Dridh's own message, never as the person's, and the person sees it too ("Dridh: you answered "Approve the
 *  dossier" for RS-7 - continuing."), followed by what the Coordinator should do. */
export function wakeText(decision: PendingDecision, chosen: string | null): string | null {
  // an answer that stops or changes nothing never wakes the Coordinator to "continue"
  if (!chosen || !decision.continues || ["cancel", "not-now", "no", "comment"].includes(chosen)) return null
  const label = decision.answers.find((answer) => answer.value === chosen)?.label ?? chosen
  return `Dridh: you answered "${label}" for ${decision.subject} \u2014 continuing. ${decision.continues}`
}

/** The one line the chat shows for that message. OpenCode's app cuts a notice at the screen's width (about 45 characters on
 *  a phone) and its opened view repeats the same line, so the line carries what matters first: who is continuing, and for what. */
export function wakeNotice(decision: PendingDecision, chosen: string | null): string | null {
  if (!wakeText(decision, chosen)) return null
  return `Dridh: continuing ${decision.subject}`
}

/** What the card that replaces an outdated one says first, in the person's words. */
export function refusalNotice(reason: string): string {
  const text = reason.replace(/^\w*Error: /, "").trim()
  if (/changed since/i.test(text)) return "Your answer wasn't recorded: it changed."
  if (/already answered|replayed/i.test(text)) return "Your answer wasn't recorded: it was already answered."
  if (/no longer waiting/i.test(text)) return "Your answer wasn't recorded: it was already decided."
  return `Your answer wasn't recorded: ${text}`.slice(0, 160)
}

/** Which session a decision form goes to: the one where the work started (a Coordinator turn's own session), or,
 *  without one, the latest Coordinator session of the project, or else the session that triggered it. One form per
 *  decision (the caller keys them), so other sessions get the /dridh-decisions card, never a second form. */
export function formSession(triggering: string | undefined, coordinator: string | undefined,
                           agent?: string): string | undefined {
  if (agent === "dridh/coordinator" && triggering) return triggering
  return coordinator ?? triggering
}

/** The waiting form of a decision, if it was posted (never one of its follow-ups): matched by the metadata (object, revision, hash), never by
 *  position, so a form for an older revision is never answered. */
export function findForm(forms: readonly { id?: string; metadata?: Record<string, unknown> }[] | undefined,
                         decision: PendingDecision): { id: string; metadata: Record<string, unknown> } | null {
  const wanted = formMetadata(decision)
  const found = (forms ?? []).find((form) => form && typeof form.id === "string"
    && !form.metadata?.followup && Object.entries(wanted).every(([key, value]) => String(form.metadata?.[key] ?? "") === value))
  return found ? { id: String(found.id), metadata: found.metadata ?? {} } : null
}

/** Whether a reply is for the revision on screen: the form's metadata must still match the decision's. */
export function isCurrent(replyMetadata: Record<string, unknown> | undefined, decision: PendingDecision): boolean {
  const metadata = formMetadata(decision)
  return Object.entries(metadata).every(([key, value]) => String(replyMetadata?.[key] ?? "") === value)
}


/** The decision data the handler records, taken only from the settled form's own detail (`session.form.get`):
 *  the answer, the revision and hash it was posted against, the name given (or the remembered one), the reason and
 *  the limit when asked, and the form's id (what makes a second answer impossible). The server keeps the reply under
 *  `state.answer` once `state.status` is "answered". An event payload can say anything - it is never read here.
 *  A decision form that needs a follow-up (a reason, a limit, a name) returns null here: `settledAnswer` says so.
 *  A follow-up form carries its answer in its metadata and the one thing it asked in its reply. */
export function decisionFrom(detail: { id?: string; metadata?: Record<string, unknown>;
                                       state?: { status?: string; answer?: Record<string, unknown> } } | undefined,
                             remembered: string): { form_id: string; kind: string; subject: string; revision?: number | string;
                               sha256?: string; answer: string; reviewer: string; reason?: string; limit?: number; ticked?: string[];
                               values?: Record<string, unknown> } | null {
  if (!detail || !detail.metadata || detail.state?.status !== "answered" || !detail.id) return null
  const answered = detail.state.answer
  const metadata = detail.metadata
  const followup = typeof metadata.followup === "string" ? metadata.followup : ""
  const chosen = followup ? String(metadata.answer ?? "") : answerFrom({ answer: answered })
  if (!chosen) return null
  // a research revision is a number; a document's is the identifier of the reviewed revision
  const rawRevision = metadata.revision === undefined || metadata.revision === null || String(metadata.revision) === "" ? undefined : String(metadata.revision)
  const revision = rawRevision === undefined ? undefined : (Number.isFinite(Number(rawRevision)) ? Number(rawRevision) : rawRevision)
  const reason = String(answered?.reason ?? "").trim()
  const limit = answered?.limit === undefined ? undefined : Number(answered.limit)
  const ticked = Array.isArray(answered?.ticked) ? (answered.ticked as unknown[]).map(String) : undefined
  // an action's follow-up: every value it asked for, as given (Dridh checks each against its own spec)
  const values = followup === "input" && answered
    ? Object.fromEntries(Object.entries(answered).filter(([key]) => key !== "name")) : undefined
  return { form_id: String(detail.id), kind: String(metadata.kind ?? ""), subject: String(metadata.subject ?? ""),
    ...(revision !== undefined ? { revision } : {}),
    ...(metadata.sha256 ? { sha256: String(metadata.sha256) } : {}),
    answer: chosen,
    reviewer: String(answered?.name ?? "").trim() || remembered,
    ...(reason ? { reason } : {}),
    ...(limit !== undefined && Number.isFinite(limit) ? { limit } : {}),
    ...(ticked ? { ticked } : {}),
    ...(values ? { values } : {}) }
}

/** What a settled form's answer calls for: the choice of a decision form that needs a follow-up asks for it; a complete
 *  answer, or a follow-up's, is recorded. */
export function settledAnswer(detail: Parameters<typeof decisionFrom>[0], decision: PendingDecision):
    { step: "followup"; kind: Followup; answer: string } | { step: "record" } | null {
  if (!detail || detail.state?.status !== "answered") return null
  if (typeof detail.metadata?.followup === "string") return { step: "record" }
  const chosen = answerFrom({ answer: detail.state.answer })
  if (!chosen) return null
  const kind = followupFor(decision, chosen)
  return kind ? { step: "followup", kind, answer: chosen } : { step: "record" }
}

/** The phone notification for a decision that waits: what it is, and its name. Never a key or a setting: it carries only the
 *  title Dridh wrote for the decision and its subject. */
export function noticeFor(decision: PendingDecision): { title: string; body: string } {
  const title = decision.kind === "research.plan" ? "Plan ready"
    : decision.kind === "research.budget" ? "Research paused"
    : decision.kind === "research.dossier" ? "Dossier ready"
    : decision.kind.startsWith("document.") ? "Document waiting"
    : decision.kind === "execute.lot" ? "Lot to review"
    : decision.kind === "execute.run" ? "Ready to run"
    : decision.kind === "feature.complete" ? "Ready to complete" : "Waiting for you"
  return { title, body: `${decision.subject}: ${decision.title}` }
}

/** The decision without some of its answers: a choice that would start what is already running is not offered twice. */
export function withoutAnswers(decision: PendingDecision, values: readonly string[]): PendingDecision {
  return { ...decision, answers: decision.answers.filter((answer) => !values.includes(answer.value)) }
}
