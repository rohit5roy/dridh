// What the status row's action means: the command the backend supplies decides what runs, never a
// hard-coded one. `jev setup` starts the provider workflow, `jev key <provider>` the secure key
// entry, `jev check` a real provider check; the panel only picks the existing UI for each.
// `tests/status-actions.test.ts` covers every command.

export type StatusAction =
  | { kind: "setup" }
  | { kind: "key"; provider: string }
  | { kind: "check" }
  | { kind: "searxng"; command: string[] }
  | { kind: "workspace"; command: string[] }
  | { kind: "none" }

/** The action for a backend command (`["jev", "key", "openrouter"]`, `["searxng", "install"]`, ...). */
export function statusAction(command?: readonly string[] | null): StatusAction {
  const args = (command ?? []).map(String)
  if (args[0] === "searxng" && args.length > 1) return { kind: "searxng", command: args }
  if (args[0] === "workspace" && (args[1] === "recreate" || args[1] === "relocate")) return { kind: "workspace", command: args }
  if (args[0] !== "jev") return { kind: "none" }
  if (args[1] === "setup") return { kind: "setup" }
  if (args[1] === "key" && args[2]) return { kind: "key", provider: args[2] }
  if (args[1] === "check") return { kind: "check" }
  return { kind: "none" }
}
