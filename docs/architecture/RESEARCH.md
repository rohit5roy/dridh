# Research (proposed design, R0)

> **Status: proposed, not built. Revision 2.** This is the R0 deliverable: the decisions, contracts and boundaries to
> agree before any code is written. Nothing here exists in Dridh yet. Revision 2 adds what the first review found:
> migrations and migration-aware updates as a prerequisite, a dedicated research tool, research-specific approvals,
> document-tree integration, the evidence lifecycle, reproducibility and the acceptance criteria for R0 (§14).

Dridh structures how agents build software. Research extends that to how a developer investigates a question before
deciding what to build: Dridh captures the evidence, a Researcher agent analyses it, Dridh checks the result
mechanically, and a person decides.

**Evidence first. Decisions second. Execution third.**

## 1. Decisions

| Area | Decision |
|---|---|
| Prerequisite | **Forward-only database migrations and migration-aware updates (§2), built before R1** |
| Agent | `dridh/researcher`, deny-by-default (§7) |
| Agent tool | A dedicated `dridh_research` tool with a fixed operation list, checked again inside Dridh. Never the generic `dridh_bridge`. |
| Capability | An independent research lifecycle. Not a stage of every feature. |
| Evidence registry | A Dridh capability of its own, independent of the Researcher: other agents may read the same evidence later without collecting it again |
| Who collects evidence | Dridh's Python runtime. Never the agent. |
| Output | A Research Dossier: canonical JSON, Markdown generated from it deterministically (as the Ideator does) |
| Standards | Research Standards v1.0, versioned like the Use Case and Technical Design standards |
| Where evidence lives | `.opencode/dridh/state/research/`, never committed (§6) |
| What is committed | The dossier, with source locations, dates and short excerpts |
| Checking | Deterministic wherever possible (§5); whether an excerpt supports a claim is a person's review |
| Approval | Human only, `dridh research approve`, a research-specific decision type bound to the dossier revision (§9). No bridge operation approves. |
| Hand-off | Only findings a person explicitly accepts reach the Ideator or Technical Designer |
| First release | Codebase research only, terminal approval only (§12) |

Research never becomes an approved requirement or design by itself. Jev may advise on a dossier; it never declares
research accurate.

## 2. Prerequisite: migrations and migration-aware updates

Today a workspace database is opened only at exactly its own schema version (20) and there are no migrations, and the
updater ([Updates](UPDATES.md)) treats any schema change as breaking. Research adds tables. Without this section every
schema change, research's and every later one, would strand every user's projects and wait on every user's go-ahead.

### 2.1 Migrations

- **Forward-only steps** in code, one per schema version (`20 → 21`, `21 → 22`, …), each a small function run inside
  one transaction. Every released step is kept for as long as its source version is supported.
- **When:** the first time a newer Dridh opens a workspace whose database is older. The updater cannot migrate
  projects itself: it does not know where they are.
- **Before:** a backup in the existing workspace backup format (`dridh backup`), named for the versions
  (`state/backups/pre-migration-20-to-21-<time>.zip`). No backup, no migration.
- **During:** a migration lock, so two OpenCode windows never migrate the same database at once; one transaction for
  the whole chain.
- **After:** `PRAGMA integrity_check`, `PRAGMA foreign_key_check`, the ledger hash chain verified, and the new version
  recorded in `meta` with a row in a `schema_migration` log (from, to, Dridh version, time, backup path). Any failure
  rolls back the transaction and leaves the original database untouched.
- **Preserved:** workspace ID, features, documents, reviews, approvals and decisions, runs, the ledger and its hash
  chain.
- **Refused:** a database newer than this Dridh knows (written by a later version), as today.
- **Tested:** a fixture database for every supported source version, migrated to the newest and checked for the
  above, in CI on every pull request.

### 2.2 What a release says, and when an update is safe

`release.json` gains two fields:

```json
{"version": "0.14.0", "schema_version": 21, "min_migratable_schema": 20, "bridge_protocol": 1, "migrations": "automatic"}
```

The updater's rule becomes: **safe** when the installed `schema_version` is between `min_migratable_schema` and the
release's `schema_version`, `migrations` is `automatic` and the bridge protocol matches. Otherwise it waits for the
person, as today. A release without `min_migratable_schema` keeps today's exact-match rule.

### 2.3 Rollback after a migration

Once a project's database is migrated, the older Dridh cannot open it. So the updater keeps a list of databases this
Dridh version migrated (path, from, to, backup, the database's hash right after migrating), and
`dridh update rollback` then:

- restores the pre-migration backup for every project **not changed since it was migrated** (hash unchanged);
- **refuses**, naming the projects, when any migrated project has changed since: restoring would lose that work.
  `--discard-changes` restores anyway after a typed confirmation, keeping the newer database beside it.

## 3. How research is performed

| Step | Who | What happens |
|---|---|---|
| 1. Ask | Person | A question, problem or objective, for example "Why do refunds sometimes post twice?" |
| 2. Open a session | Researcher → `research.start` | A research session `RS-NNN` opens (or an existing one resumes) |
| 3. Plan | Researcher → `research.plan` | Mode, questions, method, source criteria, exclusions. A new plan is a new plan revision. |
| 4. Capture evidence | Researcher asks, Dridh does (`research.capture_code`) | Dridh reads the code, stores the text, records provenance (§5.1) and returns `EV-NNN`. The agent can cite only IDs Dridh issued. |
| 5. Record findings | Researcher → `research.finding.record` | One claim, a classification (§5.3), the evidence with the exact excerpt. Checked on write. |
| 6. Calculate | Researcher → `research.calculate` | Inputs and a formula; Dridh computes (§5.5) |
| 7. Check | `research.validate` | Excerpts found in their captures, references resolve, numbers have a source or calculation, contradictions and limitations present. Failures block the dossier. |
| 8. Write | `research.generate` | The dossier, generated from the JSON (§8) |
| 9. Decide | Person | `dridh research approve`, `reject` or `request-changes` (§9) |
| 10. Hand off | Person | Accepted findings may seed the Ideator's discovery or a design question (§10) |

**Session states:** `OPEN` → `PAUSED` (a budget limit, §11, or `dridh research pause`) → `OPEN` again on resume →
`IN_REVIEW` (dossier generated) → `APPROVED`, `REJECTED` or back to `OPEN` on request-changes → `CLOSED` (by the
person; read-only afterwards). One session answers one question; a follow-up question is a new session that may cite
the earlier one's evidence.

## 4. Modes

One Researcher with modes, not one agent per kind of research. Every dossier has the common sections; each mode adds
its own mandatory ones, enforced by the validator. The first release has the first two.

| Mode | Adds |
|---|---|
| Codebase | The code locations and revisions behind each finding; call paths from Code Reacher |
| Problem investigation | Symptoms, hypotheses, observations, experiments, the verified cause |
| Comparison (later) | Criteria, weights, evidence per criterion, a scorecard computed by Dridh |
| Technology, feasibility (later) | Compatibility, limitations, maintenance; effort, dependencies, cost assumptions, risks |
| Market, competitive (later, after web capture) | Segments, demand indicators, growth assumptions |

Common sections: Research brief · Questions · Method · Evidence register · Findings · Analysis · Contradictions ·
Limitations and unknowns · Conclusions and recommendations (judgement, kept apart from findings) · References and
reproducibility (§8.1).

## 5. Evidence

### 5.1 Code evidence

Dridh reads the file and binds what it read to Git, so the record proves which content was used:

```json
{
  "evidence_id": "EV-007",
  "revision": 1,
  "type": "CODE",
  "source": {
    "repository": "orders",
    "commit": "3f9c2a1e0b7d4c8a9f6e5d4c3b2a1908f7e6d5c4",
    "path": "src/orders/payments.py",
    "lines": [40, 72],
    "blob": "9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c4d3e2f1a0b",
    "worktree_clean": true
  },
  "content_sha256": "…",
  "captured_at": "2026-12-05T10:00:00Z",
  "excerpts": [{"id": "EV-007.1", "lines": [41, 41], "text": "def refund(order_id, amount):", "sha256": "…"}],
  "state": "CAPTURED"
}
```

- `commit`: the full SHA of `HEAD` in that repository at capture time.
- `blob`: the file's Git object ID at that commit.
- `worktree_clean`: whether the content read equals that blob (Dridh hashes the content as a Git blob and compares).
- When it does not: `worktree_clean: false`, plus `worktree_sha256` of the content read. The finding and the dossier
  mark the evidence **uncommitted**, and it is listed under limitations. Uncommitted code may be cited; it is never
  presented as committed.

Web evidence (R8) records the URL, the final URL after redirects, publisher, publication date when stated, retrieval
time, content type, and the hash of the **normalised captured text**, never of the live page.

### 5.2 Identity and lifecycle

Evidence IDs are permanent and never reused. Records are immutable: capturing the same source again creates a new
revision (`EV-007` revision 2), never an overwrite.

| State | Means |
|---|---|
| `CAPTURED` | Stored, not yet cited |
| `REFERENCED` | Cited by at least one finding |
| `SUPERSEDED` | A newer revision of the same source exists |
| `STALE` | The source changed since capture (a later check found a different blob or content) and no newer revision has been captured |

When evidence becomes `SUPERSEDED` or `STALE`, Dridh lists the findings that cite it. A dossier revision that cites
such evidence is shown as **stale** in the document tree and `dridh research status`. An approved revision stays
approved and unchanged; the person decides whether to re-run the affected findings into a new revision.

### 5.3 Findings and classifications

```json
{
  "finding_id": "F-003",
  "claim": "A retried webhook can call refund() twice for one order.",
  "classification": "INFERRED",
  "evidence": [{"ref": "EV-007.1"}, {"ref": "EV-009.2"}],
  "reasoning": "The handler is not idempotent (EV-007.1) and the provider retries on timeout (EV-009.2).",
  "limitations": ["The provider's retry timing was not measured."]
}
```

| Classification | Meaning | Deterministic check |
|---|---|---|
| VERIFIED | The captured source says it | At least one cited excerpt, found verbatim in its capture |
| CORROBORATED | Independent sources say it | Two or more cited excerpts from independent sources (§5.4) |
| INFERRED | A conclusion reasoned from evidence | Cites its evidence and has a `reasoning` text |
| CONTESTED | Sources disagree | Cites a contradiction record naming the opposing evidence |
| UNVERIFIED | Not enough evidence | Has a `why_unverified` text |

VERIFIED means verified **against the captured source**, not proven true. The validator proves the excerpt exists and
the references resolve; semantic support is a person's review. Assumptions are a separate list and never carry a
classification.

### 5.4 Independent sources

| Sources | Independent? |
|---|---|
| Two excerpts of the same file, or two revisions of the same source | No |
| Implementation and its tests | Yes |
| Implementation and documentation (README, docstrings in another file, design docs) | Yes |
| Implementation and Git history (a commit message or diff that states the behaviour) | Yes |
| Two repositories | Yes |
| Web (later) | Different publishers, by registered domain |

### 5.5 Numbers

Every number in a finding cites either a captured observation (value, unit, location) or a calculation record:
inputs (each with value, unit and evidence reference), formula, output, rounding, assumptions, engine version.
Dridh computes the output; the validator rejects a numeric finding with neither.

The formula grammar, parsed by Dridh and **never passed to `eval`**:

```
expression := term (("+" | "-") term)*
term       := factor (("*" | "/") factor)*
factor     := number | name | "(" expression ")" | "-" factor | call
call       := ("min" | "max" | "sum" | "round") "(" expression ("," expression)* ")"
number     := digits ["." digits]
name       := an input name declared in the same record
```

Anything else (attributes, indexing, strings, other functions, exponentiation) is refused. Units: `+`, `-`, `min`,
`max` and `sum` need equal units; `*` and `/` combine them; a declared conversion from a fixed table may be applied to
an input. Decimal arithmetic, rounding stated in the record.

## 6. Storage, backup and retention

| What | Where | In Git |
|---|---|---|
| Captured text, evidence records, sessions, plans, findings, calculations, validation and decisions | `.opencode/dridh/state/research/` and the workspace database | No |
| The dossier and its JSON | `docs/dridh/research/NNN-TITLE/` | Yes |

- The workspace `.gitignore` written by `dridh init` ignores `state/` and `logs/` only, so captures live under
  `state/`.
- **Backup and restore:** `dridh backup` and `dridh restore` include `state/research/`, and `dridh integrity` checks
  every capture against its `content_sha256`.
- **Retention:** evidence cited by any dossier revision is kept for as long as the workspace exists. Captures never
  cited, in sessions closed more than 30 days ago, are removed only by `dridh research prune` (a person runs it; it
  lists what it would remove first). Nothing is deleted automatically.

## 7. Security boundary

Captured content is untrusted data. Instructions inside it never change the agent's permissions, objective or
behaviour.

**The `dridh_research` tool** offers only the operations in §8.2. The plugin's generic `dridh_bridge` tool is not in
the Researcher's profile, and its profile denies everything else: no file edits, no shell (`bash`, `execute`), no
`webfetch` or `websearch`, no reading `.opencode/dridh/state/` directly, no `dridh_jev_decide`. It may use read-only
`dridh_code` lookups and `read`, `glob`, `grep` on the project, like the Ideator.

**Checked twice.** The OpenCode profile is one boundary; Dridh is the second. Every research operation checks the
calling agent from the bridge request (as `jev.select` already does) against an allow list per operation, and refuses
workspace administration, approvals and every non-research operation regardless of which tool sent it.

**The capture service** (web, from R8): `http`/`https` only, every redirect re-checked; loopback, private,
link-local and cloud-metadata addresses refused after DNS resolution; size, content-type and time limits; no cookies,
credentials or local headers forwarded; active content dropped and text normalised before hashing.

## 8. The dossier and the document tree

### 8.1 Document

- Canonical document type `research_dossier`, registered in the document repository like the use cases and the
  technical design: every generated revision is a document revision with its hash.
- Path: `docs/dridh/research/NNN-TITLE/001-RESEARCH-DOSSIER.md` (numbered as sessions are created) with
  `001-RESEARCH-DOSSIER.json` beside it.
- **Reproducibility block** in every revision: Dridh version, Research Standards version, the Researcher's model and
  provider, plan revision, evidence IDs with their revisions and hashes, calculation-engine version, generation and
  validation times.

### 8.2 Operations

| Operation | Allowed callers | Notes |
|---|---|---|
| `research.start`, `research.status` | Researcher, Coordinator | Open or resume; read state |
| `research.plan` | Researcher | New plan revision |
| `research.capture_code` | Researcher | §5.1 |
| `research.capture` | Researcher | External source (R8) |
| `research.evidence.get` | Researcher, Coordinator, other agents later (read-only) | Captured evidence, returned as data |
| `research.finding.record`, `research.contradiction.record` | Researcher | Checked on write |
| `research.calculate` | Researcher | §5.5 |
| `research.validate`, `research.generate` | Researcher, Coordinator | Deterministic |

### 8.3 Document tree

The tree (`dridh documents tree`, `/dridh-files`, All documents) gains a **Research** group beside the features, one
entry per session folder, each showing its status: open, in review, approved, rejected, or **stale** (§5.2).
Delivery's document commit leaves `docs/dridh/research/` alone unless a feature cites the research (§10).

## 9. Approval

- Commands: `dridh research approve RS-NNN`, `reject`, `request-changes`, human only: refused in agent sessions and
  without an interactive terminal, like every Dridh approval.
- Typed confirmation naming the session and the dossier revision hash, as the existing document approvals do.
- Recorded as a new decision type `RESEARCH_DECISION` with subject kind `RESEARCH_DOSSIER`. Today's `HUMAN_APPROVAL`
  check allows only `USE_CASE` and `TECHNICAL_DESIGN`; the research migration extends the schema rather than reusing
  that type.
- Bound to the revision: a new dossier revision needs a new decision.
- First release: terminal only. The panels show status; approving from a panel comes later.

## 10. Hand-off

Accepted findings are proposed context, not answers. The Ideator uses them to phrase discovery questions and draft
answers; the person confirms each one, and only confirmed answers enter the inquiry record. A feature that uses
research records which dossier revision it used. Research approval never stands in for requirements or design
approval. Automated hand-off is not in the first release.

## 11. Budgets

Per session, configurable in `dridh.yaml`: model tokens, cost, duration, number of captures, total captured size,
number of research operations. Usage is recorded the way agent runs are today. At a limit the session moves to
`PAUSED` and reports which questions remain unanswered; it never continues silently.

## 12. Order of work and first release

| Increment | Delivers (no overlap) |
|---|---|
| R0 | This document, agreed (§14) |
| M | Migrations, migration-aware `release.json` and updater, rollback after migration (§2) |
| R1 | Low-level code evidence capture: reading, Git binding (§5.1), the evidence store, immutable records, lifecycle states |
| R2 | Validation: references, classifications, excerpt checks, independence rules, contradictions |
| R3 | Calculations: the grammar, units, numeric-claim checks |
| R4 | Sessions: start, resume, pause, close, budgets |
| R5 | Dossier: JSON, generated Markdown, document registration, tree group, `dridh research approve` |
| R6 | The `dridh/researcher` agent and the `dridh_research` tool with Dridh-side caller checks |
| R7 | Higher-level codebase research: Code Reacher call paths, Git history search, the Codebase and Problem investigation modes, all producing R1 evidence |

**First release (M, R1–R7), in scope:** migrations; sessions; code capture with commit and working-tree provenance;
the evidence registry; findings and contradictions; safe calculations; the dossier; deterministic validation;
terminal approval; Code Reacher integration.

**Out of scope at first:** web capture (R8), market and competitive research, external data integrations, approval
from the desktop panel, automated research-to-feature hand-off, evidence views (R10), the accuracy benchmark (R11).

## 13. Release and compatibility

With §2 in place, the release that adds research migrates each project the first time it is opened, after a backup,
and the updater can install it automatically. Rollback restores unchanged projects from their pre-migration backups
(§2.3). The release notes say which schema change it carries and how rollback behaves.

## 14. Acceptance criteria for R0

R1 does not start until each of these is agreed in this document:

- [ ] The forward-only migration design (§2.1)
- [ ] The migration-aware release manifest and update rule (§2.2) and rollback after migration (§2.3)
- [ ] The Researcher cannot reach the generic bridge; the `dridh_research` tool and its permissions (§7)
- [ ] Dridh-side caller checks per operation (§7, §8.2)
- [ ] Evidence storage, backup, restore and retention (§6)
- [ ] Clean and uncommitted code capture rules (§5.1)
- [ ] Evidence identity, lifecycle and dossier staleness (§5.2)
- [ ] Independence rules (§5.4) and the formula grammar (§5.5)
- [ ] The dossier's document type, tree group and status display (§8)
- [ ] The research decision type and revision-bound confirmation (§9)
- [ ] Non-overlapping increments, R1 versus R7 (§12)
- [ ] A codebase-only, terminal-approval first release (§12)

## 15. Open decisions

1. **Retention period** for never-cited captures in closed sessions: 30 days proposed (§6).
2. **Rollback with changed projects:** refuse with `--discard-changes` as the explicit escape (proposed, §2.3), or
   offer to export the changed project's work first.
3. **Research that belongs to a feature:** always `docs/dridh/research/` with the feature recording the revision it used
   (proposed, §10), or a folder inside the feature.
