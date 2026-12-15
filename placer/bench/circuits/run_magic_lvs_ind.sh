#!/bin/bash
# Magic + netgen LVS for layouts with spiral inductors (gen_inductor.py): a
# drop-in for the course script, same arguments --
#
#   run_magic_lvs_ind.sh <layout.gds> <netlist.sp> <top cell>
#
# -- e.g. for KLayout's "Run Magic LVS (placement)":
#   export MAGIC_LVS_SCRIPT=<signal_flow_placer>/bench/circuits/run_magic_lvs_ind.sh
#
# Each inductor's coil (metal under the 82/24 marker) is swapped, in copies
# of the GDS and the netlist, for two met5 resistors a-ct and ct-b that Magic
# extracts and netgen compares (lvs_inductors.py); then the course script
# (COURSE_MAGIC_LVS, default /cad/share/pdk/scripts/run_magic_lvs.sh) runs on
# the copies, in the current directory as before (comp.out). Without
# inductors the files pass through unchanged.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GDS="${1:?usage: run_magic_lvs_ind.sh <layout.gds> <netlist.sp> <top cell>}"
NET="${2:?usage: run_magic_lvs_ind.sh <layout.gds> <netlist.sp> <top cell>}"
TOP="${3:?usage: run_magic_lvs_ind.sh <layout.gds> <netlist.sp> <top cell>}"
COURSE="${COURSE_MAGIC_LVS:-/cad/share/pdk/scripts/run_magic_lvs.sh}"
OUT_GDS="${TOP}_lvs_ind.gds"
OUT_NET="${TOP}_lvs_ind.sp"
python3 "$HERE/lvs_inductors.py" "$GDS" "$NET" "$OUT_GDS" "$OUT_NET"
exec "$COURSE" "$OUT_GDS" "$OUT_NET" "$TOP"
