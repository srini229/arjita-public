#!/bin/bash
# Build the Arjita image on top of the EE5311 image, from THIS repository.
#
#   ./build.sh                      # amd64, loaded into the local docker
#   REF=<commit> TAG=<image:tag> ./build.sh
#
# Sources come from `git archive` of this repository's commit (default HEAD):
# committed files only, so untracked/ignored files in the working copy never
# reach the image. One tar per part -- src/placer.tar, src/router.tar,
# src/gui.tar -- installed as /opt/arjita/{placer,router,gui}. Nothing is pushed.
#
#   PLATFORM=linux/arm64 ./build.sh # arm64 (Apple silicon), under qemu here;
#                                   # tagged <TAG>-arm64 unless TAG is given
#   STAGE_ONLY=1 ./build.sh         # just stage src/ -- the directory is then
#                                   # self-contained: copy it to an arm64 machine
#                                   # (a Mac with Docker) and run ./build-staged.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"               # the Arjita repository (this dir is its docker/)
REF="${REF:-HEAD}"
BASE="${BASE:-srampr/ee5311_iitm:jul_nov_2026}"
PLATFORM="${PLATFORM:-}"
if [ -n "$PLATFORM" ] && [ "$PLATFORM" != linux/amd64 ]; then
    TAG="${TAG:-srampr/ee5311_iitm:jul_nov_2026-arjita-${PLATFORM##*/}}"
fi
TAG="${TAG:-srampr/ee5311_iitm:jul_nov_2026-arjita}"

cd "$HERE"
rm -rf src && mkdir src
for part in placer router gui; do
    git -C "$REPO" archive -o "$HERE/src/$part.tar" "$REF:$part"
done
SHA="$(git -C "$REPO" rev-parse "$REF")"
{
    printf 'arjita %s\nbase %s\n' "$SHA" "$BASE"
    git -C "$REPO" show "$REF:VERSIONS" | sed 's/^/source: /'
} > src/VERSIONS
if [ -n "${STAGE_ONLY:-}" ]; then
    echo "staged $HERE/src (arjita ${SHA:0:7}); build with ./build-staged.sh"
    exit 0
fi

docker build ${PLATFORM:+--platform "$PLATFORM"} --build-arg BASE="$BASE" \
    --label "arjita.commit=$SHA" -t "$TAG" .
echo "built $TAG (arjita ${SHA:0:7})"
echo "run:  EE5311_IMAGE=$TAG EE5311_SAVED=${TAG%%:*}:arjita-saved <ee5311 compose.sh> up"
