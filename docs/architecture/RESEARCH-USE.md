# Using research

How the Researcher works as built: what you do, what Dridh does, and the commands. The design and its reasons are in
the research design, `docs/architecture/RESEARCH.md`.

**Evidence first. Decisions second. Execution third.** Dridh captures the evidence, the Researcher (an OpenCode agent)
records findings that Dridh checks mechanically, and you decide on the Research Dossier.

## Starting

| How | What happens |
|---|---|
| Ask the Coordinator ("Investigate why refunds post twice") | It suggests research and asks; a clear request starts it at once, announced in one line |
| `/dridh-research <question>` in the terminal panel | A session opens; what will receive the research is shown before the Researcher runs |
| **Start research** in the desktop app | The same, in a dialog |
| `dridh research start "<question>" --mode codebase` | The same, from a terminal |

Nothing starts by itself, and an approved dossier never starts a feature.

**Modes:** `codebase` and `problem` always; `comparison`, `technology` and `feasibility`; `build_vs_buy`, `market` and
`competitive` only when a web search provider is configured.

## What leaves your machine

Before the Researcher receives anything, Dridh shows each model that will (the Researcher's, and Jev's when
configured): model, provider, endpoint, whether the endpoint is on this machine, and what you **declared** about where
the model really runs. A local endpoint can forward to a remote model, so "fully local" is shown only as "Declared fully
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
At a limit it pauses and says what is unanswered.

| You | Command | Terminal panel | Desktop app |
|---|---|---|---|
| Stop now | `dridh research stop RS-001` | `/dridh-research-stop` | **Stop** |
| Resume | `dridh research resume RS-001` | `/dridh-research-resume` | **Resume** |
| Close for good | `dridh research close RS-001` | `/dridh-research-close` | **Close…** |

Stop is recorded first, then OpenCode is asked to interrupt the turn; every research call is refused from that moment.
A turn OpenCode interrupts or that fails pauses the session with that reason. If Dridh cannot tell how a turn ended, it
pauses with "outcome unknown" rather than guess.

## Deciding

The dossier is in `docs/dridh/research/NNN-TITLE/001-RESEARCH-DOSSIER.md` (with its JSON), in the **Research** group of
`/dridh-files` and **All documents**.

```bash
dridh research approve RS-001 --reviewer "Your Name"
```

```bash
dridh research request-changes RS-001 --reviewer "Your Name" --reason "Check the webhook retries too"
```

```bash
dridh research reject RS-001 --reviewer "Your Name" --reason "The evidence does not support the conclusion"
```

Each asks you to type a confirmation naming the revision and its hash. The terminal panel runs the same commands on
the real terminal (keys `a`, `c`, `x` in the reader). The desktop app has **Approve…**, **Request changes…** and
**Reject…** on the research card and in the reading view: it runs the same command in a private terminal of its own and
shows Dridh's confirmation in a dialog, where you type it. Agents cannot use any of these. A dossier whose evidence
changed is marked stale.

The research card shows what matters about the research: findings, how many are verified, whether validation passes,
and the dossier's state. A budget bar appears only while the research runs, when a limit is 80% used or more, or when
it paused at a limit; `dridh research status` shows every budget.

## Build versus buy

1. The Researcher proposes options (including building in house), criteria, weights summing to 100 and assumptions.
2. You confirm them together: `dridh research confirm RS-001 --reviewer "Your Name"`. Any change needs confirming again.
3. Dridh scores from the evidence map: missing values count from worst to best, prices are never converted between
   currencies, and a sensitivity line says whether the leader changes when one weight moves by 10 points.

Record who owns a publisher when it matters for independence: `dridh research owner vendor.example "Vendor Inc."`.

**Where publisher ownership comes from, and what it cannot do.** Dridh knows who owns a domain only from a small list
that ships with it (`research/ownership.json`) or from what a person records with `dridh research owner` (your own
confirmation, or a legal notice you point to). It does not look ownership up on the internet, and it never guesses one
from a page's text, branding or WHOIS data. When ownership is not recorded it stays **unknown**: two web sources with
an unknown owner are never counted as independent, so they cannot make a finding CORROBORATED. Record an owner when you
know it and it matters; the dossier lists the independence analysis that was used for every corroborated finding.

## After research

`dridh research accept RS-001 F-001 F-003 --reviewer "Your Name"` makes findings of the approved dossier available to
the Ideator and Technical Designer as proposed context; you still confirm each answer. Other commands: `status`
(`--check` re-checks freshness), `evidence`, `evidence-view`, `findings`, `validate`, `dossier`, `prune` (removes never-cited
captures of sessions closed over 30 days, after listing them), and `benchmark` (the known-answer corpus).

## Upgrading

The release that adds research upgrades each project's database the first time it opens it, after a verified backup;
`dridh update rollback` restores the projects it upgraded. See [Updates](UPDATES.md).

## Web research setup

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
