// A pending decision as a chat form (OpenCode 2.6+ provides ctx.session.form; on older servers decisions stay
// in the panels and the CLI). Pure rules only, so they are tested without the host:
//
// * one form per decision, not per poll: its identity is the object, the revision and the hash;
// * the choice is a multiselect capped at one, plus the form's own Submit: one click on an answer, one on Submit,
//   no typing (there is no single-choice field type);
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
  readonly revision?: number
  readonly sha256?: string
  readonly continues?: string    // what the Coordinator should do after an affirmative answer
  readonly fields?: readonly string[]  // extra inputs this decision asks for (research.budget: "limit")
}

/** The answers that need a reason: Python refuses an empty one for these, and the form shows the field only for them. */
export const REASON_ANSWERS: readonly string[] = ["reject", "request-changes"]

/** The answer that is no decision: the person gives another name, and Dridh posts the same decision again with it. */
export const CHANGE_NAME = "change-name"

/** Who is deciding, said where the person reads the question. */
export function decidingAs(reviewer: string): string {
  return `Deciding as ${reviewer}.`
}

/** The form's fields, in the shape the server takes (a non-empty list, each with its key):
 *  - `answer`: one multiselect capped at one choice. When the name is known it says "Deciding as <name>." and offers
 *    "Change my name" as one more choice, so a decision is the choice and Send (no name page);
 *  - `name`: asked only the first time (a required page before the choice's Send), or after "Change my name";
 *  - `reason`: shown only for an answer that needs one (Reject, Request changes), and required then (the server
 *    refuses the reply without it, and Python refuses an empty reason too);
 *  - `limit`: the new token limit, shown only for the answer that raises it. */
export function formFields(decision: PendingDecision, reviewer = ""): Record<string, unknown>[] {
  const options = decision.answers.map((answer) => ({ value: answer.value, label: answer.label }))
  if (reviewer) options.push({ value: CHANGE_NAME, label: "Change my name" })
  const fields: Record<string, unknown>[] = [{
    key: "answer",
    type: "multiselect",
    title: decision.question,
    // the app shows a field's description in place of its title, so the question and who is deciding are one text
    ...(reviewer ? { description: `${decision.question}\n${decidingAs(reviewer)}` } : {}),
    required: true,
    minItems: 1,
    maxItems: 1,
    options,
  }]
  fields.push(reviewer
    ? { key: "name", type: "string", title: "Your name", required: true, when: [{ key: "answer", op: "eq", value: CHANGE_NAME }] }
    : { key: "name", type: "string", title: "Your name (asked once, then remembered)", placeholder: "Deciding as ...", required: true })
  const asking = decision.answers.filter((answer) => REASON_ANSWERS.includes(answer.value))
  if (asking.length) {
    // `when` conditions are all required to hold, so "any of these answers" is written as "none of the others".
    const others = options.filter((option) => !REASON_ANSWERS.includes(option.value))
    fields.push({ key: "reason", type: "string", title: "Reason (needed to reject or ask for changes)", required: true,
      when: others.map((option) => ({ key: "answer", op: "neq", value: option.value })) })
  }
  if ((decision.fields ?? []).includes("limit")) {
    const raising = decision.answers.find((answer) => answer.value === "raise")
    fields.push({ key: "limit", type: "integer", title: "New token limit", minimum: 1, required: true,
      ...(raising ? { when: [{ key: "answer", op: "eq", value: raising.value }] } : {}) })
  }
  return fields
}

/** The form's metadata: what is decided, for which revision and hash (an outdated reply is refused against it). */
export function formMetadata(decision: PendingDecision): Record<string, string> {
  return { kind: decision.kind, subject: decision.subject,
    ...(decision.revision !== undefined ? { revision: String(decision.revision) } : {}),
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
  if (!chosen || !decision.continues) return null
  const label = decision.answers.find((answer) => answer.value === chosen)?.label ?? chosen
  return `Dridh: you answered "${label}" for ${decision.subject} \u2014 continuing. ${decision.continues}`
}

/** The one line the chat shows for that message. OpenCode's app cuts a notice at the screen's width (about 45 characters on
 *  a phone) and its opened view repeats the same line, so the line carries what matters first: who is continuing, and for what. */
export function wakeNotice(decision: PendingDecision, chosen: string | null): string | null {
  if (!wakeText(decision, chosen)) return null
  return `Dridh: continuing ${decision.subject}`
}

/** The line for a refusal: the reason in a few words (the full reason stays in the message the Coordinator reads). */
export function refusalNotice(reason: string): string {
  const text = reason.replace(/^\w*Error: /, "").trim()
  if (/changed since/i.test(text)) return "Not recorded: it changed, see the new card"
  if (/already answered|replayed/i.test(text)) return "Not recorded: already answered"
  if (/no longer waiting/i.test(text)) return "Not recorded: already decided"
  return `Not recorded: ${text}`.slice(0, 120)
}

/** Which session a decision form goes to: the one where the work started (a Coordinator turn's own session), or,
 *  without one, the latest Coordinator session of the project, or else the session that triggered it. One form per
 *  decision (the caller keys them), so other sessions get the /dridh-decisions card, never a second form. */
export function formSession(triggering: string | undefined, coordinator: string | undefined,
                           agent?: string): string | undefined {
  if (agent === "dridh/coordinator" && triggering) return triggering
  return coordinator ?? triggering
}

/** The waiting form of a decision, if it was posted: matched by the metadata (object, revision, hash), never by
 *  position, so a form for an older revision is never answered. */
export function findForm(forms: readonly { id?: string; metadata?: Record<string, unknown> }[] | undefined,
                         decision: PendingDecision): { id: string; metadata: Record<string, unknown> } | null {
  const wanted = formMetadata(decision)
  const found = (forms ?? []).find((form) => form && typeof form.id === "string"
    && Object.entries(wanted).every(([key, value]) => String(form.metadata?.[key] ?? "") === value))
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
 *  `state.answer` once `state.status` is "answered". An event payload can say anything - it is never read here. */
export function decisionFrom(detail: { id?: string; metadata?: Record<string, unknown>;
                                       state?: { status?: string; answer?: Record<string, unknown> } } | undefined,
                             remembered: string): { form_id: string; kind: string; subject: string; revision?: number;
                               sha256?: string; answer: string; reviewer: string; reason?: string; limit?: number } | null {
  if (!detail || !detail.metadata || detail.state?.status !== "answered" || !detail.id) return null
  const answered = detail.state.answer
  const chosen = answerFrom({ answer: answered })
  if (!chosen) return null
  const metadata = detail.metadata
  const revision = metadata.revision === undefined ? undefined : Number(metadata.revision)
  const reason = String(answered?.reason ?? "").trim()
  const limit = answered?.limit === undefined ? undefined : Number(answered.limit)
  return { form_id: String(detail.id), kind: String(metadata.kind ?? ""), subject: String(metadata.subject ?? ""),
    ...(revision !== undefined && Number.isFinite(revision) ? { revision } : {}),
    ...(metadata.sha256 ? { sha256: String(metadata.sha256) } : {}),
    answer: chosen,
    reviewer: String(answered?.name ?? "").trim() || remembered,
    ...(reason ? { reason } : {}),
    ...(limit !== undefined && Number.isFinite(limit) ? { limit } : {}) }
}
