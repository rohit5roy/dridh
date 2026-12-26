# Migrations, rollback and the workspace lock

How a project's database moves to a newer Dridh, what makes an update safe, how a rollback puts the state back, and the lock that
keeps all of it apart. The updater itself is in [Updates](UPDATES.md).

## 1. Migrations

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
| 1. Lock | Take the workspace lock (§4) exclusively, so no other Dridh process uses the workspace and two OpenCode windows never migrate the same database | Nothing changed |
| 2. Back up | The existing backup routine (`dridh backup`): an SQLite online snapshot plus every eligible file under `.opencode/dridh/` (all except the exclusions in §4: the lock file, rollback markers and intent records), written atomically. It refuses destinations inside the workspace, so pre-migration backups go to `$XDG_DATA_HOME/dridh/backups/<workspace-id>/pre-migration-20-to-21-<time>.zip` (default `~/.local/share/dridh/…`). | No backup, no migration; the database is untouched |
| 3. Verify the backup | Re-open the archive: the snapshot passes `integrity_check`, reports the source schema version, its ledger chain verifies, and the archive's file list and hashes match what was written | The migration does not start; the bad archive is removed |
| 4. Intent record | Write `state/migration-intent.json` atomically: from, to, backup path and hash, and the database's **stable hash** (below) before migration | Recovery (below) finds no intent, or an intent whose database still has its recorded hash |
| 5. Migrate and check, in one transaction | `BEGIN IMMEDIATE`; every step; then inside the same transaction `PRAGMA integrity_check`, `PRAGMA foreign_key_check` and the ledger chain verification; then the new `schema_version` in `meta` and the `schema_migration` log row (from, to, Dridh version, time, backup path); then `COMMIT` | Any failure rolls back: the version and log row were never visible, the database is exactly as before |
| 6. Finish | Record the post-migration snapshot (§3), then delete the intent record | Recovery completes these steps |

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

The same fingerprint is used in the intent record, crash recovery and the rollback manifest (§3).

**Crash recovery,** run whenever Dridh opens a workspace that has an intent record, before anything else reads or
writes it (the workspace lock, §4, keeps other processes waiting):

| Found | Meaning | Action |
|---|---|---|
| Version `from`, stable hash equals the recorded one | The commit never happened, and nothing touched the database | It is the original: delete the intent and migrate afresh (a new backup is taken) |
| Version `from`, stable hash differs | The database changed after the intent was written, which a correct run cannot produce | **Refuse to open.** Keep the intent, name the verified backup, and explain the two ways on: `dridh restore` the backup, or `dridh recovery migration --continue` (below) |
| Version `to`, integrity, foreign-key and ledger checks pass | The commit happened; step 6 did not finish | Complete step 6 |
| Anything else (another version, or a failed check) | Not a state a migration can produce | Refuse to open; name the verified backup and `dridh restore` |

**`dridh recovery migration --continue`** accepts the changed database as the new starting point, only after every
check passes:

1. Take the workspace lock exclusively (§4).
2. Check the current database: `integrity_check`, `foreign_key_check`, the ledger hash chain, schema version equal to
   the intent's `from`, and workspace identity (the database's workspace ID equals the workspace descriptor's).
3. Verify the original backup named in the intent (§1 step 3). It is **kept**, never replaced or deleted.
4. Show what is being accepted: the workspace, the database path, the recorded and current fingerprints, the time of
   the last change, and the original backup. The typed confirmation names this database and states that its current
   contents become the migration's starting point.
5. Take a **new** backup of the current database and verify it.
6. Update the intent record atomically: the accepted fingerprint, the new backup, the original backup, who confirmed
   and when, and the reason `continue_after_changed_hash`. The `schema_migration` row written by the migration carries
   both backups, so the decision stays auditable.
7. Restart the migration from step 4 of the sequence with the new record.

Any failed check stops it, changes nothing and says which check failed.

**Tested:** a fixture database for every supported source version migrated to the newest, plus failure
injection at every step above, in CI on every pull request.

## 2. What a release says, and when an update is safe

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

## 3. Rollback after a migration

Once a project's database is migrated, the older Dridh cannot open it, so `dridh update rollback` has to put the
pre-migration state back, and must never do that over work done since. One update can migrate several projects (a
feature can span repositories), so rollback treats them as one unit.

**Post-migration snapshot.** At step 6 of §1 Dridh records, per migrated project, a manifest: the database's stable
hash (§1) and the SHA-256 of every file under `.opencode/dridh/state/`, including `state/research/`, except locks,
logs and the intent record. The updater keeps the list of projects this Dridh version migrated, with their manifests
and backup paths.

**Locks first.** Rollback takes the workspace lock (§4) of **every** affected project exclusively, in a fixed order
(sorted by the workspace's canonical path, so two processes can never deadlock), and **holds all of them** through
preflight, restoration and the reinstall of the previous Dridh version. If any lock cannot be taken within a short
timeout, rollback releases the ones it holds and stops: nothing has changed, and it names the project in use.
Checking that a lock is free is not enough, since another process could start right after the check.

**Phase 1: preflight. Nothing is changed.** With every lock held, for every project:

1. Recompute the manifest and compare it with the recorded one: unchanged, or the exact files and database that
   changed, appeared or disappeared.
2. Verify the pre-migration backup as in §1 step 3.
3. Check there is room to extract the backup beside the state folder.

Rollback is allowed only when **every** project is unchanged and **every** backup verifies (or, with
`--discard-changes`, when every backup verifies). Otherwise it releases the locks, refuses and reports every project's
result. Nothing has been touched.

**Phase 2: restore,** still holding every lock:

1. Write the rollback intent record in the updater's state (`<OpenCode config>/dridh/rollback-intent.json`): the
   projects, their backups and the order. Write a **rollback marker** in each affected workspace
   (`.opencode/dridh/ROLLBACK-IN-PROGRESS`, outside `state/`).
2. Per project, each sub-step recorded in the intent before the next one starts:
   a. Extract the backup into a temporary folder beside `state/`, and verify it (§1 step 3).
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

## 4. The workspace lock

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
