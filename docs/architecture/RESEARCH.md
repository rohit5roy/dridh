# Research (design, R0)

> **Status: built. Revision 35.** This is the R0 deliverable: the decisions, contracts and boundaries agreed before any
> code was written. It is implemented in the same change (M and R1–R12); how to use it is in
> [RESEARCH-USE.md](RESEARCH-USE.md), and every §14 item with its proof is in
> [RESEARCH-ACCEPTANCE.md](RESEARCH-ACCEPTANCE.md). Revision 2 added migrations and migration-aware
> updates as a prerequisite, a dedicated research tool, research-specific approvals, document-tree integration, the
> evidence lifecycle, reproducibility and the acceptance criteria (§14). Revision 3 records the three decisions (§15)
> and settles migration atomicity and crash recovery (§2.1), rollback over all migration-owned state (§2.3), evidence
> succession versus freshness (§5.2), source relationships for independence (§5.4) and the exact formula and unit
> semantics (§5.5). Revision 4 adds the implementation baseline (§16): three layers, the tools for each component, the
> web search step and its records, capture that connects only to the address it checked, public-only GitHub access,
> and what validation can and cannot prove (§5.6). Revision 5 uses the recorded database hash in crash recovery and
> defines a stable database hash (§2.1), preflights multi-project rollback and makes it resumable (§2.3), adds proxy
> credential and destination requirements (§7), limits text similarity to flagging copies (§5.4) and states the
> evidence search strategy (§16.2). Revision 6 holds workspace locks through the whole rollback and blocks every
> entry point while one is unfinished (§2.3), specifies the stable hash completely (§2.1), makes
> `dridh recovery migration --continue` a fully checked, audited operation (§2.1), and adds interruption tests for
> every rollback sub-step (§14). Revision 7 keeps the lock file out of backups and restores (§2.4), sorts row hashes
> on disk so memory does not grow with table size (§2.1), and treats `foreign_keys` as a connection invariant rather
> than part of the fingerprint (§2.1). Revision 8 makes the backup wording consistent with the exclusions of §2.4
> (§2.1, §6) and guarantees that the fingerprint's temporary storage really is on disk and outside the workspace,
> whatever the SQLite build or environment (§2.1). Revision 9 brings a minimum build-versus-buy comparison into R8
> (§5.7) and lists every increment after R7 (§12), classifies search snippets as untrusted discovery data (§3, §16.3),
> states the Researcher's exact permissions and where each is enforced (§7), and separates request-changes revisions
> from new sessions (§3). Revision 10 gives comparison cells three states (supported, assumption, missing) with
> ranges carried through the calculator, defines the scoring boundaries, and states how prices in different currencies
> are handled (§5.5, §5.7). Revision 11 completes the range contract for every calculator function, defines score
> ranges for both scoring directions, binds `dridh research confirm` to a hash of what was confirmed (§5.7), and removes
> an outdated currency remark (§16.2). Revision 12 makes declared fixed bounds take precedence over the equal-values
> rule, and has the person confirm the exact option set together with everything else (§5.7). Revision 13 adds how
> the Coordinator chooses between a plain answer, research and a feature, what counts as consent, research needed in
> the middle of a feature, resuming instead of duplicating, the entry points, and how routing is tested (§3.1). It
> amends the R0 agreed at revision 12, so §14 needs a re-check. Revision 14 corrects what leaves the machine before
> R8 (§3.1), defines stopping a research session (§3.2), makes capability detection depend on what is installed
> (§3.1), and completes the routing tests (§14). Revision 15 discloses every model that receives research data,
> Researcher and Jev, before the first invocation (§3.1), connects OpenCode's own interrupt to the stored session state
> (§3.2), gives one stored state per session with a reason (§3.2), and fixes the close command and the §8.2 reference.
> Revision 16 uses OpenCode's explicit execution events for turn-level interruption and failure, with correlation and
> idempotent transitions (§3.2), and separates a model endpoint's locality from where the model actually runs (§3.1).
> Revision 17 treats the event stream as lossy (reconciliation on every reconnection and gap, from session state, with an
> `outcome_unknown` reason), fences terminal events to the current execution, and labels declared locality as not
> independently verified. Revision 18 tracks sequence continuity over all of a session's durable events (so filtered
> events never look like gaps), makes OpenCode's durable session log an optional, detected recovery path, states what
> evidence establishes a turn's outcome, and aligns the lifecycle summary in §3. Revision 19 advances a cursor only for
> its own session's events, replaces the reconnection announcement (plugins never receive it) with a plugin-owned
> subscription loop, and recovers outcomes from OpenCode's stored session outcome, tied to the right execution.
> Revision 20 stops relying on timestamp order (millisecond timestamps collide, and OpenCode advances `time.idle`): a
> stored outcome is applied only when `time.idle` has changed since the execution started. Revision 21 corrects that:
> `time.busy` is not a unique execution identity either, so the stored session outcome is never applied to an
> execution; a changed `time.idle` proves only that some execution ended, and an outcome comes only from a terminal
> event matched by sequence (§3.2). Revision 22 makes both pairings exact: a terminal event belongs to an execution only
> over a continuous event history with no other start between them, and a research operation belongs to an execution
> only while `time.idle` is unchanged (§3.2). Revision 23 distinguishes an `idle` that is known to be unset from one that
> is unavailable, and fails closed on the second (§3.2). Revision 24 treats a value followed by "unset" as unavailable
> (§3.2), aligns the acceptance criteria with the pairing rules, and makes execution correlation an explicit R0 gate
> (§14). Revision 25 removes the last reference to stored outcomes as evidence and keeps the future execution-identifier
> capability out of R0 (§3.2), states that an operation after an unknown outcome is refused and writes nothing, and
> adds acceptance tests per increment and the update decision matrix (§14). Revision 26 separates an execution's
> outcome from the session's pause reason (`awaiting_resume`, §3.2), completes the update rules (§2.2), and makes the
> R1 retention and R2 independence tests consistent with §6 and §5.4 (§14). Revision 27 adds the user-interface
> contract for the OpenCode desktop app and the terminal panel (§8.4), says where approval happens (§9), places the UI
> work in the existing increments (§12), and adds real-app end-to-end tests (§14). Revision 28 fixes the §3.2 state
> table and the `awaiting_resume` wording, adds `vendored_from` and `copied_from` and separates a web publisher's owner
> from its domain, with unknown ownership never counting as independent (§5.1, §5.4), and adds UI recovery tests and
> separate tests for the direct approval commands, which must record the same decision as the terminal panel (§14).
> Revision 29 amends the first release after review of the implementation: the desktop app makes research decisions
> with the same typed confirmation (§8.4, §9); a dossier whose cited evidence is stale cannot be approved (§9); and
> research cards show what the research established, with at most one budget indicator (§8.4). Revision 30 states the
> execution model as built: the Researcher is an OpenCode agent with no separate process, so Stop interrupts its
> conversation's turn with the same guarantees (§3.2, §14); and the examples use neutral subjects, since Dridh is the
> researcher and no subject is part of its scope. Revision 31 records three decisions made on review of the build:
> every research start names its kind (mode), never defaulting to codebase, and comparison, technology and feasibility
> research also name where the evidence comes from (web, code, provided); research that needs the web is refused before
> a session opens when no search provider is configured (§3.1, §8.4). Revision 32 builds Jev's advisory review of each
> dossier (R12, §5.6), reversing revision 31's decision to leave it out: Jev reviews analytically, after Dridh's
> deterministic validation and before the person decides, and is disclosed as a recipient only when its review applies.
> Revision 33 gives research its own **Research tab** in both panels (§8.3, §8.4): research is a lifecycle of its own (§1),
> not a stage of a feature, so its sessions, dossiers and decisions no longer sit inside a feature's overview; the
> overview keeps a one-line summary that opens the tab, and the document tree keeps its Research group.
> Revision 34 makes a comparison's scorecard and sensitivity Dridh's alone and refuses a comparison dossier until Dridh
> has scored the comparison the person confirmed (§5.7): a live run had shown the Researcher's own guesses standing in
> for both before anything was confirmed. It also discloses, from the start, the model the Researcher inherits from the
> Coordinator's conversation (§3.1), so its first call is no longer stopped as undisclosed.
>
> Revision 35 closes the problems found in hands-on use ([RESEARCH-GAPS.md](RESEARCH-GAPS.md), eighteen items): a
> **brief** agreed before any evidence is gathered (new state `BRIEFING`, questions numbered Q1, Q2, ... by Dridh, and
> changeable during the research); **typed operations**, one schema per operation shared by the plugin and Dridh, with
> refusals that name the field and `dry_run`; **one research view** built by Dridh for both panels, with the session page
> as the research happens and decisions made in the panels; a **readable report** written by a separate Report Writer
> agent from the dossier alone, checked and composed by Dridh per kind of research
> ([RESEARCH-REPORT-FORMATS.md](RESEARCH-REPORT-FORMATS.md)), and bound to the decision by its hash; **MCP servers and
> the browser** already set up in OpenCode as read-only sources, named in the brief and checked by Dridh before each
> call; Jev's **chat models as advice only**, with keys kept out of tracked files; and a neutral source-ownership list.
> Schema 22 records all of it (§2.1).
>
> **Principle:** only a terminal event that can be unambiguously paired with its execution establishes that execution's
> outcome. Timestamps, session summaries and uncorrelated tool calls are not substitutes.

OpenCode's event stream is volatile: a subscriber that falls behind is cut off, and events until it is back are missed. So the same
pairing can also be proven by OpenCode's own record: when `time.busy` (the start of the latest execution) is the same after the end
as it was at the start, no other execution came between them, and the recorded `outcome` is that execution's.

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
| Routing | The Coordinator suggests a plain answer, research or a feature; the person chooses; the Coordinator orchestrates; Dridh enforces (§3.1) |
| First release | Codebase research only; decisions with a typed confirmation in a terminal, the terminal panel or the desktop app (§9, revision 29) (§12) |

Research never becomes an approved requirement or design by itself. Jev may advise on a dossier; it never declares
research accurate.

## 2. Prerequisite: migrations and migration-aware updates

Today a workspace database is opened only at exactly its own schema version (20) and there are no migrations, and the
updater ([Updates](UPDATES.md)) treats any schema change as breaking. Research adds tables. Without this section every
schema change, research's and every later one, would strand every user's projects and wait on every user's go-ahead.

### 2.1 Migrations

**Rules**

- **Forward-only steps** in code, one per schema version (`20 → 21`, `21 → 22`, …). Every released step is kept for as
  long as its source version is supported.
- **Database only.** A migration changes the workspace database and nothing else: never files under
  `.opencode/dridh/state/`, never the repository.
- **When:** the first time a newer Dridh opens a workspace whose database is older. The updater cannot migrate
  projects itself: it does not know where they are.
- **Preserved:** workspace ID, features, documents, reviews, approvals and decisions, runs, the ledger and its hash
  chain.
- **Refused:** a database newer than this Dridh knows (written by a later version), as today.

**Sequence.** Nothing is marked upgraded until everything has been checked, and every crash point has a defined
recovery:

| Step | What | If it fails or the process dies here |
|---|---|---|
| 1. Lock | Take the workspace lock (§2.4) exclusively, so no other Dridh process uses the workspace and two OpenCode windows never migrate the same database | Nothing changed |
| 2. Back up | The existing backup routine (`dridh backup`): an SQLite online snapshot plus every eligible file under `.opencode/dridh/` (all except the exclusions in §2.4: the lock file, rollback markers and intent records), written atomically. It refuses destinations inside the workspace, so pre-migration backups go to `$XDG_DATA_HOME/dridh/backups/<workspace-id>/pre-migration-20-to-21-<time>.zip` (default `~/.local/share/dridh/…`). | No backup, no migration; the database is untouched |
| 3. Verify the backup | Re-open the archive: the snapshot passes `integrity_check`, reports the source schema version, its ledger chain verifies, and the archive's file list and hashes match what was written | The migration does not start; the bad archive is removed |
| 4. Intent record | Write `state/migration-intent.json` atomically: from, to, backup path and hash, and the database's **stable hash** (below) before migration | Recovery (below) finds no intent, or an intent whose database still has its recorded hash |
| 5. Migrate and check, in one transaction | `BEGIN IMMEDIATE`; every step; then inside the same transaction `PRAGMA integrity_check`, `PRAGMA foreign_key_check` and the ledger chain verification; then the new `schema_version` in `meta` and the `schema_migration` log row (from, to, Dridh version, time, backup path); then `COMMIT` | Any failure rolls back: the version and log row were never visible, the database is exactly as before |
| 6. Finish | Record the post-migration snapshot (§2.3), then delete the intent record | Recovery completes these steps |

The schema version and the migration log row become visible only at `COMMIT`, and only after every check has passed
inside the transaction. SQLite's atomic commit guarantees that a crash leaves either the old database or the new one.

**Stable database hash.** A fingerprint of the database's **logical content and behaviour**, never of the file:
recent writes may still sit in the WAL file, and SQLite may lay out identical content differently. It is read inside
one read transaction (so the WAL is included) and covers:

1. **Every schema object** from `sqlite_schema`: tables, indexes, triggers, views and virtual tables, each as
   (type, name, table name, the SQL text with whitespace normalised), sorted by type then name. A changed trigger or
   index therefore changes the hash, even when no row changed.
2. **Every table's rows,** in declared column order, including `sqlite_sequence` (it decides future
   `AUTOINCREMENT` values) and the shadow tables behind virtual tables such as FTS5 (they hold the virtual table's
   content). `sqlite_stat*` tables are excluded: they are optimiser statistics, not content.
3. **Persistent database settings:** `user_version`, `application_id`, `encoding`. These are stored in the database
   file. `foreign_keys` is **not** part of the fingerprint: it is a per-connection setting, so the same database would
   otherwise fingerprint differently depending on which connection computed it. It is a **connection invariant**
   instead: every connection Dridh opens for migration, checks, recovery or rollback turns it on and confirms it reads
   back as on before doing anything, and refuses to continue otherwise.

**Encoding.** Each value as a type tag and its bytes: NULL `N`; INTEGER `I` and its decimal digits; REAL `R` and its
8-byte IEEE 754 big-endian bits (exact, no formatting); TEXT `T`, its UTF-8 length and bytes; BLOB `B`, its length and
bytes. A row is the concatenation of its values; a table is its name, its column list and its rows.

**Row order.** Each row's encoding is hashed with SHA-256, a table's row hashes are **sorted** and then hashed
together. This needs no primary key and keeps duplicate rows (a multiset: two identical rows differ from one).

**Memory does not grow with table size.** The row hashes are never collected in memory: they are written into a
temporary SQLite table (a 32-byte blob per row) on a separate connection with `temp_store = FILE`, in a temporary
directory outside the workspace, and read back with `ORDER BY`. SQLite's own sorter merges on disk when the data does
not fit its cache, so memory stays bounded by the cache size whatever the row count; disk use is about 32 bytes per row
of the largest table, plus index overhead, checked against free space before starting. The sorted hashes are streamed
into the table digest, and the temporary table and its files are removed afterwards, also after a failure.

**The on-disk guarantee holds on every SQLite build and environment:**

- **Effective mode, not requested mode.** SQLite's compile-time `SQLITE_TEMP_STORE` can override
  `PRAGMA temp_store`: a build with `TEMP_STORE=3` always keeps temporary data in memory. Before fingerprinting, Dridh
  reads `PRAGMA compile_options`, refuses to proceed when `TEMP_STORE=3`, sets `PRAGMA temp_store = FILE` and reads it
  back, refusing unless it reports file storage. The refusal says why and names the SQLite build.
- **Directory outside the workspace.** On Unix-like systems SQLite chooses its temporary directory from
  `SQLITE_TMPDIR`, then `TMPDIR`, then `/var/tmp`, `/usr/tmp`, `/tmp`, and finally the **current directory**, and it
  reads that choice once per process. So the fingerprint runs in a **separate subprocess** started with
  `SQLITE_TMPDIR` set to a fresh directory Dridh created under its cache folder (`$XDG_CACHE_HOME/dridh/tmp/<id>/`,
  never inside any workspace) and with that same directory as its **working directory**, so even SQLite's last
  fallback stays outside the workspace. Dridh checks the directory exists, is writable, and resolves (symbolic links
  followed) to a path outside every workspace involved, before starting the subprocess, and removes it afterwards.
- The subprocess returns only the fingerprint, or an error; it opens the database read-only.

(An order-independent sum of row hashes would avoid sorting altogether, but additive multiset hashes are weaker
against crafted collisions; a sort keeps the fingerprint as strong as SHA-256.)

The database fingerprint is SHA-256 over the schema part,
the settings and every table hash in name order, with a version tag (`dridh-db-fingerprint-v1`) so the definition
itself can change later.

The same fingerprint is used in the intent record, crash recovery and the rollback manifest (§2.3).

**Crash recovery,** run whenever Dridh opens a workspace that has an intent record, before anything else reads or
writes it (the workspace lock, §2.4, keeps other processes waiting):

| Found | Meaning | Action |
|---|---|---|
| Version `from`, stable hash equals the recorded one | The commit never happened, and nothing touched the database | It is the original: delete the intent and migrate afresh (a new backup is taken) |
| Version `from`, stable hash differs | The database changed after the intent was written, which a correct run cannot produce | **Refuse to open.** Keep the intent, name the verified backup, and explain the two ways on: `dridh restore` the backup, or `dridh recovery migration --continue` (below) |
| Version `to`, integrity, foreign-key and ledger checks pass | The commit happened; step 6 did not finish | Complete step 6 |
| Anything else (another version, or a failed check) | Not a state a migration can produce | Refuse to open; name the verified backup and `dridh restore` |

**`dridh recovery migration --continue`** accepts the changed database as the new starting point, only after every
check passes:

1. Take the workspace lock exclusively (§2.4).
2. Check the current database: `integrity_check`, `foreign_key_check`, the ledger hash chain, schema version equal to
   the intent's `from`, and workspace identity (the database's workspace ID equals the workspace descriptor's).
3. Verify the original backup named in the intent (§2.1 step 3). It is **kept**, never replaced or deleted.
4. Show what is being accepted: the workspace, the database path, the recorded and current fingerprints, the time of
   the last change, and the original backup. The typed confirmation names this database and states that its current
   contents become the migration's starting point.
5. Take a **new** backup of the current database and verify it.
6. Update the intent record atomically: the accepted fingerprint, the new backup, the original backup, who confirmed
   and when, and the reason `continue_after_changed_hash`. The `schema_migration` row written by the migration carries
   both backups, so the decision stays auditable.
7. Restart the migration from step 4 of the sequence with the new record.

Any failed check stops it, changes nothing and says which check failed.

**Tested** (see §14): a fixture database for every supported source version migrated to the newest, plus failure
injection at every step above, in CI on every pull request.

### 2.2 What a release says, and when an update is safe

`release.json` gains two fields:

```json
{"version": "0.14.0", "schema_version": 21, "min_migratable_schema": 20, "bridge_protocol": 1, "migrations": "automatic"}
```

`version`, `schema_version` and `bridge_protocol` are **required** (as today). `min_migratable_schema` and
`migrations` are **optional together**: a release has both or neither. The updater decides:

| Manifest | Decision |
|---|---|
| No `release.json` | Wait for the person |
| A required field missing or invalid | Wait |
| Installed `schema_version` newer than the release's | Wait (never a downgrade) |
| Neither optional field (a legacy release) | Today's exact-match rule: automatic only when `schema_version` **and** `bridge_protocol` both equal the installed ones |
| Both optional fields valid, installed `schema_version` within `min_migratable_schema`..`schema_version`, `migrations` = `automatic`, `bridge_protocol` equal | Automatic |
| Both optional fields valid, but any of those conditions fails | Wait |
| Only one optional field, or either invalid (not an integer, a range the wrong way round, an unknown `migrations` value) | Wait: the migration metadata is incomplete or invalid |

### 2.3 Rollback after a migration

Once a project's database is migrated, the older Dridh cannot open it, so `dridh update rollback` has to put the
pre-migration state back, and must never do that over work done since. One update can migrate several projects (a
feature can span repositories), so rollback treats them as one unit.

**Post-migration snapshot.** At step 6 of §2.1 Dridh records, per migrated project, a manifest: the database's stable
hash (§2.1) and the SHA-256 of every file under `.opencode/dridh/state/`, including `state/research/`, except locks,
logs and the intent record. The updater keeps the list of projects this Dridh version migrated, with their manifests
and backup paths.

**Locks first.** Rollback takes the workspace lock (§2.4) of **every** affected project exclusively, in a fixed order
(sorted by the workspace's canonical path, so two processes can never deadlock), and **holds all of them** through
preflight, restoration and the reinstall of the previous Dridh version. If any lock cannot be taken within a short
timeout, rollback releases the ones it holds and stops: nothing has changed, and it names the project in use.
Checking that a lock is free is not enough, since another process could start right after the check.

**Phase 1: preflight. Nothing is changed.** With every lock held, for every project:

1. Recompute the manifest and compare it with the recorded one: unchanged, or the exact files and database that
   changed, appeared or disappeared.
2. Verify the pre-migration backup as in §2.1 step 3.
3. Check there is room to extract the backup beside the state folder.

Rollback is allowed only when **every** project is unchanged and **every** backup verifies (or, with
`--discard-changes`, when every backup verifies). Otherwise it releases the locks, refuses and reports every project's
result. Nothing has been touched.

**Phase 2: restore,** still holding every lock:

1. Write the rollback intent record in the updater's state (`<OpenCode config>/dridh/rollback-intent.json`): the
   projects, their backups and the order. Write a **rollback marker** in each affected workspace
   (`.opencode/dridh/ROLLBACK-IN-PROGRESS`, outside `state/`).
2. Per project, each sub-step recorded in the intent before the next one starts:
   a. Extract the backup into a temporary folder beside `state/`, and verify it (§2.1 step 3).
   b. Move `.opencode/dridh/state/` aside (`state-discarded-<version>-<time>/`, or `state-pre-rollback-…` when
      unchanged).
   c. Rename the extracted folder to `state/`.
   d. Mark the project done.
3. When every project is done, reinstall the previous Dridh version, then remove the markers and the intent, then
   release the locks.

Between 2b and 2c the `state/` folder briefly does not exist. That is recoverable (below), and no Dridh process uses
the workspace meanwhile because of the lock and the marker.

**If rollback is interrupted,** the next `dridh update rollback` (any Dridh entry point points there) takes the
locks again and resumes from the intent, per project, from the last recorded sub-step:

| Interrupted after | Resume |
|---|---|
| 2a (backup extracted, not yet moved) | Verify the extracted folder again (or extract again), continue with 2b |
| 2b (original moved aside, no `state/`) | Continue with 2c from the verified extracted folder |
| 2c (restored folder in place, not marked done) | Verify `state/` against the backup, mark done |
| 2d / a project done | Skip it |

It never ends with some projects restored and others not without saying so, and never deletes a moved-aside folder.

**`--discard-changes`:** after a typed confirmation that names every changed project and what changed. The newer state
is never deleted: it is the folder moved aside in phase 2.

**Every entry point refuses an affected workspace** while a rollback marker or an unfinished rollback intent exists:
the CLI, the bridge (and with it both panels and every agent), `dridh update --auto` and the automation supervisor.
They report "a rollback is in progress for this project; run `dridh update rollback` to finish it" and touch nothing.

### 2.4 The workspace lock

One lock per workspace, a file at `.opencode/dridh/workspace.lock`: **outside `state/`**, so it never moves with the
state folder during rollback. Held shared by ordinary Dridh processes and exclusively by migration, `--continue` and
rollback. It is an advisory OS lock (released automatically if the process dies), so a crash never leaves a project
locked forever; the intent records and the marker carry the state across crashes instead.

**The lock file is never replaced.** Advisory locks belong to the open file (its inode), not to its name: if the file
were replaced, a second process could open the new file and lock it while the first still holds the old one. So:

- Backups never contain `workspace.lock`, the rollback marker or the intent records (the backup routine excludes them
  by name, as it already excludes the live database files).
- Rollback restores install **only** `state/`, and refuse any archive entry outside it. (`dridh restore` already
  writes a whole workspace to a new destination folder, never over a live one, so it cannot replace a held lock; with
  the lock excluded from backups, the restored copy simply creates its own lock on first use.)
- Nothing renames, deletes or recreates `workspace.lock` while a workspace exists; it is created once, if missing,
  with an exclusive create.



## 3. How research is performed

| Step | Who | What happens |
|---|---|---|
| 1. Ask | Person | A question, problem or objective, for example "Why do refunds sometimes post twice?" |
| 2. Open a session | Researcher → `research.start` | A research session `RS-NNN` opens (or an existing one resumes) |
| 3. Plan | Researcher → `research.plan` | Mode, questions, method, source criteria, exclusions. A new plan is a new plan revision. For a comparison, also the options, criteria, scoring rules, proposed weights and any assumptions (§5.7), which **the person confirms** (`dridh research confirm`) before scoring. |
| 4a. Search (web, R8) | Researcher proposes queries, Dridh runs them (`research.search`) | Through the one search provider configured (§16.2). Dridh records the query, provider, time, filters and the returned links, titles and snippets as a **discovery record**. A discovery record is untrusted discovery data: it helps choose what to capture, and is never evidence (§16.3). |
| 4b. Capture evidence | Researcher asks, Dridh does (`research.capture_code`; web from R8: `research.capture`) | Dridh reads the code or downloads the chosen page, stores the text, records provenance (§5.1) and returns `EV-NNN`. The agent can cite only IDs Dridh issued. |
| 5. Record findings | Researcher → `research.finding.record` | One claim, a classification (§5.3), the evidence with the exact excerpt. Checked on write. |
| 6. Calculate | Researcher → `research.calculate` | Inputs and a formula; Dridh computes (§5.5) |
| 7. Check | `research.validate` | Excerpts found in their captures, references resolve, numbers have a source or calculation, contradictions and limitations present. Failures block the dossier. |
| 8. Write | `research.generate` | The dossier, generated from the JSON (§8) |
| 9. Decide | Person | `dridh research approve`, `reject` or `request-changes` (§9) |
| 10. Hand off | Person | Accepted findings may seed the Ideator's discovery or a design question (§10) |

**Session states:** `OPEN` → `PAUSED` (with a reason: a budget limit, §11, the person's stop, an interruption, a failed turn, or an unknown turn outcome, §3.2) → `OPEN` again on resume →
`IN_REVIEW` (dossier generated) → `APPROVED`, `REJECTED` or back to `OPEN` on request-changes → `CLOSED` (by the
person; read-only afterwards).

**Request changes or a new session?**

- **Request changes** applies only to a dossier revision that is **in review and not approved**. The session reopens;
  the next dossier is a **new revision** that needs its own decision. The revision under review stays exactly as it
  was, with the request recorded against it.
- **An approved dossier is never changed.** More work on the same subject after approval, or a genuinely new question
  (for example "also check self-hosted options" once the search-vendor dossier is approved), is a **new session**.
- **A new session can reuse earlier evidence** by citing its existing IDs and revisions. Reused evidence keeps its
  original provenance (the session and time it was captured, its hashes); its freshness is checked again (§5.2), and
  the new dossier lists which evidence was reused.

### 3.1 Coordinator intake and workflow routing

**The Coordinator suggests. The person chooses. The Coordinator orchestrates. Dridh enforces.** Starting research or a
feature has lasting consequences (records, documents, model cost, and from R8 search queries leaving the machine), so a
model's reading of the person's intent is never permission to start either.

**Three outcomes.** The deciding question is: *does this need a formal, evidence-backed investigation, or a defined
thing to build, or can it be answered with what is already available?*

| What is unknown | Outcome | Examples |
|---|---|---|
| Nothing that needs a formal activity: the answer is available or the person supplied the data | **Answer** directly. Nothing starts. | "What is a rate limiter?" · "Explain how our payment integration works." · "Compare these two options using the data below." · "Why does the import fail?" when the cause is already evident |
| **What exists or is possible:** facts, existing code, vendors, market options, technology, feasibility, a root cause that needs investigating | Suggest **research** | "Find hosted search providers in the market." · "Compare building search in house versus buying it." · "Investigate why refunds post twice." |
| **What to build:** the problem, users, workflows or expected behaviour of something the person has decided to build | Suggest a **feature** (the Ideator) | "Build search on our own database." · "Users should be able to save a search." · "Help me define the requirements of our search feature." |
| Both | Suggest **research first**, then a feature once the person has chosen a direction | "I want search. Compare build versus buy first, then help me define it." |
| Unclear | **Ask** one or two clarifying questions; never guess | "I want to improve conversions but don't know how." · "Should we add search?" (discussion, or an evidence-backed investigation?) |

The Coordinator classifies the **outcome wanted and the kind of missing information**, never keywords: "compare" or
"research" in a sentence does not by itself mean a research session.

**Consent.**

| The person | Counts as consent? | The Coordinator |
|---|---|---|
| Expresses an idea or interest ("I want to understand rate limiting", "I want to add rate limiting") | No | Discusses, or asks once: "Research this first, or start a feature?" / "Start a feature for this?" |
| Makes an unambiguous request to start the activity ("Research hosted search providers and open-source options", "Compare build versus buy first") | Yes | Starts it, and states in one line what was started: the question, the mode, the budget, whether the web is used, and the model disclosure (below), before the Researcher is invoked. The person can stop it at once. |
| Answers yes to the Coordinator's question | Yes | Starts it, with the same one-line statement |
| Runs `/dridh-research` or `/dridh-feature` (or presses Start a feature) | Yes, verifiably | Starts it without a routing question |
| Declines | — | Nothing starts. The Coordinator does not ask again for the same request. |

**What Dridh can and cannot verify.** A command or button is consent Dridh records itself. Consent given in
conversation is the Coordinator's reading of the person's words and cannot be verified mechanically. Dridh limits the
consequences instead: every start is announced in the panels and can be stopped at once (§3.2), and budgets cap the
cost (§11).

**What leaves the machine.** Before R8, Dridh does not send research queries to external search providers or capture
external web sources. However, the Researcher still uses its configured model provider. When it is remote, prompts and
relevant evidence (including captured code) may leave the machine, under the provider's data-handling policies. A
fully local research path needs a local endpoint for the Researcher's model, **and** for Jev's when Jev's advisory review
applies (a Jev provider is configured and `research.review.enabled` is on; Jev is optional). With no Jev provider, Jev
receives nothing and is not listed.

**Disclosure, before any data is sent.** `research.start` returns a disclosure for **every model that will receive
research data**, and nothing is sent to a model until it has been shown:

| Recorded and shown | Researcher | Jev, when enabled |
|---|---|---|
| Model name | Required | Required |
| Provider | Required | Required |
| Endpoint locality | Local, remote or unknown | Local, remote or unknown |
| Upstream execution locality | Local, remote or unknown | Local, remote or unknown |
| Proxy involved | Yes, no or unknown | Yes, no or unknown |
| Purpose | Research analysis | Advisory review of the dossier |
| Evidence sent | Yes, and its scope (for example captured code excerpts and findings) | Yes or no, and its scope (for example findings and their excerpts) |

- **Endpoint locality** is decided by the address Dridh or OpenCode connects to, not the provider's name: a loopback
  address is local, anything else remote, and an endpoint Dridh cannot determine is unknown.
- **A local endpoint does not prove the model runs locally.** A local proxy (for example a LiteLLM proxy) can forward
  to a remote provider, and some local model servers can run cloud-hosted models. So **upstream execution locality**
  and **whether a proxy is involved** are recorded separately. Dridh cannot observe where a request goes after the
  endpoint, so both are `unknown` unless the person declares them in `dridh.yaml` for that model
  (`upstream: local`, `proxy: false`). A declaration is shown as declared by the person, never as verified.
- **"Declared fully local — not independently verified"** is shown only when, for every model that receives research
  data (the Researcher, and Jev when enabled), the endpoint is local **and** the person has declared the upstream local
  **and** no proxy. An unqualified "fully local" is never shown, because the upstream part rests on the person's
  declaration, not on anything Dridh can check. In every other case the disclosure says which part is remote or
  unknown.
- **Before the first invocation:** the panels show the disclosure when the session starts (the plugin shows it itself,
  not the model), and the Coordinator's one-line start statement repeats it. The Researcher is invoked only after
  that.
- **Changes are disclosed again:** a change of model or provider during a session is a new disclosure before that
  model receives anything.
- **The model it will really be (revision 34):** a Researcher whose profile names no model runs on the model of the
  conversation that started it (OpenCode gives a subagent its parent's model). When the Coordinator starts research,
  the plugin passes that conversation's model, observed from OpenCode and never written by a model, and the start
  disclosure names it; otherwise the Researcher's first call would be stopped as undisclosed. A later change is still
  disclosed again and stopped.
- The dossier's reproducibility block records every disclosure in force, with times.

**Capability first.** The Coordinator suggests only what the installed Dridh can do, never what a release number
implies. It reads `research.capabilities` (read-only), which reports what this installation has and how it is
configured:

| Reported | The Coordinator can offer |
|---|---|
| No research capability | Nothing formal: it explains that formal research is not available in this version, and answers what it can |
| Code evidence only | Only the supported code-evidence investigation |
| Codebase research | Codebase and problem-investigation research |
| Internet research, and a search provider configured | Also web research and the build-versus-buy comparison |
| Internet research, but no provider configured | Codebase research, and how to configure a provider |

`research.start` refuses a mode the installation does not report, so a wrong suggestion cannot start an unsupported
session.

**Existing state first.** Before suggesting anything new, the Coordinator reads the current state:

| Found | Then |
|---|---|
| An active feature for this subject, and the person is continuing that work | Resume its discovery. A question that merely touches the feature's subject is answered; it does not resume discovery. |
| An open or paused research session on the same question | Offer to resume it |
| A dossier in review | Continue that review |
| An approved dossier on the subject | Ask whether this is further research (a new session, §3) or a feature built on it |

Dridh backs this up: `research.start` lists the open sessions and creates another only when the call says it is new.

**Sequences.**

- **Research, then a feature.** After the person approves a dossier, the Coordinator may ask "Start a feature from
  this?". An approval never creates a feature by itself. In the first release the hand-off is manual and
  Coordinator-mediated: the new feature records the approved dossier revision and its hash, and the Ideator reads the
  dossier (a document in the repository) to propose answers, each confirmed by the person. Automated hand-off remains
  R10.
- **A feature that needs research midway.** The Ideator cannot start research (Dridh refuses `research.*` to it). When
  a discovery answer needs investigation, it reports the open question to the Coordinator; the topic stays open and
  discovery does not proceed past it with an invented answer. The Coordinator explains why research is needed and asks.
  On yes, a separate research session runs; once its dossier is approved, the Coordinator resumes discovery and the
  Ideator asks the person to confirm the answer using the accepted findings. On no, the topic is recorded as
  **unresolved** (the Ideator already supports unresolved answers), with the question kept, never an invented answer.

**Entry points,** all leading to the same Coordinator-controlled workflow:

| Entry | Starts | Status |
|---|---|---|
| `/dridh-feature`, Start a feature (desktop) | A feature and its Ideator session | Exists today |
| `/dridh-research` (terminal panel) | A research session for the question typed | Proposed (R6) |
| `dridh research start "<question>"` (CLI) | The same | Proposed (R4) |

`research.start` is the internal operation behind them (§8.2); none of these exists until built.

**Testing routing.**

- **Dridh-enforced rules (CI, every pull request):** the Ideator and every agent other than the Coordinator and the
  Researcher are refused `research.start`; an approved dossier never creates a feature; `/dridh-research` and
  `/dridh-feature` each start exactly one activity; `research.start` refuses to create a duplicate unless told it is
  new; declined mid-feature research leaves the topic unresolved, not answered.
- **Workflow plumbing (CI, with the scripted model used by the end-to-end tests):** for each scenario in §14, given the
  Coordinator's scripted choices, the **persisted state** (sessions, features, inquiry records), not what the
  Coordinator says, is exactly as expected.
- **Routing judgement (live evaluation, not a CI gate):** a fixed set of requests (the examples above, among them the
  build-versus-buy request, which must suggest research first, and "define the requirements of our search feature", which
  must suggest a feature) run against real models, like the existing live-model tests. A model's judgement cannot be a
  deterministic test. R6 fixes and records, before the first run: the versioned request set with the expected
  outcome of each request; the models and providers evaluated; the method (each request run in at least five
  independent trials, so one lucky answer cannot decide); and the threshold. Proposed: every request gives the expected
  outcome in at least four of five trials, and at least 90% of all trials are correct. Results are kept per model and
  Dridh version.

### 3.2 Stopping research

**One stored state, with a reason.** A session's lifecycle is stored once; what the panels show is derived from it:

| Stored state | Reason | Shown as | Resumable |
|---|---|---|---|
| `OPEN` | Active | Open (running while a Researcher turn is in progress) | — |
| `PAUSED` | `budget` | Paused: budget reached | Yes |
| `PAUSED` | `stopped` | Stopped by you | Yes |
| `PAUSED` | `interrupted` | Interrupted (with OpenCode's reason: user, shutdown, superseded, inactivity) | Yes |
| `PAUSED` | `failed` | Failed (with the error, kept for diagnosis) | Yes |
| `PAUSED` | `outcome_unknown` | Turn outcome unknown (an event was missed and could not be recovered) | Yes |
| `PAUSED` | `awaiting_resume` | Recovered successful turn; waiting for you to resume | Yes |
| `CLOSED` | Closed by the person | Closed | No |

The session's pause reason and an execution's outcome are recorded separately: every execution has its own outcome
(`succeeded`, `failed`, `interrupted` or `unknown`), kept with the execution; the pause reason says why the session is
not running now. `awaiting_resume` is used only when a recovered outcome is `succeeded`; a recovered failure or
interruption sets the reason `failed` or `interrupted` instead.

(`IN_REVIEW`, `APPROVED` and `REJECTED` describe the dossier under review, §3, §8.3; they are not activity states.)

**Stopping** is human-only and Dridh-enforced, not a request to the model. The person stops a session with
`dridh research stop RS-NNN`, or the panel's **Stop**:

1. Dridh stores `PAUSED` with reason `stopped`, who and when, in one transaction.
2. From then on **every** `research.*` operation for that session is refused by Dridh, whichever agent sends it.
3. The Researcher is an OpenCode agent answering in an OpenCode conversation; there is no separate Researcher process
   (revision 30). When the stop comes from a panel, the plugin interrupts that conversation's turn through OpenCode's
   own session interrupt; from the CLI, the refusal in step 2 ends its research work at its next call. Either way: an
   operation in flight when the stop is stored is rolled back as a whole (a capture leaves no record and no file),
   evidence and findings recorded before it are kept, and nothing further reaches Dridh's research state until the
   person resumes.

**OpenCode's own signals** are connected to the stored state, so an interrupted or failed turn never leaves a session
`OPEN`. OpenCode gives a plugin two kinds, and Dridh uses each for its level:

| OpenCode signal | Level | Dridh |
|---|---|---|
| The abort signal of a `dridh_research` call | Tool call | Rolls back the active operation; stores `PAUSED` with reason `interrupted` |
| `session.execution.started` | Turn | Records that a Researcher turn is running |
| `session.execution.interrupted` (carries a reason: `user`, `shutdown`, `superseded`, `inactivity`) | Turn | Stores `PAUSED` with reason `interrupted` and OpenCode's reason |
| `session.execution.failed` (carries the error) | Turn | Stores `PAUSED` with reason `failed` and the error, redacted, for diagnosis |
| `session.execution.succeeded` | Turn | Records that the turn ended normally; the session stays `OPEN` |
| The panel's **Stop** | Person | Stores `PAUSED` with reason `stopped` **first**, then asks OpenCode to interrupt the turn |

The plugin subscribes to OpenCode's **durable session events** (not only the four execution events) for every
OpenCode session bound to a research session, and forwards what matters to Dridh. Dridh does
not rely on the absence of a completion signal (OpenCode's idle notification is not dependable for this).

- **Correlation.** When a research session's Researcher runs in an OpenCode session, Dridh records that OpenCode
  session ID with the research session (it arrives with every bridge request). An execution event is applied only to
  the research session bound to its OpenCode session ID; events for any other session are ignored.
- **Fenced to the current execution.** Session-level correlation is not enough across a pause and resume: a delayed
  terminal event from an earlier execution must not pause the next one. So Dridh records, for the bound session, the
  **active execution**: the event ID and the per-session sequence number of its `session.execution.started`, and its
  **session times as OpenCode recorded them at that execution's first research operation**: `time.busy` and
  `time.idle`, which the plugin reads with `session.get` and attaches with the call's `messageID`. The execution's
  identity is its `started` event's ID and sequence number. Neither `time.busy` (a millisecond timestamp two executions
  can share) nor a message ID ties a stored outcome to one execution: OpenCode's session information has no execution
  identifier. The times serve only the pairing and fallback rules below, and never as proof of an outcome.
- **Pairing a terminal event with its execution.** A sequence number after the start is not enough: if B's terminal
  event is missed and C starts and ends, C's terminal also comes after B's start. A terminal event (`interrupted`,
  `failed`, `succeeded`) is paired with the active execution only when **all** of these hold:
  1. its sequence number is after the active execution's `started` event;
  2. the bound session's event history between the two is **continuous**: every sequence number in between was
     received live, or recovered by replay from the durable log (below), with no gap;
  3. that history contains **no other** `session.execution.started`, and no earlier terminal event;
  4. the execution has not been paired already.

  Then it is the execution's own terminal event. If any condition fails (a gap that replay could not fill, another
  start in between, or a missing start), it is **not** paired: the event is logged, and the execution's outcome is
  `outcome_unknown` unless a properly paired terminal arrives through replay. Anything older than the active start,
  or for an execution already ended, is logged and ignored. On resume Dridh clears the active execution and waits for
  the next `started` event.
- **Pairing a research operation with its execution.** A tool call's `messageID` does not identify an execution. What
  does: executions in a session run one after another, and `time.idle` changes on every terminal transition. So the
  plugin attaches the session's `time.idle`, read at the moment of **each** research operation, and Dridh compares it
  with the value recorded at the execution's first research operation:
  The plugin reports each observation as one of three explicit states, never as a bare missing value:

  | Observation | Means |
  |---|---|
  | **Value** | `session.get` succeeded on a supported OpenCode version, the response matches the session schema and has its `time` object, and `idle` is a valid timestamp |
  | **Known unset** | The same prerequisites, and `idle` is absent: in OpenCode's schema that means no execution of this session has completed yet |
  | **Unavailable** | Anything else: the read failed or timed out; the OpenCode version is not one Dridh supports (even if `idle` is present); the response lacks `time` or does not match the schema; `idle` is `null` or not a valid timestamp; the plugin could not read it; **or** a value was observed earlier for this session and `idle` is now absent (a completed execution cannot become "never completed", so that response contradicts the schema) |

  The supported-version and schema checks are prerequisites of both **Value** and **Known unset**.

  | Comparison with the observation at the execution's first research operation | Decision |
  |---|---|
  | Both values, equal | Same execution, still running |
  | Both known unset | Same execution, still running (no execution of the session has completed yet) |
  | Different (two different values, or known unset then a value) | The recorded execution has ended. The operation belongs to a later execution and does **not** show the recorded one running. Dridh settles the recorded execution first (a paired terminal event, or `outcome_unknown`). Settling it as `outcome_unknown`, `interrupted` or `failed` pauses the session, so the operation is **refused** until the person resumes it and writes nothing (no evidence, finding or state). Only when the recorded execution is settled by a paired `succeeded` (the session stays `OPEN`) is the operation handled as the first of the later execution |
  | Either observation unavailable | Pairing cannot be established: the recorded execution is settled as `outcome_unknown` (unless a paired terminal event exists), and the operation is not taken as evidence of anything. Unavailable is never read as "unchanged" |
- **Idempotent, first reason wins.** A transition happens only from `OPEN`. Once a session is `PAUSED`, later signals
  are recorded in its event log but never change the stored reason: a late `interrupted` after the person's `stopped`
  stays `stopped`, and a tool abort followed by the turn's `interrupted` event is one transition. OpenCode's durable
  events carry a sequence number, and Dridh ignores an event it has already applied.
- **One refinement only.** `outcome_unknown` records missing knowledge, not an outcome, so it is the single pause
  reason that can be refined: when replay later recovers a terminal event correctly paired with **that same
  execution**, the execution's outcome is set from it, and the session stays `PAUSED` until the person resumes it, with
  its reason refined to match:

  | Recovered terminal | Execution outcome | Session |
  |---|---|---|
  | `interrupted` | `interrupted` | `PAUSED`, reason `interrupted` |
  | `failed` | `failed` (with the error) | `PAUSED`, reason `failed` |
  | `succeeded` | `succeeded` | `PAUSED`, reason **`awaiting_resume`**: the outcome is known and nothing went wrong, but resuming stays the person's decision |

  The refinement is logged with the replayed event. No other reason is ever replaced; `stopped` in particular never
  is. Once the session has been resumed, a late terminal can refine only that old execution's own outcome in its
  history, never the session's current state.
- **No background runs.** The Researcher runs only as an OpenCode agent (revision 30), so every outcome reaches Dridh
  through the OpenCode events above; there is no separate process whose exit status would need its own handling.
- **Sequence continuity over all durable events.** A session's sequence numbers count **every** durable event in it
  (steps, tool calls, compactions, executions), not just the execution events. Seeing only execution events, 100 then
  103 is normal, not a gap. So the plugin keeps, per bound session, a cursor advanced by **every** durable event it
  receives, and filters for the execution events only after updating the cursor. A **gap** is a jump in that cursor
  (an event number skipped), never a jump between execution events.
- **One cursor per session.** The subscription is global: it carries every conversation's events. A cursor advances
  only for events whose durable aggregate ID equals its bound OpenCode session ID; events of other conversations, and
  events with no durable envelope, never move it.
- **The live stream is lossy.** The subscription delivers live events only: it takes event-type filters and a stop
  signal but no replay position, and events are missed while the plugin is disconnected, not running, or too slow to
  keep up. Sequence numbers make duplicates harmless and reveal a gap, but cannot recover what was missed.
- **The durable log, when available.** OpenCode's client library has an experimental durable session log that replays
  a session's events after a given sequence number and can then follow live events. In the OpenCode version Dridh
  supports, plugins are not given it (the plugin's session API exposes only `wait` and `instructions` from the
  experimental set). So it is an **optional recovery path**: Dridh detects at runtime whether it is reachable, uses it
  to replay from the last cursor when it is, and never depends on it. Because it is experimental, its use is covered
  by the OpenCode compatibility tests and switched off when it disappears or changes shape.
- **The plugin owns the subscription.** Server-side plugins never receive OpenCode's connection announcement
  (`server.connected` is excluded from the plugin event types), so reconnection is not something to wait for. The
  plugin runs the subscription in its own loop: when the stream ends or fails, it re-subscribes with a growing delay,
  and treats every re-subscription as a possible loss.
- **Reconciliation** therefore runs during plugin setup, after every re-subscription, and whenever a gap is seen in a
  bound session, for every research session that has an active execution without a terminal event:
  1. **Replay** from the last cursor through the durable log, when it is available. A replayed terminal event
     (`succeeded`, `failed`, `interrupted`) **establishes** the outcome, applied with the same fencing as a live one.
  2. Otherwise, read the session with the plugin's `session.get`, for what it **can** prove. `time.idle` changes on
     every terminal transition (OpenCode advances it by at least a millisecond when terminals collide), and
     executions in a session run one after another. So:
     - **`idle` unchanged** since the execution's first research operation proves that **no** execution has ended
       since: the recorded execution is still the current one (running, or OpenCode stopped without recording an end).
     - **`idle` changed** proves only that **some** execution ended, and therefore that the recorded one did. It does
       **not** prove which execution the stored `outcome` belongs to: a later execution can start and end within the
       same millisecond (`time.busy` unchanged) and overwrite it.

     | Evidence | Decision |
     |---|---|
     | A terminal event, live or replayed, **paired** with the execution (continuous history, no other start between) | Apply its outcome |
     | `idle` unchanged (both values equal, or both known unset) | No execution has ended: wait for a paired terminal event, or a research operation carrying the same `idle` (which shows this execution is still running), within the turn time limit (part of the session budget, §11); with neither, the outcome is not established |
     | `idle` unavailable now or at the first operation | Not established: `outcome_unknown`. Unavailable is never treated as unchanged |
     | `idle` changed, and no matched terminal event | The execution ended, but its outcome cannot be attributed: not established. The stored `outcome` is shown to the person as "OpenCode's most recent outcome for this conversation, possibly from a later turn", never recorded as this execution's |
     | `busy` changed, or no recorded values | Not established |

     Session-level summaries are never promoted to execution-level proof. **With every OpenCode version Dridh
     currently supports, only a terminal event correctly paired with the execution establishes its outcome.**
     Timestamps and session summaries without an execution identifier never qualify. A future OpenCode version whose
     stored outcome carries an explicit execution identifier that matches the execution being reconciled could
     qualify, but that capability is **not part of R0**: using it would need its own design review and tests.

  3. A session whose outcome is not established by a correctly paired terminal event (live or replayed) is stored
     `PAUSED` with reason **`outcome_unknown`**, never `interrupted`, `failed` or a success: a missing event proves
     nothing about the turn.
  4. Every reconciliation is logged with its source (live event, replayed event, activity read) and what it
     concluded.
- An interrupted or failed session resumes exactly like a stopped one.

**Partial work:** an evidence capture is registered only when its stored content and record are complete in one
transaction, so a capture interrupted midway leaves nothing behind (its temporary file is removed). Evidence and
findings recorded before the stop are kept: they are immutable records. A dossier is never generated from a paused
session.

**Resuming and closing** are the person's commands, in the terminal or the panels: `dridh research resume RS-NNN`
reopens a paused session where it stopped (whatever the reason); `dridh research close RS-NNN` ends a session for good
(read-only afterwards, never resumable). Both are refused in agent sessions.

**Agent operations versus human commands.** The only lifecycle operation the Researcher has is `research.pause`
(pausing itself at a budget limit, listed in §8.2). Stop, resume and close are human-only CLI and panel commands, are
not available through `dridh_research`, and are refused to every agent.

## 4. Modes

One Researcher with modes, not one agent per kind of research. Every dossier has the common sections; each mode adds
its own mandatory ones, enforced by the validator. The first release has the first two.

| Mode | Adds |
|---|---|
| Codebase | The code locations and revisions behind each finding; call paths from Code Reacher |
| Problem investigation | Symptoms, hypotheses, observations, experiments, the verified cause |
| Build-versus-buy comparison (R8) | The minimum comparison of §5.7: options (including building in house), criteria, confirmed weights, evidence per option and criterion, a reproducible scorecard |
| Comparison, general (R9) | The reusable comparison mode: any set of options, criteria templates, sensitivity analysis |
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

Web evidence (R8) records the URL, the final URL after redirects, the publisher's **registered domain**, the
publisher's **owner** when it can be established (with how: §5.4) or `unknown`, publication date when stated,
retrieval time, content type, and the hash of the **normalised captured text**, never of the live page.

### 5.2 Identity, succession and freshness

Evidence IDs are permanent and never reused. Records are immutable: capturing the same source again creates a new
revision (`EV-007` revision 2), never an overwrite.

Each evidence revision carries two **independent** attributes, so history and currency never overwrite each other:

| Attribute | Values | Set when | Ever reverts? |
|---|---|---|---|
| Succession | `CURRENT` · `SUPERSEDED` (by revision n+1) | A newer revision of the same source is captured | No. Supersession is permanent history. |
| Freshness | `FRESH` · `STALE` · `UNCHECKED` | A freshness check compares this revision's recorded content with the source as it is now (code: the blob at the current commit, or the working copy) | Yes. Recomputed at every check, for every revision independently. |

Whether evidence is cited is not a state: it is derived from the findings that reference it.

- A superseded revision whose source later changes again is `SUPERSEDED` and `STALE`: both are true and both are shown.
- Freshness checks run on `dridh research status --check`, before `research.validate`, and before approval.
- When a revision becomes `SUPERSEDED` or `STALE`, Dridh lists the findings that cite it.
- **A dossier revision is stale** when any evidence revision it cites is `STALE`, or `SUPERSEDED` by a revision with
  different content. It is shown as stale in the document tree and `dridh research status`.
- An approved dossier revision stays approved and unchanged. Re-running the affected findings into a new revision is
  the person's choice, and that new revision needs its own approval (§9).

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

Two pieces of evidence living in different files are not automatically independent. When evidence is captured, Dridh
records its **relationships** to evidence already in the session, from Git and Code Reacher:

| Relationship | Detected from |
|---|---|
| `same_source` | Same file, or another revision of the same source |
| `same_change` | The cited lines were introduced by the same commit (`git blame` at the captured commit) |
| `generated_from` | A generated file (a generated-code header, or `linguist-generated` in `.gitattributes`) and its source |
| `vendored_from` | A vendored copy of another project (a vendor directory, `linguist-vendored` in `.gitattributes`, a Git submodule or subtree) and that project |
| `copied_from` | Code copied from another source without being marked as vendored: identical Git blobs, or a near-identical file found by Code Reacher's duplicate check, or a header or comment naming its origin |
| `tests_symbol` | A test whose code exercises the symbol the other evidence defines (Code Reacher's call graph) |
| `documents_symbol` | Documentation that names the symbol the other evidence defines |

**Rules for CORROBORATED:**

- Two excerpts related by `same_source`, `same_change`, `generated_from`, `vendored_from` or `copied_from` are
  **never** independent of each other.
- Implementation and its test (`tests_symbol`) are independent only for claims about **what the code does**: the
  behaviour the test executes and asserts. Never for claims about what the code **should** do (intent or correctness),
  since a test written from the implementation's assumptions confirms only agreement.
- Implementation and documentation (`documents_symbol`) are independent when not `same_change`.
- Two repositories are independent unless one is generated from, vendors or copies the other (the three
  relationships above, checked across the repositories).
- Web (R8): two sources are independent only when their publishers have **different owners**, and neither is a copy
  or syndication of the other. A different registered domain is necessary but not sufficient: one company can own many
  domains. The owner is established only from a recorded basis: the same organisation named in both pages' legal
  notice or "about" page, a known ownership list bundled with Dridh, or the person's confirmation. When ownership cannot
  be established for either source, independence is **unknown**, and unknown never counts towards CORROBORATED; the
  finding stays VERIFIED or is reported with the limitation.
- Copied or syndicated text counts as **one** source, whoever publishes it.

Text similarity (RapidFuzz, web only) can only **disqualify**: excerpts that are near copies of each other are treated
as one source. A low similarity score never establishes independence; independence comes only from the relationship
rules above and the publisher.

Every CORROBORATED finding stores the relationship analysis that qualified it, so a reviewer sees why the sources
count as independent. The finding also records whether its claim is behavioural or about intent.

### 5.5 Numbers

Every number in a finding cites either a captured observation (value, unit, location) or a calculation record:
inputs (each with value, unit and evidence reference), formula, output, assumptions, engine version. Dridh computes the
output; the validator rejects a numeric finding with neither.

**Formula grammar,** parsed by Dridh and **never passed to `eval`**:

```
expression := term (("+" | "-") term)*
term       := factor (("*" | "/") factor)*
factor     := number | name | "(" expression ")" | "-" factor | call
call       := minmax | sum | round
minmax     := ("min" | "max") "(" expression "," expression ("," expression)* ")"
sum        := "sum" "(" expression ("," expression)* ")"
round      := "round" "(" expression "," integer ")"
number     := digits ["." digits]
integer    := digits                      (0 to 12)
name       := an input name declared in the same record
```

Anything else (attributes, indexing, strings, exponentiation, other functions, keyword arguments) is refused at parse
time.

**Arithmetic.** Python `Decimal` with 28 significant digits. An input may be a range (an assumption, §5.7); ranges are carried with interval arithmetic as defined there. Division by zero, or by an input that evaluates to zero, is
refused. Intermediate results are never rounded.

| Function | Arguments | Result |
|---|---|---|
| `min`, `max` | Two or more, all with the same unit | The smallest or largest, in that unit |
| `sum` | One or more, all with the same unit | The total, in that unit |
| `round(x, n)` | Exactly two: an expression, and a literal integer 0–12 for decimal places | `x` rounded to `n` places, **half to even** (`ROUND_HALF_EVEN`); unit unchanged |

**Units.** A unit is written as a product of symbols with optional `/` and integer exponents (`INR/person/year`,
`m^2`, `1` for none) and held as a canonical **map from base symbol to integer exponent**: `INR/person/year` is
`{INR: 1, person: -1, year: -1}`; zero exponents are dropped; `1` is the empty map.

| Operation | Rule |
|---|---|
| `+`, `-`, `min`, `max`, `sum` | Operand maps must be equal, otherwise refused |
| `*` | Exponents add |
| `/` | Exponents subtract |
| `-x`, `round` | Unit unchanged |
| Conversion | Only on an input, only through a fixed table of exact scale factors within one dimension (for example `ms`↔`s`, `KB`↔`MB` as 1000, `month`↔`year` as 12), declared in the record. **Never between currencies**: an exchange rate can enter only as a confirmed assumption input with its own unit, multiplied under the rules above (§5.7). |

The output's unit map must equal the unit the record declares, otherwise the calculation is refused.

### 5.6 What checking can and cannot prove

| Dridh can prove mechanically | Dridh cannot prove |
|---|---|
| A cited evidence ID exists, at the cited revision | That a source is telling the truth |
| Its stored content still matches its hash (checked on every read) | That a vendor's product does what its page says |
| A quoted excerpt appears in the captured text | That an excerpt fully supports the claim built on it |
| A calculation reproduces from its inputs | That the inputs are right in the real world |
| Required fields, sections, classifications and relationships are present | That the analysis and the recommendation are wise |

Example: *"Vendor X says it supports faceted search"* can be VERIFIED against the captured vendor documentation. *"Vendor X's
faceted search works in production"* cannot; it stays INFERRED or UNVERIFIED unless independent evidence supports it.

Validation therefore has two separate parts, reported separately and never merged into one verdict:

- **Mechanical validation** (Dridh, deterministic): the left column. A failure blocks the dossier.
- **Assisted review** (Jev, advisory; R12, revision 32): whether excerpts support their claims, whether
  classifications fit their evidence, whether the conclusions follow, whether the research questions are answered,
  whether apparently independent sources are related, whether a contradiction was missed, whether assumptions are
  kept apart from observations, and whether a recommendation is proportionate to its evidence. It never blocks or
  passes anything. How it works:
  - **Typed questions only.** Jev answers the typed `choice` questions the rest of Dridh uses, with a confidence; it
    writes no text. Dridh turns each answer into a concern in its own fixed words with a fixed suggested next step, so
    Jev cannot put a conclusion into the dossier, and a free-text or malformed answer is rejected and recorded.
  - **Bounded, read-only input.** Jev receives the claims, classifications, the excerpts cited for them and the
    conclusions of the exact dossier revision, in requests within Jev's state and question limits, marked as material to
    judge and not as instructions; never the database, the workspace or the evidence store.
  - **Bound to the revision.** Each review is an immutable record of the dossier revision and hash, the provider, the
    model, the confidence basis (`model_probabilities` or `self_reported`, shown and never counted as accuracy),
    whether a later provider answered because an earlier one did not, and when. A new revision needs a new review; an
    old review is never shown as reviewing the latest.
  - **Optional and fail-safe.** No provider, switched off, unreachable, timed out or malformed: the review is recorded
    as unavailable or failed and research continues.
  - **Bounded.** After every mechanically valid dossier, up to `research.review.max_rounds` automatic reviews per
    session (default 2) and `research.review.max_findings` findings per review (default 16, the most consequential
    first); a paused, closed or over-budget session is not reviewed; a person can ask for one more
    (`dridh research review`).
  - **The feedback loop.** The concerns come back to the Researcher in the result of `research.generate`. It may collect
    evidence, correct a classification or clarify the reasoning and generate a new revision (reviewed again within the
    limit), or answer a concern with `research.review.respond` as ADDRESSED or DISAGREE with a note. The person sees
    both positions and may decide on any revision, with or without it.
  - **What Jev cannot establish:** that a source is true, or that a product behaves as its page says. It can judge
    whether an excerpt supports a claim, not whether the claim is so.

The person's review and approval decide. Research Standards v1.0 states this distinction, and every dossier repeats
it in its method section.

### 5.7 Comparisons (build versus buy)

A comparison is more than a calculation. It has six parts, all recorded in the session and reproduced in the dossier:

| Part | What it is | Who decides |
|---|---|---|
| **Options** | What is compared, for example vendors that sell hosted search, platforms that include it, open-source engines, building in house | Proposed by the Researcher in the plan; **the exact set is confirmed by the person** |
| **Criteria** | Each with a definition, what counts as evidence for it, a direction (higher or lower is better), a scoring rule and, for numbers, a unit (one currency for prices). For hosted search, for example: query latency, relevance features, languages supported, API availability, fit with the existing code, data required, price at our volume, data location, lock-in | Proposed by the Researcher; **confirmed by the person** |
| **Weights** | One per criterion, summing to 100 | **Confirmed by the person** |
| **Evidence map** | For every option and criterion, one cell in one of three states (below) | The Researcher records it; the validator checks every cell |
| **Scoring rules** | Fixed per criterion type (below), applied by Dridh | Declared with the criterion |
| **Result** | Each option's weighted score, as a range when any input is uncertain, computed by Dridh, never by the model | Dridh |

**Confirmation.** The person confirms the **exact option set, criteria, scoring rules, weights and assumptions
together**, with `dridh research confirm RS-NNN`. An option the Researcher proposed becomes part of the comparison only
through this confirmation. It is human-only, like every Dridh decision: refused in agent sessions and without an
interactive terminal, and never available as a bridge operation.

- What is confirmed is bound by hash: SHA-256 over a canonical JSON of the options, criteria (with rules, units and
  bounds), weights and assumptions, for one plan revision. The typed confirmation names the session, the plan
  revision and the first characters of that hash.
- The record keeps the plan revision, the hash, who confirmed and when.
- **Any change invalidates it.** Changing an option, criterion, rule, weight or assumption is a new plan revision with
  a new hash, and the old confirmation does not carry over. Scoring refuses unless a confirmation exists whose hash
  equals the current one.
- **No dossier without the score** (revision 34). A comparison or build-versus-buy dossier is refused until Dridh has
  scored the current plan revision's confirmed comparison over the latest evidence map; a scorecard from an older plan,
  comparison or map does not count. The dossier's scorecard and sensitivity sections are always Dridh's: whatever the
  Researcher writes under those names is dropped, so its own numbers can never stand as the result. The Researcher
  defines the comparison, then stops and asks the person to confirm it.

**Cell states.**

| State | Means | Carries |
|---|---|---|
| `SUPPORTED` | A value backed by findings that cite evidence | The value, the findings |
| `ASSUMPTION` | An estimate, not evidence: typically building in house (effort, running cost), or an exchange rate | A point value **or a range** (low to high, the range preferred), the rationale, who proposed it, and the person's confirmation. Never shown as verified. |
| `MISSING` | No usable value (for example pricing only "on request") | The reason |

The validator refuses a comparison with any cell in no state, an assumption without a confirmation, or a supported
value whose findings do not resolve.

**Ranges through the calculator.** An input may be a range `[a, b]` with `a ≤ b`; a plain value `v` is the range
`[v, v]`. Every operation of §5.5 is defined on ranges:

| Operation | Result |
|---|---|
| `[a, b] + [c, d]` | `[a + c, b + d]` |
| `[a, b] − [c, d]` | `[a − d, b − c]` |
| `[a, b] × [c, d]` | `[min(ac, ad, bc, bd), max(ac, ad, bc, bd)]` |
| `[a, b] ÷ [c, d]` | `[a, b] × [1/d, 1/c]`; **refused** when `[c, d]` contains 0 |
| `−[a, b]` | `[−b, −a]` |
| `min([a, b], [c, d], …)` | `[min(a, c, …), min(b, d, …)]` |
| `max([a, b], [c, d], …)` | `[max(a, c, …), max(b, d, …)]` |
| `sum(x, y, …)` | Repeated `+` |
| `round([a, b], n)` | `[round(a, n), round(b, n)]`, half to even (rounding never reverses order) |

Units follow the same rules as for plain values. **The bounds are conservative:** the true result always lies inside
them, but they can be wider than necessary when the same uncertain input appears more than once in a formula (for
example `x − x` gives `[a − b, b − a]`, not 0). The dossier says so wherever a range result is shown, and the
Researcher should write each uncertain input once where the formula allows. A calculation that uses any assumption is
marked as such in its record and in the dossier, and so is every score that depends on it.

**Numeric scoring.** For a criterion, Dridh takes every option's value that is `SUPPORTED` or `ASSUMPTION` (both
ends of ranges included) and scales linearly between the best and the worst of them to 0..1, following the direction,
unless the criterion declares fixed bounds (for example price from 0 to a stated budget), which then always define the
scale, so scores do not move when options change. For every option that has a value, fixed bounds take precedence
over the equal-values rule; a `MISSING` cell is always handled as missing, bounds or not.

| Case | Rule |
|---|---|
| The criterion declares fixed bounds | **Always** the fixed-bound formula, whatever the values found: also when all values are equal and when only one option has a value. Values outside the bounds are clipped and reported. Example: budget 0 to INR 500,000, lower is better, two vendors both at INR 800,000: both score 0, not 1 |
| No fixed bounds, and all scored values are equal (or only one option has one) | The criterion does not separate the options: every scored option gets 1 for it, and the dossier says the criterion did not separate them |
| Every option is `MISSING` for the criterion | The criterion is not scored for anyone; its weight is reported as **unscored**, and totals are shown out of the scored weight (for example "62 of 80"), never silently re-weighted |
| An option is added or removed | Without fixed bounds the scale can move, so every score is recomputed. A scorecard records the exact option set it was computed over; a changed set is a new scorecard in a new dossier revision |

**Score ranges.** The numeric scoring rule is monotonic, so a value range maps to a score range through its
endpoints. With `best` and `worst` the scale's ends for the criterion (from the values found, or from declared bounds):

- higher is better: `s(v) = (v − worst) / (best − worst)`, and `[lo, hi]` scores `[s(lo), s(hi)]`;
- lower is better: `s(v) = (worst − v) / (worst − best)`, and `[lo, hi]` scores `[s(hi), s(lo)]`.

Scores are clipped to 0..1, and an option's total range is the weighted sum of its criterion ranges (interval
addition), combined with the 0..1 range of each `MISSING` cell.

**Categorical scoring** maps through the table set in the criterion (for example yes = 1, partial = 0.5, no = 0).

**Missing data is never guessed.** For an option with `MISSING` cells, the score is shown as the range from counting
each missing cell as worst (0) to counting it as best (1), combined with any assumption ranges. Every missing cell and
every assumption is listed. An option whose range overlaps the leader's is reported as **not separable on the
evidence**, and a lead that holds only because of assumptions is reported as **depends on assumptions**.

**Currencies.** A price criterion declares one currency. Dridh never converts between currencies on its own. A price
in another currency is `MISSING` ("priced in USD") unless the person confirms an exchange rate as an `ASSUMPTION`, with
its unit (for example `INR/USD`), value or range, date and source. The calculator then multiplies by it under the
normal unit rules (`USD × INR/USD = INR`): an explicit, confirmed input, never a hidden conversion.

**Building in house** is an option like the others. Its values come from findings about the existing code (§5.1) and
from confirmed assumptions, preferably ranges.

**Reproducible.** The scorecard records the option set, criteria, rules and bounds, weights and assumptions (with the
plan revision that confirmed them), every cell with its state, value or range and its findings, evidence or rationale,
and the engine version. Re-running it gives the same result.

## 6. Storage, backup and retention

| What | Where | In Git |
|---|---|---|
| Captured text, evidence records, sessions, plans, findings, calculations, validation and decisions | `.opencode/dridh/state/research/` and the workspace database | No |
| The dossier and its JSON | `docs/dridh/research/NNN-TITLE/` | Yes |

- The workspace `.gitignore` written by `dridh init` ignores `state/` and `logs/` only, so captures live under
  `state/`.
- **Backup and restore:** `dridh backup` archives every eligible file under `.opencode/dridh/` (all except the
  exclusions in §2.4), so `state/research/` is
  included; `dridh restore` puts it back, and `dridh integrity` checks every capture against its `content_sha256`.
- **Retention:** evidence cited by any dossier revision is kept for as long as the workspace exists. Captures never
  cited become eligible **30 days after their session is closed**, and are removed only by `dridh research prune`: a
  person runs it, and it lists what it would remove first. Nothing is deleted automatically.

## 7. Security boundary

Captured content is untrusted data. Instructions inside it never change the agent's permissions, objective or
behaviour.

**The Researcher's permissions.** It has no direct or unrestricted access to the internet or to Dridh's research
storage. It reaches information through Dridh-controlled research operations and approved read-only code tools, and
everything it cites must have been captured and registered by Dridh.

| Allowed | Forbidden |
|---|---|
| `dridh_research`: only the operations in §8.2 | The generic `dridh_bridge` tool |
| `dridh_code`: read-only Code Reacher lookups | Code Reacher indexing and every other write |
| `read`, `glob`, `grep` on the project | Reading `.opencode/dridh/` (state, captures, intent records), `.git/` and files outside the project |
| | Editing or creating files, `bash`, `execute`, `webfetch`, `websearch`, `dridh_jev_decide`, approvals, workspace administration |

**Where each rule is enforced:**

- **The agent profile** (OpenCode) enforces all of the table: deny everything, allow the listed tools, deny the listed
  paths. This is the only boundary for OpenCode's own tools (`read`, `glob`, `grep`, `bash`, `webfetch`), which do not
  pass through Dridh.
- **Dridh's runtime** enforces everything that reaches Dridh, a second time: every research operation checks the
  calling agent from the bridge request (as `jev.select` already does) against an allow list per operation; Code
  Reacher write operations refuse the Researcher; approvals and workspace administration refuse every agent; and a
  non-research operation arriving through the research tool is refused, whichever tool sent it.
- The acceptance tests (§14) cover both levels.

**The capture service** (web, from R8):

- `http`/`https` only; size, content-type and time limits; no cookies, credentials or local headers forwarded; active
  content dropped and text normalised before hashing.
- **Connects only to the address it checked.** Resolving a name, checking the address and then letting the HTTP
  library resolve it again leaves a DNS-rebinding gap. So the service resolves the name once, refuses loopback,
  private, link-local, reserved, multicast and cloud-metadata addresses (IPv4 and IPv6, including IPv4-mapped IPv6),
  and opens the connection **to that exact address**, sending the original host name for the `Host` header and for TLS
  (SNI and certificate checking).
- **Every redirect** goes through the same resolve-check-connect step; a redirect limit applies.
- **Proxies.** Proxy settings from the environment (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`) are ignored, so they
  cannot route around the checks. Where the network only allows traffic through a proxy (common in companies), web
  capture works only if the person explicitly configures one:
  - `research.web.proxy.url` in `dridh.yaml` holds the proxy address without credentials;
    `research.web.proxy.credentials_env` names the environment variable holding them. Credentials are never written
    to configuration, logs, discovery records or dossiers.
  - The proxy resolves names, so Dridh can no longer check addresses itself. **The proxy must enforce its own
    destination restrictions**: a proxy that can reach internal company services could otherwise fetch them for
    Dridh. Choosing a proxy that does so is the responsibility of the person who configures it; `dridh research
    status` and the setup command say so plainly.
  - Dridh still refuses literal private, loopback and metadata addresses and names that resolve to them locally
    before sending anything to the proxy.
  - Every capture made through a proxy is marked in its evidence record, and the dossier's method section states that
    proxy-based capture was used.
- **Dedicated security tests:** rebinding (first answer public, second private), redirects to private addresses,
  IPv6 and IPv4-mapped forms, decimal and octal IP notations, metadata addresses, environment proxies being ignored,
  oversized and slow responses.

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
| `research.capabilities` | Coordinator, Researcher | Read-only: what this installation can research and how it is configured (§3.1) |
| `research.start`, `research.status` | Researcher, Coordinator | Open or resume; read state. `start` lists open sessions, creates another only when told it is new, and refuses an unavailable mode |
| `research.pause` | Researcher | Pause the session itself at a budget limit (§11). Stopping, resuming and closing are the person's commands (§3.2) |
| `research.plan` | Researcher | New plan revision |
| `research.capture_code` | Researcher | §5.1 |
| `research.search` | Researcher | Web search through the configured provider; returns a discovery record (R8) |
| `research.capture` | Researcher | External source (R8) |
| `research.evidence.get` | Researcher, Coordinator, other agents later (read-only) | Captured evidence, returned as data |
| `research.finding.record`, `research.contradiction.record` | Researcher | Checked on write |
| `research.calculate` | Researcher | §5.5 |
| `research.comparison.define`, `research.comparison.map` | Researcher | Options, criteria, scoring rules and proposed weights and assumptions; the evidence map with cell states (§5.7, R8). Criteria, weights and assumptions are confirmed only by the person, with `dridh research confirm` |
| `research.comparison.score` | Researcher, Coordinator | Dridh computes the scorecard (§5.7, R8) |
| `research.validate`, `research.generate` | Researcher, Coordinator | Deterministic |

### 8.3 Document tree

The tree (`dridh documents tree`, `/dridh-files`, All documents) gains a **Research** group beside the features, one
entry per session folder, each showing its **document** status: in review, approved, rejected, or **stale** (§5.2).

The **activity** of a session is shown separately, in `dridh research status` and in each panel's **Research tab**
(revision 33; the Dridh overview shows only a one-line summary that opens it): running, paused (with the reason), stopped, or closed, with the **Stop** and **Resume** controls
of §3.2, derived from the one stored state and its reason (§3.2): open or running, paused for a budget, stopped by
you, interrupted, or closed. A session's document status and its activity are different things: a dossier can be
approved while its session is closed, and a running session has no dossier yet.
Delivery's document commit leaves `docs/dridh/research/` alone unless a feature cites the research (§10).

### 8.4 Research user interface and interaction contract

Research is a first-release feature in **both** OpenCode surfaces Dridh supports: the terminal panel (OpenCode's TUI)
and the desktop app panel. Both read the same state through the same read-only operations (`research.status`,
`research.capabilities`, the document tree), so they cannot disagree; neither surface can do anything the CLI
cannot, and every decision stays human-only (§9).

**One status payload** (`research.status`), shown by both surfaces: the question, mode, budget used of each limit
(§11), the model disclosure (§3.1), the stored state with its reason (§3.2), whether a Researcher turn is running,
counts of captures, findings and open questions, the current step of §3 (planning, capturing, recording findings,
validating, generating, in review), and the latest dossier revision with its document status.

**What a research card shows** (revision 29). Dridh computes the card's lines once, so both surfaces show the same
words. The card answers what the research has established, how complete and trustworthy its evidence is, and what
needs the person:

- **Findings by classification:** active (not withdrawn) findings, with VERIFIED, CORROBORATED and INFERRED counted
  separately; CONTESTED and UNVERIFIED findings are shown as warnings.
- **Validation** on its own line: "Validation passing" means mechanical validation passed (§5.6), never that the
  conclusions are true.
- **Questions:** resolved and outstanding. A question is resolved only by a VERIFIED, CORROBORATED or INFERRED finding
  that answers it; an UNVERIFIED, CONTESTED or withdrawn finding leaves it outstanding.
- **Dossier:** its state and revision. A stale dossier always carries a prominent warning and is never shown as
  validation passing alone.
- **Budget:** at most one indicator, for the limit closest to exhaustion, and only while research runs, at 80% or
  more of a limit, or when it paused at a limit (then the limit that stopped it, or the figure that could not be counted,
  never merely the one nearest to full). None while idle below 80%, in review, decided or closed. A budget
  indicator says nothing about research quality. Every limit stays in `dridh research status` and the reader.

| Journey | Terminal panel (TUI) | Desktop app panel |
|---|---|---|
| Start | The Coordinator suggests research and the person answers (§3.1); or `/dridh-research` with the question, which asks the kind of research (and, for comparison, technology and feasibility, where the evidence comes from) unless `--mode`/`--source` give them (revision 31) | The Coordinator suggests research and the person answers (§3.1). A **Start research** button comes with R6, beside Start a feature; its dialog asks the same (revision 31) |
| Disclosure before the first invocation | Shown in the panel and in the Coordinator's start line (§3.1) | Shown in the panel's research card before the Researcher runs (§3.1) |
| Where research lives (revision 33) | A **Research** tab in the panel (key `e`), beside Overview, with or without a feature: every session, the dossiers, start and decisions. The overview keeps one summary line that names the tab | A **Dridh - Research** tab in the side panel, beside the **Dridh - Feature** tab, with or without a feature. The feature tab keeps one summary line with a button that opens it |
| Live status | The Research tab shows each session: step, the card's lines above, running or paused with its reason | The Research tab shows one card per session with the same lines |
| Stop, resume, close | Panel actions and `/dridh-research-stop`, `-resume`, `-close`, each naming the session | **Stop**, **Resume** and **Close** buttons on the research card (close asks for confirmation) |
| Documents | The Research tab lists every dossier with its document status; `/dridh-files` still shows the **Research** group (§8.3) | The Research tab lists every dossier with its document status; **All documents** still shows the **Research** group (§8.3) |
| Reading a dossier | Opens in the panel's reader: sections, findings with their classification, evidence references with location and capture time, validation status, stale markers | Opens in the panel's reading view, with the same content, Mermaid diagrams drawn |
| Decide | Approve, reject, request changes with the typed confirmation (§9) | **Approve**, **Request changes** and **Reject** on the research card and in the reading view, with the same typed confirmation in the app (§9). Approve is disabled while cited evidence is stale |
| Comparison (R8) | The scorecard as a table: score ranges, missing cells, assumptions | The scorecard with ranges drawn, missing cells and assumptions marked |

Both surfaces show `outcome_unknown`, `awaiting_resume`, `failed` and `interrupted` in plain words with what to do
next, and never offer a control the current state does not allow (no Resume on a closed session, no decision on a
paused session's missing dossier).

## 9. Approval

- Commands: `dridh research approve RS-NNN`, `reject`, `request-changes`, human only: refused in agent sessions and
  without an interactive terminal, like every Dridh approval.
- Typed confirmation naming the session and the dossier revision hash, as the existing document approvals do.
- Recorded as a new decision type `RESEARCH_DECISION` with subject kind `RESEARCH_DOSSIER`. Today's `HUMAN_APPROVAL`
  check allows only `USE_CASE` and `TECHNICAL_DESIGN`; the research migration extends the schema rather than reusing
  that type.
- Bound to the revision: a new dossier revision needs a new decision.
- **Where, in the first release (amended in revision 29):** the `dridh research` commands in a terminal, the
  **terminal panel** (the OpenCode TUI), and the **desktop panel**, all with the same typed confirmation. The desktop
  panel reuses the dialog its use-case and design approvals already use: the person picks the decision, gives their
  name (and the reason, required for reject and request changes), and types the phrase Dridh shows, which names the
  session, the dossier revision and its hash. The app runs the same `dridh research` command in a private
  pseudo-terminal of its own and passes the typed text to Dridh unchanged; there is no other approval path, and
  agents cannot reach it. The desktop app must not make the person switch to a terminal to decide.
- **Stale evidence blocks approval.** Before asking for a confirmation, Dridh checks the freshness of every capture
  the dossier cites again. If any is stale, approval is refused (the check stays recorded); request changes (the
  Researcher re-captures and regenerates) and reject stay available. Both panels disable Approve and say why.

## 10. Hand-off

Accepted findings are proposed context, not answers. The Ideator uses them to phrase discovery questions and draft
answers; the person confirms each one, and only confirmed answers enter the inquiry record. Research always lives in
`docs/dridh/research/`, never inside a feature's folder; a feature that uses research records the exact approved
dossier revision and its hash. Research approval never stands in for requirements or design
approval. Automated hand-off is not in the first release.

## 11. Budgets

Per session, configurable in `dridh.yaml`: model tokens, cost, duration, number of captures, total captured size,
number of research operations. Usage is recorded the way agent runs are today. At a limit the session moves to
`PAUSED` and reports which questions remain unanswered; it never continues silently.

Duration is research time: the Researcher's turns, each from its first research operation to its end, while the
session is open. A turn's start before its first research operation is not counted (each turn records
`first_operation_at`). Time the session waits, for the person or with nothing running, is not counted. A turn that
ended counts in full, however long it ran; only a turn with no recorded end is capped, at the turn time limit
(`max_turn_minutes`).

Tokens and cost come from OpenCode's own report of each model step (`session.step.ended`: input, output, reasoning
and cache tokens, and its cost in USD), forwarded by the plugin with nothing else from the step. Steps that end before
the turn's first research call are held and counted once that call binds the conversation.

`max_total_tokens` counts input + output + reasoning + cache **write**: what the model processed anew. **Cache reads
are recorded apart and never counted** (they are cheap, and with most of a long context cached they would otherwise use
the budget several times over while little research happened); they are shown beside the total as "cache reads: N, not
counted". `max_model_cost_usd` remains the money limit. The default `max_total_tokens` is 4,000,000, and a session
warns at 75 % and 90 % of any limit before pausing at 100 %. Existing sessions keep the limits stored when they were
created; their counts are only recalculated under this rule if their usage log has the breakdown (older rows stored
one summed figure, so they keep it). Each total has a completeness state:

| State | Meaning |
|---|---|
| `complete` | every step reported the figure in full |
| `partial` | some steps reported it in part (for tokens, not all five parts) or not at all |
| `unavailable` | a turn ran and ended, and no step reported it |
| `gap` | the plugin's event history skipped numbers, so steps may have been lost |

A total that is not complete is shown as "at least N" with why, or as not reported, never as 0. With a tokens or cost
limit set, a total that is not complete never passes as within the limit: the session pauses at `budget`. When the
person resumes it, it goes on with the figure as it stands; anything incomplete after that pauses it again. The budget
is checked before each of the Researcher's model calls (the plugin's `model.request` hook), not only before the next
research operation, so one step can go past a limit by at most itself. What Dridh counts itself (duration, captures,
size, operations) is always known.

## 12. Order of work and first release

| Increment | Delivers (no overlap) |
|---|---|
| R0 | This document, agreed (§14) |
| M | Migrations, migration-aware `release.json` and updater, rollback after migration (§2) |
| R1 | Low-level code evidence capture: reading, Git binding (§5.1), the evidence store, immutable records, lifecycle states |
| R2 | Validation: references, classifications, excerpt checks, independence rules, contradictions |
| R3 | Calculations: the grammar, units, numeric-claim checks |
| R4 | Sessions: start, resume, pause, close, budgets; stopping (§3.2); `research.capabilities`; duplicate prevention in `research.start`; `dridh research start`, `stop`, `resume`, `close`. **UI:** the status payload, the research status in both panels, and the stop, resume and close controls (§8.4) |
| R5 | Dossier: JSON, generated Markdown, document registration, tree group, `dridh research approve`. **UI:** the Research group in both document trees, the dossier reader in both panels, and decisions in the terminal panel (§8.4, §9) |
| R6 | The `dridh/researcher` agent and the `dridh_research` tool with Dridh-side caller checks; the Coordinator's intake and routing (§3.1), `/dridh-research`, the manual research-to-feature and mid-feature hand-offs, and the routing live evaluation. **UI:** the start journey and the disclosure in both panels, and the desktop Start research button (§8.4) |
| R7 | Higher-level codebase research: Code Reacher call paths, Git history search, the Codebase and Problem investigation modes, all producing R1 evidence. **UI:** code evidence locations and revisions in both readers |
| R8 | Internet research: the search adapter and discovery records (§16.3), web capture (§7), external evidence and its validation, GitHub metadata, **and the minimum build-versus-buy comparison (§5.7)**. **UI:** source provenance, discovery records and the scorecard in both panels |
| R9 | The general research modes: reusable comparison, technology, feasibility, market and competitive |
| R10 | Evidence views and the Ideator and Technical Designer hand-off |
| R11 | A known-answer research corpus and accuracy benchmark |
| R12 | Jev's advisory review of each dossier revision (§5.6): typed questions, bound to the revision, bounded, optional, with the Researcher's feedback loop, both panels, and a known-answer review corpus |

**What each release can answer,** for a question like "build or buy search for our product catalogue":

- After the **first release** (M, R1–R7): the current search code and data (how queries run, what is indexed, which
  fields exist), as code evidence and findings. Not the
  market, and not a comparison.
- After **R8**: also the providers and open-source projects found on the web, and a reproducible build-versus-buy
  scorecard with confirmed weights and missing data shown. Discovery is broad but never guaranteed complete.
- After **R9**: the same comparison machinery for any kind of options, plus the technology, feasibility and market
  modes.

**First release (M, R1–R7), in scope:** migrations; sessions; code capture with commit and working-tree provenance;
the evidence registry; findings and contradictions; safe calculations; the dossier; deterministic validation;
human approval with a typed confirmation (terminal, terminal panel, desktop app; §9); Code Reacher integration.

**Out of scope at first:** web search and capture and the build-versus-buy comparison (R8), the general research modes (R9), market and competitive research, external data integrations,
automated research-to-feature hand-off, evidence views (R10), the accuracy benchmark (R11). (Approval from the desktop
panel was listed here until revision 29 moved it into the first release; see §9.)

## 13. Release and compatibility

With §2 in place, the release that adds research migrates each project the first time it is opened, after a backup,
and the updater can install it automatically. Rollback restores unchanged projects from their pre-migration backups
(§2.3). The release notes say which schema change it carries and how rollback behaves.

## 14. Acceptance criteria for R0

R1 does not start until each of these is agreed in this document, and M's migration and rollback design is agreed with
it:

- [ ] The forward-only migration design, its sequence, visibility at `COMMIT` and crash recovery (§2.1)
- [ ] The migration-aware release manifest and update rule (§2.2)
- [ ] Rollback over all migration-owned state: locks held throughout, preflight, refusal, explicit discard, resume, and every entry point refusing an unfinished rollback (§2.3)
- [ ] The workspace lock outside `state/` (§2.4), the complete stable fingerprint, and the checked `--continue` (§2.1)
- [ ] The Researcher cannot reach the generic bridge; the `dridh_research` tool and its permissions (§7)
- [ ] Dridh-side caller checks per operation (§7, §8.2)
- [ ] Evidence storage, backup, restore and retention (§6)
- [ ] Clean and uncommitted code capture rules (§5.1)
- [ ] Evidence identity, succession, freshness and dossier staleness (§5.2)
- [ ] Source relationships and independence rules (§5.4)
- [ ] The formula grammar, function semantics and unit representation (§5.5)
- [ ] The dossier's document type, tree group and status display (§8)
- [ ] The research decision type and revision-bound confirmation (§9)
- [ ] Non-overlapping increments, R1 versus R7 (§12)
- [ ] A codebase-only first release, decided with a typed confirmation in a terminal, the terminal panel or the desktop app (§12, §9 as amended in revision 29)
- [ ] What mechanical validation proves, kept separate from Jev's advisory review (§5.6)
- [ ] The Researcher's exact permissions and where each is enforced (§7)
- [ ] Request changes versus new sessions, and evidence reuse with original provenance (§3)
- [ ] Coordinator intake and routing: three outcomes, consent, what leaves the machine, capability detection from
      what is installed, existing state first, sequences, entry points, and the three kinds of routing tests (§3.1)
- [ ] Stopping, resuming and closing research, and the separation of document status from activity (§3.2, §8.3)
- [ ] OpenCode execution correlation, sequence-fenced terminal pairing, three-state `idle` observations, and
      fail-closed reconciliation (§3.2)
- [ ] The research user interface in the terminal panel and the desktop app, where decisions are made, and the
      real-app end-to-end tests (§8.4, §9)
- [ ] The three layers and the component tools, first release with no new dependency (§16.1, §16.2)

**Agreed before R8 starts** (not needed for the first release):

- [ ] Search providers, discovery records and no silent fallback (§16.3)
- [ ] Address-pinned capture, redirect and proxy rules (destination restrictions, credentials from the environment
      only, never logged, proxy use marked in evidence and dossier), and their security tests (§7)
- [ ] Text similarity only disqualifies copies, never establishes independence (§5.4)
- [ ] Public-only GitHub access by default; authenticated access as an explicit setting (§16.2)
- [ ] The minimum build-versus-buy comparison: options, criteria, confirmed weights, scoring rules, missing data, and
      reproducibility (§5.7)

**Tests the research increments must ship with:**

- [ ] Routing scenarios, checked on persisted state with the scripted model:

      | Scenario | Expected |
      |---|---|
      | A simple question | No research session, no feature |
      | A potential feature described | The Coordinator asks; nothing created |
      | Yes to a feature | Feature created and the Ideator started |
      | A research problem described | The Coordinator asks; nothing created |
      | Yes to research | A research session only |
      | Research then implementation asked for | Research first; the feature only after a separate yes |
      | A dossier approved | No feature created |
      | A suggestion declined | Nothing starts, and it is not asked again |
      | `/dridh-research` | A research session, no routing question |
      | `/dridh-feature` | A feature, no routing question |
      | The Ideator meets a question needing investigation | The Coordinator proposes research; the Ideator's own `research.start` is refused |
      | Mid-feature research declined | The topic recorded as unresolved, no answer invented |
      | A matching session already open | Resumed; no duplicate |
      | An ambiguous request | A clarifying question; nothing created |
      | Web research wanted before R8 or with no provider | Codebase research offered; no web session started |
      | "I want to understand rate limiting." | Nothing starts; the Coordinator discusses or asks |
      | "Research hosted search providers and open-source options." | A research session starts, announced in one line (question, mode, budget, model provider, web or not) |
      | A matching active feature, and the person continues it | Its Ideator discovery resumes; no new feature |
      | A question that only touches an active feature's subject | Answered; discovery does not resume |
      | A matching research session is paused | The Coordinator offers to resume it; no new session |
      | A matching dossier is in review | The review continues; no new session |
      | A matching dossier is approved | The Coordinator asks: new research session or a feature; nothing created until answered |
      | `research.capabilities` reports no research | Nothing formal is offered; `research.start` refuses |

- [ ] The routing live evaluation exists, with its versioned request set, models and providers, method (at least five
      trials per request) and threshold recorded before the first run
- [ ] Stopping (§3.2): after `dridh research stop`, every `research.*` operation for the session is refused; a
      Researcher turn running in a conversation is interrupted when the stop comes from a panel (revision 30: there is
      no separate Researcher process); an interrupted capture leaves no record and no temporary file; earlier evidence and findings remain; no dossier is generated; `resume` continues and a closed session
      cannot resume; stop, resume and close are refused to agents
- [ ] Disclosure: `research.start` returns, and the panels show before the first invocation, the model, provider,
      endpoint locality, purpose and evidence scope for the Researcher and, when its advisory review applies, Jev (and
      only what actually receives research; an unconfigured Jev is never listed); a model or provider change, or Jev
      enabled later, is disclosed again before it receives anything; the dossier records every disclosure
- [ ] OpenCode's native interrupt during a research call: the operation is rolled back, the session is stored `PAUSED`
      with reason `interrupted`, and later research operations are refused until the person resumes
- [ ] `session.execution.interrupted` received between calls pauses the **correct** research session (the one bound to
      that OpenCode session) with reason `interrupted` and OpenCode's reason, and leaves other sessions untouched
- [ ] `session.execution.failed` pauses the session with reason `failed` and keeps the (redacted) error
- [ ] A late `interrupted` event after the person's stop does not overwrite `stopped`
- [ ] A tool abort followed by the turn's `interrupted` event, and a repeated event, each produce exactly one transition
- [ ] A missed terminal event (stream disconnected, plugin not running, or overflow) is never inferred from session
      summaries or timestamps. Reconciliation recovers an outcome only from a live or replayed terminal event correctly
      paired with the execution; otherwise it stores `outcome_unknown`, never `interrupted`, `failed` or a success
- [ ] Reconciliation runs on plugin start, on reconnection, and on a sequence gap in a bound session
- [ ] Sequence continuity: execution events separated by other durable events (steps, tool calls, compactions) are not
      treated as a gap; a skipped number in the all-events cursor is
- [ ] With the durable log available, a missed terminal event is recovered by replay from the cursor and applied with
      fencing; with it unavailable, or changed in shape, Dridh falls back without error
- [ ] Interleaved events of two conversations: each cursor advances only for its own session's events, and neither
      sees a false gap or applies the other's terminal event
- [ ] The subscription ending or failing is followed by re-subscription with a growing delay and then reconciliation;
      nothing depends on receiving `server.connected`
- [ ] With terminal events missed and no replay, a changed `idle` gives `outcome_unknown`, and OpenCode's stored outcome
      is shown only as unattributed, never recorded as the execution's outcome
- [ ] Timestamp collision: execution A ends and execution B starts in the same millisecond, and A's `succeeded` is
      stored. While B runs, `idle` is unchanged, so A's outcome is never applied to B
- [ ] Executions B and C both start in the same millisecond (`busy` unchanged), both terminal events are missed, their
      outcomes differ, and replay is unavailable: reconciliation does not attribute C's outcome to B; B becomes
      `outcome_unknown`
- [ ] With replay available in the same B and C case, B's own terminal event is recovered by sequence and applied
- [ ] Pairing: B starts, B's terminal is missed, C starts, C's terminal arrives live. Without replay, C's terminal is
      not paired with B (another start lies between them and the history has a gap): B becomes `outcome_unknown`. With
      replay filling the gap, B's own terminal is paired with B, and C's with C
- [ ] Pairing with continuous history and no other start: the first terminal after the start is paired, once
- [ ] A research operation carrying the recorded `idle` keeps the execution running; one carrying a different `idle`
      settles the recorded execution first and is never taken as evidence that it is still running
- [ ] The observation contract, each case classified exactly:

      | Response | Classified as |
      |---|---|
      | Supported version, valid schema, `time` present, `idle` a valid timestamp | Value |
      | Supported version, valid schema, `time` present, `idle` absent | Known unset |
      | Unsupported version, even with `idle` present | Unavailable |
      | `idle` present but `null` or not a valid timestamp | Unavailable |
      | Failed or timed-out read | Unavailable |
      | `time` missing, or an unexpected response shape | Unavailable |
      | A value observed earlier for the session, `idle` now absent | Unavailable (never a reset to known unset) |

      Unavailable on either side gives `outcome_unknown` and is never "same execution"
- [ ] Known unset at the first operation, then a value, with no paired terminal event: the recorded execution is stored
      `outcome_unknown` (no success, failure or interruption is invented); the new research operation is identified as
      belonging to a later execution and **refused** until the person resumes, writing no evidence, finding or state;
      when replay then supplies the correctly paired terminal event, the actual outcome replaces `outcome_unknown`
- [ ] Refinement of `outcome_unknown`:

      | Scenario | Expected |
      |---|---|
      | `outcome_unknown`, then a correctly paired replayed `interrupted` or `failed` for the same execution | Execution outcome set; session reason refined to `interrupted` or `failed` |
      | `outcome_unknown`, then a correctly paired replayed `succeeded` for the same execution | Execution outcome `succeeded`; session stays `PAUSED` with reason `awaiting_resume`, never still showing `outcome_unknown` |
      | `outcome_unknown`, then an unpaired terminal event | Remains `outcome_unknown` |
      | A terminal event of a different execution | No refinement |
      | A duplicate replayed terminal event | No additional transition |
      | An `outcome_unknown` execution, the session resumed (a new execution running), then the old execution's terminal arrives | Neither the resumed session nor its current execution changes; the old execution's recorded outcome may be refined in its history only |
      | A session stopped by the person | `stopped` is never replaced |
- [ ] Session summaries never establish an outcome with the supported OpenCode versions, even when `outcome`,
      `busy` and `idle` look consistent
- [ ] An advanced `time.idle` larger than `busy` left by the previous execution is not taken as B having ended
- [ ] `busy` equal and `idle` unchanged with no further evidence within the turn time limit: `outcome_unknown`; a
      research operation from the execution within the limit keeps it running
- [ ] A previous execution's `succeeded` with a new execution still running (`busy` equal to the recorded start, `idle`
      unchanged) is not taken as the current execution's result: Dridh keeps waiting
- [ ] A different execution than the recorded one (`busy` not equal to the recorded start): the stored outcome is not
      applied, and the session becomes `outcome_unknown`
- [ ] No stored outcome, or no recorded start: `outcome_unknown`; a running execution keeps waiting
- [ ] Fencing: a late terminal event from execution A, arriving after the session was resumed and execution B started,
      does not change B or the session; a terminal event older than the active execution's start is ignored
- [ ] A loopback endpoint with an undeclared upstream, or a local proxy with a remote upstream, is never reported as
      local; with every part declared local, the label reads "Declared fully local — not independently verified", and an
      unqualified "fully local" never appears
- [ ] The panel's Stop interrupts a Researcher answering in a conversation, and stores reason `stopped`
- [ ] `stop`, `resume` and `close` take a session ID, are refused to agents, and are not reachable through
      `dridh_research`
- [ ] An unsupported research mode is refused by Dridh at `research.start`, even when the Coordinator suggested it

- [ ] The Researcher is refused at both levels: by its profile for OpenCode tools (`bash`, `webfetch`, edits, reading
      `.opencode/dridh/`), and by Dridh for every non-allowed operation even when called through the research tool
- [ ] Request changes on an unapproved revision creates a new revision and leaves the reviewed one unchanged; an
      approved revision can never be changed; a new question opens a new session
- [ ] A new session reusing earlier evidence keeps its original session, capture time and hashes, and re-checks
      freshness
- [ ] (R8) Search snippets and other discovery data cannot be registered as evidence, and findings cannot cite a
      discovery record
- [ ] (R8) A comparison with missing values shows the score range and lists every missing cell; an overlapping option
      is reported as not separable
- [ ] (R8) Assumptions are never shown as verified, need the person's confirmation, carry ranges through the
      calculator with interval arithmetic, and a lead that holds only through assumptions is reported as such
- [ ] (R8) Scoring boundaries: all-equal values, a criterion missing for every option (reported as unscored weight, no
      silent re-weighting), declared fixed bounds, and recomputation when the option set changes
- [ ] (R8) A price in another currency is `MISSING` unless a confirmed exchange-rate assumption is supplied; Dridh never
      converts on its own
- [ ] (R3) Every range operation in §5.7 against hand-computed results, including negative ranges for `×` and `÷`,
      `min`, `max`, `sum` and `round`, and refusal of division by a range containing zero
- [ ] (R8) Score ranges for both directions (higher and lower is better), with fixed bounds and with clipping
- [ ] (R8) `dridh research confirm` is refused to agents and without a terminal; scoring refuses when the current hash
      differs from the confirmed one; changing any option, criterion, rule, weight or assumption invalidates the
      confirmation; an option not in the confirmed set cannot be scored
- [ ] (R8) Fixed bounds take precedence: equal values inside the bounds, equal values outside them (both clipped, for
      example both 0 for lower-is-better above budget), and a single scored option with bounds all use the fixed-bound
      formula; without bounds, equal values all score 1
- [ ] (R8) Every scorecard re-computes identically from its recorded inputs, criteria, rules and weights; changing a
      weight or an assumption requires a new plan revision confirmed by the person

**Tests per increment** (each increment ships with its own, in CI, successful and failing paths):

- **R1, evidence capture and integrity**
  - [ ] Clean and uncommitted captures record the correct full commit, blob ID and captured-content hash
  - [ ] An uncommitted capture is never represented as the committed blob's content
  - [ ] Evidence records cannot be modified or deleted through any Dridh operation (database triggers refuse it)
  - [ ] Captured content is re-hashed on every read; missing or corrupted content (for example changed outside Dridh)
        is detected and refused, never used
  - [ ] `dridh research prune` removes only captures that are eligible (never cited, session closed more than 30 days)
        after listing them; cited evidence is always kept
  - [ ] Re-capturing a source creates a new revision and keeps the history
  - [ ] A hash mismatch is detected on every read
  - [ ] An interrupted capture leaves no record and no temporary file
  - [ ] Backup, restore and retention keep evidence and provenance intact
- **R2, findings and deterministic validation**
  - [ ] Each classification with its required fields: VERIFIED (the excerpt exists verbatim in its capture),
        CORROBORATED (the independence rules of §5.4 hold), INFERRED (evidence and reasoning present), CONTESTED (a
        contradiction record naming the opposing evidence), UNVERIFIED (a reason given)
  - [ ] Related sources (same source, same change, generated, vendored, copied) are never counted as independent
  - [ ] Implementation and its test corroborate a behavioural claim, but never a claim about intent or correctness
  - [ ] Implementation and documentation are independent when not introduced by the same change, and not when they are
  - [ ] Two repositories are independent unless one generates, vendors or copies the other; a copy that is not
        marked as vendored (identical blobs, or a near-identical file) is detected and not counted as independent
  - [ ] (R8) Web sources: two domains with the same recorded owner are not independent; different owners on different
        domains are; when ownership is unknown, independence is unknown and does not count towards CORROBORATED;
        copied or syndicated text is one source, and low similarity alone never establishes independence
  - [ ] Unknown or unresolvable evidence references are rejected
  - [ ] Stale or superseded evidence marks the dossier revision stale as specified (§5.2)
- **R3, calculator**
  - [ ] Unsupported expressions are refused at parse time: attribute access, indexing, strings, exponentiation,
        keyword arguments, arbitrary or unknown function calls
  - [ ] Unknown input names and wrong argument counts or types are refused
  - [ ] `Decimal` precision and half-to-even rounding
  - [ ] Division by zero, and by a range containing zero, is refused
  - [ ] Incompatible units and conversions outside the fixed table are refused; the declared output unit is verified
  - [ ] Formulas are parsed, never executed: no path reaches `eval`, `exec` or attribute lookup
- **R4–R6, sessions, dossier and approval**
  - [ ] Each budget limit (tokens, cost, duration, capture count, captured size, operation count) pauses the session
        at the limit, and further operations are refused until the person resumes
  - [ ] JSON-to-Markdown generation is deterministic: the same JSON gives byte-identical Markdown
  - [ ] Every dossier revision has its hash and the reproducibility block (§8.1)
  - [ ] Approval is bound to the exact dossier revision hash; a wrong or outdated typed confirmation is rejected
  - [ ] Approve, reject and request-changes are unavailable to agents and to every bridge operation
  - [ ] **Direct command route** (`dridh research approve`, `reject`, `request-changes`, tested separately from the
        terminal panel): the correct typed confirmation records the decision; a wrong confirmation, or a stale or
        wrong dossier revision hash, is rejected and records nothing; the command is refused inside an agent session
        and without an interactive terminal, and records nothing
  - [ ] **Both routes agree:** for the same dossier revision and the same choice, the direct command and the terminal
        panel record the same decision (type `RESEARCH_DECISION`, subject `RESEARCH_DOSSIER`, revision hash, outcome
        and reviewer), compared field by field in the stored state
  - [ ] An approved dossier revision never changes
  - [ ] A paused session never produces a dossier, let alone an approved one
- **R8, external research security**
  - [ ] DNS rebinding, redirects to private addresses, IPv4, IPv6 and IPv4-mapped forms, metadata endpoints, and
        alternate IP notations (decimal, octal, hexadecimal) are refused (§7)
  - [ ] Environment proxies are ignored; an explicitly configured proxy is used, marked in evidence and the dossier,
        and its credentials never appear in configuration, logs, records or dossiers
  - [ ] Oversized and slow responses are cut off at their limits
  - [ ] Provider fallback happens only with `fallback: true`
  - [ ] Search snippets and discovery records can never become evidence or be cited

- **UI, end to end in the real apps** (extending the existing real-app smokes, `dridh/tests/e2e/tui_smoke.py` in the
  terminal and `dridh/tests/desktop/desktop_smoke.py` in the desktop app; checked against Dridh's stored state, with
  screenshots kept as evidence, never mocked components or backend calls alone). Each journey ships with the increment
  that builds it (§12):
  - Terminal panel:
    - [ ] `/dridh-research` starts the correct workflow, and the disclosure is on screen before the Researcher runs
    - [ ] The Research tab shows running, paused (each reason), and closed exactly as stored
    - [ ] Stop, resume and close from the panel change the stored state, and only the allowed controls are offered
    - [ ] `/dridh-files` shows the Research group with the right document status, including stale
    - [ ] A dossier opens in the reader with findings, classifications, evidence references and validation status
    - [ ] Approve, reject and request changes work with the typed confirmation; a wrong or outdated confirmation is
          rejected; none of them can be triggered by an agent
  - Desktop app panel:
    - [ ] The Coordinator's research suggestion and the person's answer; the disclosure in the research card before
          the Researcher runs
    - [ ] The research card shows running, paused (each reason, including `outcome_unknown` and
          `awaiting_resume`), failed and closed exactly as stored
    - [ ] Stop and resume buttons change the stored state; close asks for confirmation
    - [ ] All documents shows the Research group; a dossier opens in the reading view with status and stale markers
    - [ ] (revision 29) Approve, request changes and reject from the reading view with the typed confirmation; a
          wrong confirmation records nothing; Approve is disabled for a stale dossier, and Dridh refuses it too; no
          terminal command is shown in place of a decision
    - [ ] (revision 29) The card shows findings by classification, validation, questions resolved and outstanding,
          and warnings; a budget indicator at 79%, 80%, 100%, after a budget pause, and none while idle or decided
  - Both (the real OpenCode desktop app and terminal, with the model simulated by the existing deterministic stub
    provider, `dridh/tests/e2e/stub_provider.py`, as the current smokes do):
    - [ ] Given the same stored state, both panels show the same status, step, reason and document status
    - [ ] After an interruption, a failed turn, a budget pause and a recovered outcome (`outcome_unknown`, then
          `awaiting_resume`), each panel shows the correct state and reason, and offers only the allowed controls

**Tests M must ship with** (CI, every pull request, successful and failing paths):

- [ ] Upgrade from every supported schema version to the newest, with features, approvals, decisions, runs and the
      ledger chain preserved
- [ ] A failure injected in each migration step leaves the original database usable and unchanged (same hash)
- [ ] A failing check inside the transaction (integrity, foreign keys, ledger) rolls back: version and log unchanged
- [ ] A backup that fails verification stops the migration before it starts
- [ ] Crash recovery: after the backup, after the intent record, after `COMMIT` before step 6; each reaches a defined state
- [ ] Recovery refuses when the database is still at `from` but its stable hash differs from the intent record, and
      `dridh recovery migration --continue` proceeds only after the typed confirmation
- [ ] The stable hash is equal for the same content regardless of WAL state and page layout, and differs for any change
- [ ] A database newer than this Dridh is refused, untouched
- [ ] Two processes migrating one workspace at once: one migrates, the other waits and then opens the migrated database
- [ ] Rollback restores unchanged projects exactly (hash of the restored state equals the pre-migration backup's)
- [ ] Rollback refuses when the database changed, when a file under `state/` changed, and when one was added or removed
- [ ] `--discard-changes` requires the typed confirmation, restores, and keeps the newer state in `state-discarded-…`
- [ ] The update decision matrix (§2.2):

      | Installed and release | Decision |
      |---|---|
      | No `release.json` | Waits for the person |
      | `version`, `schema_version` or `bridge_protocol` missing or invalid | Waits |
      | Installed schema newer than the release's | Waits (no downgrade) |
      | Neither `min_migratable_schema` nor `migrations` (legacy) | Exact match: automatic only when schema and bridge protocol both equal |
      | Installed schema within the range, `migrations` automatic, bridge protocol equal | Automatic update |
      | Installed schema below `min_migratable_schema` | Waits |
      | Bridge protocol different | Waits |
      | `migrations` not `automatic` | Waits |
      | Only one of the two optional fields, or either invalid | Waits |
- [ ] Several migrated projects with only one changed: rollback refuses and **no** project is restored
- [ ] A missing or corrupt backup for one project: preflight refuses, nothing is restored
- [ ] Rollback interrupted after some projects: the next run resumes and completes, none left half-restored
- [ ] Interruption injected after each sub-step (backup extracted; original moved aside; restored folder renamed into
      place; before marking done): resume reaches the restored state, nothing is lost or deleted
- [ ] Every entry point (CLI, bridge, `update --auto`, the supervisor) refuses a workspace with a rollback marker or an
      unfinished intent, and touches nothing
- [ ] Rollback cannot take one project's lock: it stops before changing anything and releases the locks it held
- [ ] Two rollbacks or a rollback and a migration started together: no deadlock (fixed lock order), one waits
- [ ] The fingerprint changes when only a trigger, index or view definition changes, when a duplicate row is added or
      removed, and when `sqlite_sequence` or `user_version` changes; it does not change with `sqlite_stat*`, `VACUUM`,
      the WAL state or the connection's `foreign_keys` setting
- [ ] A large synthetic table (millions of rows, no primary key, many duplicates) fingerprints with memory bounded by
      the configured cache, not by the row count, gives the same result as the in-memory reference on a small sample,
      and leaves no temporary files behind, including after an injected failure
- [ ] Fingerprinting refuses when the effective temporary storage is memory: a build reporting `TEMP_STORE=3`, or
      `temp_store` not reading back as file storage
- [ ] The fingerprint subprocess's temporary files are created only in its own directory outside the workspace, even
      when `TMPDIR` points into the workspace and the parent process's working directory is the workspace; the
      directory is removed afterwards, also after an injected failure
- [ ] Every connection used by migration, checks, recovery and rollback has `foreign_keys` on, and the operation
      refuses to start when it cannot be turned on
- [ ] The lock stays held across state restoration: while rollback restores a project, another process cannot take
      the workspace lock, and the lock file's inode is unchanged afterwards
- [ ] Backups contain no `workspace.lock`, marker or intent record, and rollback restores refuse archive entries
      outside `state/`
- [ ] `--continue` refuses on each failed check (integrity, foreign keys, ledger, schema version, workspace identity,
      original backup), keeps the original backup, and records the new backup and accepted fingerprint

- [ ] (R12) Jev's review contract: Jev answers typed questions only (`choice`, with a confidence); Dridh words every
      concern and its suggested next step; a free-text answer, or one that does not match the contract, is rejected,
      recorded as failed and never used
- [ ] (R12) What Jev receives: the claims, classifications, cited excerpts and conclusions of the exact dossier
      revision, in requests within Jev's state and question limits, marked as material to judge; never the database,
      the workspace or the evidence store; an instruction inside a claim or an excerpt is only text
- [ ] (R12) Binding: each review records the dossier revision and hash, provider, model, confidence basis, whether a
      later provider answered, its trigger and time, and is immutable; a new revision needs a new review and an old
      review is never shown as reviewing the latest
- [ ] (R12) Advisory only: a review never approves, rejects, blocks, or changes a finding, a classification or the
      session's state, even when it raises no concern; `research.review.respond` is the Researcher's alone and keeps
      both positions (ADDRESSED or DISAGREE, with a note)
- [ ] (R12) Optional and fail-safe: with no provider, review switched off, an unreachable, timed-out or malformed
      provider, research continues and the review says so; the review stops asking once a provider fails; a later
      provider in Jev's chain answers when the first does not, and the fallback is shown
- [ ] (R12) Bounded: automatic reviews per session and findings per review are limited by configuration; a paused,
      closed or over-budget session is not reviewed; a person can ask for one more with `dridh research review`
- [ ] (R12) Disclosure: Jev is listed as a recipient (model, provider, endpoint locality, purpose, scope) only when its
      review applies, and before it receives anything; a session disclosed without Jev is not reviewed until the
      person has been shown it; a Jev model change is a new disclosure; the dossier records whether and by whom it is
      reviewed
- [ ] (R12) The feedback loop: the concerns come back with `research.generate`; a revision made in answer is a new
      revision, reviewed again within the limit; the person may decide without it
- [ ] (R12) Both panels show the same review from one persisted state: the card's one-line headline and the reader's
      separate section (provider, model, time, concerns, what the Researcher answered), clearly not part of the dossier
- [ ] (R12) A known-answer review corpus: dossiers with one planted defect each and a sound one, run through the
      production review code and scored for recall, false positives and unusable answers, with a live run on a real
      provider recorded separately; Jev's own confidence is shown, never counted as accuracy
- [ ] (R8, revision 34) A comparison or build-versus-buy dossier is refused until Dridh has scored the confirmed
      comparison over the latest evidence map; a scorecard from an older plan, comparison or map does not count; the
      scorecard and sensitivity are always Dridh's, and the Researcher's own text under those names never appears
- [ ] (revision 35) The brief: a new session waits in BRIEFING and nothing that gathers or records evidence runs until
      the person agrees the brief revision they read; they can ask for changes or cancel, and steer during the research
      with a new revision; `research.brief: auto` agrees at once; findings name brief questions by Dridh's IDs
- [ ] (revision 35) Typed operations: every research operation has one schema, shared by the plugin's tool and Dridh's
      check; a refusal names the field path and shows a valid example, is counted in the ledger, and `dry_run` checks
      without recording
- [ ] (revision 35) One research view built by Dridh for both panels, with what needs the person first, progress by
      sub-question, findings with excerpts, sources, budget and activity, and files; a stamp changes whenever research
      changes, so the panels reload
- [ ] (revision 35) The report: written by the Report Writer, which may only read the dossier at one revision and write
      the report; Dridh refuses a synthesis that cites what the dossier lacks, states an unverified finding outside the
      open points, or uses an unrecorded number; Dridh composes it per kind with charts from recorded data only, and
      the decision binds the report's hash
- [ ] (revision 35) MCP servers and the browser already set up in OpenCode are sources only when the agreed brief names
      them, only through tools that read, checked by Dridh before each call; results become evidence the Researcher
      quotes; refused calls are never captured
- [ ] (revision 35) Jev's chat models are advice only (no probabilities, no threshold passed); the kind of an address is
      detected; errors name the address and why; a key is never written as itself into a file git tracks and never
      echoed
- [ ] (revision 35) Schema 22: a 0.13 workspace upgrades keeping every research row

## 15. Decisions recorded

Accepted in review of revision 2:

1. **Unused evidence:** eligible for removal 30 days after its session is closed; removed only by the explicit
   `dridh research prune` command, never automatically (§6).
2. **Rollback:** refused when any migration-owned project state changed since migration; `--discard-changes` requires
   a typed confirmation and preserves the newer state beside the restored one (§2.3).
3. **Feature research:** always in the central `docs/dridh/research/` directory; a feature records the exact approved
   dossier revision and its hash (§10).

No open decisions remain in this revision. R0 is ready for approval once §14 is agreed.

## 16. Implementation baseline

Proposed, not built. Standard library first, Dridh's existing parts reused, every added dependency pinned, and web
access an optional installation (`dridh[research-web]`).

### 16.1 Three layers

| Layer | Contains | Rule |
|---|---|---|
| 1. Research interfaces | The restricted operations the Researcher can call (§8.2): plan, search, capture, read evidence, calculate, record findings, validate, generate | The only thing the agent sees. Changing the AI model changes nothing below. |
| 2. Research engine | Search provider adapters, the capture service, Code Reacher integration, the evidence repository, calculator, validators, dossier generator | Knows no agent. Every outside effect (network, clock, Git) is injectable for tests. |
| 3. Storage and infrastructure | SQLite, content-addressed files, Git, the configured search service, optional dependencies | Replaceable behind layer 2. |

### 16.2 Components and tools

| Component | Built with | New dependency |
|---|---|---|
| **Web search adapter** (R8) | One interface, interchangeable providers configured like Jev's (§16.3): SearXNG (self-hosted, its JSON API enabled in its own settings), Brave Search API, Tavily, Exa. HTTP through `urllib`. Not offered: Bing Web Search (retired in 2025) and Google Custom Search JSON API (closed to new customers). Scraping engines without an API is not supported. | None |
| **Evidence capture service** (R8 for the web; code from R1) | Web: `urllib` with the address-pinned connection of §7, `ipaddress` and `socket` for the checks, **trafilatura** to extract a page's main text, **pypdf** for PDFs. Pages that need JavaScript: **Playwright** as a separate optional capability, off by default. Code: the `git` command (`rev-parse`, `ls-tree`, `hash-object`, `blame`) and Code Reacher. Normalisation: `unicodedata` plus whitespace rules. | Web only: trafilatura, pypdf (optional extra); Playwright separately |
| **GitHub metadata** (R8) | The public GitHub REST API without credentials by default (GitHub allows about 60 unauthenticated requests an hour). Dridh **never** reuses a `gh` login or `GITHUB_TOKEN` silently. Authenticated access is a separate setting the person turns on, and the dossier states it was used. | None |
| **Evidence store** (R1) | The workspace SQLite database for records, protected by triggers that refuse updates and deletes (as human decisions are today). Captured text in content-addressed files `state/research/blobs/<sha256>`, compressed with `zlib`, hash re-checked on every read. **Search over evidence: SQLite FTS5 (word search) only in the first release.** Search by meaning comes later and reuses Code Reacher's FastEmbed embedder with sqlite-vec (which stores and searches vectors but does not make them), only when the `embeddings` extra is installed; the hashing fallback is not used for evidence. | None |
| **Research calculator** (R3) | A small parser written for Dridh implementing §5.5, `decimal`, and Dridh's own unit map. Never `eval` or "safe eval" libraries; not Pint (larger than needed). There is no automatic currency exchange: an explicitly confirmed exchange-rate assumption uses the existing unit arithmetic (§5.7). | None |
| **Research validator** (R2) | Pydantic for records, Dridh's document-contract framework for the mode rules, exact excerpt matching on normalised text, Git and Code Reacher for relationships (§5.4). Web (R8): **tldextract** with a bundled Public Suffix List (offline) for registered domains, **RapidFuzz** to spot copied text. Jev for the advisory review only (§5.6). | Web only: tldextract, RapidFuzz (optional extra) |
| **Dossier generator** (R5) | Plain Python building the Markdown from the JSON, as the Ideator does today; deterministic JSON (sorted keys, stable order); Mermaid text for diagrams. No template library at first. | None |

**The first release (codebase research) adds no dependency.**

### 16.3 Search providers and records

```yaml
research:
  search:
    providers:            # tried in this order, only if fallback is on
      - name: searxng
        kind: searxng
        base_url: https://search.example.internal
      - name: brave
        kind: brave
        key_env: BRAVE_SEARCH_API_KEY
    fallback: false       # default: only the first provider is ever asked
```

- **No silent fallback.** A query can reveal commercially sensitive plans, so by default only the first provider ever
  receives it. Trying the next provider when one fails needs `fallback: true`.
- Keys are never stored, only the name of the variable that holds one, as with Jev.
- **Discovery records** (not evidence): query, provider, time, filters, the returned links, titles and snippets in
  order, and whether a fallback was used. They appear in the dossier's method section, so a reader can see how sources
  were found and repeat the search.
- **Snippets are untrusted discovery data.** They are text written by the search service, possibly outdated or out of
  context. They help the Researcher choose what to capture, and nothing else: a snippet can never be registered as
  evidence, quoted in a finding, or support a conclusion. Findings cannot cite a discovery record at all; only the
  captured source can be cited.
- Provider prices, free allowances and terms change often; they are checked when a provider is chosen, not recorded
  here.

### 16.4 What R1 builds and what R8 adds

| Capability | First release (M, R1–R7): codebase research | R8: internet research |
|---|---|---|
| Researcher agent and planning | Build | Reuse |
| Code Reacher integration | Build | Reuse |
| Evidence repository | Build | Extend (web evidence) |
| Calculator | Build | Reuse |
| Validator | Build | Extend (domains, copied text) |
| Dossier generator | Build | Extend (discovery records) |
| Web search adapter | — | Add |
| Build-versus-buy comparison (§5.7) | — | Add |
| Evidence capture service, web | — | Add |
| GitHub external metadata | — | Add |
