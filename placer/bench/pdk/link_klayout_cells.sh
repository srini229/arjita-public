#!/bin/sh
# Point KLayout's sky130 PCell package (~/.klayout/python/cells, or
# $KLAYOUT_HOME/python/cells) at this repo's copy, so the GUI always runs the
# same PCells the placer flow generates primitives with -- no manual sync.
# Re-runnable. A real directory already there is moved aside, never deleted.
#
# This repository carries the PCell code only, not the PDK's fixed-layout
# devices (fixed_devices/: BJT, VPP capacitor, photodiode, RF GDS files). When
# the directory moved aside has them, they are linked in here, so KLayout
# keeps offering those PCells; without them the library just leaves them out.
set -e
src=$(cd "$(dirname "$0")/sky130_klayout_pdk/python/cells" && pwd)
dst="${KLAYOUT_HOME:-$HOME/.klayout}/python/cells"
mkdir -p "$(dirname "$dst")"
if [ -L "$dst" ]; then
  rm "$dst"                       # an old link: just repoint it
elif [ -e "$dst" ]; then
  bak="${KLAYOUT_HOME:-$HOME/.klayout}/python-cells.bak-$(date +%Y%m%d-%H%M%S)"
  mv "$dst" "$bak"                # outside python/, so KLayout won't import it
  echo "moved the old $dst to $bak"
  if [ -d "$bak/fixed_devices" ] && [ ! -e "$src/fixed_devices" ]; then
    ln -s "$bak/fixed_devices" "$src/fixed_devices"
    echo "linked the PDK's fixed-layout devices: $src/fixed_devices -> $bak/fixed_devices"
  fi
fi
ln -s "$src" "$dst"
echo "linked $dst -> $src"
if [ ! -e "$src/fixed_devices" ]; then
  echo "note: no fixed_devices/ here, so KLayout will not list the BJT, VPP, photodiode and RF PCells;"
  echo "      to have them, link a PDK's: ln -s <pdk klayout>/python/cells/fixed_devices $src/"
fi
