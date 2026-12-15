"""Serpentine (meander) poly resistors: a long res_poly folded into `legs`
legs joined by poly U-turns -- one continuous body, contacts at its two ends
only, one guard ring (bench/primitives/_klayout_serpentine.py). The KLayout
res_poly PCell draws only one straight strip, so a 56 um resistor is a
1.9 x 61.6 um cell; folded, it can be near square.

Resistance: the body keeps the straight resistor's square count
(cells/serpentine_plan.py, shared with the res_serpentine PCell, has the
arithmetic; leg_length() solves it for each leg's length).

Like a FET's finger arrays (gen_array), the folds are cell candidates the
placer chooses among: `<abstract>_X1_Y1` is the straight PCell resistor,
`<abstract>_X1_Y1_S<legs>` a meander (pick_legs_set: one per aspect target
in gen_array.ASPECTS). Each comes with a gen_array-format sidecar
(`.array.json`: no PCell rows, every shape a box) so the live KLayout build
draws exactly this cell.
"""
import importlib.util
import json
import math
import pathlib

from bench.pdk.klrun import run_klayout
from bench.primitives.gen_array import ASPECTS, sidecar_path

_SCRIPT = pathlib.Path(__file__).resolve().parent / "_klayout_serpentine.py"
# The fold arithmetic (CORNER_SQ, LEG_MIN_UM, leg_length) is the res_serpentine
# PCell's own, cells/serpentine_plan.py; loaded by file path like the
# interleave planner (primitives/interleave.py).
_spec = importlib.util.spec_from_file_location(
    "sky130_cells_serpentine_plan",
    pathlib.Path(__file__).resolve().parents[1] / "pdk" / "sky130_klayout_pdk" / "python" / "cells"
    / "serpentine_plan.py")
_plan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_plan)
CORNER_SQ, SPACE_NM, LEG_MIN_UM, RING_CLEAR_NM = _plan.CORNER_SQ, _plan.SPACE_NM, _plan.LEG_MIN_UM, _plan.RING_CLEAR_NM
RES_TAP_NM, REV = _plan.RES_TAP_NM, _plan.REV
leg_length, gaps = _plan.leg_length, _plan.gaps
HEAD_NM = 2170            # one contact head beyond the body (the PCell's, w = 0.35)
RING_NM = 2 * (RING_CLEAR_NM + 170 + 125)     # both sides: clearance + tap + psdm enclosure


def estimate(l_um, w_um, legs, space_nm=SPACE_NM):
    """(width, height) um of the cell, estimated."""
    head_w = max(w_um, 0.74)                      # the npc pad around a head
    wdt = (legs - 1) * w_um + sum(gaps(legs, space_nm)) / 1000.0 + head_w + RING_NM / 1000.0
    # an even count ends on the bottom, beside the first head: a U-turn on top, not a head,
    # RES_TAP_NM from the ring instead of RING_CLEAR_NM (poly.9)
    ends = HEAD_NM / 1000.0 + (w_um + (RES_TAP_NM - RING_CLEAR_NM) / 1000.0 if legs % 2 == 0
                               else HEAD_NM / 1000.0)
    hgt = leg_length(l_um, w_um, legs, space_nm) + ends + RING_NM / 1000.0
    return wdt, hgt


def pick_legs(l_um, w_um, aspect=1.0, max_legs=64, space_nm=SPACE_NM):
    """The leg count whose cell comes closest to width / height = `aspect`
    (1 for a straight resistor too short to fold)."""
    best, best_err = 1, None
    for legs in range(1, max_legs + 1):
        try:
            wdt, hgt = estimate(l_um, w_um, legs, space_nm)
        except ValueError:
            break
        err = abs(math.log((wdt / hgt) / aspect))
        if best_err is None or err < best_err:
            best, best_err = legs, err
    return best


def pick_legs_set(l_um, w_um, aspects=ASPECTS, space_nm=SPACE_NM):
    """The leg counts > 1 to build for an L x w resistor: per width/height
    target in `aspects`, the count whose cell comes closest. Sorted, no
    duplicates; empty when it is too short to fold."""
    return sorted({k for k in (pick_legs(l_um, w_um, a, space_nm=space_nm) for a in aspects) if k > 1})


def serpentine_name(abstract, legs):
    return f"{abstract}_X1_Y1_S{int(legs)}"


def generate(rtype, w_um, l_um, legs, out_gds, space_nm=SPACE_NM, ring_clear_nm=RING_CLEAR_NM):
    """Write the serpentine GDS `out_gds` (+ its .array.json sidecar);
    returns {w, h (nm), legs, leg_nm, pitch}."""
    out_gds = pathlib.Path(out_gds)
    side = sidecar_path(out_gds)
    leg = leg_length(l_um, w_um, legs, space_nm)
    proc = run_klayout(str(_SCRIPT), [rtype, str(w_um), f"{leg:.3f}", str(int(legs)), str(int(space_nm)),
                                      str(int(ring_clear_nm)), str(out_gds), str(side)])
    if proc.returncode != 0 or not out_gds.exists() or not side.exists():
        raise RuntimeError(f"serpentine {out_gds.name} failed:\n{proc.stdout[-2000:]}\n{proc.stderr[-4000:]}")
    for line in reversed(proc.stdout.strip().splitlines()):
        if line.startswith("{"):
            return json.loads(line)
    raise RuntimeError(f"serpentine {out_gds.name}: no result line\n{proc.stdout[-2000:]}")
