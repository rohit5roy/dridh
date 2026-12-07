# Local Docker testing

Run the CI test suite on your machine, in containers that match the CI
toolchain, before pushing. The normal loop is: implement → run the focused
local test → fix → push → let GitHub Actions verify.

## Prerequisites

- Docker (Desktop or Engine) with the Compose plugin.
- A checkout of the repository. Nothing else: Python, Node and OpenCode all
  live inside the test image (CI pins: Python 3.13, uv 0.13.7, Node 24.22.2).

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
./scripts/test-local.sh py tests/unit/test_foo.py -q  # one file; extra args pass through
./scripts/test-local.sh py tests/unit/test_foo.py::test_bar -q
./scripts/test-local.sh research                       # Researcher unit + integration suites
./scripts/test-local.sh security                       # security tests
./scripts/test-local.sh plugin                         # plugin build + TypeScript tests
./scripts/test-local.sh py                             # whole mandatory suite (CI's `-m "not live and not docker"`)
./scripts/test-local.sh wheel                          # clean-room wheel install + bridge smoke
./scripts/test-local.sh full                           # build + lint + mandatory pytest + plugin + wheel
```

Run only the relevant test while implementing a small change; run `full`
before pushing a milestone that touches several subsystems.

## Full-system E2E and TUI

The deterministic E2E builds and drives its own disposable image; it only
needs Docker on the host, so it runs from the host exactly like CI does:

```bash
./scripts/test-local.sh e2e   # E2E_EVIDENCE_DIR and E2E_RUN_ID override the defaults
```

This covers the product journey, persisted-state assertions, the real OpenCode
TUI screenshots and the secret scan of the evidence. It takes a while (CI
allows 75 minutes); run it before declaring application-level work complete.

## Desktop E2E

The desktop smoke drives the real Linux desktop app (AppImage) on a virtual
screen with `xdotool`. It runs in CI (`desktop-e2e` job) and on a Linux host:

```bash
python3 dridh/tests/desktop/desktop_smoke.py --app <extracted AppImage> --dridh <dridh> --out <dir>
```

It does **not** run from this macOS checkout and is not containerised here:
the AppImage is `linux-x86_64` and this project's Docker daemon is `arm64`,
so it cannot execute locally even under emulation. GitHub Actions remains the
verification for desktop. Do not mark desktop tests passed without a CI run.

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

## Inspecting evidence and cleaning up

- pytest runs print to the terminal; pass `-rs` (already the default) to list
  skip reasons. JUnit XML is a CI artifact; locally, read the log.
- `./scripts/test-local.sh clean` removes disposable containers and keeps the
  `uv-cache`, `npm-cache` and `venv` volumes. Add `--caches` to drop them too
  (next run re-downloads everything).
- `docker compose -f docker/compose.yml down` never touches your checkout:
  the repo is a bind mount, and tests write only to temp dirs and `$TMPDIR`.

## CI-to-local mapping

| CI job | Local equivalent | Notes |
|---|---|---|
| docs, security (scan/shellcheck/actionlint/version) | host tools | No container needed; run the same scripts |
| build (ruff, plugin build, assets, wheel) | `lint`, `plugin`, `wheel` | Same commands; plugin uses the locked SDK locally instead of newest |
| python-tests | `py` (default args = CI's `-m "not live and not docker"`) | `DRIDH_OPENCODE_BIN` points at the container's CLI; open a shell with `docker compose -f docker/compose.yml run --rm test bash` for anything custom |
| plugin-tests | `plugin` | Full `node --test` + gui typecheck/test, as CI |
| packaging | `wheel` | Clean venv outside the checkout, bridge ping, init smoke |
| docker-e2e (+ TUI) | `e2e` | Same `run_docker_e2e.py`, from the host |
| desktop-e2e | CI only (from macOS) | Linux AppImage + virtual screen; see above |
| opencode-compat | CI only | Needs several installed CLI versions; the container carries newest only |
| live-models / live evals | `live` + `searxng-*` | Explicit, credentialed, never automatic |

When a local test passes but CI fails (or the reverse), suspect the
environment first: OpenCode CLI version (newest moves), asset staleness (run
`uv run python scripts/build_assets.py` — CI does it before testing), or a
developer `~/.config` leaking in. The container deliberately has no developer
config, so capability detection behaves like a clean runner.
