// The person's answer to Dridh's research brief question, read from OpenCode's question tool. Only the person answers
// that tool, never the agent, so when the question is Dridh's own the answer is the person's decision. Dridh decides
// whether it is (the exact question for the waiting revision); this module only picks the answer out and words the
// note the agent reads afterwards.

export const BRIEF_AGENTS = ["dridh/researcher", "dridh/coordinator"]

export interface ToolAfter {
  tool: string
  status?: string
  agent?: string
  sessionID?: string
  input?: unknown
  result?: unknown
}

export interface Recorded {
  session_id: string
  revision: number
  decision: string
  state: string
  note?: string
}

/** The hook.brief_answer payload for a finished question tool call by the Coordinator or Researcher, else null. */
export function briefAnswerRequest(call: ToolAfter): { agent: string; session_id?: string; questions: unknown; answers: unknown } | null {
  if (call.tool !== "question" || call.status !== "completed" || !BRIEF_AGENTS.includes(call.agent ?? "")) return null
  const result = call.result as { output?: { answers?: unknown }; metadata?: { answers?: unknown } } | undefined
  const answers = result?.metadata?.answers ?? result?.output?.answers
  const questions = (call.input as { questions?: unknown } | undefined)?.questions
  if (answers === undefined || questions === undefined) return null
  return { agent: call.agent as string, session_id: call.sessionID, questions, answers }
}

export const PLAN_QUESTION_REFUSED = "Dridh already asks the person about this plan, with a form in the chat: asking it again would give one plan two answers. "
  + "Do not ask. Say in one line that the plan waits for their approval, and end your turn; you are called when they answer."

/** Whether a question tool call asks the person to decide a research plan, which only Dridh's own form does. */
export function isPlanQuestion(tool: string, input: unknown): boolean {
  if (tool !== "question") return false
  const questions = (input as { questions?: unknown } | undefined)?.questions
  return (Array.isArray(questions) ? questions : []).some((item: { question?: unknown; options?: unknown }) => {
    const labels = (Array.isArray(item?.options) ? item.options : []).map((option: { label?: unknown }) => String(option?.label ?? "").toLowerCase())
    return /\bRS-\d+, brief revision \d+/i.test(String(item?.question ?? ""))
      || (labels.some((label) => label.startsWith("start research")) && labels.some((label) => label.startsWith("cancel research")))
  })
}

/** What the agent is told Dridh recorded, so it goes on in the same turn. */
export function briefAnswerNote(recorded: Recorded): string {
  if (recorded.decision === "NOT_RECORDED") {
    return `\n\n[Dridh did not record this answer for ${recorded.session_id}: ${recorded.note ?? "it was not the waiting plan"}.]`
  }
  const said = recorded.decision === "AGREED"
    ? `agreed; ${recorded.session_id} is now ${recorded.state}: hand it to the Researcher to start gathering evidence`
    : recorded.decision === "CANCELLED" ? `cancelled; ${recorded.session_id} is closed and nothing is gathered`
    : `a change was asked (${recorded.note ?? ""}); have the Researcher propose a revised brief`
  return `\n\n[Dridh recorded the person's answer: brief revision ${recorded.revision} ${said}.]`
}
