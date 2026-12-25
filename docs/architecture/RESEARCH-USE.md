# Using research

How the Researcher works as built: what you do, what Dridh does, and the commands. The design and its reasons are in
the research design, `docs/architecture/RESEARCH.md`.

**Evidence first. Decisions second. Execution third.** Dridh captures the evidence, the Researcher (an OpenCode agent)
records findings that Dridh checks mechanically, and you decide on the Research Dossier.

## Starting

| How | What happens |
|---|---|
| Ask the Coordinator ("Investigate why refunds post twice") | It suggests research and asks; a clear request starts it at once, announced in one line. It chooses the kind of research from your request, or asks you when that is unclear |
| `/dridh-research [--mode M] [--source S] <question>` in the terminal panel | Without `--mode`, it asks what kind of research; for a comparison, technology assessment or feasibility study it also asks where the evidence comes from. What will receive the research is shown before the Researcher runs |
| **Start research** in the desktop app | The same, in a dialog: the question, the kind of research and, when needed, where the evidence comes from |
| `dridh research start "<question>" --mode M [--source S]` | The same, from a terminal; `--mode` is required |

Nothing starts by itself, nothing starts in a kind of research you did not choose, and an approved dossier never starts
a feature.

## The brief: what will be researched, agreed first

A new session waits in **BRIEFING**. Before it gathers anything, the Researcher proposes a brief: the question in its
own words, numbered sub-questions (Q1, Q2, ..., numbered by Dridh), what is in and out of scope, the sources it means to
use and why, and what you will get. Nothing that searches, captures or records evidence runs until you answer:

| Answer | Terminal panel | Desktop app | Command |
|---|---|---|---|
| Agree: research starts | `a` on the session page | **Start research** | `dridh research agree RS-001` |
| Ask for a change | `g`, then your note | **Change…** | `dridh research change RS-001 --note "Add Q6 on cost"` |
| Cancel: nothing is gathered | `x` | **Cancel** | `dridh research cancel RS-001` |
| Any of these, in the conversation | the Coordinator asks with three buttons | the same | |

**In the conversation.** When the Researcher has proposed the brief, the Coordinator asks you with buttons in the chat:
**Start research**, **Change the brief**, **Cancel research**, or you type what to change. Your answer is recorded as
your decision (source CHAT), and the Coordinator hands the agreed brief to the Researcher in the same turn. The agent
cannot answer for you: Dridh records only the answer you give to its own question, worded exactly as Dridh worded it.

**In a panel.** Agreeing in the desktop app puts "The brief for RS-001 is agreed…" in the message box: press Enter and
the research starts. In the terminal panel, tell the Coordinator "go on". The desktop app also opens the **Dridh -
Research** tab by itself, with a notice, whenever research needs you (a brief, a comparison to confirm, a dossier to
decide on), even when the side panel is closed.

You can ask for a change during the research too: the Researcher sees your note, records a revised brief, says in one
line what changed and continues. `research.brief: auto` in `dridh.yaml` agrees each brief at once (opt-in; the default
is `wait`). Findings, the dossier and the report are organised by the brief's question IDs.


**Kinds of research (`--mode`):** `codebase` (how this code behaves) and `problem` (why something goes wrong here) use
this code; `comparison`, `technology` and `feasibility` use the sources you name; `build_vs_buy`, `market` and
`competitive` use public web pages and need web search, which Dridh provides itself (its own SearXNG, below).

**Where the evidence comes from (`--source`)**, for comparison, technology and feasibility: `web` (public pages),
`code` (this repository) and `provided` (what you give the Researcher in the conversation); repeat for several. Research
that needs the web is refused **before a session opens** when web search cannot run here (no Docker and no native
SearXNG, and no provider listed), with how to fix that (see Web research setup below): such a session could not find or
capture any source. A comparison of things in this codebase, or of information you provide, works without it.

## What leaves your machine

Before the Researcher receives anything, Dridh shows each model that will: the Researcher's and, when Jev's advisory
review applies (see below), Jev's. For each: model, provider, endpoint, whether the endpoint is on this machine, what it
is for and what it receives, and what you **declared** about where the model really runs. With no Jev provider
configured, Jev receives nothing and is not listed. A local endpoint can forward to a remote model, so "fully local" is shown only as "Declared fully
local — not independently verified", and only when you declared it in `dridh.yaml`:

```yaml
research:
  models:
    ollama/qwen3:
      upstream: local
      proxy: false
```

A changed model or provider is disclosed again before it receives anything. This includes a model chosen when the conversation runs (picked in the app, or `opencode run -m`): before each model call of the Researcher, OpenCode asks Dridh, and a model not yet shown for that research is recorded as a new disclosure and the call is stopped until you resume. With web research, queries go to your one
configured search provider.

## What the Researcher can and cannot do

It reaches research only through the `dridh_research` tool, and code through read-only Code Reacher and
`read`/`glob`/`grep` (never `.opencode/dridh/` or `.git/`). It cannot edit, run commands, browse, approve, stop, resume
or close. Dridh checks every call again: the calling agent, the session's state, its budget, and that the call belongs
to the Researcher's current turn.

## Evidence and findings

- **Code** is captured with its exact commit, file version and lines; code you have not committed is marked
  uncommitted. **Call paths** and **Git history** are captured the same way.
- **Web pages** (with a search provider) are fetched by Dridh: public addresses only, every redirect checked, and the
  page's main text stored with its URL, domain, publisher's owner (when known) and retrieval time.
- **Relationships between code captures** come from Code Reacher: a test counts as a second source for what code
  does only when the call graph shows it calls that code, and code is a copy when duplicate detection finds it
  near-identical. Without an index of the repository, a test that merely names a symbol is recorded as related (so it
  never corroborates) but is not a second source; index the repository (`dridh index`) for the call graph.
- **Findings** are VERIFIED (the capture says it), CORROBORATED (independent sources say it), INFERRED, CONTESTED or
  UNVERIFIED. Sources from the same file, the same commit, generated, vendored or copied code, or publishers with the
  same owner are never independent; a test corroborates what code does, never what it should do. Every number cites an
  observation or a calculation Dridh computed.

Findings are never edited or deleted. The same claim cannot be recorded twice; a wrong finding is **withdrawn** with
its reason and stays listed under "Withdrawn findings" in the dossier, and a corrected one is recorded. When the
dossier is generated, Dridh re-checks whether each cited capture still matches the code, including captures reused
from an earlier session (which keep their original session, capture time and hash).

Mechanical checks prove the evidence exists, matches its hash and contains the quoted words; they do not prove a source
is true. That judgement is yours.

## Budgets and stopping

Each session has limits in `dridh.yaml` (`research.budget`: tokens, cost, minutes, captures, captured size, operations).
At a limit it pauses and says which limit it was and what is unanswered; the form raises that limit and continues in one
answer. Dridh counts tokens and cost from OpenCode's own reports. When a report is missed (OpenCode was restarted, for
example), it counts what was missed from the conversation's total in OpenCode; only if there is no total either does it
pause, and then it says that it lost count and that no limit was reached. A subscription or a free model reports no cost:
the cost limit cannot stop such research, and Dridh says so beside it.

| You | Command | Terminal panel | Desktop app |
|---|---|---|---|
| Stop now | `dridh research stop RS-001` | `/dridh-research-stop` | **Stop** |
| Resume | `dridh research resume RS-001` (also on an OPEN one: it does nothing then) | `/dridh-research-resume` | **Resume** |
| Raise the limits | `dridh research budget RS-001 --max-total-tokens N` (your confirmation) | `/dridh-research-budget` | **Raise budget…** |
| Close for good | `dridh research close RS-001` | `/dridh-research-close` | **Close…** |

Stop is recorded first, then OpenCode is asked to interrupt the turn; every research call is refused from that moment.
A session keeps the budget it was created with: editing `research.budget` in `dridh.yaml` changes new sessions only.
`dridh research budget` raises an existing one's limits (never lowers them), recorded under your name, and resume
continues it. A turn OpenCode interrupts or that fails pauses the session with that reason. If Dridh cannot tell how a turn ended, it
pauses with "outcome unknown" rather than guess.

## Where research is in the panels

Research has its own **Research** tab in both panels, beside the feature's tabs, because it is its own lifecycle, not a
stage of a feature. It works with or without a feature:

- **Terminal panel:** press `e` (or pick **Research** in the tab row). Every session is listed with its state, step and
  next action; press `1`–`9` to open that session's page (below), and `b` to come back to the list.
- In both panels what needs you comes first: dossiers waiting for your decision, then paused sessions, then open ones,
  then decided ones (newest first within each).
- **Desktop app:** the **Dridh - Research** tab beside the **Dridh - Feature** tab in the side panel (or the palette command
  *Dridh: Open research*): **Start research**, a card per session, and the **Dossiers** list.

### The session page, as the research happens

Opening a session shows one page, built by Dridh (`dridh ui research-view RS-001`) and identical in both panels:

- **What needs you**, first, with the one action that answers it: a brief to agree, a comparison to confirm, a paused
  session to resume, a dossier to decide on.
- **Now:** what the Researcher is doing, and its latest progress note (what it found, what is left).
- One section at a time (`Tab` in the terminal): **Progress** by sub-question (not started, in progress, answered, with
  the number of findings), **Findings** with the excerpts they cite, **Sources** (each capture, its owner, its quotes,
  and every search with its result count), **Budget and activity**, and **Files** (the dossier and the report).

The page reloads when Dridh's state changes (the panels poll a small stamp, `dridh ui stamp`, every 1.5 seconds), and a
panel tells you when a brief, a comparison or a dossier is waiting for you. In the desktop app, a brief to agree or a
comparison to confirm (the research cannot go on without them) brings the Research tab forward even when the side panel
is closed. A dossier to decide, or research paused by its budget, shows a notice instead, so the panel is not pulled
away from what you are doing. Research you stopped yourself shows neither. Keys on the terminal page: `a` agree, `g`
change, `x` cancel, `f` confirm a comparison, `u` resume, `p` stop, `r` read, `b` back.

The Dridh overview keeps one line about research (how many sessions, how many dossiers wait for you) that names, or
in the app opens, the Research tab.

## Deciding

The dossier is in `docs/dridh/research/NNN-TITLE/001-RESEARCH-DOSSIER.md` (with its JSON), on the **Research** tab, and
in the **Research** group of `/dridh-files` and **All documents**.

```bash
dridh research approve RS-001 --reviewer "Your Name"
```

```bash
dridh research request-changes RS-001 --reviewer "Your Name" --reason "Check the webhook retries too"
```

```bash
dridh research reject RS-001 --reviewer "Your Name" --reason "The evidence does not support the conclusion"
```

Each asks you to type a confirmation naming the revision and its hash, and the report's hash when there is a report:
your decision covers both. The terminal panel runs the same commands on the real terminal (keys `a`, `c`, `x` in the
reader). The desktop app has **Approve…**, **Request changes…** and
**Reject…** on the research card and in the reading view: it runs the same command in a private terminal of its own and
shows Dridh's confirmation in a dialog, where you type it. Agents cannot use any of these. A dossier whose evidence
changed is marked stale.

The research card shows what matters about the research: findings, how many are verified, whether validation passes,
and the dossier's state. A budget bar appears only while the research runs, when a limit is 80% used or more, or when
it paused at a limit; `dridh research status` shows every budget.

## The plan, comparisons and the dossier, as built

**The plan** (`research.plan`) must list the research questions and state the method; each change is a new plan
revision. Anything else in it (sources to look at, exclusions, options) is the Researcher's own notes: Dridh records it
but does not require it. The dossier cites the plan revision that produced it.

**A comparison** (comparison and build versus buy) has three steps, each a separate operation:

1. **Define** (`research.comparison.define`): the Researcher proposes the options (for build versus buy, including
   building in house), the criteria with their definitions, weights summing to 100, the scoring rules and the
   assumptions. You confirm them together: `dridh research confirm RS-001 --reviewer "Your Name"`; the confirmation is
   bound to their hash, and any change needs confirming again.
2. **Map** (`research.comparison.map`): one cell per option and criterion, each SUPPORTED (by findings that cite
   evidence), ASSUMPTION (a confirmed assumption) or MISSING (with why).
3. **Score** (`research.comparison.score`): Dridh computes the result, never the model. A missing value counts from
   worst to best, a criterion no option has a value for is unscored and its weight is not handed to the others, prices
   are never converted between currencies, overlapping results are reported as not separable, and a sensitivity line
   says whether the leader changes when one weight moves by 10 points.

**The dossier** reads as a story: *At a glance*, then 1 The problem, 2 What we set out to achieve, 3 What we looked
for, 4 Where we looked (the sources of truth), 5 What we found, 6 How we reached the answer (with any calculations),
7 The answer, 8 What we recommend (and where in the code), 9 How sure we are and what we do not know, 10 How the
research was done; then every finding in detail and the appendices (evidence register, evidence map, withdrawn findings,
reproducibility: the Dridh version, research standards, calculation engine, the Researcher's model and the plan
revision). A comparison adds its scorecard and sensitivity. The Markdown is generated from the dossier's JSON, which
is the record.

Record who owns a publisher when it matters for independence: `dridh research owner vendor.example "Vendor Inc."`.

**Where publisher ownership comes from, and what it cannot do.** Dridh knows who owns a domain only from a small list
that ships with it (`research/ownership.json`) or from what a person records with `dridh research owner` (your own
confirmation, or a legal notice you point to). It does not look ownership up on the internet, and it never guesses one
from a page's text, branding or WHOIS data. When ownership is not recorded it stays **unknown**: two web sources with
an unknown owner are never counted as independent, so they cannot make a finding CORROBORATED. Record an owner when you
know it and it matters; the dossier lists the independence analysis that was used for every corroborated finding.

## The report

The dossier is the record; the report is what you read. Once the dossier is waiting for your decision, Dridh
asks the **Report Writer** (`dridh/reporter`) to write `002-RESEARCH-REPORT.md` beside it. Each report revision is
kept as written in `reports/002-RESEARCH-REPORT-revision-N.md` (the recorded file, bound to its hash), and each dossier revision in `dossiers/001-RESEARCH-DOSSIER-revision-N.md`; the file beside
the dossier is a copy of the latest, and says on its first line when a newer dossier revision has made it out of date.
Only one Report Writer works at a time (`research.status` says when one does), and a report you
approved is never written again. The Report Writer has one
tool, Dridh's research tool, and sees only the dossier at one revision (`research.report.context`): no web, no code, no
conversation. It writes structured text per section and cites finding and evidence IDs; Dridh then checks it and refuses
it, with the reasons, when:

- a reference names a finding or evidence that is not in that dossier revision;
- an unverified finding is stated anywhere but the open points, or an inferred one without hedging;
- a number is not one recorded in the dossier (within the precision shown; 1,200,000, 12,00,000, 1.2 million and 12 lakh are one number);
- a deliverable the brief promised is missing, or a verdict contradicts Dridh's own scorecard.

Dridh composes the accepted text itself, in the format for the kind of research (see `RESEARCH-REPORT-FORMATS.md`):
the answer first, then the evidence by sub-question with numbered footnotes to the captures, and charts drawn only from
recorded data (a comparison matrix, scores, cost estimates with low, mid and high scenarios, a cause chain). In the
reader, `t` switches between the report and the dossier; the desktop app has the same two tabs.

The Researcher can record structure the report uses: tags on findings (`research.finding.tag`), links between them
(`research.finding.link`, such as causes or contradicts), estimates with their calculation (`research.estimate`), and how
much a source can be trusted (`research.source.tier`).

## MCP servers and the browser as sources

Dridh reuses the MCP servers already set up in OpenCode (`mcp.servers` in `opencode.json`, for this project or for you, or
directly under `mcp` in an older one); it adds none of its own. A server OpenCode reports as connected counts too.
`research.capabilities` lists them. The Researcher may use one only when the agreed brief names it as a source
(`{kind: "mcp", name: "<server>"}`, or `{kind: "browser"}` for OpenCode's browser), and only its tools that read. Dridh
checks every call before it runs (the plugin asks Dridh first) and refuses anything that writes, sends, clicks, types or
deletes, saying why (a few page actions can be allowed, below). Each answer is captured as evidence (MCP or BROWSER), and the Researcher quotes from it with
`research.excerpt` like any page. A browser signed in as you may show private pages: the brief says so, and the
evidence is marked private.

**Moving around in the browser.** The Researcher opens addresses; it does not click links. A link's address is in the page's
outline (Browse's `snapshot` with `mode: "aria"`), and most searches and next pages have an address of their own.

**Page actions, when you allow them.** Some pages show the rest only after a click, hide behind a cookie notice, or have a search
without an address. The brief then says "In your browser it may expand pages, close cookie notices and use search boxes"
(`page_actions: true` on its browser source). You agree it with the first plan. When the Researcher adds it by changing the plan
during the research, it applies at once and the changed plan is shown to you, like any other change of course. Dridh then allows:

| Allowed | Refused |
|---|---|
| Buttons and links such as Load more, Show more, Show 3 more replies, Read more, Expand, Next | Any other name, also in another language |
| On a page about cookies: Reject all, Only necessary, Close. Accept only with `research.mcp.accept_cookies: true` | "Decline" or "Reject all" on any other page |
| One line of text in a field the page marks as a search, then Enter | Any other field; a password field, whatever it is called |

A control is named by its ref, and Dridh looks its name up in the outline it captured itself, never in what the model says. After
the tab went to another address or something was pressed, a new outline is needed first. Each action is in the research's
activity. What Dridh cannot see is a page that gives a harmful button a harmless name. Logins and human checks stay yours.

**Which server is OpenCode Browse.** Only the OpenCode team's own Browse (its MCP server and extension): the server called
`browse`, or one whose command runs the `browse` program or the `@opencode/browse` package (or whose address is
opencode.ai/browse). Nothing else counts, whatever a name contains. A brief with `{kind: "browser"}` allows only Browse and its
reading tools; any other MCP server is usable in research only when the brief names it (`{kind: "mcp", name: "<server>"}`) and
you list each of its tools that only read under `research.mcp.read_only`.

**The Browse row of the status.** Whether Browse is connected is known only to OpenCode. The server-side plugin writes
OpenCode's live MCP state (names and states only) to `.opencode/dridh/mcp-live.json`, and the terminal panel also passes it
with `dridh ui state --mcp-live`; Dridh's Python never connects to an MCP server. connected → ● ok; pending, or no live state →
?; failed or needs sign-in → ▲ check, with OpenCode's own error text and the fix; switched off or not configured → ○ off. Every
other MCP server is listed on its own line in the details with its own state, and never changes the Browse row.

In `dridh.yaml`:

```yaml
research:
  mcp:
    enabled: true          # false: no MCP server is ever a research source
    read_only: []          # extra tool names you know only read (server_tool)
    deny: []               # tools never to use, even when they read
```

## Jev's advisory review

When a Jev provider is configured (`dridh jev setup`), Jev reviews each dossier revision after Dridh's own checks have
passed and before you decide. The Researcher produces findings, Dridh validates them mechanically, **Jev reviews them
analytically**, and **you decide**. Jev's review is advice: it never approves, rejects or blocks anything, and the
Researcher cannot treat it as evidence.

- **What it checks:** whether each cited excerpt supports its claim; whether each classification fits its evidence;
  whether the conclusions follow; whether the research questions are answered; whether sources counted as independent
  are related; whether a disagreement was missed; whether assumptions are kept apart from observations; whether a
  recommendation is proportionate. It cannot tell whether a source is true or a product works as its page says.
- **What it receives:** the claims, classifications, cited excerpts and conclusions of that revision, in bounded
  requests; never your database, workspace or evidence store. Jev answers typed questions, not free text: what you read is
  Dridh's wording of Jev's choice, with a suggested next step. The provider's own confidence is shown (and whether it is
  the provider's probability or the model's own say-so); it is not proof of accuracy.
- **Where you see it:** the research card has one line ("Jev review (advice only): 2 concerns · 6 checks"), and the
  reader ends with a separate section, **not part of the dossier**, naming the provider and model, when it ran, each
  concern, and what the Researcher answered. A new revision needs a new review: the card says "Revision 2 has not been
  reviewed (revision 1 was)" until it has one.
- **The Researcher's part:** the concerns come back to it when it generates the dossier. It can collect more evidence,
  correct a classification or clarify the reasoning and generate a new revision (reviewed again), or answer a concern as
  addressed or disagreed, with a note. You see both positions, and you may decide on any revision without it.
- **If Jev is down:** research carries on; the review says it was unavailable or failed. A later provider in Jev's list
  answers if the first does not, and the review says so.
- **Limits and cost:** at most `research.review.max_rounds` automatic reviews per session (default 2) and
  `research.review.max_findings` findings per review (default 16, the most consequential first). Set
  `research.review.enabled: false` to switch it off. A paused or over-budget session is not reviewed.
  `dridh research review RS-001` asks for one more yourself; asking is your consent to what receives the dossier.
- **Not sure is not fine:** an answer the evaluator itself gives less than an even chance is shown as "not sure", never as no concern.
- **Decision models and chat models:** a decision model (`kind: systemone`) answers with probabilities and can be used
  where Dridh has a threshold. A chat model (`kind: openai_compatible`: OpenRouter, a gateway, a local server) is
  **advice only**: Dridh shows the confidence it stated, never turns it into probabilities, and never lets it pass a
  threshold. `dridh jev add NAME --kind auto --test` finds out which kind an address is. A reasoning model that spends
  its whole answer budget thinking is reported as such; choose one that answers directly.
- **OpenCode SystemOne, the default:** a decision model at `/inference/systemone/v1/systemone`. Another decision
  model may answer at its own path: set it as **Decision path** in the desktop dialog, the terminal's
  `/dridh-evaluator`, `dridh jev setup`, or `dridh jev add --kind decision --path /v2/decide`. Its key is read from
  `DRIDH_JEV_API_KEY`, `OPENCODE_PROVIDER_CREDENTIAL` or `OPENCODE_API_KEY` (OpenCode's own name for it).
- **Changing the address, LiteLLM:** every provider's address can be changed, in the terminal panel (`/dridh-evaluator`)
  and in the desktop app (Evaluator (Jev) → Change…), which shows the exact URL Dridh will call. A LiteLLM
  proxy is tried as a decision model first (`/inference/systemone/v1/systemone` under its address, for a gateway in
  front of SystemOne), and as a chat model (`/chat/completions`, advice only) only if that does not answer; the test
  says which it found. OpenRouter and Ollama are chat models (advice only).
- **Keys:** in `dridh.yaml` as `api_key: "{env:NAME}"` or `"{file:~/path}"`, or saved in your own settings file
  (`~/.config/dridh/dridh.yaml`, readable only by you) with `dridh jev key NAME`, which reads the key without showing it.
  A key written as itself in a file git tracks is refused. The panels have **Set key** beside each provider.

```yaml
research:
  review:
    enabled: true
    max_rounds: 2
    max_findings: 16
```

## Evidence views

In the terminal panel's reader and the desktop app's reading view, the evidence is part of the dossier: **Appendix A**
(the evidence register: every source, where and when it was captured, and whether it is still current) and **Appendix B** (the evidence map: which
source each finding rests on). `dridh research evidence-view RS-001` gives the same as data, with the source
relationships and the graph, and `dridh research evidence EV-001` shows one capture, re-checked against its hash. There
is no separate evidence screen in the panels in this release.

## After research

`dridh research accept RS-001 F-001 F-003 --reviewer "Your Name"` makes findings of the approved dossier available to
the Ideator and Technical Designer as proposed context; you still confirm each answer. Other commands: `status`
(`--check` re-checks freshness), `evidence`, `evidence-view`, `findings`, `validate`, `dossier`, `review` (Jev's advisory review, above), `prune` (removes never-cited
captures of sessions closed over 30 days, after listing them), and `benchmark` (the known-answer corpus).

## Upgrading

The release that adds research upgrades each project's database the first time it opens it, after a verified backup;
`dridh update rollback` restores the projects it upgraded. See [Updates](UPDATES.md).

## Web research setup

**Nothing to set up.** With no provider listed, research searches through **Dridh's own SearXNG**, which Dridh runs on
this machine:

- reachable only from 127.0.0.1, with its own random secret (in `~/.local/share/dridh/searxng/`, readable by you only);
- JSON answers on, and the engines that answered real automated queries when this release was made: Brave, Yahoo and
  DuckDuckGo (Google, Qwant and Bing refused them). Three independent engines, so one refusing does not stop a search;
- in Docker when Docker is running (a pinned image), otherwise natively from a pinned, checksum-verified source in its
  own Python environment (installed with uv);
- prepared by `install.sh` (skip with `--no-searxng`), started by the first web search, stopped after 30 idle minutes.

The first health check of a project (when a panel first opens it) starts it and runs one real search, nothing about the
project, and says how many results came back and from which engines, or what to do: start Docker, run
`dridh searxng install --native`, or, if every engine refuses your network, add a Brave, Tavily or Exa key below.

| Command | What |
|---|---|
| `dridh searxng status` | Docker or native, prepared, running, its engines |
| `dridh searxng install [--native]` | Prepare it now (the image, or the native install) |
| `dridh searxng start`, `dridh searxng stop` | By hand; a search starts it anyway |
| `dridh searxng first-run [--again]` | Start it and run one real search, as the first health check does |

To use your own provider instead, list it; a listed provider always wins. `research.search.dridh_searxng: false` keeps a
project to codebase research.

```yaml
research:
  search:
    providers:
      - name: brave
        kind: brave              # searxng, brave, tavily or exa
        key_env: BRAVE_SEARCH_API_KEY
    fallback: false              # only the first provider ever receives a query
  web:
    proxy:
      url: http://proxy.example:3128     # only if your network requires one; it must enforce its own restrictions
      credentials_env: RESEARCH_PROXY_CREDENTIALS
```

Install the optional extra for better page text, PDFs, domains and copy detection: `dridh[research-web]`.

### Checking a SearXNG instance

A self-hosted SearXNG needs no key, but Dridh asks it for JSON and SearXNG only answers JSON when its `settings.yml`
allows it (restart it after the change):

```yaml
search:
  formats:
    - html
    - json
```

Point Dridh at the instance's own address; Dridh adds `/search` itself, so `/search` must not be in `base_url`:

```yaml
research:
  search:
    providers:
      - name: local-searxng
        kind: searxng
        base_url: http://127.0.0.1:8080     # from another container, use its service name, not localhost
```

Check it from the machine where Dridh runs:

```bash
curl -sS -i -G "http://127.0.0.1:8080/search" --data-urlencode 'q=OpenCode AI coding agents' --data-urlencode 'format=json'
```

| What comes back | Meaning |
|---|---|
| 200, JSON with a non-empty `results` list | Working |
| 403 | JSON is not enabled (or a proxy refused it); Dridh says so and names `search.formats` |
| 429 | Rate limiting |
| 200 with HTML | Wrong address, a proxy or login page in front, or the HTML format only |
| JSON with `results: []` | The search ran but found nothing; look at `unresponsive_engines` |

Dridh never records a malformed answer (JSON without a `results` list, or HTML) as an empty search: the search fails with
what happened and what to do. A real but thin answer is recorded with a warning and the names of the engines that did not
answer. These filters in a search are sent to SearXNG: `language`, `categories`, `time_range` (`day`, `month`, `year`),
`safesearch` (`0`–`2`) and `pageno`; the discovery record lists the ones that were applied.

The automated tests use a stand-in server and canned answers; they do not prove that your SearXNG works. To run the one
test that does, start a SearXNG with JSON enabled and run
`DRIDH_SEARXNG_URL=http://127.0.0.1:8080 pytest tests/integration/test_research_searxng_live.py`. It is skipped otherwise.
