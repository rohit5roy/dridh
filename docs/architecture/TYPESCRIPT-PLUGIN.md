# TypeScript Plugin

**Path:** `dridh/opencode/plugins/dridh-bridge/`  
**Plugin ID:** `dridh.bridge`  
**Tools:** `dridh_bridge` (Code Mode: `tools.dridh.bridge`) and `dridh_code`, the read-only code search  
**SDK:** `@opencode/plugin` is lock-pinned for the shipped build; runs on OpenCode 2.2.5 or later. CI always tests the newest OpenCode release (CLI, plugin SDK and desktop app, resolved when a job runs) plus the oldest supported, 2.2.6 and 2.2.5. Node 24 is required to build and test it.

The plugin is the OpenCode side of Dridh. It registers a tool that forwards calls to the Python runtime through the [bridge protocol](BRIDGE-PROTOCOL.md), a read-only code search tool, a terminal UI (TUI) that shows the state of a Dridh feature inside OpenCode, and the same for the OpenCode desktop app.

## Files

| File | Purpose |
|---|---|
| `src/index.ts` | OpenCode plugin and typed tool registration |
| `src/bridge-client.ts` | Protocol v1 client: transport, validation, timeout, cancellation, redaction |
| `src/executable.ts` | Finds the `dridh` command for the server bridge and the TUI |
| `src/cli-result.ts` | Reads a `dridh ... --json` result for the TUI: data from stdout, the error envelope from stderr |
| `tui/index.tsx` | Terminal UI: sidebar, session panel, status line and slash commands |
| `gui/src/gui.tsx` | Desktop app: the Dridh side panel tab and palette command |
| `gui/src/panel.tsx` | Desktop app screens: overview, document reading view, checklist, Approve and Request changes dialogs |
| `gui/src/main.ts` | Desktop app main process: runs the `dridh` command for the app's windows |
| `gui/src/commands.ts` | The commands the desktop panel may run, and the reply format |
| `gui/src/confirm.py` | Runs a decision in a pseudo-terminal of its own and relays its typed confirmation |
| `gui/tests/*.test.ts` | Desktop allowlist, reply and confirmation tests |
| `tests/bridge-client.test.mjs` | Bridge client tests (PL-01 to PL-23, REL-02) |
| `tests/executable.test.mjs` | Executable resolution tests |
| `tests/cli-result.test.mjs` | Result and error parsing tests, including the real CLI without a workspace |
| `tests/code-search.test.mjs` | `dridh_code` and search-first enforcement, against a stand-in OpenCode context |
| `tests/tui-plugin.test.mjs` | TUI build, wiring and command tests |
| `tests/fake-bridge.mjs` | Deterministic fake bridge for failure injection |
| `package.json` / `package-lock.json` | Pinned SDK, TypeScript and Node types |
| `tsconfig.json` | ES2022/NodeNext build to `dist/` |

## Tool input

```json
{
  "operation": "runtime.ping",
  "payload": {},
  "timeout_ms": 30000
}
```

`operation` is restricted to `ALL_OPERATIONS` in `src/index.ts`: the runtime, Jev, workflow, Ideator, Designer, Planner, Coordinator and Code Reacher operations listed in the [bridge protocol](BRIDGE-PROTOCOL.md#4-operations). The hook operations (`hook.*`) are not in the list, so agents cannot call them.

`payload` is an object. `timeout_ms` is clamped to between 1 ms and 30 min. Without it, runtime and Jev calls use 30 s (`DRIDH_BRIDGE_TIMEOUT_MS`), and the workflow, Ideator, Designer, Planner, Coordinator and Code Reacher operations use 20 min (`DRIDH_WORKFLOW_TIMEOUT_MS`).

## Transport

```text
spawn(<dridh executable>, ["bridge"])        no shell
  -> one protocol v1 JSON request on stdin
  -> exactly one JSON object on stdout
  -> diagnostics on stderr
```

### Finding the `dridh` command

The executable is resolved by `resolveDridhExecutable()` in `src/executable.ts`, in this order:

1. `DRIDH_BIN`, when set. It is used as given.
2. The installer's `dridh-bin` record: the file beside `dist/` and `tui/` in the plugin directory, then the one under the OpenCode configuration directory (`OPENCODE_CONFIG_DIR`, or `~/.config/opencode`). A recorded value is used only if it is an absolute path to an executable file. A bare name or a path that no longer exists is skipped.
3. The first executable `dridh` on `PATH`.
4. A bare `dridh`, so that the failure names the command that is missing. The message tells the user to re-run the installer or set `DRIDH_BIN`.

OpenCode does not always inherit the `PATH` of the shell that ran the installer, which is why the record exists. The server bridge and the TUI both use this resolver.

### Validation

The client checks:

- exactly one non-empty stdout line, and valid JSON;
- `protocol_version === 1`;
- the echoed `request_id` equals the generated UUID;
- a boolean `ok`;
- `ok: false` gives a structured `error` with `code`, `message`, `details`, `retryable` and `recovery`;
- `ok: true` gives a `data` object.

Exit code `0` is not success by itself. `ok: false` with exit `0` is mapped to `BRIDGE_OPERATION_FAILED`, and the bridge's error code is kept as `bridgeCode`. The error taxonomy is in [ERROR-CLASSIFICATION.md](ERROR-CLASSIFICATION.md).

## Timeout and cancellation

- Each call has a bounded timeout (see above), overridable per call.
- A timeout kills the child and returns `BRIDGE_TIMEOUT`.
- `context.signal` is passed to the client. An abort kills the child and returns `BRIDGE_CANCELLED`.
- Cancellation is never classified as a timeout or a process failure.
- stdout and stderr are each capped at 1 MB.

## TUI

`tui/index.tsx` runs in OpenCode's terminal UI. It does not change OpenCode. It reads state with read-only `dridh ui` commands, and it changes state only through existing Dridh CLI commands.

- **Session panel.** Inside a session, the Dridh views (overview, checklist, document, execution lot) open in the session panel beside the conversation. On the home screen they open in a large dialog, so closing one leaves OpenCode in its current folder. Documents render through `glow` when it is installed, with Mermaid diagrams drawn as text.
- **Sidebar.** A Dridh section lists the stages, the documents, the open checklist, the next step and the actions. Each line can be clicked, or run by its command.
- **First run.** In a project without a Dridh workspace, `/dridh` opens *Set up Dridh*: new or existing codebase (the person chooses; the mode is never guessed). It runs `dridh init --mode ...`. Until the first feature exists, the overview lists the setup steps (set up, index the code for an existing codebase, start your first feature) with the one next action, and the status line shows `dridh · setup n/N`.
- **Folder changes.** The TUI reads OpenCode's current folder on every refresh, so after `/cd` the status line, `/dridh` and every command act on the new folder; what was shown for the previous one is cleared.
- **Indexing.** Choosing *Existing codebase* starts `dridh index --progress` in the background, beside OpenCode. Its progress (JSON lines on stderr) shows in the status line, such as `dridh · setup 2/3 · indexing 37/116 files`, and a notification says when it is done. `/dridh-index` starts it by hand; the Dridh Coordinator can also run it (`code_reacher.index`).
- **Status line.** A one-line status shows in the home screen footer, and in the prompt footer while a session is open: the feature and its stage; before the first feature, the setup step and the next action (`dridh · setup 3/3 · Shift+Tab: Dridh/Coordinator, describe a feature`, or `describe a feature to start` in a Dridh Coordinator session); or an error as its message (never raw JSON).
- **Slash commands.** `/dridh` opens the overview (or the first-run setup); `/dridh-index` indexes the code in the background; `/dridh-next` does the next human step; `/dridh-review` opens a document (`use cases`, `design` or `plan`); `/dridh-checklist` opens the review checklist; `/dridh-approve` approves the document under review; `/dridh-lot` opens the execution lot review; `/dridh-files` (or `t` in the panel) shows every document as a tree per feature folder, with its status (`dridh ui documents`); `/dridh-coverage` and `/dridh-metrics` open the flow coverage and the metrics; `/dridh-merge` merges a run's pull requests in order; `/dridh-repo-add` and `/dridh-repo-clone` manage the feature's repositories. The same actions are in the command palette.
- **Automation.** In `post_approval` mode, or when a notification is open, the overview has an *AUTOMATION* section: whether Dridh may act (the qualification state), what is waiting for the person (`dridh automation notifications`), and the recent decisions, each with who made it: a person icon and their name, or a robot and "Dridh" for its own `DRIDH-AUTO` decisions (`dridh/approvals/history.py`). It is read-only; when the lifecycle asks nothing of the person, the next-step line points to the first open notification.
- **Human confirmations.** Approvals, lot verdicts, starting a run and completing a feature are typed confirmations when a person makes them (all of them in `manual` mode; in a qualified `post_approval` mode Dridh's supervisor may find the plan ready, start the run and release lots instead, as `DRIDH-AUTO`). Decisions typed here are recorded with the source `TUI`. For those, the plugin suspends OpenCode's screen, as OpenCode does for `$EDITOR`, and hands the real terminal to the Dridh command. The person types the confirmation into Dridh's own prompt. The plugin never sees or types it. Agents have no tool that reaches any of this.
- **Checklist ticks** run `dridh reviews checklist`, the same record the CLI keeps.

The TUI finds `dridh` with the same resolver as the server bridge. It imports `dist/executable.js` and `dist/cli-result.js`, which the installer places beside `tui/`. The CLI writes a failure as a JSON envelope on stderr; `cli-result.ts` turns it into its message and code, so `WORKSPACE_NOT_FOUND` is recognised as a first run. `tests/tui-plugin.test.mjs` checks that every `dridh` command the TUI starts goes through that resolver, and that the TUI only shells out to the `dridh` CLI (and `glow`).

## Desktop app

`gui/` adds Dridh to the OpenCode desktop app (2.4 or later) through its plugin interface for app windows, which
OpenCode marks experimental. `npm run build` bundles it into one CommonJS file, `gui/dist/gui-experimental.cjs`, which the
installer places beside `dist/` and `tui/`; the plugin's `./gui-experimental` export points to it. OpenCode itself is not
modified, and the terminal UI is unchanged: the server, terminal and desktop parts share one OpenCode server.

`rune/` is the same panel for OpenCode 2.6 and later, whose desktop app is native: a plugin folder (`plugin.toml`, with
`init.js` and its modules in plain CommonJS JavaScript, no build step) that draws the panel with the app's own UI nodes
and runs `dridh ... --json` through the app's Process service (the one capability it asks for, shown in the app's
"Enable plugin" prompt). `model.js` and `reader.js` are its pure logic (tested with node's test runner); `helper.js` is
generated from `gui/src/confirm.py` by `scripts/sync-helper.mjs`, so typed confirmations work the same way. The
installer ships both parts and points `./gui-experimental` at `./rune/plugin.toml` for OpenCode 2.6 or later (or when
OpenCode is not found) and at the bundle for 2.5 and earlier; `DRIDH_DESKTOP_PLUGIN=rune|electron` decides explicitly. It
also writes `rune/dridh-bin.json` with the `dridh` command's absolute path, because the app's scripts cannot read the
extensionless `dridh-bin` file.

- **Side panel.** Projects with a Dridh workspace get a pinned *Dridh* tab in each session's side panel (the palette
  command *Dridh: Open panel* opens it anywhere). The overview shows the feature, a stage track, the next step ("Your
  turn" in amber when it is the person's) and the documents with their review status and checklist progress.
- **Reading view.** A document opens with an outline (a sticky column when the panel is wide, a toggle when narrow),
  its revision and validation, and the text rendered by the app's own Markdown renderer, which draws Mermaid diagrams.
  Clicking a diagram opens it large.
- **Review.** The checklist is real checkboxes (`dridh reviews checklist`). Under the document, *Approve* stays disabled
  until every item is checked; *Request changes* puts the person's note into the session's message box, addressed to
  the agent, for the person to send.
- **All documents.** Under the overview, every document Dridh wrote, as a tree per feature folder (`dridh ui documents`):
  folders open and close, each file shows its status, and a reviewable document opens in the reading view. Dridh has no reject command for use cases and designs: the agent revises the
  document and it is reviewed again.
- **Typed confirmation.** Approve asks for the reviewer's name (remembered), then starts the same command as the
  terminal (`dridh ideator|designer|planner approve`). The app has no terminal, so `confirm.py` runs the command in a
  pseudo-terminal of its own and relays Dridh's summary and the exact phrase to a dialog. The person types it; the text
  is passed to Dridh unchanged and Dridh compares it. A wrong phrase is refused by Dridh; Cancel or Escape stops the
  command and nothing is recorded. Decisions from the panel need macOS or Linux.
- **What it may run.** Windows cannot start programs, so the app's main process runs `dridh` for them, and only the
  commands listed in `gui/src/commands.ts`: `ui state`, `ui document`, `ui documents`, `ui repositories` and `ui journeys` (read),
  `reviews checklist` and `repo add|clone|move` (record), and the three approvals and `deliver merge` (typed confirmation,
  recorded with the source `DESKTOP`). It sets `--project` and `--json` itself. Agents have no tool that reaches the
  main process.
- **Engineering.** When engineering rules exist, the panel shows a read-only Engineering card: the thresholds in force and where each comes from, the design's layers and contexts, the feature-wide findings (blocking first, each with its exception if any), and each story's checks grouped as enforced, measured and reviewed. At most three findings appear per check; the rest are counted. A design that predates the rules shows one plain line instead. The grouping and the limit are in `src/engineering-view.ts`, shared with the terminal panel and tested in `tests/engineering-view.test.mjs`.
- **Automation.** The *Automation* card shows the same status, notifications and recent decisions (a person by name, or Dridh) as
  the terminal panel, read-only.
- **Look.** Colours and fonts come from the app's theme variables, so the panel follows light and dark mode; status is
  shown with an icon as well as colour.
- **The web version.** OpenCode's browser version does not load plugin screens, so the panel appears only in the
  desktop app.

## Build and test

```bash
cd dridh/opencode/plugins/dridh-bridge
npm ci
npm test
```

`npm test` builds with `tsc` and runs the Node test suite: `bridge-client.test.mjs` (the real `dridh bridge` for PL-01, PL-02 and PL-04, a fake bridge for the rest; `DRIDH_BIN` sets the real path), `executable.test.mjs`, `cli-result.test.mjs`, `code-search.test.mjs` (Code Reacher first, profiles, and decision commands refused in agent shells) and `tui-plugin.test.mjs`. It also builds and tests the desktop part (`gui/tests/`): the command allowlist, the reply format and `confirm.py` against a stand-in for Dridh's typed confirmation. CI's *Plugin tests* job reports the counts.

## Hooks

The hooks apply to Dridh agents (`dridh/...`) only. Ordinary OpenCode sessions are not touched.

| Hook | What it does | Bridge operation |
|---|---|---|
| session `context` | Adds a compact Dridh summary (feature, stage, next human step, blockers, the human-only rules) to the model request; cached 20 s per session | `hook.context` |
| tool `execute.before` / `execute.after` | Records each tool call's metadata in `tool_invocation`: tool, agent, session, status, duration, input key names and SHA-256 (never the input). For Dridh tools the operation is part of the name (`opencode.tool:dridh_code:lookup`) | `hook.tool_call` |
| tool `execute.before` | Search first: a Dridh agent's `grep` or `glob` is refused until that session has searched with `dridh_code` (or a `code_reacher.*` operation); the model sees why. The refusal is recorded with `TOOL_REFUSED` | `hook.tool_call` |
| event stream | Records `session.execution.*` and `session.compaction.*` of Dridh sessions. Events that arrive before a session is identified are buffered and flushed | `hook.session_event` |

The hook operations are not in the `dridh_bridge` tool's allow-list.

## Code search first (`dridh_code`)

Every Dridh agent, the tool-less workers included, is granted `dridh_code` and told in its profile ("Finding code") to
use it before `grep` or `glob`. Its operations are Code Reacher's read-only ones: `lookup` (by meaning or by name),
`symbol`, `dependencies`, `code_for`, `owners` and `index_status`; indexing stays with the Coordinator. Each call
reaches the bridge as `code_reacher.<operation>`, as the calling agent. After the first search in a session, `grep` and
`glob` are allowed for exact text or when the index has no answer.

## Working indicator

While Dridh is working (setting up, indexing, syncing a feature, a review, or a Dridh tool call in a session) the
status line starts with a braille spinner and what is being done, for example `⠹ dridh · searching code`. The Dridh
panel shows the same spinner below its list (the setup steps or the feature overview), for example
`⠹ indexing the code · embedding 42%…`. The frame timer runs only while something is in progress.

## Re-indexing after an upgrade

Code Reacher stores each vector with the model and text format that made it. When an upgrade changes either, `dridh ui
state` reports `code_index.vectors_stale`, and the panel re-indexes the folder in the background (once per folder per
OpenCode session, so a failure is never retried in a loop). It shows "Code search was improved. Re-indexing the code in
the background." and, when done, "Code search is up to date (N files re-indexed).", with the usual spinner and progress
in between. Until then, lookups return full-text matches and say why (`vector.stale`).

## Keeping the index current

Code that changes outside Dridh (an editor, `git pull`, another tool) is indexed without being asked. Every refresh
(5 s), `dridh ui state` compares a fingerprint of the indexed folder's source files (path, size and modification time;
no file is read) with the one taken when it was indexed, and reports `code_index.code_changed`. Once the fingerprint
holds still for one refresh, the panel runs `dridh index --if-changed` in the background: only new and changed files
are parsed and embedded, deleted ones are removed, and calls are re-linked. A routine update shows the spinner, not a
toast; a failure shows a toast once and is retried only after the files change again.

Dridh's own changes do not trigger this: delivery indexes each story it merges. During delivery the index follows the
feature's integration worktree, so the check watches the folder the index was built from and never swaps it for the
person's checkout. Index runs are serialised by a lock, so the panel, the Coordinator and delivery never index at the
same time. Lookups made while files have changed say so (`index.code_changed`).

## Metrics

`/dridh-metrics`, the `m` key in the Dridh panel, or the panel's Metrics tab shows how the workspace is doing, as tables:
features and time in stage; stories and repairs; which model each agent uses and why (Models by agent); model usage by stage, model and story (runs, failures, tokens, cost and
time); reviews, deviations and delivery; the code index and the bridge. The rows come from `dridh ui metrics`, laid out
by Python, so they are the same tables `dridh observe` prints in a terminal. The overview shows a one-line summary
(stories done, repairs, agent runs, tokens and cost) and a `MODELS` line, for example `opencode/big-pickle (all 16 agents)`. The Coordinator's own conversation runs in OpenCode, not through
Dridh, so it is not counted; the table says so and points to `opencode stats --project .`.

## Coverage

`/dridh-coverage`, the `v` key in the Dridh panel, or the panel's Coverage tab shows the completion matrix: one row per
approved flow, grouped by use case, with the story that owns it, its state (proven, deviation approved or awaiting you,
not proven, story in review or not started, and so on), the test that proves it or the ledger entry that explains it,
and the files the story's code is in (before the code is mapped: the files the story owns, marked `owns`). `j`/`k` select
a flow and show its text, approved contract, tests, code, lot and ledger note; `enter` opens the story's execution lot
in the Lots tab, `g` shows the whole ledger entry, and `a` approves a deviation that awaits a decision, on the real terminal with the typed confirmation. The rows come
from `dridh ui coverage`, the same matrix `dridh coverage` prints, built by `coordinator/coverage.py` with the same rules
as the delivery check. The overview shows a one-line summary once stories exist.

### Keyboard focus in the panel

Where the panel gets its keys differs per host, and only one of them has a gap:

- **Terminal UI (OpenCode's TUI):** when the session panel has keyboard focus, OpenCode sends it the keys, and a plugin
  cannot hand focus back to the message box or add text to it. The `tui.prompt.append` event exists, but nothing in the
  2.6 TUI plugin API lets a plugin emit it (its context has slots, dialogs, toasts, routes, keymap, tabs, model and
  storage, with no prompt or focus accessor). Dridh's panel never calls `stopPropagation` or `preventDefault`: it reacts
  to its own keys (`o`, `e`, `d`, `h`, `l`, the tab row) only while `input.focused` is true. To type a message, click
  the message box; the panel says so in one line under the tabs. This is an OpenCode TUI API gap.
- **Desktop app, native panel (`rune/`):** the host forwards keys to a plugin only where it opts in with
  `ui.surface({ captureKeys: true })`. Dridh's panel does not, so ordinary typing goes to the composer and there is
  nothing to fix. Its dialogs are the host's (`Dialog.PromptAsync`, `Dialog.SelectAsync`), and `focusReturn` on the
  dialog's root frame returns focus to the trigger when they close.
- **Desktop app, Electron panel (`gui/`, OpenCode up to 2.5):** a DOM sidebar; typing in the composer is unaffected.

The retries in the desktop smoke are for OCR and click timing, not swallowed keystrokes.
