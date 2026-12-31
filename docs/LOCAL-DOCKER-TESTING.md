# Local Docker testing

Run the CI test suite on your machine, in containers that match the CI
toolchain, before pushing. The normal loop is: implement → run the focused
local test → fix → push → let GitHub Actions verify.

## Prerequisites

- Docker (Desktop or Engine) with the Compose plugin.
- A checkout of the repository. Nothing else: Python, Node and OpenCode all
  live inside the test image (CI pins: Python 3.13, uv 0.13.7, Node 24.22.2).

**Everything runs in containers, never on your machine.** Tests that start
containers themselves (the story-container tests, the full-system E2E) run in
the `runner` service: the same test image with the Docker client, reaching your
Docker through its socket. The repository is mounted there at its own absolute
path too, and their temporary folders live in it, so a folder a test hands to
`docker run -v` is the same folder for Docker. Only downloads (the desktop app)
and SearXNG's per-start key happen on the host; no test does.

**Your machine's architecture.** Images and containers are built for and run on
the architecture of the machine you develop on: arm64 on Apple silicon, amd64 on
Intel and AMD, with no emulation. `DRIDH_TEST_ARCH=amd64` (or `arm64`) chooses
the other one under emulation, for example to reproduce CI's amd64 on a Mac.
Images are tagged per architecture (`dridh-local-test:arm64`) and the Python
venv volume is kept per architecture, so switching never mixes compiled
packages. CI runs amd64.

## First build

```bash
./scripts/test-local.sh build
```

This builds the `test` image (toolchain + the newest OpenCode CLI from npm).
Python and npm packages are **not** baked in: they resolve from the mounted
`uv.lock` / `package-lock.json` into named volumes on first use, so dependency
changes never need a rebuild — only toolchain changes do. Re-run `build` to
refresh the OpenCode CLI.

## Fast commands

```bash
./scripts/test-local.sh lint                          # ruff, like CI stage 1
./scripts/test-local.sh ci-checks                     # docs, secret scan, shellcheck, actionlint, version guard
./scripts/test-local.sh py tests/unit/test_foo.py -q  # one file; extra args pass through
./scripts/test-local.sh py tests/unit/test_foo.py::test_bar -q
./scripts/test-local.sh research                       # Researcher unit + integration suites
./scripts/test-local.sh security                       # security tests
./scripts/test-local.sh plugin                         # plugin build + TypeScript tests
./scripts/test-local.sh py                             # whole mandatory suite, judged by CI's own pass rule
./scripts/test-local.sh wheel                          # clean-room wheel install + bridge smoke
./scripts/test-local.sh full                           # build + ci-checks + lint + mandatory pytest + plugin + wheel
```

Run only the relevant test while implementing a small change; run `full`
before pushing a milestone that touches several subsystems.

## Full-system E2E and TUI

The deterministic E2E builds and drives its own disposable image (no mounts,
no network); its orchestrator runs in the `runner` service:

```bash
./scripts/test-local.sh e2e   # E2E_EVIDENCE_DIR (inside the repository) and E2E_RUN_ID override the defaults
```

This covers the product journey, persisted-state assertions, the real OpenCode
TUI screenshots and the secret scan of the evidence. It takes a while (CI
allows 75 minutes); run it before declaring application-level work complete.

## Desktop E2E

CI's `desktop-e2e` job drives the real OpenCode desktop app (the newest
`linux-x86_64` AppImage) on a virtual screen with Xvfb, `xdotool` and
tesseract OCR. From OpenCode 2.6 the app is native: `tests/desktop/rune_smoke.py`
installs Dridh, presses Enable on the app's trust prompt, opens the Dridh panel
and reads it back. OpenCode 2.6 is the oldest supported release, so there is
no older-desktop job. Locally:

```bash
./scripts/test-local.sh desktop
```

This builds the wheel in the test container, then runs the same smoke in an
Ubuntu 24.04 container with the same packages as the CI runner, built for the
host's own architecture. OpenCode publishes the desktop app for both x86_64 and
arm64, so on Apple silicon the arm64 AppImage runs natively: no emulation and no
Rosetta. The app is downloaded on the host (from inside Docker, GitHub's
download host can be unreachable), checked against the digest GitHub publishes
for it, and cached per release tag and architecture. Evidence (screenshots,
`steps.json`) goes to `.local-evidence/desktop/`.

CI runs the x86_64 build; a local arm64 run tests the same app and the same
smoke on the other architecture. Never report desktop steps as passed without
one of the two actually having run.

## Real SearXNG

Unit tests use a local HTTP stand-in for transport errors; only a real SearXNG
proves the integration. Start one (JSON search enabled, loopback only):

```bash
./scripts/test-local.sh searxng-up     # waits until /search?format=json answers
./scripts/test-local.sh searxng-test   # the live discovery-record test, inside the test container
./scripts/test-local.sh searxng-down
```

The compose file pins the SearXNG image by digest. Upstream engines still reach
the public internet; results are live data, so assert only parsing, provenance
and the discovery record — never specific result contents.

## Live model evaluations (opt-in, never in the loop)

```bash
./scripts/test-local.sh live   # prints the commands and their requirements
```

- Coordinator routing (55 trials) and the R11/R12 corpora need a real model
  and its quota; record provider, model, per-trial results and errors.
- The evals start opencode with a fresh temporary HOME, so they cannot see
  your `opencode auth login` in `~/.local/share/opencode/auth.json` and would
  use the logged-out free tier. For local runs on your own subscription, set
  `DRIDH_OPENCODE_AUTH_FILE` to your auth file: the eval copies it into the
  temp HOME (mode 0600). Nothing secret is printed, stored in results, or
  committed — and this variable is never set in CI.
- Never reuse older results as proof for a newer request set or revision.
- Never run live evaluations automatically after a code change.

Whole researches with real models run in a container with a home folder of its own; your own OpenCode and Dridh are neither read nor changed:

```bash
export OPENCODE_API_KEY=...                       # your OpenCode Go key; passed on by name, never written down
./scripts/test-local.sh live-research code        # also: web, four, double-refund, docs-versus-code, review, ...
```

## Inspecting evidence and cleaning up

- pytest runs print to the terminal; pass `-rs` (already the default) to list
  skip reasons. The full `py` and `desktop` runs keep their JUnit,
  summaries, screenshots and `steps.json` in `.local-evidence/` (git-ignored;
  scanned for credential material like CI's evidence).
- `./scripts/test-local.sh clean` removes disposable containers and keeps the
  `uv-cache`, `npm-cache` and `venv` volumes. Add `--caches` to drop them too
  (next run re-downloads everything).
- `docker compose -f docker/compose.yml down` never touches your checkout:
  the repo is a bind mount, and tests write only to temp dirs and `$TMPDIR`.

## CI-to-local mapping

| CI job | Local equivalent | Notes |
|---|---|---|
| docs, security (scan/shellcheck/actionlint/version) | `ci-checks` | Same scripts and pinned tools, in the test container |
| build (ruff, plugin build, assets, wheel) | `lint`, `plugin`, `wheel` | Same commands; plugin uses the locked SDK locally instead of newest |
| python-tests (4 parts, `.github/scripts/test_shard.py`) | `py` (default args = CI's `-m "not live and not docker"`) | The whole suite in one go. Writes JUnit to `.local-evidence/` and applies CI's own pass rule (`summarize_results.py`): a mandatory skip fails |
| plugin-tests | `plugin` | Full `node --test`, as CI |
| packaging | `wheel` | Clean venv outside the checkout, bridge ping, init smoke |
| docker-e2e (+ TUI) | `e2e` | Same `run_docker_e2e.py`, in the `runner` service. The terminal journey runs as two parts side by side (`tui_smoke.py --part`) |
| chat-journey, chat-feature | none | `dridh/tests/e2e/chat_journey.py`, `terminal_forms.py` and `whole_feature.py`, each with `--opencode`, `--dridh` and `--out` |
| desktop-e2e | `desktop` | Same smoke, same OS packages; the desktop app for your machine's architecture (native) |
| live-models / live evals | `live` + `searxng-*` | Explicit, credentialed, never automatic |

When a local test passes but CI fails (or the reverse), suspect the
environment first: OpenCode CLI version (newest moves), asset staleness (run
`uv run python scripts/build_assets.py` — CI does it before testing), or a
developer `~/.config` leaking in. The container deliberately has no developer
config, so capability detection behaves like a clean runner.
