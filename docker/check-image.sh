#!/bin/bash
# Run the four demos (../demo) in a throwaway container of the Arjita image,
# the way their READMEs say, through the menus:
#   xschem      Arjita > Detect primitives (2, 4), Place & Legalize... and
#               Place, Save schematic as topology... (1, 3)
#   KLayout     (the one Place & Legalize opens) Arjita > Generate Power Grid
#               (2, 3, 4), Route All Nets, Sky130 > Run Magic LVS (placement)
# The container starts as compose.sh starts it (the image's own entrypoint:
# its user, home and desktop session on :1); nothing is published, and the
# demos are copied to ~/arjita there, which is check-out/ here. The desktop
# must also be there for a browser: noVNC on port 6080 (check/novnc_check.py).
#
#   ./check-image.sh [image]      # default srampr/ee5311_iitm:jul_nov_2026-arjita
#
# ARJITA_CHECK_TIMEOUT=<seconds> (540): how long each circuit's KLayout part
# may take; raise it on a machine with few cores (a placement starts many
# processes at once).
#
# One line for noVNC and one per circuit, then PASS (exit 0) only if noVNC
# answers, every circuit placed, routed and ended in "Circuits match
# uniquely.", both menus have their entries, and the detections found what the
# READMEs say. Everything written
# is in check-out/ (check-out/<n>/: xschem.json, klayout.json, the logs).
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGE="${1:-srampr/ee5311_iitm:jul_nov_2026-arjita}"
OUT="$HERE/check-out"
NAME="arjita-check-$$"

docker image inspect "$IMAGE" >/dev/null 2>&1 || { echo "no image $IMAGE: ./build.sh first" >&2; exit 2; }
rm -rf "$OUT" && mkdir -p "$OUT" && cp -r "$HERE/../demo" "$OUT/demo"

cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; }
trap cleanup EXIT
docker run -d --name "$NAME" -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" -e HOST_USER=check \
    -v "$OUT:/home/check/arjita" -v "$HERE/check:/check:ro" "$IMAGE" >/dev/null || exit 2
# the desktop session: the entrypoint's Xvnc on :1
for _ in $(seq 1 150); do
    docker exec "$NAME" test -S /tmp/.X11-unix/X1 2>/dev/null && break
    sleep 0.2
done
docker exec "$NAME" test -S /tmp/.X11-unix/X1 || { echo "the image's desktop session did not start:" >&2; docker logs "$NAME" 2>&1 | tail -20 >&2; exit 2; }

# a login shell, as the desktop session is: /etc/profile.d/arjita.sh sets the tools' environment
docker exec "$NAME" su - check -c "ARJITA_CHECK_TIMEOUT='${ARJITA_CHECK_TIMEOUT:-540}' bash /check/flow.sh"
status=$?
echo "(written: $OUT)"
exit $status
