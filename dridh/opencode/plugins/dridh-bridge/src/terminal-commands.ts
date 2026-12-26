// Every command the panels run on the person's terminal, and whether it takes `--project`.
//
// A decision command runs against one project, so the panel passes `--project <folder>`. A few commands are about
// the person, not a project (Jev's key lives in the user's own settings file), and appending `--project` makes them
// fail with "No such option". The table is the one place that says which is which; a command not in it is refused,
// so a new terminal command cannot silently get the wrong arguments. `tests/terminal-commands.test.mjs` checks every
// entry against the real `dridh` CLI (`--project` is accepted exactly when the table says so).

export interface TerminalCommand {
  /** The words that identify the command: its first one or two (research approve, jev key). */
  readonly path: readonly string[]
  /** Whether the command takes `--project <folder>`. */
  readonly project: boolean
  /** What it is for, in one line. */
  readonly about: string
}

export const TERMINAL_COMMANDS: readonly TerminalCommand[] = [
  { path: ["deliver", "merge"], project: true, about: "Merge the run's pull requests in dependency order" },
  { path: ["execute", "review"], project: true, about: "A person's verdict on a checkpoint lot" },
  { path: ["execute", "start"], project: true, about: "Start an execution run" },
  { path: ["execute", "resume"], project: true, about: "Resume a paused run" },
  { path: ["feature", "complete"], project: true, about: "Complete a feature" },
  { path: ["jev", "key"], project: false, about: "Save a provider's key in the person's own settings file" },
  { path: ["ledger", "approve"], project: true, about: "Approve a recorded deviation" },
  { path: ["ideator", "approve"], project: true, about: "Approve the use case document" },
  { path: ["designer", "approve"], project: true, about: "Approve the technical design" },
  { path: ["planner", "approve"], project: true, about: "Approve the plan" },
  { path: ["quality", "accept"], project: true, about: "Accept one engineering finding until a date" },
  { path: ["workspace", "recreate"], project: true, about: "Back up, move aside and rebuild this project's workspace" },
  { path: ["workspace", "relocate"], project: true, about: "Point a moved project's workspace at its new folder" },
  { path: ["research", "accept"], project: true, about: "Use findings of an approved report for a feature" },
  { path: ["research", "answer"], project: true, about: "Answer what a question does not say yet" },
  { path: ["research", "begin"], project: true, about: "Start a planned research with the two models" },
  { path: ["research", "change"], project: true, about: "Have the plan changed" },
  { path: ["research", "stop"], project: true, about: "Stop a research; everything found stays" },
  { path: ["research", "resume"], project: true, about: "Go on where it stopped" },
  { path: ["research", "write-up"], project: true, about: "Have the report written with what was found so far" },
  { path: ["research", "close"], project: true, about: "End a research for good" },
  { path: ["research", "approve"], project: true, about: "Approve a finished report" },
  { path: ["research", "request-changes"], project: true, about: "Have a report changed" },
  { path: ["models", "set"], project: true, about: "Use another small or strong model" },
  { path: ["update"], project: false, about: "Update Dridh itself (a tool, not a project)" },
  { path: ["config", "edit"], project: true, about: "Edit the project's (or the user's) settings file" },
]

/** The entry for the command `args` starts with. Throws when there is none: a new terminal command needs one. */
export function terminalCommand(args: readonly string[]): TerminalCommand {
  const found = TERMINAL_COMMANDS.find((command) =>
    command.path.length <= args.length && command.path.every((word, index) => args[index] === word))
  if (!found) throw new Error(`No terminal-command entry for: ${args.slice(0, 2).join(" ")} (add it to src/terminal-commands.ts)`)
  return found
}

/** The argv the panel runs: the command's own arguments, then `--project <root>` only when it takes one. */
export function terminalArgs(args: readonly string[], root: string): string[] {
  return terminalCommand(args).project ? [...args, "--project", root] : [...args]
}

/** Whether a command takes `--project` (the desktop's helper builds its argv the same way). */
export function takesProject(args: readonly string[]): boolean {
  return terminalCommand(args).project
}
