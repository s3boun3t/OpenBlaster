#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail
mkdir -p "$RUNNER_TEMP/openblaster-packages"
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
  --user "$(id -u):$(id -g)" \
  --mount "type=bind,source=$GITHUB_WORKSPACE,target=/app" \
  --mount "type=bind,source=$RUNNER_TEMP/openblaster-packages,target=/artifacts" \
  --workdir /app openblaster-alpha-ci bash .github/ci/run.sh "$1"
