# syntax=docker/dockerfile:1
#
# Local desktop E2E image: the same OS and packages as CI's desktop-e2e job
# (ubuntu-24.04 runner, `apt-get install xvfb xdotool imagemagick tesseract-ocr
# ffmpeg libnss3 libgbm1 libasound2t64 libgtk-3-0t64 libxss1`), so OCR and
# rendering match. The OpenCode desktop app ships a Linux AppImage for both
# x86_64 and arm64, so this image is built for the host's own architecture: native
# on Apple silicon (no emulation, no Rosetta), amd64 like CI elsewhere.
#
# Python 3.13 for the Dridh venv comes from uv (CI uses actions/setup-python 3.13).
# The app itself is downloaded at run time by scripts/test-local.sh desktop,
# digest-verified like CI, and cached in a volume.

FROM ubuntu:24.04

ARG UV_VERSION=0.13.7
ENV DEBIAN_FRONTEND=noninteractive \
    UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    PYTHONUNBUFFERED=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git jq python3 python3-venv \
      xvfb xdotool imagemagick tesseract-ocr ffmpeg libnss3 libgbm1 libasound2t64 libgtk-3-0t64 libxss1 libxkbcommon-x11-0 \
      squashfs-tools fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

# uv from PyPI, pinned, as in docker/dridh-test (GitHub's release-asset host is not reachable from every network).
RUN set -eux; \
    python3 -m venv /opt/uv-tool; \
    /opt/uv-tool/bin/pip install --no-cache-dir --disable-pip-version-check "uv==${UV_VERSION}"; \
    ln -s /opt/uv-tool/bin/uv /usr/local/bin/uv; \
    test "$(uv --version | cut -d' ' -f2)" = "${UV_VERSION}"; \
    uv python install 3.13; \
    ln -s "$(uv python find 3.13)" /usr/local/bin/python3.13; \
    python3.13 --version

# glow renders Dridh's documents in the terminal panel (dridh install also installs it when missing); pinned and
# checksum-verified by the same code as dridh install.
COPY dridh/src/dridh/install/glow.py /tmp/glow.py
RUN python3 /tmp/glow.py --into /usr/local/bin && glow --version && rm /tmp/glow.py

WORKDIR /repo
CMD ["bash"]
