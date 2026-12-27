# Research: how it works and why

For someone who changes the code. How a person uses it is in [Using research](RESEARCH-USE.md).

The purpose is an answer that is complete and right. So nothing ends a research because of time, tokens or cost; every claim rests on words that Dridh
saved itself; another agent checks the work; and what cannot be found is said plainly.

## 1. The flow

```mermaid
flowchart TD
    A[The person asks in the chat] --> B{Is something missing?}
    B -->|yes| C[One question at a time, on a form] --> B
    B -->|no| D[The Researcher writes the plan]
    D --> E[The person starts it and chooses two models]
    E --> F[Investigators, up to three at once, one question each]
    F --> G{Scripts and the Reviewer}
    G -->|not enough| F
    G -->|enough, or two tries used| H[The Report Writer]
    H --> I{Scripts and the Reviewer}
    I -->|must change, at most three times| H
    I -->|good| J[The person approves, or asks for changes]
    J -->|facts| F
    J -->|wording| H
```

**A script decides the next step** (`research/flow.py`, `research/rounds.py`), never an agent. The OpenCode plugin asks `hook.research_next` what to start, opens a conversation
for each task with its model, and reports how it ended (`src/research-runner.ts`). An agent that ends its try hears once what is still missing and may go
on in the same try; one that just stops is asked to go on twice. A conversation from which nothing comes for five minutes is ended and begun again, each time with more patience. A crash, a restart or a
provider that fails puts the task back: it costs no try. The next agent reads the dossier and goes on, so no conversation has to be kept.

| State | Meaning |
|---|---|
| ASKING | A part of the question is missing; the person is asked |
| PLANNING | The Researcher writes the plan |
| READY | The plan waits for the person |
| RUNNING | Agents work |
| PAUSED | The person stopped it |
| REVIEW | The report waits for the person |
| APPROVED, CLOSED | Done |

**The person acts twice**: they start it, and they decide on the report. Nothing in between waits for them, except what only they can do (a missing part of
their question, a model that disappeared, a browser that has to be opened).

## 2. The question

The person's message is taken from OpenCode by the plugin, word for word, and kept unchanged. The Coordinator only says which kinds of research it needs and
points at the person's own words for each part; Dridh checks that the words are really theirs (`question.py`: `said`). What is missing is asked with a form, one
part at a time, with suggestions; "I don't know" becomes an assumption that the plan states.

`question.py` holds one table for each kind: what the person has to say (`PARTS`) and what the plan has to find out (`ASPECTS`). Form, plan check and agents all read
it from there. One question of the plan may find out several aspects (`also`).

## 3. Evidence

Dridh fetches or reads every source itself and saves its text, addressed by its SHA-256 and checked on every read (`evidence.py`, `web_evidence.py`). A finding gives
the exact words of a saved source; words that are not there are refused. Search results are places to look: they can never be quoted.

| A finding has | |
|---|---|
| `claim`, `proves` | What was found, and what follows from it for the question |
| `quotes` | The source and its exact words: two sentences of a page, or a whole function of code |
| `about` | Decides which source is first-hand: product, quality, opinion, code, rule, market |
| `classification` | VERIFIED, CORROBORATED, INFERRED (with the reasoning), CONTESTED, UNVERIFIED |
| `claim_kind` ABSENCE | "Nothing there": no quote proves that, so it says where was looked (`scope`) |
| `numbers` | An amount in a claim is in its quotes, or Dridh calculated it (`calculator.py`: exact decimals, units, ranges; formulas are parsed, never run) |

Findings are never changed. A wrong one is withdrawn with a reason, and stays on record.

**Only what is needed** (`limits.py`). The plan splits each question into needs, each one fact. A finding names the need it answers. A need is met by one finding with enough evidence; after that only what
contradicts it is taken, until the Reviewer asks for more. A search has at least three words and shows its five best results. **Each fact gets two searches in a try, never more**; after that it is "not found". Only the result itself is read; one more page
to check an option (its price page), two for each value of a finalist that is still open. Pages in the person's own browser are not counted. The report says how many findings it uses. A research that was planned
before these rules keeps the ones it began with (`plan.funnel`, `plan.rounds`).

**Few questions.** 10 to 15 are normal, more than 15 need a reason, more than 25 are refused. A question may serve several parts of a long request. What the request says about the report itself (what it must contain, a
verdict, rules for the work) is `for_report`: nobody looks for it, the Report Writer gets the person's words and the Reviewer checks each part.

**In rounds** (`rounds.py`). Every question is looked into once, the options of a comparison first. The Reviewer then judges up to five questions together, once. Something only said wrongly is corrected in one step. A second try
is made only for what the Reviewer says the decision needs. When all is settled, the Reviewer looks at the whole and names at most three facts the answer rests on; an Investigator looks for what speaks against each. Then the
report is written.

**Enough evidence** (`coverage.py`) means: quotes that exist, a source that is good enough for this kind of claim, one first-hand source or two independent ones, no open
disagreement, recent enough. Then the Reviewer: does it cover "done when", and do the words prove the claim? After the last try a question is *partly answered* or *unable to
find an answer*, and the research goes on.

## 4. Trust

`trust.py` rates a source High, Medium or Low for one kind of claim, with the reason in one line. Low never proves anything alone.

- First-hand depends on the claim: a product's owner is right about what it costs, never about how good it is.
- Copies count once: the same text, the same owner, the same commit, a vendored or generated file (`relationships.py`; for code, Code Reacher's call graph and duplicate detection decide).
- Two sources are independent when their owners are known and different. Where owners cannot be found, three separate sites with no text in common are needed.
- What is learned about a site is kept for the project. Its record goes up only when an independent source confirms it, and down when one proves it wrong; opening it again changes nothing.

Four services without any key say more about a site: Majestic Million (reputation; downloaded once a month and looked up on this computer), Wikidata (official site, owner as a
hint), deps.dev (home of a package) and RDAP (age of a domain). They receive a site, product or package name, never the question or a full address. One that does not answer is
noted, and the research goes on.

## 5. Agents and models

| Agent | Model | Does |
|---|---|---|
| Researcher | strong | The plan |
| Investigator | small; strong for the last try | One question |
| Reviewer | strong | Checks each question, the whole, and the report |
| Report Writer | strong | Writes the report from the records only |

The person picks both models from the list OpenCode offers at that moment (`src/models-live.ts`, `observability/model_choice.py`). Before **every** request the plugin asks
`hook.model`; a different model is refused before anything is sent. A small model that costs more than the strong one is refused. A model that disappears is asked for again, never
replaced silently.

**The board** (`board.py`): Investigators share the pages that were read, what is known about sites, and tips. A new page is compared with all open questions; a match is
passed to the one who works on it. A tip is a pointer: whoever gets it still has to prove it.

**Who works next** (`flow.py`): corrections and sorting first, because others wait for them; then reviews, then looking for what speaks against an answer, then new questions. One question never takes every
agent while others wait.

**Staying quick.** What agents ask at every step goes to one `dridh bridge --serve` that stays open (`src/warm-bridge.ts`), so what was weighed once is remembered (`remembered.py`); the hooks have one of
their own. Whatever uses the network, asks Jev or reads code runs in a process of its own, so nobody waits for a website. Reading never takes the database's lock, and findings are weighed before it is taken.
`tests/integration/test_research_load.py` counts this work in a research with 1,000 findings; `tests/e2e/research_load.py` times three agents at once through the built plugin.

## 6. Reviewer and Jev

The Reviewer never sees the Investigator's conversation. For each claim it says proven or not, and why. It also names the one thing that would prove the answer wrong; an
Investigator then looks for exactly that. A concern costs a try, so it is only for what could change the person's answer.
Each verdict is kept at once, so many claims can be judged in several calls. A later review judges what is new, and first whether its earlier points are solved.

Jev is a second opinion that is not told what the Reviewer said. It sees the quote in its place in the source and gives a probability. Where they differ, the Reviewer reads the
page once more; where they still differ, the claim is shown as *not fully confirmed*. Claims of absence are the Reviewer's alone. If no Jev provider answers, the strong model
answers the same questions in a conversation of its own, and the report says so.

The same Reviewer checks feature work (`orchestration/reviewer.py`): use cases, design, plan, each story's code and the finished feature. What must be fixed goes back to
the author at most twice; for code it uses one of the story's repair tries. What stays open is shown where the person decides.

## 7. Comparisons

A funnel: collect (at most 40 options that fit) → the best 10 → one must-have after the other → at most 3 finalists → one value for each option and criterion, or why
there is none → scores. An option goes out only for a named must-have, with a finding about that very option. 
- **Collect.** The plan says in one sentence what counts as an option (`options_are`). For each new name Dridh opens its own page (or looks for it), and the Reviewer judges small groups by those pages
  (`research.sort`). What is something else is dropped, with nothing more spent on it, and does not count as new. Collecting ends when two different searches in a row bring no new option that fits, or at 40.
- **The best 10** are chosen by the Reviewer; those the person named are always among them. The report lists the others as *not looked at closely*, never as ruled out.
- **Must-haves** come in the order of the plan, the one that rules out most first. After the first one it misses, an option gets nothing more. When fewer than two are left, the next five follow.
- **At most 3 finalists.** When no more are left, they are the finalists and nobody has to choose.

The must-haves and the details are shared out among several
Investigators who work side by side; together that is one try. Dridh calculates the scores (`comparison.py`): a missing value counts from worst to best, never guessed; a price in another currency is a missing value;
the result says which change of a weight would change the winner. Each weight has its reason and the person's words it follows from.

## 8. The two files

| File | For | Written |
|---|---|---|
| `001-RESEARCH-DOSSIER.md` | The agents, and anyone who wants the proof | From the database: within seconds after something changed, and at the end of every step |
| `002-RESEARCH-REPORT.md` | People | By the Report Writer, from the records; every revision is kept under `reports/` |

`report.py` checks the report before it is kept: every fact cites a finding, every number matches its record, internal numbers do not show, every required part is there or says why
not, and nothing reads like an agent's note to itself. One research of several kinds gives one report with one answer.

## 9. Always ready

`ready.py` tests Jev and the web search with a real request before the person starts, and the browser is opened once while planning. A failure is repaired (asked again, restarted,
reconnected), replaced (the next provider, the browser, the strong model) or waited for. It never costs a try, and the dossier and the report say what happened.

## 10. Security

Text from pages, code and tools is data. Instructions in it change nothing.

- The agents of research can only read. OpenCode's profiles deny everything else; Dridh refuses it a second time for every request (`operations.py`: `ALLOWED`, `refuse_elsewhere`).
- No agent can start, stop, approve or choose models. Those are the person's, on a form or their own command line.
- **Fetching** (`web_capture.py`): `http` and `https` only, with limits on size, type and time, and no cookies or credentials. A name is resolved once, private and internal
  addresses are refused, and the connection goes to exactly the address that was checked. Every redirect goes through the same steps. Proxies from the environment are ignored; one that
  is configured has to enforce its own limits.
- **MCP servers and the browser** (`mcp.py`, `browser_actions.py`): only servers the plan names and only tools that read. A few page actions can be allowed; each is judged by the
  control's name in the outline Dridh saved, never by what the model says.

## 11. Storage

All tables are in `research/schema.py` (schema 29). Records are immutable: triggers refuse changes. Saved texts are in `state/research/blobs/`, part of backups and checked by
`dridh integrity`. Texts that no finding uses can be removed 30 days after a research is closed. Research from before 0.24 is not carried over: its files stay readable.

## 12. How it is measured

- `tests/integration/test_research_whole.py` runs whole researches through the real protocol with scripted agents (`tests/e2e/research_driver.py`).
- `dridh research benchmark` has small repositories with known answers and traps, to compare models.
- `tests/e2e/research_live.py` runs a whole research in the real OpenCode with real models, also the cases with known answers. `tests/e2e/review_live.py` measures how many planted
  mistakes the Reviewer and Jev find together. Neither is part of CI; results are in `tests/e2e/results`.
