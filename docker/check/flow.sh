#!/bin/bash
# In the container, as the image's user, from check-image.sh: noVNC, then the four demos.
set -uo pipefail
# what a terminal of the desktop session has: the session's display, and ~/.bashrc ($PDK_ROOT)
export DISPLAY=:1
set +u; . "$HOME/.bashrc"; set -u
W="$HOME/arjita"
export ARJITA_CHECK_TIMEOUT="${ARJITA_CHECK_TIMEOUT:-540}"      # per circuit, KLayout's part (klayout_check.py)
# the KLayout-side driver: an autorun macro in the user's own KLayout home, idle unless
# $ARJITA_CHECK_OUT is set (klayout_check.py)
cp /check/arjita_check.lym "$HOME/.klayout/pymacros/"

fail=0
# the same desktop in a browser: the entrypoint's websockify (noVNC) on port 6080
python3 /check/novnc_check.py || fail=1
# the folder shared with the host is ~/arjita: the desktop's own terminal opens in it
if grep -qsx "Exec=xfce4-terminal --working-directory=$W" "$HOME"/.config/autostart/*.desktop && [ -d "$W/demo" ]; then
    echo "shared folder: ~/arjita, where the desktop's terminal opens"
else
    echo "shared folder: FAILED: the desktop's terminal does not open in ~/arjita ($(grep -hs '^Exec=' "$HOME"/.config/autostart/*.desktop | head -1))"
    fail=1
fi

#       folder             schematic        detect grid save-topology  topologies.yaml from
for spec in \
    "1_inverter         inverter         0 0 1 -" \
    "2_strongarm_latch  strongarm_latch  1 1 0 1_inverter" \
    "3_ota              ota              0 1 1 -" \
    "4_ldo              ldo              1 1 0 3_ota"; do
    set -- $spec
    dir=$1; stem=$2; detect=$3; grid=$4; save=$5; from=$6
    out="$W/$dir"; mkdir -p "$out"
    cd "$W/demo/$dir" || exit 2
    [ "$from" = - ] || cp "../$from/topologies.yaml" . || { echo "$dir: no ../$from/topologies.yaml"; fail=1; continue; }
    export ARJITA_CHECK_OUT="$out" ARJITA_CHECK_DIR="$W/demo/$dir" ARJITA_CHECK_STEM="$stem" \
           ARJITA_CHECK_DETECT="$detect" ARJITA_CHECK_GRID="$grid" ARJITA_CHECK_SAVE="$save" \
           ARJITA_CHECK_DRIVER=/check/klayout_check.py
    t0=$(date +%s)
    # xschem as the README starts it; the script works the Arjita menu and leaves when KLayout is done
    timeout -k 10 $((ARJITA_CHECK_TIMEOUT + 360)) xschem --script /check/xschem_check.tcl "$stem.sch" > "$out/xschem.log" 2>&1
    # (when it had to be stopped: the windows that were up, e.g. a dialog nobody answered)
    [ $? -lt 124 ] || xwininfo -root -tree 2>/dev/null | grep '"' > "$out/windows-at-timeout.txt"
    pkill -u "$(id -u)" -x klayout 2>/dev/null; sleep 1; pkill -9 -u "$(id -u)" -x klayout 2>/dev/null
    # The course's "Sky130 > Run Magic LVS" shows, in KLayout's LVS browser, what this converter
    # makes of Magic's netlist and the schematic -- not netgen's verdict. Run it as that macro
    # does, on the files the LVS above left: the browser must say what netgen said.
    ( cd "$W/demo/$dir/arjita_work" 2>/dev/null \
      && MAGIC_LVS_GDS="${stem}_lvs_ind.gds" MAGIC_LVS_EXT="$stem.ext" MAGIC_LVS_LAYOUT_SPICE="${stem}_lvs.spice" \
         MAGIC_LVS_REF_SPICE="${stem}_lvs_ind.sp" MAGIC_LVS_TOP="$stem" MAGIC_LVS_OUT="$out/lvs_browser.lvsdb" \
         timeout -k 10 180 klayout -zz -b -r /cad/share/pdk/scripts/magic_lvs_to_lvsdb.py ) > "$out/lvs_browser.log" 2>&1
    python3 /check/verdict.py "$dir" "$out" "$(( $(date +%s) - t0 ))" || fail=1
done
python3 /check/verdict.py --menus "$W" || fail=1
if [ "$fail" = 0 ]; then echo PASS; else echo FAIL; fi
exit $fail
