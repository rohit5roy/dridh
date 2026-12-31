// Where a person does an action without a terminal. A command listed here is answered inside OpenCode: the decision is a form
// in the chat (it appears by itself; /dridh-decisions lists what waits) or, for the evaluator's key, OpenCode's own key screen.
// The terminal panel shows this instead of handing the screen to a shell. Anything not listed still has no route inside
// OpenCode; dridh/src/dridh/approvals/registry.py names each one as `pending`.

const FORMS = /^(research (answer|begin|change|approve|request-changes|stop|resume|write-up|close|prune|accept)|models (choose|set)|ideator approve|designer approve|planner (approve|review)|reviews (approve|reject|checklist|comment)|execute (start|combine|hand-over|review|discard|pause|resume|stop)|deliver (run|merge)|feature complete|searxng (install|start|stop)|update(?: (?:off|on|rollback))?(?! \S)|config (edit|set)|jev (setup|add|use|remove)|ledger (approve|reject)|automation (signoff|dependency|pause|resume|stop)|quality accept|workspace (recreate|relocate)|recovery migration|repo (add|clone))\b/
const KEY = /^jev key\b/

/** Said once OpenCode's list of services is open. A key is never typed in the chat. */
export const KEY_SCREEN = "On this key screen, type dridh, choose \"Dridh: Jev evaluator\" and paste the key. Dridh saves and checks it; it is never typed in the chat."
/** Said when no chat could be opened for the form. */
export const IN_CHAT = "This is a form in your chat, and no chat is open. Open one and choose this again, or type /dridh-actions there."

/** The action whose own form a command opens. The others are decisions that wait: the chat shows those. */
export function actionFor(args: readonly string[]): string | undefined {
  const words = args.filter((word) => !word.startsWith("--")).join(" ")
  return /^update\b/.test(words) ? "update.run" : /^config edit\b/.test(words) ? "settings.edit" : /^searxng\b/.test(words) ? "search.setup"
    : /^research (stop|resume|write-up|close)\b/.test(words) ? "research.control" : /^models\b/.test(words) ? "models.change" : undefined
}

export function isKey(args: readonly string[]): boolean {
  return KEY.test(args.join(" "))
}

export function inOpenCodeRoute(args: readonly string[]): string | undefined {
  const words = args.filter((word) => !word.startsWith("--")).join(" ")
  if (KEY.test(words)) {
    return KEY_SCREEN
  }
  if (FORMS.test(words)) return IN_CHAT
  return undefined
}
