#!/bin/bash
# Install Arjita from this checkout:
#   1. build the router (make in router/; OpenMP as its Makefile has it);
#   2. symlink the KLayout macros -- router/klayout/pymacros/*.lym and
#      placer/bench/circuits/klayout_macros/arjita_*.lym -- into
#      ${KLAYOUT_HOME:-~/.klayout}/pymacros. An existing symlink of the same
#      name is replaced (its old target is reported); a regular file is never
#      touched (reported, and the script exits 1 at the end);
#   3. point KLayout's sky130 PCells (${KLAYOUT_HOME:-~/.klayout}/python/cells)
#      at this checkout's (placer/bench/pdk/link_klayout_cells.sh: a directory
#      already there is moved aside, never deleted). The layouts the flow
#      builds are made of these PCells;
#   4. PRINT the xschemrc lines to add -- xschemrc is never written.
# Usage: ./install.sh [--no-build] [--no-cells]
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
BUILD=1
CELLS=1
for a in "$@"; do
    case "$a" in
        --no-build) BUILD=0 ;;
        --no-cells) CELLS=0 ;;
        -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
        *) echo "install.sh: unknown argument $a" >&2; exit 2 ;;
    esac
done

if [ "$BUILD" = 1 ]; then
    echo "== building the router (make -C $ROOT/router)"
    make -C "$ROOT/router" -j"$(nproc 2>/dev/null || echo 4)" hanan_router
    test -x "$ROOT/router/hanan_router"
fi

DEST="${KLAYOUT_HOME:-$HOME/.klayout}/pymacros"
echo "== KLayout macros -> $DEST"
mkdir -p "$DEST"
REFUSED=0
for f in "$ROOT"/router/klayout/pymacros/*.lym "$ROOT"/placer/bench/circuits/klayout_macros/arjita_*.lym; do
    b="$(basename "$f")"
    t="$DEST/$b"
    if [ -L "$t" ]; then
        old="$(readlink "$t")"
        if [ "$old" = "$f" ]; then echo "  ok        $b"; continue; fi
        rm -f "$t"
        ln -s "$f" "$t"
        echo "  replaced  $b (was -> $old)"
    elif [ -e "$t" ]; then
        echo "  REFUSED   $t is a regular file, not a symlink: left alone (move it away and re-run)" >&2
        REFUSED=$((REFUSED + 1))
    else
        ln -s "$f" "$t"
        echo "  linked    $b"
    fi
done

if [ "$CELLS" = 1 ]; then
    echo "== KLayout sky130 PCells -> ${KLAYOUT_HOME:-$HOME/.klayout}/python/cells"
    sh "$ROOT/placer/bench/pdk/link_klayout_cells.sh" | sed 's/^/  /'
fi

cat <<EOF

== xschem: add these lines to your xschemrc (~/.xschem/xschemrc), after the
   PDK's xschemrc is sourced -- this script does not edit it:

append XSCHEM_LIBRARY_PATH :$ROOT/placer/bench/circuits/xschem_symbols
append user_startup_commands {
  source $ROOT/placer/bench/circuits/xschem_macros/symm_shortcut.tcl
  source $ROOT/placer/bench/circuits/xschem_macros/sfp_place.tcl
}

== then, in every shell:  source $ROOT/env.sh
EOF
if [ "$REFUSED" -gt 0 ]; then
    echo "install.sh: $REFUSED macro(s) not installed (regular files in the way, see above)" >&2
    exit 1
fi
