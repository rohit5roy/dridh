# Health check, activity and discovery status

Three questions a person has while using Dridh in OpenCode: *is Dridh ready?*, *is it doing something right now?*, and *when does discovery start?*. This page says how each is answered.

## What starts what

Nothing starts by itself. The Ideator (discovery) runs only inside a feature, and a feature exists only after one of these:

| You | What happens |
|---|---|
| Open OpenCode in a project Dridh is not set up in | The status line says "not set up". Nothing is created. OpenCode gives plugins no signal when you switch agents, so selecting Dridh/Coordinator by itself does nothing. |
| Say anything to Dridh/Coordinator there | Before anything else it asks once: "Set up Dridh here: is this a new codebase or an existing repository?" (or Not now). On your answer it creates the workspace (`workspace.init`) and, for an existing repository, indexes the code. It never guesses the mode. |
| `/dridh` in the terminal, or **New codebase** / **Existing repository** in the desktop panel (Dridh: Open panel) | The same question answered directly; the workspace is created at once. |
| Ask questions, raise doubts, compare options in Dridh/Coordinator | The Coordinator answers. No feature, no Ideator. |
| Describe something you want built, and there is no feature for it | The Coordinator asks once: "Start a feature for this?" Only on your yes does it create the feature and start the Ideator. |
| Press **Start a feature** (desktop panel), or type `/dridh-feature` (terminal panel), or run `dridh feature create` then `dridh ideator start` | The feature and its Ideator session are created. The Coordinator sees them on its next turn and asks the first question. |

The Coordinator enforces the first two from its instructions; the third is a deliberate action. The context every Dridh agent receives says "no feature yet, nothing starts by itself" so the rule does not depend on the model remembering it.

## Health

`dridh health` runs the checks below. The same report appears in the panels, in the Coordinator's first message of a session and in the context each Dridh agent receives.

| Check | Looks at | Not OK means |
|---|---|---|
| Workspace | The state database opens (full mode: SQLite integrity) | Run `dridh init`, or restore from a backup |
| Code index | Existing codebase: indexed, unchanged since, vectors current. New codebase: nothing to index | Discovery cannot look at the code: `/dridh-index` |
| Agent models | The configured model and whether a provider credential or OpenCode login is present | Log in or export the key. The model itself is not called |
| Jev evaluator | Its first provider's key and recorded answers; with `--live`, one sample question | `/dridh-evaluator`. See [Jev providers](JEV-PROVIDERS.md) |
| Repositories | Each listed repository is on this computer | `/dridh-repo-clone` |
| Automation | Mode, and qualification when `post_approval` | `dridh automation status` |
| Docker | Reachable (full mode, or always when containers or automation need it) | Start Docker |
| Updates | The Dridh version here and what the last update check found (local state only; see [Updates](UPDATES.md)) | A release that cannot open your current projects is waiting, or the last update failed: `dridh update` |
| Git, OpenCode | Identity configured; version supported (full mode) | `dridh doctor` has the detail |

Three depths: **quick** (panels, hook, bridge) reads local state only and takes milliseconds; **full** (`dridh health`) also runs git, Docker and OpenCode; **live** (`--live`, **Check again**, the Coordinator's first call) additionally sends Jev's first provider a fixed sample question with a three-second timeout. No project data is sent and no agent model is called, so a health check never costs tokens.

When something is wrong, each panel shows it once as a toast (again only if the problems change) and keeps it in the status card. The Coordinator calls `runtime.health {live: true}` first in a session and tells you in at most three lines.

## Activity

The plugin's hooks already record each Dridh agent tool call and each session event. The status card reads them: **Working** while an execution has started and not ended (with the last action in plain words, for example "Ideator: recording your answer"), **Idle** with the last action and how long ago otherwise. An execution with no end recorded for fifteen minutes is treated as over.

## Discovery progress

While the Ideator runs, the card shows topics answered out of fourteen, each topic as answered, unresolved, next or to do, and the rule: the use cases are written once every topic is answered or marked unresolved. The Coordinator ends its replies with a one-line status (`Dridh · feature · stage · 6 of 14 topics`).

## Where the data comes from

`dridh ui state` carries `health`, `activity`, `discovery` and `trigger` for the panels; `dridh ui health --live` is the **Check again** button; `runtime.health` is the bridge operation; `hook.context` adds the problems and discovery line to each agent's request. All are read-only.
