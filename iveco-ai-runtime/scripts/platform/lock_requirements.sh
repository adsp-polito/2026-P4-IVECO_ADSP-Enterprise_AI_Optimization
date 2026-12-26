#!/usr/bin/env bash
# Resolve the exact versions of every dependency (with hashes) for the image: requirements.lock.
# The Dockerfile installs with --require-hashes, so a build never pulls an unexpected package.
# Re-run after changing pyproject.toml, then commit requirements.lock.
set -euo pipefail
cd "$(dirname "$0")/../.."
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/w" -w /w ghcr.io/astral-sh/uv:0.8-python3.12-bookworm-slim@sha256:1e63e300ec9908733d44d2eaa37688dd2c51fc7c1350f8fd046413d05f21486c \
  uv pip compile pyproject.toml --generate-hashes --python-version 3.12 --python-platform x86_64-manylinux_2_28 \
  --no-header --quiet -o requirements.lock
echo "requirements.lock: $(grep -c '==' requirements.lock) packages"
