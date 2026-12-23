# Dridh in OpenCode: every action done, no terminal needed

PR: rohit5roy/dridh#60 (draft), branch `feat/dridh-in-the-chat`.
All commits are authored as Rohit Roy, unsigned (you sign them at the end), with no AI or session lines.

## What a person can now do without a terminal

Everything except the first install. Three ways in, the same in the terminal and the desktop app:

- **It waits for you:** a form posts itself in the chat when Dridh needs a decision.
- **You start it:** `/dridh-actions` lists what you can do right now. Pick one, its own form follows, then a "Done" card.
- **Terminal panel:** it never hands the screen to a shell. It says "This is a form in your chat" before asking anything.

| Area | Done in the chat |
|---|---|
| Runs | Start a run, pause, resume, stop; review a lot (approve or rework); discard a story's work |
| Delivery | Deliver a run; merge pull requests in order; complete the feature |
| Research | Cancel at the plan; stop, resume, close; remove old captures; record a domain's owner; accept findings for a feature |
| Documents | Add a comment; open the plan's review (it waits for you) |
| Web search | Prepare (with or without Docker), start, stop |
| Updates | Update Dridh; turn automatic updates off or on; roll back |
| Settings | Change a setting: chosen from a list, checked by the same rules as the file, previous file kept as `.bak`. Keys are never a setting |
| Evaluator (Jev) | Add, switch, remove. Its key stays on OpenCode's own key screen |
| Deviations | Approve or reject (each waits for you) |
| Automation | Sign off a passing qualification; approve or reject a dependency change; pause, resume, stop |
| Quality | Accept an engineering finding until a date |
| Repositories | List another repository; clone a missing one |
| Broken workspace | When it cannot open (moved, failing database, interrupted upgrade), the repair is the one form: move it here, rebuild it (backed up first), or finish the upgrade |

## How it stays safe

- An answer is recorded only by the server plugin's form handler, with its secret. An agent is always refused.
- Each form is answered once (replay is refused). An outdated form is refused and a fresh one is posted.
- The command a form runs comes from Dridh's own decision, never from the reply. A typed value is checked against the form's own choices and can never become a command option.
- A key never appears in the chat, a form, a log or a screenshot.

## Guards that keep it this way

- The action registry has no pending action left, and a test fails if one is added without a way in OpenCode.
- The agent prompts name no terminal command for a person (27 at the start, 0 now).
- Python messages point to the chat forms: 190 terminal mentions at the start, 108 now. Those left are read-only or setup commands, such as `dridh health`, `dridh index` and `dridh install`.
- A test checks every hand-off left in the terminal panel is routed to the chat.

## Fixed along the way

- **Run never finished:** a run resumed or started in the background could not find OpenCode when it was not on PATH, so it sat "running" with nobody driving it. Both panels now pass the OpenCode they run in.
- **Resume right after pause:** the background driver now waits for the stopping one to let go.
- **Terminal panel:** it checks the chat route before asking for a name.
- **Desktop smoke:** gets its own display and starts the app once.
- **Jev key:** Dridh's copy follows OpenCode's key screen; disconnecting there deletes it.

## How it was checked

All against OpenCode 2.6.7, the newest release (`@opencode/cli` and `@opencode/plugin` 2.6.7):

- Python suite: 2394 passed, 0 failed.
- Plugin tests: 157 passed, built against `@opencode/plugin` 2.6.7.
- Chat journey against a real OpenCode 2.6.7 server, here and in CI: 57 of 57 steps passed, including `/dridh-actions`, with phone-size screenshots of the web app (light and dark).
- CI on 1daac38: every check passes, including the Docker full-system E2E (`opencode v2.6.7`) and the desktop app E2E (newest release).

## Where it stands

- CI's phone-size screenshots of `/dridh-actions` (OpenCode's web app at 390 px, light and dark; not the phone app itself) are in `docs/pr-evidence/phone-action*.png`.
- The PR is still a draft. Nothing was merged, marked ready, or released.
