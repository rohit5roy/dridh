# Contributing

Everyone taking part in this project follows the [Code of Conduct](CODE_OF_CONDUCT.md).

## Licence and the CLA

Dridh is licensed under the AGPL-3.0 and may also be offered under commercial licences. Before your first pull request
is merged, you accept the [Contributor License Agreement](CLA.md): the CLA check on your pull request tells you how (one
comment). You keep the copyright in your work.

## Set up

Requirements: Python 3.13 with [uv](https://docs.astral.sh/uv/), Node.js 24 with npm, Git, and OpenCode 2.2.5 or later.

```bash
git clone https://github.com/rohit5roy/dridh && cd dridh/dridh
uv sync --frozen
(cd opencode/plugins/dridh-bridge && npm ci && npm run build)
uv run python scripts/build_assets.py
```

## Check your change

```bash
uv run ruff check src tests
DRIDH_OPENCODE_BIN="$(command -v opencode)" uv run pytest -m "not live and not docker" -q
(cd opencode/plugins/dridh-bridge && npm test)
```

Every pull request runs the same checks in CI (`.github/workflows/ci.yml`), in stages: security and lint first, then
the tests and the packaged wheel, then the Docker full-system E2E (with real OpenCode terminal UI screenshots) and the desktop app E2E (the real OpenCode desktop app on a virtual screen: review, approve with the typed confirmation, document tree; screenshots in the `desktop-e2e-evidence` artifact). Run the desktop one locally with `python3 dridh/tests/desktop/desktop_smoke.py --app <extracted AppImage> --dridh <dridh> --out <dir>` (needs Xvfb, xdotool and ImageMagick). The `CI gate` job must pass before merging.

To run the suite in Docker locally (same toolchain and commands as CI), see
[docs/LOCAL-DOCKER-TESTING.md](docs/LOCAL-DOCKER-TESTING.md): `./scripts/test-local.sh full` for the
mandatory checks, plus the E2E, SearXNG and opt-in live-evaluation commands.

## Rules the code keeps

The design notes for the bridge, the plugin, the agent runner and recovery are indexed in [docs/README.md](docs/README.md). Update them in the same change when you alter the behaviour they describe.

- Approvals stay human-only and typed in a terminal; never add a bridge operation or agent tool that approves.
- Every behaviour change comes with a test; a bug fix comes with a test that fails without it.
- The version is set only in `dridh/src/dridh/__init__.py`, and releases move it forward (see below).

## Releasing

Releases need the maintainer's approval and never lower the version.

1. Actions → **Release** → Run workflow on `main`: **rc** publishes the current release candidate (`0.8.0rc2`),
   **stable** publishes the final version (`0.8.0`). Pushing a tag `vX.Y.Z[rcN]` that matches the code works too.
2. The workflow checks that you may release, that CI passed for that commit and that the version is newer than every
   earlier release; then it builds and smoke-tests the wheel and waits for approval.
3. After approval it tags, publishes the GitHub Release (release candidates as pre-releases) and moves `main` to the
   next version: `0.7.9` → `0.8.0rc1` → `0.8.0rc2` … → `0.8.0` → `0.9.0rc1` (`dridh/scripts/version.py`).

Never edit the version by hand except to start a new minor or major line (raise it; CI refuses a lower one).

### The next-version pull request is signed by GitHub

`main` requires signed commits, and the runner has no signing key. The "Start the next version" commit is therefore not made
with `git commit`: `.github/scripts/signed_commit.sh` creates the branch and makes the commit through the GitHub API
(GraphQL `createCommitOnBranch`, with `RELEASE_BOT_TOKEN`), which GitHub signs. The version file
(`dridh/src/dridh/__init__.py`) is the only change; the script refuses any other, and fails the release step if the commit is
not `verified`. `.github/scripts/release_pr.sh` (with `RELEASE_PR_NO_PUSH=1`, because the branch already exists) opens the
pull request, which merges by itself once CI and the CLA check pass. How releases are tagged and approved does not change.
