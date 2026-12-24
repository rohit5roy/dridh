# Everything in OpenCode: no step a person takes needs a terminal

The goal is that no step a person takes in Dridh needs a terminal. A person answers in OpenCode, in whichever app they use:
a form in the chat (the same in the terminal and the desktop app), the native desktop panel, or the terminal panel, which stays
inside OpenCode and never hands the screen to a shell. The one step before the plugin exists is the first install (`install.sh`).
The `dridh` command line stays as an alternative for those who want it.

The list below is `dridh/src/dridh/approvals/registry.py`, the one source of truth. A test (`tests/unit/test_action_registry.py`)
fails when a command that needs a person has no entry, or has no way in OpenCode.

## Done inside OpenCode

| Action | Commands it replaces |
|---|---|
| Agree the research plan, or ask for a change | `dridh research agree`, `dridh research change` |
| Decide on a research dossier | `dridh research approve`, `dridh research reject`, `dridh research request-changes` |
| Raise a paused limit and continue | `dridh research budget`, `dridh research continue` |
| Confirm a comparison (proposed with the plan: agreeing the plan confirms it) | `dridh research confirm` |
| Approve the use cases | `dridh ideator approve` |
| Approve the technical design | `dridh designer approve` |
| Approve the plan | `dridh planner approve` |
| Tick a review's checklist, then approve or reject | `dridh reviews approve`, `dridh reviews reject`, `dridh reviews checklist` |
| Set the evaluator's key, on OpenCode's own key screen (never a chat form) | `dridh jev key` |
| Start a run (it waits for you once the plan is approved); pause, resume or stop it (`/dridh-actions`) | `dridh execute start`, `dridh execute pause`, `dridh execute resume`, `dridh execute stop` |
| Review a lot, with each story's evidence (it waits for you); discard a story's work (`/dridh-actions`) | `dridh execute review`, `dridh execute discard` |
| Deliver a run, and merge its pull requests in dependency order (`/dridh-actions`) | `dridh deliver run`, `dridh deliver merge` |
| Complete a feature (it waits for you in delivery review) | `dridh feature complete` |
| Cancel research before it starts (on the plan's form) | `dridh research cancel` |
| Stop, resume or close a research session (`/dridh-actions`) | `dridh research stop`, `dridh research resume`, `dridh research close` |
| Remove old captures never cited (`/dridh-actions`, when there are any) | `dridh research prune` |
| Record who owns a web domain (`/dridh-actions`) | `dridh research owner` |
| Start the run, making the project's first Git commit when there is none (it waits for you) | `dridh execute start --first-commit` |
| Put the finished stories together and test them as one program (it waits for you when that failed) | `dridh execute combine` |
| Put the finished program in your folder (it waits for you in delivery review) | `dridh execute hand-over` |
| Accept findings of an approved dossier for a feature (`/dridh-actions`) | `dridh research accept` |
| Comment on a review ("Add a comment" on the document's form) | `dridh reviews comment` |
| Open the plan's review (it waits for you once the plan is generated) | `dridh planner review` |
| Prepare, start or stop Dridh's web search (`/dridh-actions`) | `dridh searxng install`, `dridh searxng start`, `dridh searxng stop` |
| Update Dridh, switch automatic updates off or on, or roll back (`/dridh-actions`; then `/reload`) | `dridh update`, `dridh update off`, `dridh update on`, `dridh update rollback` |
| Change a setting, checked by the same rules as the file (`/dridh-actions`; never a key) | `dridh config edit`, `dridh config set` |
| Add, switch or remove the evaluator (`/dridh-actions`; its key on OpenCode's key screen) | `dridh jev setup`, `dridh jev add`, `dridh jev use`, `dridh jev remove` |
| Approve or reject a deviation from the approved use cases (each waits for you) | `dridh ledger approve`, `dridh ledger reject` |
| Sign off a passing qualification, or decide a dependency change (each waits for you) | `dridh automation signoff`, `dridh automation dependency` |
| Pause, resume or stop automation for a feature (`/dridh-actions`) | `dridh automation pause`, `dridh automation resume`, `dridh automation stop` |
| Accept an engineering finding until a date (`/dridh-actions`) | `dridh quality accept` |
| List another repository, or clone a missing one (`/dridh-actions`) | `dridh repo add`, `dridh repo clone` |
| Rebuild or move the workspace, or finish an interrupted upgrade (it waits for you when the workspace cannot open) | `dridh workspace recreate`, `dridh workspace relocate`, `dridh recovery migration` |

The first choice on a form that decides something commits to nothing (it shows more, asks, or says "Not now"), so a stray Enter never
approves. A panel's button for one of these actions opens its form in the chat you are looking at. The status line, the desktop
panel and `/dridh-status` show one line that Dridh writes once (`now` in `dridh ui state`): what waits for you, or the work under
way with its step and the time passed.

The evaluator's key is set on OpenCode's own key screen: `/dridh-jev-key` opens it in the terminal (type `dridh`, then choose "Dridh: Jev evaluator"), and on the desktop it is under Settings, Integrations. OpenCode stores it; Dridh
saves a copy for the person only, checks it, and posts a card without the key. Disconnecting it on that screen deletes
Dridh's copy too; a key the person saved themselves is never removed for them. A key is never typed in the chat.

## How an action runs

An action that does something (start a run, merge, complete a feature) is answered in a form Dridh posts, and recorded by the
server plugin's form handler (with its secret; never an agent). It is then queued once (`approval_action_job`) and a runner
process of its own runs the same command the command line has, with its "Proceed? [y/N]" already answered by the form. A long
one (a run, a delivery) shows "Started", then a card with the result and a notification. The command it runs is read
from Dridh's own decision, never from the reply; a value the form asks for (a story, a reason) is checked against the form's
own choices and is always one argument, never an option.

When the workspace itself cannot be opened (it moved, its database fails its checks, an upgrade was interrupted), its
decisions cannot be kept in it. Then the one decision is its repair: Dridh reads the read-only diagnosis, posts the repair
form, keeps the form's use in the person's own state folder (so it is answered once) and runs the repair at once.

## Read-only, for the agents

- `dridh planning evidence-list`: lists recorded test evidence. Nothing to decide: a lot's card shows each story's evidence,
  and the agents read the same with their tools.

## Not an action a person takes

Each is exempt from the registry for one reason:

- `dridh install`: runs before the plugin exists: the one step that needs a shell
- `dridh upgrade`: bootstrap: replaces Dridh itself, before the plugin it would run in
- `dridh bridge`: internal: the plugin's own process, never typed by a person
- `dridh start`: internal: starts Dridh's services for the plugin
- `dridh searxng watch`: internal: Dridh runs it beside its SearXNG, to stop it once idle
- `dridh ideator start`: starts a session and reads the OS user name; it decides nothing (the agent runs it)
