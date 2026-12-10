# Research: gaps found in hands-on use

Status: analysis, for deciding what to build next. Checked against `main` at 0.14.0rc1 (after 0.13.0). Nothing here is
built yet.

Seventeen problems were noticed while using Dridh's research hands on, in the OpenCode terminal (TUI) and desktop app.
Each one below was traced to the code that causes it. Where the cause could not be confirmed from the code alone, the
entry says so and names what would confirm it.

## Summary

The seventeen items come down to five underlying problems:

| Theme | Items | What is wrong |
|---|---|---|
| A. The output is a record, not a report | 5, 8, 17 | The dossier is built for audit (evidence register, maps, finding IDs). Nothing turns it into something a person wants to read. |
| B. Research in progress is invisible | 6, 11, 15 | Until a dossier exists, the panels show counts and summaries only. Evidence, findings and files cannot be read from the UI. |
| C. Human steps only work in a terminal | 3, 4, 10, 12 | Comparison confirmation, Jev keys and provider setup need the CLI or environment variables. The desktop app has no route at all for some. |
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

### 1. Jev appends `/chat/completions`

`src/dridh/jev/client.py` builds every request one of two fixed ways:

- `kind: systemone` posts to `base_url + /inference/systemone/v1/systemone`.
- `kind: openai_compatible` posts to `base_url + /chat/completions`, always.

That breaks in several ways a person will hit:

- A `base_url` that already ends in `/chat/completions` (what most provider pages show you to copy) becomes
  `…/chat/completions/chat/completions`.
- A provider whose OpenAI-compatible path is not `<base>/chat/completions` cannot be reached. OpenCode Go is one: its
  base must be `https://opencode.ai/zen/go/v1`, and nothing tells the person that.
- The only OpenCode preset is SystemOne (`kind: systemone`). A person who picks an OpenCode chat or reasoning model is
  given the SystemOne path, or has to know to choose "custom" and work out the URL.
- Every chat request sends `response_format: {type: json_object}`, `temperature: 0` and `max_tokens: 1200`. Reasoning
  ("decision") models often reject `response_format` or `temperature`, or spend all 1200 tokens thinking and return an
  empty answer. The 30-second client timeout cuts off slow reasoning models too. The review evaluation saw this: 31% of
  answers from free reasoning models were unusable.

**Verified in a sandbox (2026-12-10)**, with `dridh jev add --test-only` on 0.14.0rc1 (sample text only, nothing
saved). Jev itself works; the failures come from how the address is given and from slow models:

| Setup | Result |
|---|---|
| SystemOne preset (`opencode`), model `jev-1.13-free` | Answered, 284 ms |
| Custom, `https://opencode.ai/zen/go/v1`, `beam-contributor` | Answered, 1.9 s |
| Custom, `https://opencode.ai/zen/go/v1/chat/completions` (the full endpoint pasted) | **HTTP 404**: Dridh called `…/chat/completions/chat/completions` |
| Custom, `https://opencode.ai/zen/go` (no `/v1`) | **HTTP 405** |
| Custom, `https://opencode.ai/zen/go/v1`, `subq-savant-1.4-free` (a slow free model) | **Timeout**, and the message says "within 10 seconds" though the test took 21.5 s over two attempts |
| Custom, `https://opencode.ai/zen/v1` (Zen instead of Go), `beam-contributor` | HTTP 400: the model is not on Zen |
| OpenRouter, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free` (a reasoning model) | Answered, 5.7 s |
| OpenRouter, two free Gemma models | Rate-limited upstream (not a Dridh fault) |

So the cause in item 1 is the URL: a pasted endpoint gets `/chat/completions` added a second time, and a base without
`/v1` reaches the wrong path. The 404 and 405 messages do not show the URL Dridh called, so the person cannot see why.
A reasoning model did answer here, so `response_format` is not refused by every reasoning model, but slow models time
out in the 10-second test.

**Fix:** normalise the URL (strip a trailing
`/chat/completions`, warn on a missing `/v1`); add OpenCode Zen/Go chat presets with the right base and session
header; send `response_format` only when the provider's model list says it is supported, and retry once without it on
a 400; let the timeout and token limit follow the model (longer for reasoning models), and report the timeout that
actually applied; name the URL Dridh called in every HTTP error ("HTTP 404 from …/chat/completions/chat/completions:
remove /chat/completions from the base URL"); show the exact URL Dridh will call in the picker before testing.

### 2. MCP servers cannot be used

The Researcher's profile (`opencode/agents/dridh/researcher.md`) starts with `"*": deny` and allows only
`dridh_research`, `dridh_code`, `read`, `glob` and `grep`. Every MCP tool is denied, whatever the person has
configured.

That is deliberate: evidence must be captured by Dridh so it can be checked, hashed and re-verified. But it also blocks
legitimate sources: an internal wiki, a ticket system, a docs server, a database schema.

**Decision (owner): reuse the MCP servers already configured in OpenCode.** Dridh does not configure, start or call
MCP servers itself.

**Fix:**

- Dridh reads the MCP servers OpenCode has (the `mcp` section of the project's and the user's OpenCode config) and
  lists them in the start dialog and in `dridh.yaml` as research sources: `research.sources.mcp: [server, ...]`. The
  person chooses which ones research may use; they are named in the disclosure at start, like web search.
- The Researcher's profile allows those servers' tools by name (OpenCode prefixes each tool with its server's name), and
  only those. Everything else stays denied.
- The call runs in OpenCode as usual. The plugin's `tool.execute.after` hook forwards the tool's name, arguments and
  exact result to Dridh, which stores and hashes it as a capture with an evidence ID (source: "MCP server *name*,
  tool *tool*"). A finding can cite only that capture, never the raw output in the conversation.
- A tool that writes or changes anything is denied even on an allowed server: Dridh keeps a list of read-only tools per
  server, and the person confirms it once when adding the server.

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

**Fix:** a live research view in both panels, available from the moment a session starts:

- **Plan:** the questions being answered, and which are answered.
- **Findings so far:** each finding's claim, class (verified, corroborated, inferred, unverified) and the excerpt it
  cites, readable in place.
- **Evidence:** each capture with its source, title and the quoted excerpt; open the source.
- **Activity:** what the Researcher did last (searched, captured, recorded a finding), from the existing ledger.
- **Draft report:** once the report step below exists, a preview regenerated on demand, marked as a draft.

### 7. The OpenCode browser extension cannot be used

Web evidence is captured by Dridh itself, with a plain HTTP fetch through Python's `http.client`
(`src/dridh/research/web_capture.py`), with no JavaScript. Pages that
need JavaScript, a login, or a consent click come back empty or wrong, and the Researcher cannot use the browser tool
even when the person has it installed (the profile denies it, item 2).

**Fix:** when the person allows it, capture through the browser: Dridh asks the browser tool for the rendered page
text and its final URL, then stores, hashes and records it exactly as a web capture, marked "captured through the
browser" with the browser's identity. A page behind the person's own login is disclosed as such before it is captured,
because its content may be private.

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

## Proposal: a separate report-generation step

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
| 2. One view, both panels | 13, 12, 4, 9 | A shared view model and in-panel confirmations remove the terminal round trips and the disagreements. |
| 3. See research as it happens | 6, 11, 15, 16 | The live view and a proper reader. |
| 4. The report | 8, 5, 17 | The report step, templates per kind, diagrams from data, and the comparison confirmation as a readable page. |
| 5. More sources | 2, 7, 3 | MCP and browser captures through Dridh; Jev settings in the panels. |

Each phase can ship on its own. Phase 4 is the largest and the one that most changes what research feels like.

## Open questions for the owner

1. **Report authorship:** written by the Researcher in the same session, or by a separate report agent that sees only
   the dossier JSON? The separate agent is stricter (it cannot know anything not recorded) and costs one more call.
2. **Approval binding:** should approval bind the report too, or only the dossier, with the report shown as derived?
3. **Browser scope:** allowed per project only, or per session with the person's consent at start?

Decided:

- **Jev keys** may be kept in `dridh.yaml` (or a user-level `~/.config/dridh/dridh.yaml`), in the same forms
  OpenCode's config allows: the key itself, `{env:…}` or `{file:…}` (item 3).
- **MCP** reuses the servers configured in OpenCode; the person chooses which ones research may use (item 2).
- **Item 1** was verified in a sandbox: Jev works; a pasted endpoint or a base without `/v1` breaks the URL, and slow
  models time out in the test.
