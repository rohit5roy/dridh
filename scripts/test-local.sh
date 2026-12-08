#!/usr/bin/env bash
# Local Docker test runner for Dridh. Mirrors the CI jobs in
# .github/workflows/ci.yml as closely as a laptop reasonably can; see
# docs/LOCAL-DOCKER-TESTING.md for the CI-to-local mapping and limitations.
#
# Usage (from the repository root):
#   ./scripts/test-local.sh build            # build (or refresh) the test image
#   ./scripts/test-local.sh lint             # ruff, like CI stage 1
#   ./scripts/test-local.sh ci-checks        # docs, secret scan, shellcheck, actionlint, version guard
#   ./scripts/test-local.sh py [PYTEST...]   # pytest in the container (default: mandatory suite)
#   ./scripts/test-local.sh research        # Researcher unit + integration suites
#   ./scripts/test-local.sh security        # security tests
#   ./scripts/test-local.sh plugin          # plugin build + TypeScript tests, like CI
#   ./scripts/test-local.sh wheel           # clean-room wheel install + bridge smoke, like CI
#   ./scripts/test-local.sh e2e             # full-system Docker E2E from the host
#   ./scripts/test-local.sh compat 2.2.5    # CI's opencode-compat job for one exact older OpenCode
#   ./scripts/test-local.sh desktop         # CI's desktop-e2e job, natively (the arm64 app on Apple silicon)
#
# Everything runs in containers for this machine's architecture (arm64 or amd64); DRIDH_TEST_ARCH=amd64|arm64 overrides.
#   ./scripts/test-local.sh desktop-capture [PROJECT]  # every research screen of a real project in the desktop app
#   ./scripts/test-local.sh site-media                 # the website's animations, from recordings (see cmd_site_media)
#   ./scripts/test-local.sh searxng-up      # start a real SearXNG (JSON enabled) on 127.0.0.1:8888
#   ./scripts/test-local.sh searxng-test    # run the live SearXNG test against it
#   ./scripts/test-local.sh searxng-down    # stop it again
#   ./scripts/test-local.sh live            # print the opt-in live-evaluation commands
#   ./scripts/test-local.sh live-research [QUESTION]  # a real research session end to end, with screenshots (opt-in, costly)
#   ./scripts/test-local.sh full            # build + lint + mandatory pytest + plugin + wheel
#   ./scripts/test-local.sh clean [--caches] # remove disposable containers (and, with --caches, the caches too)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export DRIDH_ROOT="$ROOT"  # the runner service mounts the repository at this same path too (docker/compose.yml)

# Every image and container is built for, and runs on, this machine's own architecture: arm64 on Apple silicon,
# amd64 on Intel and AMD; no emulation. DRIDH_TEST_ARCH=amd64 (or arm64) chooses the other one, under emulation, for
# example to reproduce CI's amd64 on a Mac. Images and the venv volume are kept apart per architecture.
machine_arch() {
  # The hardware, not this process: a shell running under Rosetta on Apple silicon reports x86_64 from uname -m.
  if [ "$(uname -s)" = Darwin ] && [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ]; then echo arm64; else uname -m; fi
}
case "${DRIDH_TEST_ARCH:-$(machine_arch)}" in
  arm64|aarch64) TEST_ARCH=arm64 ;;
  amd64|x86_64) TEST_ARCH=amd64 ;;
  *) echo "unsupported architecture ${DRIDH_TEST_ARCH:-$(machine_arch)}: set DRIDH_TEST_ARCH to amd64 or arm64" >&2; exit 2 ;;
esac
export DRIDH_TEST_ARCH="$TEST_ARCH"
export DOCKER_DEFAULT_PLATFORM="linux/$TEST_ARCH"
COMPOSE=("$ROOT/docker/compose.yml")
SEARXNG_URL="http://127.0.0.1:8888"

compose() { docker compose -f "${COMPOSE[@]}" "$@"; }

# Sync Python deps against the mounted lock files (fast when nothing changed)
# and build the plugin once, like the CI jobs do before testing.
sync_container() {
  compose run --rm --no-deps test bash -lc '
    set -euo pipefail
    uv lock --check
    uv sync --frozen
    uv run python scripts/build_assets.py >/dev/null
  '
}

cmd_build() { compose build test; }

cmd_lint() {
  sync_container
  compose run --rm --no-deps test uv run --no-sync ruff check src tests
}

cmd_py() {
  sync_container
  # OPENCODE_CONFIG_DIR is left alone: the container has no developer config,
  # so capability detection behaves like a clean CI runner.
  # The runner service: the same image, with the host's Docker, as CI's Python job has (a test that behaves differently
  # where Docker runs, such as Dridh's own SearXNG becoming available, then fails here as it would in CI).
  if [ "$#" -gt 0 ]; then
    compose run --rm --no-deps runner uv run --no-sync pytest "$@"
    return
  fi
  # The whole mandatory suite, judged exactly as CI judges it: JUnit, then
  # summarize_results.py, which fails on any failure, error or mandatory skip.
  # Nothing runs on the host. The story-container tests start containers, so
  # they run in the runner service (the same image, with the host's Docker
  # socket), their temporary folders under the repository's own host path.
  local ev="$ROOT/.local-evidence"
  mkdir -p "$ev"
  rm -f "$ev/pytest-category-a.xml" "$ev/pytest-containers.xml"  # never judge a previous run's results
  compose run --rm --no-deps runner uv run --no-sync pytest -m "not live and not docker" -q -rs -p no:cacheprovider \
    --ignore=tests/integration/test_story_containers.py --ignore=tests/integration/test_searxng_container.py \
    --junitxml /repo/.local-evidence/pytest-category-a.xml || true
  rm -rf "$ev/pytest-containers-tmp"
  compose run --rm --no-deps runner uv run --no-sync pytest -m "not live and not docker" -q -rs -p no:cacheprovider \
    --basetemp "$ev/pytest-containers-tmp" tests/integration/test_story_containers.py tests/integration/test_searxng_container.py \
    --junitxml /repo/.local-evidence/pytest-containers.xml || true
  compose run --rm --no-deps -w /repo test python3 .github/scripts/summarize_results.py junit \
    .local-evidence/pytest-category-a.xml .local-evidence/pytest-containers.xml --json .local-evidence/summary-python.json
}

cmd_ci_checks() {
  # CI stage 1 (docs, security): the same scripts and pinned tools.
  compose run --rm --no-deps -w /repo test bash -lc '
    set -euo pipefail
    git config --global --add safe.directory /repo
    python3 .github/scripts/check_docs.py
    python3 .github/scripts/scan_secrets.py --tracked --root /repo
    bash -n install.sh
    uvx -q --from shellcheck-py==0.11.0.1 shellcheck -S warning install.sh scripts/test-local.sh
    uvx -q --with shellcheck-py==0.11.0.1 --from actionlint-py==1.7.12.25 actionlint -color
    mapfile -t tags < <(git tag -l "v*")
    python3 dridh/scripts/version.py check-newer ${tags[@]+"${tags[@]}"}
    echo "CI stage-1 checks passed"
  '
}

cmd_research() {
  cmd_py tests/unit/test_research_sessions.py tests/unit/test_research_dossier.py \
    tests/unit/test_research_evidence.py tests/unit/test_research_findings.py \
    tests/unit/test_research_calculator.py tests/unit/test_research_review.py \
    tests/unit/test_migrations.py tests/unit/test_rollback_projects.py tests/unit/test_updates.py \
    tests/integration/test_research_bridge.py tests/integration/test_research_web.py \
    tests/integration/test_research_searxng_live.py tests/integration/test_research_routing.py \
    tests/integration/test_research_codebase.py tests/integration/test_research_handoff.py \
    tests/integration/test_research_benchmark.py "$@"
}

cmd_security() { cmd_py tests/security "$@"; }

cmd_plugin() {
  # Same steps as CI's plugin-tests job (locked SDK locally instead of newest).
  compose run --rm --no-deps test bash -lc '
    set -euo pipefail
    export DRIDH_BIN=/opt/venv/bin/dridh
    cd opencode/plugins/dridh-bridge
    npm ci --no-audit --no-fund
    npx tsc -p tsconfig.json
    npm run build
    node --test --test-reporter=spec tests/*.test.mjs
    # The desktop panel: typecheck and unit tests (no display needed).
    npm --prefix gui run typecheck
    npm --prefix gui test
  '
}

cmd_wheel() {
  # Same shape as CI's packaging job: build the wheel, install it into a clean
  # venv outside the checkout, and smoke-test install/bridge/init from there.
  compose run --rm --no-deps test bash -lc '
    set -euo pipefail
    mkdir -p /tmp/local-dist
    DRIDH_SKIP_ASSET_BUILD=1 uv build --wheel --out-dir /tmp/local-dist
    python3 -m venv /tmp/clean-venv
    /tmp/clean-venv/bin/python -m pip install --quiet /tmp/local-dist/dridh-*.whl
    /tmp/clean-venv/bin/dridh --version
    mkdir -p /tmp/smoke-config /tmp/smoke-workspace /tmp/smoke-project
    /tmp/clean-venv/bin/dridh install --config-dir /tmp/smoke-config --dry-run
    test ! -e /tmp/smoke-config/opencode.json
    printf "%s" "{\"protocol_version\":1,\"request_id\":\"3f0d6f1e-2f7a-4c39-9f31-2a8c2f6f2a01\",\"workspace_root\":\"/tmp/smoke-workspace\",\"operation\":\"runtime.ping\",\"payload\":{}}" \
      | /tmp/clean-venv/bin/dridh bridge | grep -q "\"status\":\"healthy\""
    /tmp/clean-venv/bin/dridh init --project /tmp/smoke-project --mode new > /dev/null
    echo "wheel smoke passed"
  '
}

cmd_e2e() {
  # The deterministic full-system E2E builds and drives its own image (no mounts, no network). Its orchestrator runs
  # in the runner service, which reaches the host's Docker through the socket; the evidence is copied out under the
  # repository's .local-evidence (or E2E_EVIDENCE_DIR, which must be inside the repository).
  local evidence="${E2E_EVIDENCE_DIR:-$ROOT/.local-evidence/e2e}"
  case "$evidence" in "$ROOT"/*) ;; *) echo "E2E_EVIDENCE_DIR must be inside $ROOT" >&2; return 2 ;; esac
  # E2E_TUI_RECORD=1 also records the terminal smoke's screen as it changes (tui-recording.jsonl), for the website.
  compose run --rm --no-deps -w /repo -e E2E_TUI_RECORD runner python3 dridh/tests/e2e/run_docker_e2e.py \
    --evidence-dir "/repo/${evidence#"$ROOT"/}" --run-id "${E2E_RUN_ID:-local-$(date +%H%M%S)}"
}

cmd_site_media() {
  # The website's four animations (docs/site/assets/media/), from recordings made by:
  #   E2E_TUI_RECORD=1 E2E_EVIDENCE_DIR=$PWD/.local-evidence/e2e-media E2E_RUN_ID=media ./scripts/test-local.sh e2e
  #   ./scripts/test-local.sh desktop --dark --record   (the smoke reads buttons for the light theme: a dark run can stop
  #     after 18c; end the feature segment there, or at the last step it reached)
  #   ./scripts/test-local.sh desktop-capture /repo/.local-evidence/live/project --dark --record
  compose run --rm --no-deps test bash -lc '
    set -euo pipefail
    cd /repo; media=docs/site/assets/media; tui=.local-evidence/e2e-media/media/scenario; live=.local-evidence/live/screens-desktop
    build() { uv run --no-project --quiet --with pillow==13.0.0 python3 scripts/site_media.py "$@"; }
    build tui --recording $tui/tui-recording.jsonl --steps $tui/tui-screens/steps.json \
      --segments 9-feature-overview:15-execution-lot-review,21a-run-running:22-automation-auto-release --out $media/feature-terminal.gif
    build tui --recording $tui/tui-recording.jsonl --steps $tui/tui-screens/steps.json \
      --segments 23a-research-summary-on-overview:26-research-stopped,34-research-approved-reader:34-research-approved-confirmation \
      --out $media/research-terminal.gif
    build video --video .local-evidence/desktop/desktop.mp4 --steps .local-evidence/desktop/steps.json \
      --segments 2-dridh-tab-overview:9-approved,18b-run-running:18d-run-resumed --out $media/feature-desktop.gif
    build video --video $live/capture.mp4 --steps $live/shots.json --segments research-tab-01:dossier-10 \
      --out $media/research-desktop.gif'
}

cmd_searxng_up() {
  # A fresh random key for every start: SearXNG refuses its default one, and no
  # key is ever kept in the repository.
  SEARXNG_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')" compose up -d searxng
  for _ in $(seq 1 30); do
    if curl -fsS --max-time 5 "$SEARXNG_URL/search?q=test&format=json" | grep -q '"results"'; then
      echo "SearXNG is answering JSON at $SEARXNG_URL"
      return 0
    fi
    sleep 2
  done
  echo "SearXNG did not answer JSON in time" >&2
  compose logs searxng | tail -20
  return 1
}

cmd_searxng_test() {
  sync_container
  compose run --rm --no-deps -e DRIDH_SEARXNG_URL=http://searxng:8080 test \
    uv run --no-sync pytest -q -rs "tests/integration/test_research_searxng_live.py::test_a_real_searxng_returns_results_that_become_a_discovery_record"
}

cmd_searxng_down() { compose stop searxng; compose rm -f searxng; }

cmd_live() {
  cat <<'EOF'
Live evaluations are opt-in: they need a real model or service and are never
part of the mandatory suite (CI runs `-m "not live and not docker"`).

  Coordinator routing (55 trials, needs a model + quota):
    python3 dridh/tests/e2e/routing_live_eval.py --dridh dridh/.venv/bin/dridh \
      --opencode "$(command -v opencode)" --model <model> --out <dir> --trials 5

  R11 Researcher known-answer cases / R12 Jev review corpus:
    python3 dridh/tests/e2e/research_live_eval.py --help
    python3 dridh/tests/e2e/review_live_eval.py --help

  Real SearXNG (needs ./scripts/test-local.sh searxng-up first):
    DRIDH_SEARXNG_URL=http://127.0.0.1:8888 pytest tests/integration/test_research_searxng_live.py

Live evals run opencode with a fresh temporary HOME, so opencode cannot see
your normal login (~/.local/share/opencode/auth.json) and falls back to the
free tier. To use your own subscription locally, point the eval at your auth
file (it is copied into the temp HOME with mode 0600; never printed, stored
in results, or committed — and never set this in CI):
    DRIDH_OPENCODE_AUTH_FILE=~/.local/share/opencode/auth.json python3 dridh/tests/e2e/routing_live_eval.py ...

Record the provider, model, trial results and errors with the results; never
reuse older results as proof for a newer request set or revision.
EOF
}

cmd_compat() {
  # CI's opencode-compat job for one exact older OpenCode release (2.2.5, 2.2.6):
  # the tests that run OpenCode itself, then the two terminal-panel journeys.
  local version="${1:?usage: test-local.sh compat <opencode version, e.g. 2.2.5>}"
  mkdir -p "$ROOT/.local-evidence"
  compose run --rm --no-deps -e CLI="$version" test bash -lc '
    set -euo pipefail
    T=/tmp/compat; E=/repo/.local-evidence/compat-$CLI; rm -rf "$E"; mkdir -p "$T/opencode-old" "$E"
    (cd "$T/opencode-old" && npm init -y >/dev/null && npm install --no-audit --no-fund --save-exact "@opencode/cli@$CLI" >/dev/null)
    test "$($T/opencode-old/node_modules/.bin/opencode --version)" = "opencode v$CLI"
    uv sync --frozen >/dev/null 2>&1
    (cd opencode/plugins/dridh-bridge && npm ci --no-audit --no-fund >/dev/null && npm run build >/dev/null)
    uv run --no-sync python scripts/build_assets.py >/dev/null
    DRIDH_SKIP_ASSET_BUILD=1 uv build --wheel --out-dir "$T/dist" >/dev/null 2>&1
    python3 -m venv "$T/venv" && "$T/venv/bin/python" -m pip install --quiet "$T"/dist/dridh-*.whl
    DRIDH_OPENCODE_BIN="$T/opencode-old/node_modules/.bin/opencode" uv run --no-sync pytest -m "not live and not docker" -q -rs \
      tests/contract/test_orchestration_bridge_contract.py tests/integration/test_opencode_config.py \
      tests/integration/test_doctor.py tests/integration/test_cli_polish.py tests/integration/test_research_routing.py
    cd /repo
    uv run --no-project --with pillow==13.0.0 python dridh/tests/e2e/tui_smoke.py \
      --opencode "$T/opencode-old/node_modules/.bin/opencode" --dridh "$T/venv/bin/dridh" --out "$E/first-run" --first-run-only
    python3 dridh/tests/e2e/tui_smoke_contract.py "$E/first-run" --first-run-only --summary "$E/summary.md"
    py="$T/venv/bin/python"
    "$py" dridh/tests/e2e/multi_repo_fixture.py prepare "$T/work/orders" >/dev/null
    "$py" dridh/tests/e2e/multi_repo_fixture.py deliver "$T/work/orders" > "$T/delivered.json"
    phrase=$("$py" -c "import json,sys; print(json.load(open(sys.argv[1]))[\"phrase\"])" "$T/delivered.json")
    uv run --no-project --with pillow==13.0.0 python dridh/tests/e2e/tui_smoke.py \
      --opencode "$T/opencode-old/node_modules/.bin/opencode" --dridh "$T/venv/bin/dridh" \
      --out "$E/merge" --multi-project "$T/work/orders" --merge-phrase "$phrase" --multi-only
    python3 dridh/tests/e2e/tui_smoke_contract.py "$E/merge" --multi-only --summary "$E/summary.md"
    "$py" dridh/tests/e2e/multi_repo_fixture.py merged "$T/work/orders" \
      | "$py" -c "import json,sys; m=json.load(sys.stdin)[\"merges\"]; assert len(m)==11 and m[-1][\"head\"]==\"dridh/documents/order-intake\", m; print(\"merged in order:\", len(m))"
    python3 .github/scripts/scan_secrets.py --paths "$E"
    echo "compat $CLI passed; evidence in .local-evidence/compat-$CLI"
  '
}

# The newest OpenCode desktop app (AppImage, digest-verified like CI, cached per release tag) and the wheel in a
# clean venv, then $1 run inside the desktop container (the host's architecture) with $app and /tmp/venv/bin/dridh set.
# GitHub's API allows 60 anonymous requests an hour, which a day of local runs uses up (curl: 403). Signed in with the
# GitHub CLI, or with GH_TOKEN set, lookups use that instead; the token is passed by environment only, never written.
github_token() { printf '%s' "${GH_TOKEN:-$(gh auth token 2>/dev/null || true)}"; }

github_api() {
  local token; token=$(github_token)
  if [ -n "$token" ]; then curl -fsSL -H "Authorization: Bearer $token" "$1"; else curl -fsSL "$1"; fi
}

desktop_run() {
  local inner="$1"
  mkdir -p "$ROOT/.local-evidence"
  compose run --rm --no-deps test bash -lc '
    set -euo pipefail
    rm -rf /repo/.local-evidence/dist
    uv sync --frozen >/dev/null 2>&1
    (cd opencode/plugins/dridh-bridge && npm ci --no-audit --no-fund >/dev/null && npm run build >/dev/null)
    uv run --no-sync python scripts/build_assets.py >/dev/null
    DRIDH_SKIP_ASSET_BUILD=1 uv build --wheel --out-dir /repo/.local-evidence/dist >/dev/null 2>&1
    ls /repo/.local-evidence/dist
  '
  # The AppImage is downloaded here, on the host: from inside Docker the release-asset host can be unreachable when
  # Docker's resolver keeps returning one dead address first. The container checks the digest again.
  # The app for the architecture under test (this machine's, unless DRIDH_TEST_ARCH says otherwise).
  local release tag url arch asset cache
  if [ "$TEST_ARCH" = arm64 ]; then arch=arm64; else arch=x86_64; fi
  asset="opencode-desktop-linux-$arch.AppImage"
  release=$(github_api "https://api.github.com/repos/anomalyco/opencode/releases/latest")
  tag=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["tag_name"])' <<<"$release")
  url=$(ASSET="$asset" python3 -c 'import json,os,sys; print(next(a["browser_download_url"] for a in json.load(sys.stdin)["assets"] if a["name"] == os.environ["ASSET"]))' <<<"$release")
  cache="$ROOT/.local-evidence/appimage/$tag/$arch"
  if [ ! -s "$cache/opencode.AppImage" ]; then
    mkdir -p "$cache"
    curl -fsSL --retry 5 --retry-all-errors -o "$cache/opencode.AppImage.part" "$url"
    mv "$cache/opencode.AppImage.part" "$cache/opencode.AppImage"
  fi
  compose build desktop
  GH_TOKEN="$(github_token)" compose run --rm --no-deps -e GH_TOKEN -e DESKTOP_ASSET="$asset" -e DESKTOP_ARCH="$arch" desktop bash -lc '
    set -euo pipefail
    repo=anomalyco/opencode; asset="$DESKTOP_ASSET"
    auth=(); [ -n "${GH_TOKEN:-}" ] && auth=(-H "Authorization: Bearer $GH_TOKEN")
    release=$(curl -fsSL "${auth[@]}" "https://api.github.com/repos/$repo/releases/latest")
    unset GH_TOKEN; auth=()  # only for the lookup: the app and the tests never see it
    tag=$(jq -r .tag_name <<<"$release")
    url=$(jq -r --arg n "$asset" ".assets[] | select(.name == \$n) | .browser_download_url" <<<"$release")
    digest=$(jq -r --arg n "$asset" ".assets[] | select(.name == \$n) | .digest // \"\"" <<<"$release")
    test -n "$url" || { echo "$asset is missing from $repo $tag" >&2; exit 1; }
    app=/opt/appimage/$tag/$DESKTOP_ARCH
    if [ ! -d "$app/squashfs-root" ]; then
      rm -rf "$app"; mkdir -p "$app"; cp "/repo/.local-evidence/appimage/$tag/$DESKTOP_ARCH/opencode.AppImage" "$app/opencode.AppImage"
      if [[ "$digest" == sha256:* ]]; then echo "${digest#sha256:}  $app/opencode.AppImage" | sha256sum --check
      else echo "warning: no published digest for $asset in $tag" >&2; fi
      chmod +x "$app/opencode.AppImage"
      # Where the app image starts: the end of the AppImage launcher, read from its ELF header (section headers come
      # last), so the launcher itself never runs (the arm64 one needs a libz.so this image does not have).
      offset=$(python3 -c "import struct,sys; h=open(sys.argv[1],\"rb\").read(64); shoff,=struct.unpack_from(\"<Q\",h,0x28); size,count=struct.unpack_from(\"<HH\",h,0x3A); print(shoff+size*count)" "$app/opencode.AppImage")
      (cd "$app" && unsquashfs -q -d squashfs-root -o "$offset" opencode.AppImage >/dev/null)
    fi
    echo "OpenCode desktop app under test: $tag ($asset)"
    python3.13 -m venv /tmp/venv && /tmp/venv/bin/python -m pip install --quiet /repo/.local-evidence/dist/dridh-*.whl
    app="$app/squashfs-root"
    '"$inner"'
  '
}

cmd_desktop() {
  # CI's desktop-e2e job: the real app on a virtual screen, Xvfb + xdotool + OCR. Extra options go to the smoke:
  # --dark (the app's dark theme), --record (the screen to desktop.mp4, each step's time in steps.json).
  desktop_run '
    out=/repo/.local-evidence/desktop; rm -rf "$out"
    python3.13 dridh/tests/desktop/desktop_smoke.py --app "$app" --dridh /tmp/venv/bin/dridh --out "$out" '"$*"'
    python3 .github/scripts/scan_secrets.py --paths "$out"'
}

cmd_desktop_capture() {
  # Every research screen of a real research project (default: the live-research run) in the real desktop app.
  local project="${1:-/repo/.local-evidence/live/project}"  # then --dark, --record (capture.mp4), --feature-only
  # A project under /tmp is copied there from .local-evidence first (one built in a container, where SQLite works,
  # keeps that path as its root): e.g. desktop-capture /tmp/auto-release --feature-only --dark
  desktop_run '
    out=/repo/.local-evidence/live/screens-desktop; rm -rf "$out"
    case '"$project"' in /tmp/*) rm -rf '"$project"'; cp -a /repo/.local-evidence/$(basename '"$project"') '"$project"' ;; esac
    python3.13 dridh/tests/desktop/desktop_capture.py --app "$app" --dridh /tmp/venv/bin/dridh --project '"$project"' --out "$out" '"${*:2}"'
    python3 .github/scripts/scan_secrets.py --paths "$out"'
}

cmd_live_research() {
  # A real research session end to end, in containers: real SearXNG, the real Coordinator and Researcher on your
  # model, Jev on OpenCode Go, and every terminal screen saved for review. Needs your OpenCode auth file (mounted
  # read-only, never copied into the evidence). Costly and opt-in.
  local question="${1:-Which browser is best for agentic capabilities?}"
  local auth="${DRIDH_OPENCODE_AUTH_FILE:-$HOME/.local/share/opencode/auth.json}"
  test -f "$auth" || { echo "no OpenCode auth file at $auth (opencode auth login, or set DRIDH_OPENCODE_AUTH_FILE)" >&2; return 2; }
  cmd_searxng_up
  sync_container
  compose run --rm --no-deps -v "$auth:/run/secrets/opencode-auth.json:ro" -w /repo/dridh test \
    uv run --no-project --with pillow==13.0.0 --with pyyaml==6.0.2 python tests/e2e/live_research.py \
      --question "$question" --model "${LIVE_MODEL:-opencode-go/beam-contributor}" \
      --jev-model "${LIVE_JEV_MODEL:-subq-savant-1.4-free}" --out /repo/.local-evidence/live --decide
  compose run --rm --no-deps -w /repo test python3 .github/scripts/scan_secrets.py --paths .local-evidence/live
}

cmd_full() {
  cmd_build
  cmd_ci_checks
  cmd_lint
  cmd_py
  cmd_plugin
  cmd_wheel
}

cmd_clean() {
  compose down --remove-orphans
  if [ "${1:-}" = "--caches" ]; then
    compose down --volumes --remove-orphans
  fi
}

usage() {
  sed -n '2,/^set -euo/p' "$0" | sed 's/^# \{0,1\}//'
  echo "Run './scripts/test-local.sh <command>'."
}

command="${1:-}"; shift || true
case "$command" in
  build) cmd_build ;;
  lint) cmd_lint ;;
  ci-checks) cmd_ci_checks ;;
  py) cmd_py "$@" ;;
  research) cmd_research "$@" ;;
  security) cmd_security "$@" ;;
  plugin) cmd_plugin ;;
  wheel) cmd_wheel ;;
  e2e) cmd_e2e ;;
  compat) cmd_compat "$@" ;;
  desktop) cmd_desktop "$@" ;;
  desktop-capture) cmd_desktop_capture "$@" ;;
  site-media) cmd_site_media ;;
  searxng-up) cmd_searxng_up ;;
  searxng-test) cmd_searxng_test ;;
  searxng-down) cmd_searxng_down ;;
  live) cmd_live ;;
  live-research) cmd_live_research "$@" ;;
  full) cmd_full ;;
  clean) cmd_clean "$@" ;;
  *) usage; exit 2 ;;
esac
