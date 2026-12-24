# syntax=docker/dockerfile:1
#
# Local Dridh test image. Mirrors the CI toolchain (`.github/actions/setup` and
# `dridh/tests/e2e/Dockerfile`): Python 3.13, uv 0.13.7, Node.js 24.22.2, the
# newest OpenCode CLI from npm, plus tmux and screenshot fonts for the TUI smoke.
# Dependency layers (uv, npm, OpenCode) are separated from the repository mount,
# so code changes never trigger a rebuild: the image holds the toolchain, while
# `uv sync --frozen` runs inside the container against the mounted lock files.
#
# Build context: the repository root.
#   docker build -f docker/dridh-test/Dockerfile -t dridh-test .
# Normal use is through compose (`docker/compose.yml`) and `scripts/test-local.sh`,
# which mount the checkout at /repo and keep caches in named volumes.

ARG PYTHON_VERSION=3.13.18
ARG NODE_VERSION=24.22.2
ARG UV_VERSION=0.13.7

ARG OPENCODE_CLI_VERSION=2.6.7
FROM python:${PYTHON_VERSION}-slim-bookworm AS base

ARG NODE_VERSION
ARG UV_VERSION

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_CACHE_DIR=/opt/uv-cache \
    npm_config_cache=/opt/npm-cache

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl xz-utils procps git tmux fonts-dejavu-core \
      ffmpeg gifsicle fonts-noto-color-emoji \
 && rm -rf /var/lib/apt/lists/*

# Node.js 24, pinned and checksum-verified like the E2E image.
RUN set -eux; \
    case "$(dpkg --print-architecture)" in \
      amd64) NODE_ARCH=x64 ;; \
      arm64) NODE_ARCH=arm64 ;; \
      *) echo "unsupported architecture" >&2; exit 1 ;; \
    esac; \
    base="https://nodejs.org/dist/v${NODE_VERSION}"; \
    file="node-v${NODE_VERSION}-linux-${NODE_ARCH}.tar.xz"; \
    cd /tmp; \
    curl -fsSLO "${base}/${file}"; \
    curl -fsSL -o SHASUMS256.txt "${base}/SHASUMS256.txt"; \
    grep " ${file}\$" SHASUMS256.txt | sha256sum -c -; \
    tar -xJf "${file}" -C /usr/local --strip-components=1; \
    rm -f "${file}" SHASUMS256.txt; \
    test "$(node --version)" = "v${NODE_VERSION}"

RUN pip install --no-cache-dir "uv==${UV_VERSION}" \
 && test "$(uv --version | cut -d' ' -f2)" = "${UV_VERSION}"

# Newest OpenCode CLI from npm, as CI installs it per run. Refresh with a rebuild.
RUN mkdir -p /opt/opencode-cli && cd /opt/opencode-cli \
 && npm init -y >/dev/null \
 && npm install --no-audit --no-fund "@opencode/cli@${OPENCODE_CLI_VERSION}" \
 && ./node_modules/.bin/opencode --version

# The Docker client, compose and buildx plugins (the E2E builds with BuildKit, as CI does), from Docker's own Debian repository (its signing key checked by fingerprint),
# pinned. Used only by the `runner` service (docker/compose.yml): tests that start containers run inside this image
# and reach the host's Docker through its socket, so no test runs on the host itself.
ARG DOCKER_CLI_VERSION=5:29.10.1-1~debian.12~bookworm
ARG DOCKER_COMPOSE_VERSION=5.8.1-1~debian.12~bookworm
ARG DOCKER_BUILDX_VERSION=0.39.1-1~debian.12~bookworm
RUN set -eux; \
    apt-get update; apt-get install -y --no-install-recommends gnupg; \
    install -m 0755 -d /etc/apt/keyrings; \
    curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc; \
    gpg --show-keys --with-colons /etc/apt/keyrings/docker.asc | grep -q '^fpr:::::::::9DC858229FC7DD38854AE2D88D81803C0EBFCD88:'; \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian bookworm stable" \
      > /etc/apt/sources.list.d/docker.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends "docker-ce-cli=${DOCKER_CLI_VERSION}" "docker-compose-plugin=${DOCKER_COMPOSE_VERSION}" \
      "docker-buildx-plugin=${DOCKER_BUILDX_VERSION}"; \
    rm -rf /var/lib/apt/lists/*; \
    docker --version; docker compose version; docker buildx version

# glow renders Dridh's documents in the terminal panel (dridh install also installs it when missing); pinned and
# checksum-verified by the same code as dridh install. Python tests use a stand-in (tests/conftest.py).
COPY dridh/src/dridh/install/glow.py /tmp/glow.py
RUN python3 /tmp/glow.py --into /usr/local/bin && glow --version && rm /tmp/glow.py

ENV DRIDH_OPENCODE_BIN=/opt/opencode-cli/node_modules/.bin/opencode \
    PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin

WORKDIR /repo/dridh
CMD ["bash"]
