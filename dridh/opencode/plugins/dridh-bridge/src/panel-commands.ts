/**
 * The two panels' commands side by side: the terminal panel registers slash commands (tui/index.tsx) and the native
 * desktop panel palette commands (rune/init.js). A command one panel has and the other lacks needs a recorded reason,
 * and a test (tests/panel-commands.test.mjs) fails when a command exists in either panel but not in this table.
 * (The Electron panel for OpenCode 2.5 and older was removed: Dridh supports OpenCode 2.6 or later.)
 */
export interface PanelCommand {
  /** The terminal panel's slash command, without the slash. */
  terminal?: string
  /** The native panel's palette command (its title), in rune/ (OpenCode desktop 2.6+). */
  rune?: string
  /** Why the other panel has none: where the same thing is done there. Required when one side is missing. */
  reason?: string
}

const IN_PANEL = "done with a button in the desktop panel's Feature tab"

export const PANEL_COMMANDS: readonly PanelCommand[] = [
  { terminal: "dridh", rune: "Dridh: Open panel" },
  { terminal: "dridh-evaluator", rune: "Dridh: Choose the Jev evaluator" },
  { terminal: "dridh-jev-key", rune: "Dridh: Set the Jev key" },
  { terminal: "dridh-config", rune: "Dridh: Settings" },
  { terminal: "dridh-research-budget", rune: "Dridh: Research budget" },
  { rune: "Dridh: Update", reason: "/dridh-update is a command of the chat itself (src/index.ts); a second one here would list it twice" },
  { rune: "Dridh: Open research", reason: "the terminal panel opens Research with the e key in the panel (and /dridh-research-this starts one)" },
  { terminal: "dridh-research-this", reason: "the desktop app starts research from the Research tab's \"Start research\" button" },
  { terminal: "dridh-research-continue", reason: "the desktop continues a session from its research detail page (the Continue button)" },
  { terminal: "dridh-approve", reason: `approvals are ${IN_PANEL}, each with its one [y/N] question` },
  { terminal: "dridh-automation-pause", reason: IN_PANEL },
  { terminal: "dridh-automation-resume", reason: IN_PANEL },
  { terminal: "dridh-automation-stop", reason: IN_PANEL },
  { terminal: "dridh-run-pause", reason: IN_PANEL },
  { terminal: "dridh-run-resume", reason: IN_PANEL },
  { terminal: "dridh-run-stop", reason: IN_PANEL },
  { terminal: "dridh-merge", reason: IN_PANEL },
  { terminal: "dridh-feature", reason: `${IN_PANEL} (Start a feature)` },
  { terminal: "dridh-next", reason: "the desktop panel always shows the next action at its top" },
  { terminal: "dridh-checklist", reason: "the desktop panel shows the checklist inside each document" },
  { terminal: "dridh-coverage", reason: "shown in the desktop panel's Feature tab" },
  { terminal: "dridh-files", reason: "shown in the desktop panel's Feature tab" },
  { terminal: "dridh-lot", reason: "shown in the desktop panel's Feature tab" },
  { terminal: "dridh-metrics", reason: "shown in the desktop panel's Feature tab" },
  { terminal: "dridh-health", reason: "the desktop panel's status row and health list" },
  { terminal: "dridh-status", reason: "the desktop panel's status row is always visible (Details expands it)" },
  { terminal: "dridh-index", reason: "the desktop panel indexes the code on its own and shows the progress" },
  { terminal: "dridh-repo-add", reason: "the desktop panel's Repositories section" },
  { terminal: "dridh-repo-clone", reason: "the desktop panel's Repositories section" },
] as const
