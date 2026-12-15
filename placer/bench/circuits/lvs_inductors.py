#!/usr/bin/env python3
"""LVS with spiral inductors (bench/primitives/gen_inductor.py) under Magic +
netgen.

Magic reads the GDS flattened and extracts the coil as plain metal: a, b and
the centre tap come out as one net, and netgen sees no device. The PDK's own
inductors are no better off (Magic: "script-generated subcells", not
extracted). So, for LVS only:

  - prep_gds: in a copy of the GDS, the metal and vias under each inductor
    marker (82/24) are cut out -- the coil -- and replaced by two met5
    stand-ins from the a and b leads to the marker's centre, each through a
    MET5RES (72/13) section: Magic extracts sky130_fd_pr__res_generic_m5
    a-ct and ct-b. The centre tap's met3 lead comes up to the centre through
    a via stack. Everything outside the marker -- leads, pins, routes -- is
    untouched, so every inductor terminal's connection is checked.
  - prep_netlist: each inductor X-card becomes the same two resistors.

    lvs_inductors.py <in.gds> <in.sp> <out.gds> <out.sp>

run_magic_lvs_ind.sh (next to this file) does both and then runs the course
LVS script on the results -- a drop-in for MAGIC_LVS_SCRIPT.
"""
import pathlib
import re
import sys

import klayout.db as db

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from bench.circuits.sp2placement import IND_MODEL_RE  # noqa: E402

MARKER = (82, 24)
M3, V3, M4, V4, M5, M5RES = (70, 20), (70, 44), (71, 20), (71, 44), (72, 20), (72, 13)
CLIPPED = (M3, V3, M4, V4, M5, (69, 20), (69, 44), (68, 20), (68, 44), (67, 20), (67, 44))
STANDIN_W, STANDIN_L = 1, 1             # um: the stand-in resistors' width and length
STANDIN_W_NM, RES_FROM_EDGE_NM = 1000, 3000
STACK_NM = 2000                          # the centre tap's met3 -> met5 stack
RES_MODEL = "sky130_fd_pr__res_generic_m5"


def prep_netlist(src, dst):
    """Write `src` with each inductor X-card replaced by two met5 resistors
    (a-ct, ct-b) to `dst`. Returns how many it replaced."""
    out, n = [], 0
    for line in pathlib.Path(src).read_text().splitlines():
        tok = line.split()
        if tok and tok[0][:1] in "Xx" and any(IND_MODEL_RE.match(t) for t in tok[1:]):
            k = next(i for i, t in enumerate(tok) if IND_MODEL_RE.match(t))
            a, b, ct = tok[1:k][:3]
            # R-cards, as Magic writes them (an X-card is a black box to
            # netgen, pins 1/2 instead of the resistor's end_a/end_b)
            out.append(f"R{tok[0]}_A {a} {ct} {RES_MODEL} w={STANDIN_W} l={STANDIN_L}")
            out.append(f"R{tok[0]}_B {ct} {b} {RES_MODEL} w={STANDIN_W} l={STANDIN_L}")
            n += 1
        else:
            out.append(line)
    text = "\n".join(out) + ("\n" if pathlib.Path(src).read_text().endswith("\n") else "")
    pathlib.Path(dst).write_text(text)
    return n


def _box(x1, y1, x2, y2):
    return db.Box(min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))


def prep_gds(src, dst, top_name=None):
    """Write `src` flattened, each inductor's coil swapped for the LVS
    stand-ins, to `dst`. Returns the number of inductors."""
    ly = db.Layout()
    ly.read(str(src))
    top = ly.cell(top_name) if top_name else ly.top_cell()
    ly.flatten(top.cell_index(), -1, True)
    li = lambda spec: ly.layer(*spec)
    markers = db.Region(top.shapes(li(MARKER))).merged()
    if markers.is_empty():
        ly.write(str(dst))
        return 0
    for spec in CLIPPED:
        shapes = top.shapes(li(spec))
        if shapes.is_empty():
            continue
        kept = db.Region(shapes) - markers
        shapes.clear()
        shapes.insert(kept)
    m5, m3 = db.Region(top.shapes(li(M5))), db.Region(top.shapes(li(M3)))
    n = 0
    for marker in markers.each():
        n += 1
        mreg = db.Region(marker)
        c = marker.bbox().center()
        edge = mreg.sized(10)
        hw = STANDIN_W_NM // 2
        # the a and b leads: met5 cut at the marker edge
        for lead in (m5 & edge).each():
            t = lead.bbox()
            tx, ty = t.center().x, t.center().y
            inward = 1 if c.y > ty else -1
            y0 = ty - inward * 10                       # overlap the lead's end
            top.shapes(li(M5)).insert(_box(tx - hw, y0, tx + hw, c.y + inward * hw))
            top.shapes(li(M5)).insert(_box(tx, c.y - hw, c.x, c.y + hw))
            ry = ty + inward * RES_FROM_EDGE_NM
            top.shapes(li(M5RES)).insert(_box(tx - 2 * hw, ry, tx + 2 * hw, ry + inward * STANDIN_L * 1000))
        # the centre tap's met3 lead: via stack up to met5, met5 to the centre
        for lead in (m3 & edge).each():
            t = lead.bbox()
            tx, ty = t.center().x, t.center().y
            inward = 1 if c.y > ty else -1
            s0 = ty - inward * 10
            stack = _box(tx - STACK_NM // 2, s0, tx + STACK_NM // 2, s0 + inward * STACK_NM)
            for spec in (M3, M4, M5):
                top.shapes(li(spec)).insert(stack)
            sc = stack.center()
            top.shapes(li(V3)).insert(_box(sc.x - 100, sc.y - 100, sc.x + 100, sc.y + 100))
            top.shapes(li(V4)).insert(_box(sc.x - 400, sc.y - 400, sc.x + 400, sc.y + 400))
            top.shapes(li(M5)).insert(_box(tx - hw, sc.y, tx + hw, c.y))
    ly.write(str(dst))
    return n


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 4:
        raise SystemExit("usage: lvs_inductors.py <in.gds> <in.sp> <out.gds> <out.sp>")
    n_gds = prep_gds(argv[0], argv[2])
    n_sp = prep_netlist(argv[1], argv[3])
    print(f"inductors: {n_gds} in the layout, {n_sp} in the netlist -> two met5 resistor stand-ins each")
    return 0 if n_gds == n_sp else 1


if __name__ == "__main__":
    raise SystemExit(main())
