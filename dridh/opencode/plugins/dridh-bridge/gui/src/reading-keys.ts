// The document reading view's keyboard shortcuts, matching the terminal panel's reader (a approve,
// c request changes): active only while the reading view is open, no dialog is open and no input has
// focus, so a letter typed into a field is never a shortcut. The desktop app's own shortcuts are
// leader- and ctrl-based (cli.json keybinds), so plain letters here clash with none of them.
// `tests/reading-keys.test.ts` covers each condition.

export interface ReadingKeyState {
  /** The reading view is open (always true where this is called, kept explicit for the rule). */
  readingViewOpen: boolean
  /** A Dridh dialog is open over it (the approve or changes dialog, a diagram). */
  dialogOpen: boolean
  /** An input, textarea, select or editable element has focus. */
  inputFocused: boolean
  /** The review is open, so a decision is possible. */
  reviewOpen: boolean
  /** Every checklist item is ticked (the Approve button's own rule). */
  canApprove: boolean
}

export type ReadingAction = "approve" | "request-changes"

/** What a pressed key does in the reading view, or null when it does nothing. */
export function readingKey(key: string, state: ReadingKeyState): ReadingAction | null {
  if (!state.readingViewOpen || state.dialogOpen || state.inputFocused || !state.reviewOpen) return null
  if (key === "a" && state.canApprove) return "approve"
  if (key === "c") return "request-changes"
  return null
}

/** The hint shown beside the actions (only what is possible now). */
export function readingHint(state: Pick<ReadingKeyState, "reviewOpen" | "canApprove">): string {
  if (!state.reviewOpen) return ""
  return state.canApprove ? "a approve · c request changes" : "c request changes"
}
