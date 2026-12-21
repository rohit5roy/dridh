// What agents may never read or edit, whatever tool they use.
//
// The decision-form handler's secret (~/.local/state/dridh/form-secret) and Dridh's state database hold what
// agents must not see or change: an agent that could read the secret could record decisions, and one that could
// edit the database could rewrite every record. The server plugin evaluates OpenCode's permission hook and denies
// both, for read and edit, on any path at or under them. The tools are refused by name too (tool-operations.ts);
// this is the rule for every other tool (read, edit, bash's file access where the host routes it).
// `tests/agent-guard.test.mjs` covers it with plain paths - no host needed.

import { join } from "node:path"

export const PROTECTED_REASON = "Dridh's form-handler secret and state database are not for agents to read or edit."

/** The absolute paths an agent must never touch, for this workspace and home. */
export function protectedPaths(workspace: string, home: string): string[] {
  return [
    join(home, ".local", "state", "dridh", "form-secret"),
    join(workspace, ".opencode", "dridh", "state", "dridh.sqlite"),
  ]
}

/** Whether a permission request (action + resources) touches one of them: read or edit, at or under the path. */
export function protects(action: string, resources: readonly string[], workspace: string, home: string): boolean {
  if (action !== "read" && action !== "edit") return false
  const guarded = protectedPaths(workspace, home)
  return resources.some((resource) => {
    const asked = String(resource).replace(/\/+$/, "")
    // At, under, or the atomic write's sibling (.tmp, -wal, -shm): all of them can hold the same content.
    return guarded.some((target) => asked === target || asked === `${target}.tmp` || asked.startsWith(target + "/")
      || asked.startsWith(target + "-"))
  })
}
