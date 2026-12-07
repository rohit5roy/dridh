# syntax=docker/dockerfile:1
#
# Local desktop E2E image: the same OS and packages as CI's desktop-e2e job
# (ubuntu-24.04 runner, `apt-get install xvfb xdotool imagemagick tesseract-ocr
# ffmpeg libnss3 libgbm1 libasound2t64 libgtk-3-0t64 libxss1`), so OCR and
# rendering match. The OpenCode desktop app is a linux-x86_64 AppImage, so this
# image is always amd64; on an arm64 host Docker runs it under emulation, which
# is much slower than CI (see docs/LOCAL-DOCKER-TESTING.md).
#
# Python 3.13 for the Dridh venv comes from uv (CI uses actions/setup-python 3.13).
# The app itself is downloaded at run time by scripts/test-local.sh desktop,
# digest-verified like CI, and cached in a volume.

FROM --platform=linux/amd64 ubuntu:24.04

ARG UV_VERSION=0.13.7
ENV DEBIAN_FRONTEND=noninteractive \
    UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    PYTHONUNBUFFERED=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git jq python3 python3-venv \
      xvfb xdotool imagemagick tesseract-ocr ffmpeg libnss3 libgbm1 libasound2t64 libgtk-3-0t64 libxss1 \
      squashfs-tools fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    file="uv-x86_64-unknown-linux-gnu.tar.gz"; \
    base="https://github.com/astral-sh/uv/releases/download/${UV_VERSION}"; \
    cd /tmp; curl -fsSLO "${base}/${file}"; curl -fsSLO "${base}/${file}.sha256"; \
    sha256sum -c "${file}.sha256"; \
    tar -xzf "${file}" -C /usr/local/bin --strip-components=1; rm -f "${file}" "${file}.sha256"; \
    test "$(uv --version | cut -d' ' -f2)" = "${UV_VERSION}"; \
    uv python install 3.13; \
    ln -s "$(uv python find 3.13)" /usr/local/bin/python3.13; \
    python3.13 --version

WORKDIR /repo
CMD ["bash"]
