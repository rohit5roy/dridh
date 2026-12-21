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
}

/** The form's fields: one multiselect capped at one choice (Submit is the form's own button). */
export function formFields(decision: PendingDecision): Record<string, unknown> {
  return {
    answer: {
      type: "multiselect",
      title: decision.question,
      required: true,
      minItems: 1,
      maxItems: 1,
      options: decision.answers.map((answer) => ({ value: answer.value, label: answer.label })),
    },
  }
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
 *  Dridh's own message, never as the person's ("Dridh: you approved the plan for RS-7 - continue"). */
export function wakeText(decision: PendingDecision, chosen: string | null): string | null {
  if (!chosen || !decision.continues) return null
  const label = decision.answers.find((answer) => answer.value === chosen)?.label ?? chosen
  return `Dridh: you answered "${label}" for ${decision.subject} - ${decision.continues}`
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
 *  the answer, the revision and hash it was posted against, and the name given (or the remembered one). An event
 *  payload can say anything - it is never read here. */
export function decisionFrom(detail: { metadata?: Record<string, unknown>; answer?: Record<string, unknown> } | undefined,
                             remembered: string): { kind: string; subject: string; revision?: number; sha256?: string;
                               answer: string; reviewer: string } | null {
  if (!detail || !detail.metadata) return null
  const chosen = answerFrom({ answer: detail.answer })
  if (!chosen) return null
  const metadata = detail.metadata
  const revision = metadata.revision === undefined ? undefined : Number(metadata.revision)
  return { kind: String(metadata.kind ?? ""), subject: String(metadata.subject ?? ""),
    ...(revision !== undefined && Number.isFinite(revision) ? { revision } : {}),
    ...(metadata.sha256 ? { sha256: String(metadata.sha256) } : {}),
    answer: chosen,
    reviewer: String(detail.answer?.name ?? "").trim() || remembered }
}
