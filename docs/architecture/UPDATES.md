# Updates

Dridh keeps itself up to date. An update that cannot break anything installs by itself; one that would stop your
current projects from opening waits for you.

## What happens

| When | What Dridh does |
|---|---|
| OpenCode starts with Dridh | The plugin starts `dridh update --auto` in the background (detached, silent; it never delays the session). |
| The last check was within a day | Nothing. |
| No newer stable release | Records the check. Release candidates are never installed automatically. |
| A newer release that opens the same projects | Installs it, without asking, once no Dridh work is running on this computer. |
| A newer release that cannot open your current projects | Installs nothing. `dridh health` and the panels say so once; you run `dridh update` when your work is done. |
| Dridh work is running (a run, an agent turn, a bridge call) | Waits up to five minutes; if it is still running, tries again at the next OpenCode start. |
| Offline | Nothing. |

The new version is used by the `dridh` command at once and by OpenCode's plugin from its next start.

## How a release says whether it is safe

Each release publishes `release.json` beside its files, written by the released wheel itself during the release
workflow:

```json
{"version": "0.13.0", "schema_version": 20, "bridge_protocol": 1}
```

`schema_version` is the version of the project database a release opens (Dridh opens only its own version, and has no
migrations before 1.0); `bridge_protocol` is what the OpenCode plugin and the `dridh` command speak. An update is
**safe** when both match the installed version. Anything else, including a release published before `release.json`
existed, is treated as one that needs your go-ahead.

## How it installs

Exactly as a person would: Dridh downloads that release's own `install.sh` and runs it with `--release vX.Y.Z
--no-glow --config-dir <your OpenCode configuration>` (and `--no-embeddings` when this install has no FastEmbed). The
script checks the wheel and the embedding model against their checksums and refreshes Dridh's files in OpenCode,
backing up anything it changes. The output goes to `dridh/update.log` in the OpenCode configuration. Afterwards Dridh
checks that `dridh --version` reports the new version.

Only installs made by the install command update themselves (their uv tool environment holds `uv-receipt.toml`). A
checkout or development install is left alone. One updater runs at a time (a lock in the OpenCode configuration), so
several OpenCode windows starting together do not collide.

## Commands

| Command | What it does |
|---|---|
| `dridh update` | Check now and install the newest release. For one that cannot open your current projects it asks first (`--yes` skips the question). Refused while Dridh work is running. |
| `dridh update status` | The version here, whether updates are automatic, the last check and update, and anything waiting. No network. |
| `dridh update off` / `on` | Stop or restart automatic updates. `dridh update` still works when you run it. |
| `dridh update rollback` | Put back the version the last update replaced. The newer one is then not installed again automatically; `dridh update` installs it when you want it. |
| `dridh --version` | Includes whether updates are automatic and when Dridh last updated. |

Automatic updates are also off when `DRIDH_NO_AUTO_UPDATE=1` is set, and in CI (`CI` set). An agent cannot run
`dridh update`, `off`, `on` or `rollback`: they are refused in an agent session.

## What is sent

Requests go to GitHub only: the latest-release link, the release's `release.json` and, when installing, its
`install.sh` and files. The request names a generic client (`dridh-updater`); nothing about you, your projects or your
configuration is sent.

## Code

`dridh/src/dridh/updates.py` (the logic, with every outside effect injectable), `dridh/src/dridh/cli/main.py`
(`dridh update`), `startUpdateCheck` in `dridh/opencode/plugins/dridh-bridge/src/index.ts`, and the `release.json`
step of `.github/workflows/release.yml`. Tests: `dridh/tests/unit/test_updates.py` and the plugin's
`tests/code-search.test.mjs`.
