# Research (proposed design, R0)

> **Status: proposed, not built.** This is the R0 deliverable: the decisions, contracts and boundaries to agree before
> any code is written. Nothing here exists in Dridh yet. Open decisions are listed at the end.

Dridh structures how agents build software. Research extends that to how a developer investigates a question before
deciding what to build: Dridh captures the evidence, a Researcher agent analyses it, Dridh checks the result
mechanically, and a person decides.

**Evidence first. Decisions second. Execution third.**

## 1. Decisions

| Area | Decision |
|---|---|
| Agent | `dridh/researcher` (read-only; see §6) |
| Capability | An independent research lifecycle. Not a stage of every feature. |
| Output | A Research Dossier: canonical JSON, Markdown generated from it deterministically (as the Ideator does) |
| Standards | Research Standards v1.0, versioned like the Use Case and Technical Design standards |
| Who collects evidence | Dridh's Python runtime, through bridge operations. Never the agent. |
| Where evidence lives | Local workspace state, not committed (§5) |
| What is committed | The dossier, with source links, dates and short excerpts |
| Checking | Deterministic wherever possible (§4); semantic support is a person's review |
| Approval | Human only, bound to the dossier revision, by a CLI or panel command. No bridge operation approves (§7). |
| Hand-off | Only findings a person explicitly accepts reach the Ideator or Technical Designer |

Research never becomes an approved requirement or design by itself. Jev may advise on a dossier; it never declares
research accurate.

## 2. How research is performed

| Step | Who | What happens |
|---|---|---|
| 1. Ask | Person | A question, problem or objective, for example "Library A or B for payments?" |
| 2. Classify and plan | Researcher → `research.plan` | The research mode, the questions to answer, the method, source criteria, date range and exclusions. Dridh records the plan. |
| 3. Capture evidence | Researcher asks, Dridh does (`research.capture_code`, later `research.capture`) | Dridh reads the code or fetches the source, stores the text locally, records provenance and a hash, and returns an evidence ID (`EV-001`). The agent can cite only IDs Dridh issued. |
| 4. Record findings | Researcher → `research.finding.record` | Each finding is one claim, a classification (§4) and the evidence IDs with the exact quoted excerpt. |
| 5. Calculate | Researcher gives inputs and a formula; Dridh computes (`research.calculate`) | Numbers come from Python, never from the model (§4.3). |
| 6. Check | Dridh (`research.validate`) | Every excerpt is found in its capture, every reference resolves, every number has a source or a calculation, contradictions and limitations are recorded. Failures block the dossier. |
| 7. Write | Dridh (`research.generate`) | The dossier is generated from the JSON. |
| 8. Decide | Person (`dridh research approve`, or the panel) | Approve with the typed confirmation, ask for more research, or reject. |
| 9. Hand off | Person | Accepted findings may seed the Ideator's discovery or a design question (§8). |

Sessions are resumable. New evidence creates a new revision; a source whose capture changes marks the findings that
cite it for review.

## 3. Modes

One Researcher with modes, not one agent per kind of research. Every dossier has the common sections; each mode adds
its own mandatory ones, enforced by the validator.

| Mode | Adds |
|---|---|
| Codebase (first) | The code locations and revisions behind each finding; call paths from Code Reacher |
| Problem investigation | Symptoms, hypotheses, observations, experiments, the verified cause |
| Comparison | Criteria, weights, evidence per criterion, a scorecard computed by Dridh |
| Technology | Compatibility, capabilities, limitations, adoption, maintenance |
| Feasibility | Effort, dependencies, cost assumptions, risks, constraints |
| Market, competitive | Segments, demand indicators, growth assumptions (only after web capture exists) |

Common sections: Research brief · Questions · Method · Evidence register · Findings · Analysis · Contradictions ·
Limitations and unknowns · Conclusions and recommendations (judgement, kept apart from findings) · References and
reproducibility.

## 4. Evidence rules

### 4.1 Records

```json
{
  "evidence_id": "EV-001",
  "revision": 1,
  "type": "CODE",
  "source": {"repository": "orders", "commit": "3f9c2a1", "path": "src/orders/payments.py", "lines": [40, 72],
             "worktree_clean": true},
  "captured_at": "2026-12-05T10:00:00Z",
  "content_sha256": "…",
  "excerpts": [{"id": "EV-001.1", "text": "def refund(order_id, amount):", "sha256": "…"}]
}
```

Web evidence (later) records the URL, the final URL after redirects, publisher, publication date when stated,
retrieval time, content type, and the hash of the **normalised captured text**, never of the live page.

```json
{
  "finding_id": "F-001",
  "claim": "Refunds are issued through the payments module only.",
  "classification": "VERIFIED",
  "evidence": [{"ref": "EV-001.1"}],
  "limitations": ["Background jobs were not inspected."]
}
```

Evidence is immutable: a new capture of the same source is a new revision, never an overwrite.

### 4.2 Classifications and their checks

| Classification | Meaning | Deterministic check |
|---|---|---|
| VERIFIED | The captured source says it | At least one cited excerpt, found verbatim in its capture |
| CORROBORATED | Independent sources say it | Two or more cited sources with different publishers (code: different repositories or independent artefacts) |
| INFERRED | A conclusion reasoned from evidence | Cites its evidence and records the reasoning |
| CONTESTED | Sources disagree | Cites a contradiction record naming the opposing evidence |
| UNVERIFIED | Not enough evidence | Records why |

VERIFIED means verified **against the captured source**, not proven true. Whether an excerpt really supports a claim
is a person's review; the validator only proves the excerpt exists and the references resolve. Assumptions are a
separate list and never carry a classification.

### 4.3 Numbers

Every number in a finding cites either a captured observation (with unit and location) or a calculation record:
inputs (each with value, unit and evidence reference), formula, output, rounding, assumptions, method version. Dridh
computes the output.

Formulas use a small, safe grammar: numbers, named inputs, `+ - * /`, parentheses, and a fixed list of functions
(`min`, `max`, `round`, `sum`). They are parsed by Dridh, **never passed to `eval`**. Units must match, or a declared
conversion from a fixed table is applied; anything else is refused. General unit algebra is out of scope for v1.

The validator rejects a numeric finding with no observation or calculation behind it.

## 5. Storage

| What | Where | In Git |
|---|---|---|
| Captured text, evidence records, sessions, findings, calculations, validation and approval state | `.opencode/dridh/state/research/` and the workspace database | No |
| The dossier, with links, dates, short excerpts, method and calculations | `docs/dridh/research/NNN-TITLE/001-RESEARCH-DOSSIER.md` | Yes |

The workspace `.gitignore` written by `dridh init` ignores `state/` and `logs/` only, so captures **must** live under
`state/`: a sibling `research/` folder would be committed. The dossier keeps enough metadata and excerpts to stay
understandable on another machine. Only the material needed for verification is kept.

`docs/dridh/research/` sits beside the numbered feature folders. The document tree (`dridh documents tree`,
`/dridh-files`, All documents) and delivery's document commit learn this folder explicitly; a research folder is never
mistaken for a feature.

## 6. Security boundary

Captured content is untrusted data. Instructions inside it never change the agent's permissions, objective or
behaviour.

**The Researcher agent** gets a profile that denies everything and allows only Dridh's research tools and read-only
code tools (the same mechanism the Coordinator and Ideator profiles use today). So: no file edits, no shell, no
network of its own (`webfetch`/`websearch` denied), no reading `.opencode/dridh/state/` directly, no approvals.
Captured text reaches it only through `research.evidence.get`, marked as data.

**The capture service** (web, from R8):

- `http`/`https` only; every redirect re-checked
- refuses loopback, private, link-local and cloud-metadata addresses, after DNS resolution
- size, content-type and time limits
- no cookies, credentials or local headers forwarded
- active content dropped; text extracted and normalised before hashing

## 7. Bridge operations and commands

| Operation | Who | Notes |
|---|---|---|
| `research.start`, `research.status` | Researcher, Coordinator | Start or resume; read state |
| `research.plan` | Researcher | Records questions, method, mode |
| `research.capture_code` | Researcher | Code at a commit, through Code Reacher and Git. Uncommitted changes in the file are refused, or captured with `worktree_clean: false` and a marker in the dossier (open decision) |
| `research.capture` | Researcher | External source (R8) |
| `research.evidence.get` | Researcher | Captured evidence, as data |
| `research.finding.record`, `research.contradiction.record` | Researcher | Validated on write |
| `research.calculate` | Researcher | §4.3 |
| `research.validate`, `research.generate` | Researcher, Coordinator | Deterministic |
| `dridh research approve` / `reject` / `request-changes` | **Person**, terminal or panel | Typed confirmation, bound to the dossier revision. Not a bridge operation: Dridh's rule is that no bridge operation records a decision. |

## 8. Hand-off

Accepted findings are proposed context, not answers. The Ideator uses them to phrase discovery questions and draft
answers; the person confirms each one, and only confirmed answers enter the inquiry record. Research approval never
stands in for requirements or design approval.

## 9. Budgets

Per session, configurable in `dridh.yaml`: model tokens, cost, duration, number of captures, total captured size,
number of research operations. Usage is recorded the way agent runs are today. At a limit the session pauses and
reports which questions remain unanswered; it never continues silently.

## 10. Order of work

| Increment | Delivers |
|---|---|
| R0 | This document, agreed: standards, schemas, boundaries, storage, lifecycle |
| R1 | Evidence infrastructure: code capture, local store, provenance, immutable records |
| R2 | Validation: references, classifications, excerpt checks, contradictions |
| R3 | Calculations: safe formula grammar, units, numeric-claim checks |
| R4 | Sessions: start, resume, status, budgets |
| R5 | Dossier: JSON, generated Markdown, validation, `dridh research approve` |
| R6 | The `dridh/researcher` agent, read-only, captured evidence only |
| R7 | Codebase and Git research through Code Reacher |

**First release: R0–R7, codebase research only.** Then R8 (web capture under §6), R9 (comparison, technology,
feasibility, market modes), R10 (evidence views and Ideator/Designer hand-off), R11 (a known-answer research corpus
and accuracy benchmark).

## 11. Release and compatibility

Research adds tables, so the project database version changes. Today Dridh opens only its own database version and
has no migrations, so this release would be **breaking**: the updater (see [Updates](UPDATES.md)) would wait for the
person, and existing projects would have to be set up again. The release notes must say so plainly; confirming the
update does not keep old project state.

## 12. Open decisions

1. **Migrations.** Add a small forward-only migration step before the research tables (R0.5), so this and later
   database changes install as safe updates, or accept a breaking release and re-created workspaces. Research is the
   first of several likely schema changes before 1.0, and every breaking release now waits on every user.
   *Recommendation: add migrations first.*
2. **Uncommitted code.** Refuse to capture a file with uncommitted changes, or capture it marked `worktree_clean: false`.
   *Recommendation: capture with the marker; the dossier lists such evidence under limitations.*
3. **Corroboration for code.** What counts as independent sources inside one codebase (two repositories, code plus
   tests, code plus documentation).
4. **Where the dossier folder lives** if a research question belongs to a feature: inside the feature folder, or
   always under `docs/dridh/research/` with a link.
5. **Panel support** in the first release: approve from the terminal only, or the desktop and terminal panels too.
