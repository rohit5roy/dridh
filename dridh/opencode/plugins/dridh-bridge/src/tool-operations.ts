// What the agent tools may never send, whatever their schema says.
//
// Recording a decision is the person's, through the chat form or the CLI, and only the server plugin's form
// handler records it - as itself, with no agent. The tools always carry the session's agent, and they can never
// set or override the caller they are given, so the operation is refused by name here and again in Dridh.
// `approval.pending` is read-only and is not refused: the Coordinator may read it (other agents are refused in
// Dridh), to point the person at the right button.

export const NEVER_FROM_TOOLS: readonly string[] = ["approval.record", "approval.secret"]

export function refuseFromTools(operation: string | undefined): void {
  if (operation && NEVER_FROM_TOOLS.includes(operation)) {
    throw new Error(operation === "approval.secret"
      ? `${operation} is not available to any agent: only the server plugin sets its own secret at startup.`
      : `${operation} is not available to any agent: the person answers the decision form, and the server records it.`)
  }
}
