// What the desktop plugin does when research comes to need the person (RESEARCH-USE.md: the Research tab). Only what
// holds the research up until the person answers brings the tab forward; the rest is a notice, and a stop the person
// made themselves is neither, so the panel is never pulled away from what the person is doing for something that waits.

export const BLOCKING = new Set(["brief", "comparison"])

export interface Need { kind: string; title: string; detail?: string }

export type Notice = "open" | "toast" | "none"

/** How a new need is shown: the Research tab brought forward with a notice, a notice alone, or nothing. */
export function noticeFor(need: Need): Notice {
  if (need.kind === "paused" && /by you/i.test(need.title)) return "none"
  return BLOCKING.has(need.kind) ? "open" : "toast"
}

/** A need's identity, so each is announced once: the folder, the session, its kind and what it says. */
export function needKey(directory: string, sessionId: string, need: Need): string {
  return `${directory}|${sessionId}|${need.kind}|${need.detail ?? ""}`
}
