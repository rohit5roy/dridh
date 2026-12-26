/**
 * The person's own messages in a chat, word for word, for `research.start`: Dridh keeps the question as they typed it, and an agent can only point
 * at it. What an agent, Dridh or a command wrote is never among them.
 */
const KEPT = 50

export class PersonWords {
  private readonly said = new Map<string, string[]>()

  /** A message as it was sent (OpenCode's `prompt` hook). */
  heard(sessionID: string, text: string): void {
    if (!text.trim()) return
    const list = this.said.get(sessionID) ?? []
    if (list[list.length - 1] !== text) list.push(text)
    this.said.set(sessionID, list.slice(-KEPT))
    if (this.said.size > 20) this.said.delete(this.said.keys().next().value as string)
  }

  /** Those heard since OpenCode started, after those the chat's history has. */
  all(sessionID: string, history: unknown): string[] {
    const list = Array.isArray(history) ? history : Array.isArray((history as { data?: unknown })?.data) ? (history as { data: unknown[] }).data : []
    const earlier = list.filter((item) => (item as { type?: unknown })?.type === "user").map((item) => String((item as { text?: unknown }).text ?? "")).filter((text) => text.trim())
    return [...new Set([...earlier, ...(this.said.get(sessionID) ?? [])])].slice(-KEPT)
  }
}
