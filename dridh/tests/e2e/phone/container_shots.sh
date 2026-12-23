#!/usr/bin/env bash
# Takes one journey step's phone-size screenshots in the official Playwright image, as a container of its own (nothing is
# added to the runner or to Dridh's image). It shares the host's network, where the journey's OpenCode server listens.
# Run by chat_journey.py through --on-step; JOURNEY_* name the step, the session and the server. Needs PW_MODULES (a folder
# whose node_modules holds the same Playwright version as the image) and PLAYWRIGHT_IMAGE.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p "${JOURNEY_OUT}/shots"
exec docker run --rm --network host --ipc=host --user "$(id -u):$(id -g)" \
  -v "${PW_MODULES}/node_modules:/pw/node_modules:ro" -v "${here}:/work:ro" -v "${JOURNEY_OUT}/shots:/shots" \
  -e NODE_PATH=/pw/node_modules -e JOURNEY_BASE_URL -e JOURNEY_AUTH_TOKEN -e JOURNEY_PROJECT -e JOURNEY_SESSION -e JOURNEY_STEP \
  -e JOURNEY_SHOTS=/shots "${PLAYWRIGHT_IMAGE}" node /work/shots.cjs
