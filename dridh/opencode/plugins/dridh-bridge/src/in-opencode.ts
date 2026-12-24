// Where a person does an action without a terminal. A command listed here is answered inside OpenCode: the decision is a form
// in the chat (it appears by itself; /dridh-decisions lists what waits) or, for the evaluator's key, OpenCode's own key screen.
// The terminal panel shows this instead of handing the screen to a shell. Anything not listed still has no route inside
// OpenCode; dridh/src/dridh/approvals/registry.py names each one as `pending`.

const FORMS = /^(research (agree|change|approve|reject|request-changes|budget|continue|confirm|cancel|stop|resume|close|prune|owner|accept)|ideator approve|designer approve|planner (approve|review)|reviews (approve|reject|checklist|comment)|execute (start|combine|hand-over|review|discard|pause|resume|stop)|deliver (run|merge)|feature complete|searxng (install|start|stop)|update(?: (?:off|on|rollback))?(?! \S)|config (edit|set)|jev (setup|add|use|remove)|ledger (approve|reject)|automation (signoff|dependency|pause|resume|stop)|quality accept|workspace (recreate|relocate)|recovery migration|repo (add|clone))\b/
const KEY = /^jev key\b/

export function inOpenCodeRoute(args: readonly string[]): string | undefined {
  const words = args.filter((word) => !word.startsWith("--")).join(" ")
  if (KEY.test(words)) {
    return "Connect the key on OpenCode's own key screen: Integrations, then \"Dridh: Jev evaluator\" (Jev API key). Dridh saves it for you and checks it. A key is never typed in the chat."
  }
  if (FORMS.test(words)) return "This is a form in your chat. A decision that waits appears by itself (/dridh-decisions lists them); /dridh-actions offers what you can do now."
  return undefined
}
