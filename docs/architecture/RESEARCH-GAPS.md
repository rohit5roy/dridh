# Research: gaps found in hands-on use

Status: analysis, for deciding what to build next. Checked against `main` at 0.14.0rc1 (after 0.13.0). Nothing here is
built yet.

Eighteen problems were noticed while using Dridh's research hands on, in the OpenCode terminal (TUI) and desktop app.
Each one below was traced to the code that causes it. Where the cause could not be confirmed from the code alone, the
entry says so and names what would confirm it.

## Summary

The eighteen items come down to six underlying problems:

| Theme | Items | What is wrong |
|---|---|---|
| A. The output is a record, not a report | 5, 8, 17 | The dossier is built for audit (evidence register, maps, finding IDs). Nothing turns it into something a person wants to read. |
| B. Research in progress is invisible | 6, 11, 15 | Until a dossier exists, the panels show counts and summaries only. Evidence, findings and files cannot be read from the UI. |
| C. Human steps only work in a terminal | 3, 4, 10, 12 | Comparison confirmation, Jev keys and provider setup need the CLI or environment variables. The desktop app has no route at all for some. |
| F. The person cannot steer the research | 18 | The Researcher starts gathering evidence the moment it gets the query. It never states what it will research, never asks, and nothing waits for the person until the dossier exists. |
| D. The two panels disagree | 9, 12, 13, 16 | The TUI and desktop panel each poll on their own and each decide which controls to show. They drift apart and offer different next steps. |
| E. The Researcher's tools are narrow and loosely specified | 1, 2, 7, 14 | One untyped `payload` for about 30 operations, no MCP, no browser, and a Jev client that builds its URL one fixed way. |

The proposal at the end answers the question asked: **yes, add a separate report-generation step.** It is the
single change that fixes theme A and makes B and C easier.

## The items

Severity: **High** blocks a normal research run or misleads the person; **Medium** makes it much harder; **Low** is
friction.

| # | Gap | Theme | Severity | Cause found in the code |
|---|---|---|---|---|
| 1 | Jev fails: it appends `/chat/completions` on decision models | E | High | Confirmed in a sandbox (see below) |
| 2 | MCP servers cannot be used | E | Medium | Confirmed |
| 3 | Jev configuration is only possible from the terminal | C | Medium | Confirmed |
| 4 | `dridh research confirm` and similar are not reachable from the TUI or desktop app | C | High | Confirmed |
| 5 | A confirmation is asked before any dossier exists | A | Medium | Confirmed (by design, badly placed) |
| 6 | During research the person can read nothing but summaries | B | High | Confirmed |
| 7 | The OpenCode browser extension cannot be used | E | Medium | Confirmed |
| 8 | The dossier reads as a fact registry, not a research report | A | High | Confirmed |
| 9 | TUI options are not selectable; the person types plain text | D | Medium | Confirmed |
| 10 | Feature tab: "LiteLLM key missing" for Jev, and clicking does nothing | C | Medium | Confirmed |
| 11 | Desktop app shows only "x of 200 captures" for research in progress | B | High | Confirmed |
| 12 | TUI says `dridh research confirm RS-002`, desktop says "Resume"; confirming takes two TUI steps | C, D | High | Likely cause found; needs the session state to confirm |
| 13 | The desktop panel and the TUI go out of sync | D | Medium | Likely cause found |
| 14 | `research.calculate`, comparison and other tools fail often | E | High | Confirmed |
| 15 | Files the Researcher produces are hard to reach in the TUI | B | Medium | Confirmed |
| 16 | The desktop markdown reader's modal is too small to use | D | Medium | Confirmed |
| 17 | The person's question becomes the dossier's heading | A | Low | Confirmed |
| 18 | The Researcher never asks or says what it will research; it starts at once, with no chance to steer | F | High | Confirmed |

### 1. Jev appends `/chat/completions` on decision models

Jev is meant to be a **decision model**: it answers typed questions (`noul`, `choice`, `score`) with real
probabilities over the allowed answers. OpenCode's SystemOne API (`kind: systemone`, endpoint
`/inference/systemone/v1/systemone`, model `jev-1.13-free`) is one, and Jev's readiness thresholds were tuned on it.
Dridh also accepts ordinary chat models (`kind: openai_compatible`): they are asked the same questions in a prompt and
reply with an answer and a confidence they state themselves. That is not a decision model.

**Verified in a sandbox (2026-12-10)**, with `dridh jev add --test-only` on 0.14.0rc1 (sample text only, nothing
saved):

| Setup | Model | Result |
|---|---|---|
| Preset `opencode` (kind `systemone`), address `https://opencode.ai` | `jev-1.13-free` (decision) | Answered, 284–566 ms |
| Preset `custom`, **same address, same model** | `jev-1.13-free` (decision) | **HTTP 405** |
| Preset `opencode` with another address (`…/zen/go/v1`) | `jev-1.13-free` (decision) | HTTP 404 |

The cause is that **the kind is fixed by the preset, not chosen**. Only the `opencode` preset uses the decision API.
Every other route, `custom` included, is forced to `openai_compatible`, so Dridh posts the decision model's request to
`<address>/chat/completions` in the chat format, and the decision API refuses it. `dridh jev add` has no `--kind`
option and the panels' picker has no choice either; only editing `kind: systemone` into `dridh.yaml` by hand works. A
decision model on any address other than the preset's (a proxy, a gateway, a self-hosted or newer decision model) cannot
be set up from the CLI wizard or the panels. The 404 and 405 messages do not name the URL called, so the person cannot
see why.

The same tests with chat models (OpenCode Go `beam-contributor`, OpenRouter Nemotron) answered, and showed the same
URL problem on the chat path: a pasted `…/chat/completions` is doubled (HTTP 404) and a base without `/v1` reaches the
wrong path (HTTP 405). Those models are relevant only to the chat fallback, not to typed decisions.

**A second, related gap: chat answers are dressed as decisions.** For a chat model, Dridh builds the `probabilities`
field itself (`_spread` in `src/dridh/jev/client.py`): the chosen answer gets the stated confidence and the other
answers share the rest. The result has exactly the shape of a decision model's answer. The record notes
`confidence_basis: self_reported`, but the readiness checks (`src/dridh/jev/evaluation.py`) compare that number with
thresholds tuned on SystemOne probabilities, with no regard to the basis. A chat model saying "0.9" passes the same
threshold a real 0.9 probability would.

**Fix:**

- Make the kind an explicit choice, separate from the provider: "Decision model (typed answers with probabilities)"
  or "Chat model (self-reported confidence)". Allow a decision model at any address (`--kind systemone` with
  `--base-url`, and the same choice in the panels).
- Detect it when testing: try the decision endpoint first; if it answers in the typed format, save `systemone`;
  otherwise test the chat path and say plainly that this will be a chat model with self-reported confidence.
- Normalise addresses on both paths: strip a pasted endpoint (`/chat/completions`, `/inference/systemone/...`), warn
  when a chat base has no `/v1`, and show the exact URL that will be called before testing. Name that URL in every
  HTTP error.
- Stop presenting chat answers as decisions: do not synthesise `probabilities` for a chat model (record only the stated
  choice and confidence), and do not apply SystemOne-tuned thresholds to self-reported numbers. **Decision (owner):
  a chat model's answers are advice only, with no thresholds:** its readiness is shown as the model's own statement and
  never produces a pass or a flag. Only a decision model's probabilities are compared with thresholds.
- Report the timeout that actually applied (a slow model timed out after two 10-second attempts, but the message said
  "within 10 seconds"), and allow a longer one for slow models.

### 2. MCP servers cannot be used

The Researcher's profile (`opencode/agents/dridh/researcher.md`) starts with `"*": deny` and allows only
`dridh_research`, `dridh_code`, `read`, `glob` and `grep`. Every MCP tool is denied, whatever the person has
configured.

That is deliberate: evidence must be captured by Dridh so it can be checked, hashed and re-verified. But it also blocks
legitimate sources: an internal wiki, a ticket system, a docs server, a database schema.

**Decision (owner): reuse the MCP servers already configured in OpenCode; the Researcher chooses which ones a
session uses; read-only actions only.** Dridh does not configure or start MCP servers, and the person does not pick
them per session.

**Fix:**

- **Which servers exist:** the ones OpenCode has (the `mcp` section of the project's and the user's OpenCode config).
  `research.capabilities` lists them, with each server's tools and whether each tool is read-only, so the Researcher
  sees what it can use.
- **The Researcher chooses.** It names the servers it intends to use in the plan (`research.plan {..., sources: {mcp:
  [{server, why}]}}`), so the choice and the reason are recorded and appear in the dossier's method section. Using a
  server not named in the current plan is refused: a new plan revision adds it.
- **Read-only, enforced by Dridh, not by the model's judgement.** Before any MCP call from the Researcher, the plugin's
  `tool.execute.before` hook checks the tool against Dridh's rule and blocks it otherwise:
  - allowed only when the server marks the tool read-only (MCP's `readOnlyHint: true`) and not destructive;
  - a tool with no such mark is treated as able to write, and blocked;
  - the person can widen or narrow this per tool in `dridh.yaml` (`research.mcp.read_only: [server.tool, ...]` to allow
    a tool the server did not mark, `research.mcp.deny: [...]` to block one it did). Server marks are hints the server
    gives about itself, so this override exists for servers that mark wrongly or not at all.
  The Researcher's profile allows MCP tools in general; the hook is what decides, so the rule holds whatever the model
  attempts.
- **Disclosure.** An MCP call sends the Researcher's arguments (often a search query) to that server. The session's
  disclosure lists each server the moment the plan names it, and the panels show it, as they do for web search. A
  project can switch MCP off for research entirely (`research.sources.mcp: false`).
- **Evidence.** The call runs in OpenCode as usual. The plugin's `tool.execute.after` hook forwards the tool's name,
  arguments and exact result to Dridh, which stores and hashes it as a capture with an evidence ID (source: "MCP server
  *name*, tool *tool*"). A finding can cite only that capture, never the raw output in the conversation.

**To verify before building:** that OpenCode gives the plugin each MCP tool's annotations (`readOnlyHint`,
`destructiveHint`). If it does not, Dridh reads them from the server's own tool list, a metadata request that runs
nothing, or treats every tool as able to write until the person lists it in `research.mcp.read_only`.

### 3. Jev configuration only from the terminal

The panels can choose and reorder providers (`Choose another evaluator`, `Use first`), but:

- Keys are read only from environment variables (`key_env`, such as `LITELLM_API_KEY`) in the environment OpenCode
  started from. Setting one means quitting OpenCode, exporting the variable in a shell and starting OpenCode again.
- Base URL, model, timeout and fallback order beyond the first choice are edited with `dridh jev setup`.

**Decision (owner): keys may be kept in `dridh.yaml`, the way OpenCode allows keys in `opencode.json`.** Today
`dridh.yaml` may hold only the *name* of an environment variable.

**Fix:**

- A provider's key may be given in three forms, matching OpenCode's config:
  - `api_key: "{env:OPENROUTER_API_KEY}"`: read from that variable (today's behaviour, new spelling);
  - `api_key: "{file:~/.secrets/openrouter}"`: read from a file;
  - `api_key: "sk-..."`: the key itself.
  The existing `key_env` keeps working.
- The same settings may live in a user-level file, `~/.config/dridh/dridh.yaml`, merged under the project's, as
  OpenCode merges its global and project config. A key used in every project belongs there.
- A literal key in a file Git tracks is refused with the fix ("move it to ~/.config/dridh/dridh.yaml, or use
  {env:…}"), so it is never committed by accident. Keys are never printed, never written to the ledger, and are
  redacted from errors, as now.
- A Jev settings form in both panels writes these: provider, base URL (with the URL shown as Dridh will call it),
  model (listed live), key (stored in the user-level file by default, or as `{env:…}` if the person prefers), and
  timeout. A Test button runs the same check as `dridh jev check` and shows the real error. No restart is needed.

### 4. `research confirm` and other human steps are terminal-only

The person's research decisions are typed confirmations, by design: an agent must never be able to make them. They are
CLI commands (`src/dridh/cli/research_cli.py`):

- `confirm` (the comparison), `approve`, `request-changes` and `reject` (the dossier), `accept` (findings for a
  feature), and `owner` (publisher ownership).

The panels cover approve, request changes and reject. They do not cover `confirm`, `accept` or `owner`:

- In the TUI they are reached only by "Continue in terminal": OpenCode steps aside and Dridh's own prompt asks for the
  typed confirmation.
- The desktop app has no route to them at all. The person must open a terminal.

**Fix:** offer every human decision in both panels, the same way approve already works: the panel shows exactly what
is being confirmed (for a comparison, the options, criteria, weights and assumptions as a readable table, not JSON),
the person types the confirmation in Dridh's own dialog, and Dridh checks the revision and hash. The plugin still never
forwards a typed confirmation for an agent.

### 5. A confirmation before the dossier exists

This is the comparison confirmation (`src/dridh/research/comparison.py`). For comparison and build-versus-buy research,
the person must confirm the options, criteria, weights and assumptions together, bound by hash, before anything is
scored. Dossier generation refuses an unscored comparison (`src/dridh/research/dossier.py`).

The rule is right: the person, not the model, decides what counts and how much. The placement is wrong. The person is
asked to confirm a JSON definition (shown as JSON in the CLI) with no context, before seeing any findings, and is not
told why.

**Fix:** keep the rule; change how it is asked. Show it as a short "How we will compare" page: options, criteria with
one line each on why they matter, weights as a bar, assumptions. Ask in the panel (item 4). Say plainly: "Scoring waits
for this so the weights are yours, not the model's." Let the person adjust weights there and see the effect on the
ranking once evidence is mapped (sensitivity is already computed).

### 6 and 11. Nothing readable while research runs

`dridh ui research-dossier` returns empty text until a dossier file exists. Before that, both panels show the
session card only: state, question, budget ("x of 200 captures"), quality line and next step. The desktop app shows
even less than the TUI.

The data is all there. `dridh research evidence`, `findings`, `evidence-view` and `status` print the plan, captures and
findings, but only in a terminal.

**Fix: show the research as it happens, the same in the TUI and the desktop app.** Both draw the same view, built by
Dridh (item 13) and updated when something changes, not every 5 seconds.

#### Where it appears

| Where | TUI | Desktop app |
|---|---|---|
| Always visible | The sidebar's one-line summary: session, stage, progress ("RS-004 · answering Q2 of 5 · 14 sources") | The Dridh side panel's summary line, the same text |
| The session page | Research tab (key `e`), then the session: a full page with sections you move between with Tab | Research tab in the side panel, then the session: the same sections, scrolling |
| The conversation | The Researcher's progress notes at each checkpoint | The same |
| Alerts | A toast when something needs you, at each checkpoint, and when the dossier is ready | A desktop notification for the same three |

#### What the session page shows

From top to bottom, in both apps:

1. **Header:** the title, the kind of research, the stage in words, and time running.
2. **Needs you** (only when something does), first and highlighted: the brief to agree, a clarifying question, a
   comparison to confirm, a source owner to record, a dossier to decide on. Each with its button.
3. **Now:** one line saying what the Researcher is doing ("Reading the payment retry code", "Searching the web: …",
   "Capturing a page from …", "Recording a finding for Q3", "Writing the dossier"), from the latest tool call.
4. **Progress by sub-question:** each sub-question from the brief with its state (not started, in progress,
   answered, could not be answered) and the number of findings for it. Select one to see its findings.
5. **Findings so far**, grouped by sub-question: each claim as a sentence, how sure it is in words ("the source says
   this", "our conclusion", "not confirmed"), and its excerpt and source, opened in place.
6. **Sources:** each capture with its title, site, owner and when it was captured; open the source or the captured
   text. Searches are listed with how many results each gave.
7. **Budget:** bars for time, captures and tokens (and cost when known), turning amber at 75% and red at 90%.
8. **Activity:** the last 20 events in plain words, with times: searched, captured, recorded a finding, revised the
   brief, Jev reviewed.
9. **Files:** what the session has produced so far (captures, the draft report, the dossier), each with Open.
10. **Controls:** Pause, Change the brief (add, drop or reorder sub-questions), Stop, and Open the draft report.

#### What changes with the stage

| Stage | What the person sees |
|---|---|
| Briefing | The brief in full (question restated, sub-questions, scope, sources, deliverables, budget), any clarifying questions, and Start research / Change / Cancel. Nothing else is happening yet. |
| Researching | The page above, updating as the Researcher works. |
| Checkpoint | A progress note in the conversation and on the page (found so far, what is left, any proposed change of course); the research continues unless the person steps in. |
| Paused | Why it paused (by the person, a budget limit, an error), what was done, and Resume. |
| Writing | "Writing the report", with the findings fixed and the draft not yet ready. |
| In review | The report opens by itself; the session page shows the decision buttons. |

The TUI shows the same content in text: sub-question states as `○ ◐ ● ✕`, budget bars drawn in characters, and the
draft report in its reader.

### 7. The OpenCode browser extension cannot be used

Web evidence is captured by Dridh itself, with a plain HTTP fetch through Python's `http.client`
(`src/dridh/research/web_capture.py`), with no JavaScript. Pages that
need JavaScript, a login, or a consent click come back empty or wrong, and the Researcher cannot use the browser tool
even when the person has it installed (the profile denies it, item 2).

**Decision (owner): allowed per session, and used whenever required.** The browser is OpenCode Browse
(opencode.ai/product/browse): an MCP server plus a browser extension that works in the person's own browser, with its
tabs, logins and extensions. Because it is an MCP server, it follows the MCP rules in item 2.

**Fix:**

- **Allowed per session, in the brief.** If Browse is installed in OpenCode, the brief (item 18) says the Researcher may
  use the person's browser, and what that means: pages are opened in their real browser, signed in as them. Agreeing to
  the brief allows it for that session; the person can untick it there. Nothing is set per project.
- **Used whenever required.** Once allowed, the Researcher uses the browser when a plain capture is not enough (a page
  needs JavaScript, a login or a consent click), without asking again. Plain pages are still captured by Dridh's own
  fetch.
- **Read-only.** Only tools that read are allowed: opening a page in a new background tab, the page outline, scrolling,
  waiting, screenshots, and listing tabs. Clicking, typing, filling, uploading, running scripts, dialogs and handing a
  tab back are blocked by Dridh's hook (item 2). The Researcher never uses a tab the person lent; it opens its own.
  Browse's own read-only and allowed-sites settings are used where they help.
- **Evidence.** The page text and the URL Browse reports are stored, hashed and recorded as a web capture marked
  "captured through the person's browser". A page behind the person's login is labelled as such in the dossier and the
  disclosure, because its content may be private.
- **To verify before building:** which Browse tool returns a page's rendered text (the outline tool may return
  structure rather than full text), and whether the final URL after redirects is reported. If neither is available, the
  capture records what Browse returns and says so.

### 8. The dossier is a fact registry

The dossier template (`src/dridh/research/dossier.py`) is the same for every kind of research: At a glance, then ten
numbered sections (problem, goal, what we looked for, sources, findings, how we reached the answer, the answer,
recommendations, how sure we are, how it was done), then Findings in detail and four appendices (evidence register,
evidence map, withdrawn findings, reproducibility).

What a reader gets is mostly bookkeeping: finding IDs, classes, excerpt references, tables of evidence. Narrative
sections are filled from short fields the Researcher writes (`brief`, `analysis`, `conclusions`). There is one kind of
chart (a pie of finding classes) and no diagrams that explain the subject: no architecture sketch for a codebase
question, no comparison chart, no timeline, no flow.

The dossier is good at what it was built for: a checkable record a person can approve. It is a poor thing to read, and
the same layout fits a market scan, a bug investigation and a technology choice equally badly.

**Fix:** the report step below. Keep the dossier as the record; add a report built for reading, with a different
shape per kind of research.

### 9. TUI options are plain text

Only the Coordinator may use OpenCode's `question` tool, which shows selectable options. Its instructions use it once
(setting up the workspace). Everywhere else they say "ask for the yes as a direct question in its own line", so choices
like "research or a feature", the kind of research, and its sources come as plain text the person must type an answer
to. The Researcher has no `question` permission at all (`"*": deny`).

**Fix:** use the `question` tool for every choice with a fixed set of answers (research or feature; research kind;
evidence sources; yes or no to start), in the Coordinator's instructions. Allow `question` for the Researcher for
clarifying the question and choosing between plan options. Keep plain text only for open questions.

### 10. "LiteLLM key missing" with no action

The desktop Evaluator card (`opencode/plugins/dridh-bridge/gui/src/panel.tsx`) shows, for a provider whose key is
missing, the text "Set LITELLM_API_KEY in the environment OpenCode starts from." The status pill next to it is not a
button. There is nothing to click, so nothing happens.

Two further problems:

- The LiteLLM preset has `needs_key: False` but sets `key_env: LITELLM_API_KEY`, and `key_status()`
  (`src/dridh/jev/providers.py`) reports any unset `key_env` as missing. A local LiteLLM that needs no key is flagged
  as broken.
- It appears on the Feature tab even when the person is doing research, where it reads as an error to fix now.

**Fix:** make the row actionable: "Set key…" (item 3's form), "Test", "Remove". Do not report a key as missing when the
preset does not need one and the provider answers without it. Group Jev's status in one place rather than on every tab.

### 12. TUI and desktop offer different next steps

When the comparison awaited confirmation, the TUI showed `dridh research confirm RS-002` and the desktop app showed
"Resume". Confirming took two steps in the TUI.

**Likely cause:** the "next step" text comes from Dridh (`research.status` returns it), but each panel picks its own
buttons from the session's `controls` list. The desktop panel has no button for the comparison confirmation (item 4),
so it shows the only control the state allows, Resume, which is a different action. The TUI shows the next-step text
and routes it through "Continue in terminal": one step to leave the TUI, one to type the confirmation.

**To confirm:** the output of `dridh research status RS-002` at that moment (state and controls). **Fix:** Dridh
returns the next human action as data (`next_action: {kind: "confirm_comparison", session, revision, sha256}`), and
both panels render that one action the same way, in a dialog (item 4). Resume is shown only when the session is
actually paused.

### 13. The panels go out of sync

The TUI (`tui/index.tsx`) and the desktop panel (`gui/src/panel.tsx`) each poll every 5 seconds by running the Dridh
CLI separately. Each then derives its own view: which cards, which buttons, which counts. Neither is told when
something changes: `research-events.ts` carries OpenCode's session events into Dridh, not Dridh's changes out to the
panels.

So they can show different things for up to one poll interval, and permanently where their derivation differs (item
12).

**Fix:** one view model built by Dridh (`dridh ui state` already exists for features: extend it to research and make
it the only source), rendered by both panels; subscribe both to the same change events (the ledger) instead of
polling; add a test that renders both panels from the same recorded state and compares the actions offered.

### 14. Research tools fail often

The `dridh_research` tool (`opencode/plugins/dridh-bridge/src/index.ts`) takes `{operation, payload}` for about 30
operations, and `payload` is declared as `type: object` with no fields. The real shape of each operation is described
only in prose in the Researcher's instructions, for example:

`research.calculate {session_id, record: {metric, formula, unit, inputs: [{name, value, unit, evidence_ref | assumption + rationale}]}}`

The model sees no schema, so it guesses field names and nesting; Dridh then refuses the call. Several rules are
strict and hard to satisfy from prose: units on every input, `evidence_ref` pointing at an excerpt (not a finding),
weights that sum to exactly 100, one cell per option and criterion, currencies never mixed.

**Fix:**

- Split the tool by operation family with a real JSON Schema each (`research_calculate`, `research_comparison_define`,
  `research_comparison_map`, …), generated from the Python validators so they cannot drift.
- Make refusals say what to change, with the field path and an example of a valid value.
- Add `dry_run: true` to the strict operations, so the Researcher can check a definition before recording it.
- Track refusals per operation and field in the ledger, and add a live evaluation of tool-call success rates on the
  free models, so the next change is measured.

### 15. Files are hard to reach in the TUI

The dossier and its markdown live under the project's research folder, but the TUI only shows them in its own reader,
and only once a dossier exists. Captures, calculations and exports are not opened anywhere. Nothing opens when a file
is produced.

**Fix:** when the Researcher writes or Dridh generates a file, show a toast with "Open"; open the report in the
reader automatically when it is generated; list the session's files in the live view (item 6) with Open beside each.

### 16. The desktop reader is too small

The desktop reader is a dialog (`ResearchReader`, `size="x-large"`). A long dossier with tables in a dialog over the
conversation is cramped, hides the conversation, and closes when the person clicks away.

**Fix:** open the report in a full side panel or its own tab (the desktop app already has a side-panel tab for
Dridh), with a table of contents, search, and the decision buttons pinned. Keep the dialog only for short documents.

### 17. The question becomes the heading

The dossier's first line is `# {the question as typed} — Research Dossier` (`src/dridh/research/dossier.py`). A
question typed quickly ("why do refunds sometimes post twice??") becomes the document's title.

**Fix:** a separate, short title. The Researcher proposes one with the plan; the person can change it; the question
stays, verbatim, under "We were asked".

### 18. No chance to steer the research

The Researcher's instructions (`opencode/agents/dridh/researcher.md`) go from `research.status` to `research.plan` to
capturing evidence, with nothing in between:

- `research.plan` records the plan; nobody confirms it. The Researcher moves straight on to searching and capturing.
- The Researcher has no `question` permission, so it cannot ask the person anything with options, and its
  instructions never tell it to ask.
- Dridh does not stop evidence gathering before the plan is agreed: `research.search`, `research.capture` and
  `research.finding` work as soon as the session is open.
- The person first sees what was researched when the dossier exists. A misread question, a wrong scope, or a missing
  sub-question is found only at the end, after the budget is spent. The comparison confirmation (item 5) is the only
  earlier checkpoint, and only for comparisons.

**Fix: a research brief, agreed before any evidence is gathered.**

1. **The Researcher proposes a brief.** Right after the session opens, before any search or capture, it records:
   - the question as it understands it, restated in one or two sentences, and a short title (item 17);
   - the sub-questions it will answer, numbered by Dridh;
   - what is in scope and out of scope;
   - the sources it intends to use (code, web, which MCP servers) and why;
   - the deliverables it will produce (a recommendation, a design, a list of corrections, a roadmap…);
   - for a comparison, the proposed options, criteria and weights (this replaces item 5's separate confirmation);
   - its assumptions, and the budget it expects to use.
2. **It asks before it starts.** Where the query is ambiguous, it asks up to three clarifying questions with the
   `question` tool (fixed options plus free text), and folds the answers into the brief.
3. **The person agrees or changes it.** The brief is shown in the conversation and in both panels, with **Start
   research**, **Change** and **Cancel**. Change lets the person edit the brief or say what to change; the Researcher
   revises it. Agreeing is a single action recorded with who and when; it is not a typed confirmation, because it
   decides nothing irreversible. For a comparison, the person confirms the criteria and weights here, as now, bound by
   hash.
4. **Dridh enforces the gate.** A new session state, `BRIEFING`, comes before `OPEN`. In it, every evidence operation
   (`research.search`, `research.capture`, `research.capture_code`, `research.finding`, `research.calculate`) is refused
   with "the brief is not agreed yet". The gate holds whatever the model does.
5. **Steering during the run.** The person can add, drop or reorder sub-questions at any time, from the panel or by
   saying so; the Researcher records a new brief revision and continues. At checkpoints (each sub-question answered,
   and at 50% of the budget) the Researcher posts a short progress note: what it found so far, what is left, and
   whether it proposes a change of course. It continues unless the person steps in.
6. **The Coordinator hands over to the brief.** Its consent step ("Shall I start research on …?") leads to the brief,
   not straight into evidence gathering.

A project that wants the old behaviour can set `research.brief: auto` in `dridh.yaml`: the brief is still recorded and
shown, but agreed automatically. The default is to wait for the person.

## Proposal: a separate report-generation step

The formats for each kind of research, and what one real dossier showed, are in
[Research report formats](RESEARCH-REPORT-FORMATS.md).

**Recommendation: yes.** Keep the dossier as the record, and add a report, generated from it, that is built for
reading.

### Why a separate step

- The two have different jobs. The dossier must be complete, checkable and stable, so a decision can be bound to its
  hash. A report must be short, readable and shaped to the question. One document cannot do both well (item 8).
- The report can be regenerated without touching the record: a different template, a shorter version for a
  stakeholder, or a fix to wording, all without a new dossier revision.
- It gives the person something readable early. A draft report can be generated from the findings so far (item 6).

### What it is

1. **Input:** the dossier JSON at one revision (findings, evidence, calculations, comparison, limitations). Nothing
   else: the report step cannot introduce facts.
2. **Template chosen by kind of research**, for example:

   | Research kind | Report shape |
   |---|---|
   | Problem (bug, incident) | What happens, why (cause chain), where in the code, how to fix, how sure |
   | Codebase (how does X work) | Overview, architecture diagram, the flow step by step, where to change things |
   | Comparison, build versus buy | Recommendation, scorecard chart, the trade-offs, what would change the answer |
   | Technology | What it is, fit for us, risks, cost, alternatives |
   | Feasibility | Can we, what it takes, risks, unknowns, the smallest next step |
   | Market, competitive | Landscape, positioning chart, who does what, gaps |

3. **Written by a model, checked by Dridh.** The Researcher (or a dedicated report-writing step) writes the narrative.
   Every sentence that states a fact must carry a finding reference, rendered as a footnote. Dridh checks each
   reference exists and that the sentence does not claim more than the finding's class allows (an inferred finding is
   never written as certain). A sentence with no reference is allowed only in clearly marked framing ("This report
   answers…") and is checked for numbers or named facts.
4. **Diagrams from data, not invented.** Mermaid diagrams generated from recorded structures: the code call graph
   (Code Reacher), the comparison scorecard, a timeline from dated evidence, the cause chain from linked findings. The
   Researcher may add a diagram only if each node and edge cites a finding.
5. **Output:** `report.md` (and HTML for the desktop reader) beside the dossier, with a short title (item 17), a
   one-paragraph answer up front, and a link to the dossier for the evidence.

### How it fits the decision

- The person reads the report and decides on the dossier. Approval binds both hashes: the dossier revision and the
  report generated from it, so what was read is what was approved.
- Request changes can target the report (wording, emphasis) without new research, or the dossier (the facts).
- Jev's advisory review can review the report as well, with a "does the report claim more than the findings" question.

### What it does not change

- Findings, evidence, verification and the record stay exactly as they are.
- The report is never evidence. A finding can never cite it, and Ideator or Designer hand-offs keep using findings.

## Suggested order

| Phase | Items | Why first |
|---|---|---|
| 1. Stop the failures | 1, 14, 10 | Broken Jev and refused tool calls waste a run before anything else matters. |
| 2. Steering and one view | 18, 13, 12, 4, 9 | The brief gives the person control before evidence is gathered; a shared view model and in-panel confirmations remove the terminal round trips and the disagreements. |
| 3. See research as it happens | 6, 11, 15, 16 | The live view and a proper reader. |
| 4. The report | 8, 5, 17 | The report step, templates per kind, diagrams from data, and the comparison confirmation as a readable page. |
| 5. More sources | 2, 7, 3 | MCP and browser captures through Dridh; Jev settings in the panels. |

Each phase is its own pull request (owner's decision). Phase 4 is the largest and the one that most changes what
research feels like.

## Open questions for the owner

1. **Report authorship:** written by the Researcher in the same session, or by a separate report agent that sees only
   the dossier JSON? The separate agent is stricter (it cannot know anything not recorded) and costs one more call.
2. **Approval binding:** should approval bind the report too, or only the dossier, with the report shown as derived?
Decided:

- **Chat models in Jev** give advice only, with no thresholds (item 1).
- **The brief** waits for the person by default; `research.brief: auto` is opt-in (item 18).
- **The browser** (OpenCode Browse) is allowed per session in the brief and used whenever required, read-only (item 7).
- **Delivery:** one pull request per phase.

- **Jev keys** may be kept in `dridh.yaml` (or a user-level `~/.config/dridh/dridh.yaml`), in the same forms
  OpenCode's config allows: the key itself, `{env:…}` or `{file:…}` (item 3).
- **MCP** reuses the servers configured in OpenCode; the Researcher chooses which ones a session uses, and only
  read-only tools may be called, enforced by Dridh (item 2).
- **Item 1** was verified in a sandbox: the SystemOne decision model works, but only through the `opencode` preset;
  entered any other way it is sent to `/chat/completions` and refused.
