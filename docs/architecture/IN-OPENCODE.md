# Everything in OpenCode: what is done there, and what still needs a terminal

The goal is that no step a person takes in Dridh needs a terminal. A person answers in OpenCode, in whichever app they use:
a form in the chat (the same on the desktop, the web and the phone), the native desktop panel, or the terminal panel, which stays
inside OpenCode and never hands the screen to a shell. The one step before the plugin exists is the first install (`install.sh`).
The `dridh` command line stays as an alternative for those who want it.

The list below is `dridh/src/dridh/approvals/registry.py`, the one source of truth. A test (`tests/unit/test_action_registry.py`)
fails when a command that needs a person has no entry, and keeps the list of what is still pending from growing.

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

The evaluator's key is set on OpenCode's own key screen (Integrations, then "Dridh: Jev evaluator"). OpenCode stores it; Dridh
saves a copy for the person only, checks it, and posts a card without the key. Disconnecting it on that screen deletes
Dridh's copy too; a key the person saved themselves is never removed for them. A key is never typed in the chat.

## Still needs a terminal (no form yet)

| Action | Commands | What is missing |
|---|---|---|
| Cancel research | `dridh research cancel` | no form yet |
| Stop, resume or close a session | `dridh research stop`, `dridh research resume`, `dridh research close` | no form yet |
| Prune old research files | `dridh research prune` | no form yet |
| Name the owner of a research domain | `dridh research owner` | no form yet |
| Accept findings for hand-off | `dridh research accept` | no form yet |
| Comment on a review, list planning evidence, run the plan's pre-review | `dridh reviews comment`, `dridh planning evidence-list`, `dridh planner review` | no form yet |
| Start, pause, resume or stop a run | `dridh execute start`, `dridh execute pause`, `dridh execute resume`, `dridh execute stop` | no form yet |
| Review or discard a lot | `dridh execute review`, `dridh execute discard` | no form yet |
| Deliver a run and merge its pull requests | `dridh deliver run`, `dridh deliver merge` | no form yet |
| Complete a feature | `dridh feature complete` | no form yet |
| Sign off, or pause and resume automation | `dridh automation signoff`, `dridh automation dependency`, `dridh automation pause`, `dridh automation resume`, `dridh automation stop` | no form yet |
| Approve or reject a deviation | `dridh ledger approve`, `dridh ledger reject` | no form yet |
| Accept an engineering exception | `dridh quality accept` | no form yet |
| Recreate or move a workspace, or migrate it | `dridh workspace recreate`, `dridh workspace relocate`, `dridh recovery migration` | no form yet |
| Add or clone a repository | `dridh repo add`, `dridh repo clone` | no form yet |
| Choose, add or switch the evaluator | `dridh jev setup`, `dridh jev add`, `dridh jev use`, `dridh jev remove` | no form yet |
| Prepare, start or stop web search | `dridh searxng install`, `dridh searxng start`, `dridh searxng stop`, `dridh searxng watch` | no form yet |
| Update Dridh, switch updates off or on, or roll back | `dridh update`, `dridh update off`, `dridh update on`, `dridh update rollback` | no form yet |
| Change a setting | `dridh config edit` | no form yet |

## Not an action a person takes

Each is exempt from the registry for one reason:

- `dridh install`: runs before the plugin exists: the one step that needs a shell
- `dridh upgrade`: bootstrap: replaces Dridh itself, before the plugin it would run in
- `dridh bridge`: internal: the plugin's own process, never typed by a person
- `dridh start`: internal: starts Dridh's services for the plugin
- `dridh ideator start`: starts a session and reads the OS user name; it decides nothing (the agent runs it)
