#!/bin/bash
# Build the image from an already staged directory (STAGE_ONLY=1 ./build.sh
# in the Arjita repository) -- no repository needed: Dockerfile, patches/,
# arjita-env.sh and src/{placer,router,gui}.tar + src/VERSIONS are everything.
# On an Apple-silicon Mac:
#   ./build-staged.sh                     # native arm64
#   PLATFORM=linux/amd64 ./build-staged.sh
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"
test -f src/placer.tar -a -f src/router.tar -a -f src/gui.tar -a -f src/VERSIONS || {
    echo "src/ not staged: run STAGE_ONLY=1 ./build.sh in the Arjita repository" >&2; exit 1; }
BASE="${BASE:-srampr/ee5311_iitm:jul_nov_2026}"
ARCH="$(uname -m)"; case "$ARCH" in arm64|aarch64) ARCH=arm64 ;; x86_64) ARCH=amd64 ;; esac
PLATFORM="${PLATFORM:-linux/$ARCH}"
TAG="${TAG:-srampr/ee5311_iitm:jul_nov_2026-arjita-${PLATFORM##*/}}"
SHA="$(awk '/^arjita /{print $2}' src/VERSIONS)"
docker build --platform "$PLATFORM" --build-arg BASE="$BASE" \
    --label "arjita.commit=$SHA" -t "$TAG" .
echo "built $TAG for $PLATFORM (arjita ${SHA:0:7})"
