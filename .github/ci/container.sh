#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail
mkdir -p "$RUNNER_TEMP/openblaster-packages"
source_dir=${CI_SOURCE_DIR:-$GITHUB_WORKSPACE}
mounts=(--mount "type=bind,source=$source_dir,target=/src,readonly"
        --mount "type=bind,source=$RUNNER_TEMP/openblaster-packages,target=/artifacts")
if [[ "$1" != compile ]]; then
    # The digest comes from the compile job output, independently of the archive.
    archive="$RUNNER_TEMP/runtime.tar.gz"
    [[ "${RUNTIME_SHA256:-}" =~ ^[0-9a-f]{64}$ ]]
    printf '%s  %s\n' "$RUNTIME_SHA256" "$archive" | sha256sum --strict -c -
    bundle=$(mktemp -d "$RUNNER_TEMP/runtime.XXXXXXXX")
    tar -xzf "$archive" -C "$bundle" --no-same-owner --same-permissions
    mounts+=(--mount "type=bind,source=$bundle,target=/runtime,readonly"
             --mount "type=bind,source=$bundle/test-root,target=/app,readonly")
fi
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
  --user "$(id -u):$(id -g)" "${mounts[@]}" \
  --workdir /src openblaster-alpha-ci bash .github/ci/run.sh "$1"
