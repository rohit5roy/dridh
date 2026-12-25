# Updates

> **Breaking change (0.19):** Dridh now needs **OpenCode 2.6 or later**. The Electron desktop panel (OpenCode 2.5 and
> older) was removed; the native desktop panel (`rune/`) is the desktop one. `dridh install`, the plugin's startup,
> `dridh health` and `dridh doctor` refuse an older OpenCode with "Update OpenCode to 2.6 or later".


Dridh keeps itself up to date. An update that cannot break anything installs by itself, including one that upgrades
your projects' database (after a verified backup); one that would stop your current projects from opening waits for
you.

## What happens

| When | What Dridh does |
|---|---|
| OpenCode starts with Dridh | The plugin starts `dridh update --auto` in the background (detached, silent; it never delays the session). |
| The last check was within a day | Nothing. |
| No newer stable release | Records the check. Release candidates are never installed automatically. |
| A newer release that opens the same projects, or upgrades them itself | Installs it, without asking, once no Dridh work is running on this computer. Each project's database is upgraded the first time the new version opens it ([Migrations](#project-database-upgrades)). |
| A newer release that cannot open your current projects | Installs nothing. `dridh health` and the panels say so once; you run `dridh update` when your work is done. |
| Dridh work is running (a run, an agent turn, a bridge call) | Waits up to five minutes; if it is still running, tries again at the next OpenCode start. |
| Offline | Nothing. |

The new version is used by the `dridh` command at once. An open OpenCode notices that Dridh's files changed and loads the new
plugin and terminal panel within seconds; if a panel still looks old, type `/reload` or restart OpenCode.

## How a release says whether it is safe

Each release publishes `release.json` beside its files, written by the released wheel itself during the release
workflow:

```json
{"version": "0.14.0", "schema_version": 21, "bridge_protocol": 1, "min_migratable_schema": 20, "migrations": "automatic"}
```

`schema_version` is the project database version a release writes; `bridge_protocol` is what the OpenCode plugin and
the `dridh` command speak. Both, and `version`, are required. `min_migratable_schema` and `migrations` come **together
or not at all**: a release with them upgrades project databases from `min_migratable_schema` up to its own version.

| `release.json` | Decision |
|---|---|
| Missing (a release published before it existed) | Waits for you |
| `version`, `schema_version` or `bridge_protocol` missing or invalid | Waits |
| Older database version than this install writes | Waits: Dridh never downgrades a project |
| Neither optional field (an older release) | Automatic only when `schema_version` and `bridge_protocol` both equal this install's |
| Both optional fields, this install's database version within `min_migratable_schema`..`schema_version`, `migrations` is `automatic`, same bridge protocol | Automatic |
| Both optional fields, but one of those conditions fails | Waits |
| Only one optional field, or either invalid | Waits: the upgrade description is incomplete |

## Project database upgrades

A newer Dridh that opens a project with an older database upgrades it the first time, and nothing else changes:

1. It takes the project's lock (`.opencode/dridh/workspace.lock`) exclusively, so no other Dridh process uses the
   project meanwhile; ordinary Dridh processes hold it shared.
2. It backs up the project outside it, to `~/.local/share/dridh/backups/<workspace-id>/pre-migration-<from>-to-<to>-<time>.zip`
   (`$XDG_DATA_HOME` when set), and verifies the backup: the database passes its integrity checks and its ledger
   chain verifies, and every file matches the hash recorded when it was written.
3. It writes `state/migration-intent.json` with the database's stable fingerprint (its logical content, never the file
   bytes).
4. In one transaction it upgrades the database and checks it (`integrity_check`, `foreign_key_check`, the ledger
   chain); the new version and a `schema_migration` log row become visible only when every check passed.
5. It records the upgraded project's snapshot for rollback, then removes the intent record.

A crash at any point has a defined outcome: before the commit the database is untouched and the next open upgrades
it afresh; after it, the next open finishes step 5. If the database changed after the intent was written, which a
correct run cannot produce, Dridh refuses to open it and names two ways on: `dridh restore` the backup, or
`dridh recovery migration --continue`, which accepts the database as it is now after every check passes and a typed
confirmation, and keeps the original backup.

A database newer than this Dridh, or older than the oldest version it upgrades, is refused untouched.

## How it installs

Exactly as a person would: Dridh downloads that release's own `install.sh` and runs it with `--release vX.Y.Z
--no-glow --config-dir <your OpenCode configuration>` (and `--no-embeddings` when this install has no FastEmbed). The
script checks the wheel and the embedding model against their checksums and refreshes Dridh's files in OpenCode,
backing up anything it changes. The output goes to `dridh/update.log` in the OpenCode configuration. Afterwards Dridh
checks that `dridh --version` reports the new version.

Then, where Dridh's own SearXNG was set up (web search, [Research](RESEARCH-USE.md#web-research-setup)), the new
`dridh searxng install` runs in the background to prepare the new release's pinned SearXNG: the image in Docker, or a
native install beside the old one (each pinned version has its own Python environment, so a running SearXNG is never
changed underneath; older ones are removed once none runs). The first web search after an update does not wait for it,
and a SearXNG still running from before keeps answering until it idles out. Its output goes to
`~/.local/share/dridh/searxng/after-update.log`. Where SearXNG was never set up (`install.sh --no-searxng`), nothing is
done. The update passes `--no-searxng` to the release's `install.sh` so it is not prepared twice.

Only installs made by the install command update themselves (their uv tool environment holds `uv-receipt.toml`). A
checkout or development install is left alone. One updater runs at a time (a lock in the OpenCode configuration), so
several OpenCode windows starting together do not collide.

## Commands

| Command | What it does |
|---|---|
| `dridh update` | Check now and install the newest release. For one that cannot open your current projects it asks first (`--yes` skips the question). Shows each step as it happens. Waits up to 20 seconds for Dridh's own quick checks to end, and is refused while Dridh work is running. |
| `dridh update status` | The version here, whether updates are automatic, the last check and update, and anything waiting. No network. |
| `dridh update off` / `on` | Stop or restart automatic updates. `dridh update` still works when you run it. |
| `dridh update rollback` | Put back the version the last update replaced. The newer one is then not installed again automatically; `dridh update` installs it when you want it. Projects that version upgraded are restored too (below). |
| `dridh update rollback --discard-changes` | Also restore projects that changed since the upgrade; their newer state is moved aside, never deleted, after a confirmation naming each one. |
| `dridh recovery migration --continue` | After an interrupted upgrade whose database changed since, accept the database as it is now as the upgrade's starting point (checks and a confirmation first). |
| `dridh --version` | Includes whether updates are automatic and when Dridh last updated. |

Automatic updates are also off when `DRIDH_NO_AUTO_UPDATE=1` is set, and in CI (`CI` set). An agent cannot run
`dridh update`, `off`, `on` or `rollback`: they are refused in an agent session.

## Rolling back upgraded projects

An older Dridh cannot open a project the newer one upgraded, so `dridh update rollback` restores each such project's
`state/` from its pre-migration backup, as one unit:

- **Locks first.** It takes every affected project's lock exclusively, in a fixed order, and holds them all until the
  older version is installed again. If one is in use, it stops before changing anything and names it.
- **Preflight, changing nothing.** Every project must be unchanged since its upgrade (its database fingerprint and every
  file under `state/`), and every backup must verify. Otherwise nothing is restored, and the report lists what changed.
- **Restore, resumable.** A record in the OpenCode configuration (`dridh/rollback-intent.json`) and a marker in each
  project (`.opencode/dridh/ROLLBACK-IN-PROGRESS`) carry the progress; each project's state is extracted and verified,
  the current `state/` moved aside (`state-pre-rollback-…`, or `state-discarded-…`), and the restored one put in
  place. Only `state/` is restored. An interruption at any step resumes on the next `dridh update rollback`.
- While a rollback is unfinished, every entry point (the CLI, the bridge and with it the panels and agents, the
  automation supervisor, and automatic updates) refuses the affected projects and touches nothing.

## What is sent

Requests go to GitHub only: the latest-release link, the release's `release.json` and, when installing, its
`install.sh` and files. The request names a generic client (`dridh-updater`); nothing about you, your projects or your
configuration is sent.

## Code

`dridh/src/dridh/updates.py` (the logic, with every outside effect injectable), `dridh/src/dridh/state/migrations.py`
(upgrades and crash recovery), `dridh/src/dridh/state/fingerprint.py` (the stable database fingerprint),
`dridh/src/dridh/workspace/lock.py` (the project lock and rollback marker), `dridh/src/dridh/cli/main.py`
(`dridh update`, `dridh recovery`), `startUpdateCheck` in `dridh/opencode/plugins/dridh-bridge/src/index.ts`, and the
`release.json` step of `.github/workflows/release.yml`. Tests: `dridh/tests/unit/test_updates.py`,
`test_migrations.py` and `test_rollback_projects.py` (against a real schema-20 workspace backup in
`dridh/tests/fixtures/state/`), and the plugin's `tests/code-search.test.mjs`.

## Updating from inside OpenCode

`/dridh-update` works in every OpenCode app (Update Dridh in the terminal's command palette): it opens a form in the chat to update now, turn automatic updates off or on, or go back to the previous version. On the terminal's home screen it opens a chat for it. Changes to Dridh's own files under `.opencode/dridh` are reloaded by the plugin (agents, commands, skills, tools, MCP servers), so they take effect without a restart; the plugin's own code and the terminal UI still need `/reload` or a restart, and the panel never claims otherwise.
