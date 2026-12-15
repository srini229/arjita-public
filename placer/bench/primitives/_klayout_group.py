"""Runs inside `klrun`. Reads argv = [group_json, out_gds].

Builds a matched-device *group* as a single flat leaf cell:

  * `len(patt)` nf=1 unit FETs on a fixed pitch, in the order given by `patt`
    ("ABBA" -> common centroid, "AB" -> a plain 1:1 mirror pair);
  * one met1 source strap running under the whole array, dropped onto every
    unit's met1 S pad by a vertical met1 stub -- the sources are common in
    both a diff pair (tail node) and a current mirror (ground);
  * for a current mirror, one met1 gate comb across the top shorting every
    unit's upper gate bar, plus a met1 stub tying the A finger's drain into
    it (the diode connection);
  * for a diff pair, one met2 comb per matched net (D1 G1 D2 G2), reached by
    a met1 riser and a via1 from each of that net's fingers -- naming two
    disjoint met1 shapes "D1" does not make them one node, and the router
    would leave all but one of them floating;
  * per-finger relabelling of the unit D/G pins (diff pair -> D1/G1, D2/G2;
    mirror -> IN on the gates and the A drain, OUT on the B drain);
  * a guard ring wrapping the lot, drawn by the PDK's own `draw_gr`, with a
    single labelled met1 B pad tapped onto its bottom arm with an mcon.

Every unit is built with `bulk: None`, so no unit brings its own ring or its
own B pin -- the group's ring is the only bulk contact. Prints one JSON line
with the A/B finger centre x coordinates (nm, in the final cell frame).

GEOMETRY NOTE -- the met1 pad positions of a unit are *not* hard-coded. A
throwaway probe layout is built first and its 68/20 boxes are classified by
the 68/5 label sitting inside them, so the same arithmetic works for any
(w, l): at w=2.0/l=0.5 the gate bar clears the S and D pads in x, at
w=4.0/l=1.0 it runs underneath both of them and the stubs have to be pushed
to the outer edge of each pad.
"""
import json
import os

import pya

from cells.draw_guard_ring import draw_gr
from cells.pdk import take_component
from cells.via_generator import via_generator

group_json, out_gds = argv                                    # noqa: F821
g = json.loads(group_json)

CELL_NAME = os.path.splitext(os.path.basename(out_gds))[0]
KIND = g["kind"]
PATT = list(g["patt"])
PCELL = g["unit"]["pcell"]

unit_params = dict(g["unit"]["params"])
unit_params.setdefault("gate_con_pos", "alternating")
unit_params["nf"] = 1
unit_params["m"] = 1
unit_params["route_to_m1"] = True

if KIND not in ("diff_pair", "current_mirror"):
    raise RuntimeError(f"unknown group kind {KIND!r}")
if PCELL != "nfet":
    # Checked before any layout work: a pfet group additionally needs an nwell
    # around the guard ring, which is not drawn here.
    raise RuntimeError(f"group unit pcell {PCELL!r}: only nfet groups are supported")

# ---------------------------------------------------------------- constants
# All in dbu (= nm; every layout here is dbu 0.001).
#
# sky130 rules that fix these:
#   m1.1  min met1 width                    0.14
#   m1.2  min met1 spacing                  0.14
#   nsdm.2 / psdm.2  min implant spacing    0.38
#   difftap.3 min diff spacing              0.27
# The gutter is set by the implant rule: each unit carries its own nsdm 0.125
# beyond its diffusion, so anything under 0.38 of clear space between units
# leaves two nsdm rectangles too close to merge and too close to be legal.
M1_SP = 140
M1_MIN_W = 140
GUTTER = 400
# Guard ring: same width the single-FET devices use (fet.py fet_01v8_grw), and
# the same 0.32 diff-to-tap spacing draw_fet uses, rounded up for the extra
# implant clearance the ring's own psdm/nsdm frame needs.
GRW = 170
RING_CLEAR = 400
# Source strap: one met1 bar M1_SP below the lowest met1 in the array.
STRAP_H = 230                 # mcon 0.17 + 2 x 0.03 met1 enclosure (m1.4)
STRAP_GAP = M1_SP
# B pad on the ring's bottom arm, mirroring draw_fet._add_bulk_m1_pin.
B_PAD_HALF_W = 200
B_PAD_ENC = 30                # m1.4 met1 enclosure of mcon
# met2 combs that tie a net's matched fingers together. sky130B.lydrc runs the
# AL back-end flow, so the rules that fix these are:
#   via.1a  via1 is exactly 0.15 square       via.2  min via1 spacing   0.17
#   via.4a  min m1 enclosure of via1          0.055
#   via1.5a min m1 enclosure, 2 opposite edges 0.085  (the riser is tall, so
#           its long axis covers this; only the width has to clear 0.055)
#   m2.4    min m2 enclosure of via1          0.055
#   m2.5    min m2 enclosure, 2 opposite edges 0.085 (covered along the bar)
#   m2.1 width 0.14   m2.2 spacing 0.14   m2.6 area 0.0676
V1 = 150
V1_SP = 170
V1_ENC = 55                   # the rule
V1_ENC_PLAN = 70              # what the via placer actually leaves
COMB_H = 300                  # 150 via + 75 met2 enclosure top and bottom
COMB_PITCH = 600              # 300 bar + 300 clear (m2.2 needs 140)
COMB_BASE_GAP = 200           # first band this far above the array
COMB_EXT = 100                # met2 overhang past the outermost riser
COMB_OVER = 150               # met1 riser overhang past the top of its bar --
                              # via1.5a wants 0.085 of met1 on two *opposite*
                              # via edges, and a drain riser is only ~610 wide,
                              # so the pair that has to satisfy it is top and
                              # bottom, not left and right.

DBU = 0.001
L_M1 = (68, 20)
L_M1_LBL = (68, 5)
L_MCON = (67, 44)
L_VIA1 = (68, 44)
L_M2 = (69, 20)
L_M2_LBL = (69, 5)


def _um(v):
    return v * DBU


def _round10(v):
    """Snap to the 10nm grid. `take_component` snaps the guard ring onto the
    5nm manufacturing grid on its way in, so every coordinate handed to it has
    to already be grid-legal or the snap moves the ring out from under us."""
    return int(round(v / 10.0)) * 10


def _shape_boxes(cell, layer_index):
    return [s.bbox() for s in cell.shapes(layer_index).each() if not s.is_text()]


def _shape_texts(cell, layer_index):
    return [(s.text.string, s.text.x, s.text.y)
            for s in cell.shapes(layer_index).each() if s.is_text()]


# --------------------------------------------------- probe: measure one unit
probe = pya.Layout()
probe.dbu = DBU
probe_cell = probe.create_cell("_probe")
_decl = LIB.layout().pcell_declaration(PCELL)                 # noqa: F821
probe_cell.insert(pya.CellInstArray(
    probe.add_pcell_variant(LIB, _decl.id(), unit_params), pya.Trans()))  # noqa: F821
probe.flatten(probe_cell.cell_index(), -1, True)

UB = probe_cell.bbox()
_p_m1 = probe.layer(*L_M1)
_p_lbl = probe.layer(*L_M1_LBL)
_m1_boxes = _shape_boxes(probe_cell, _p_m1)

pads = {}
for _name, _x, _y in _shape_texts(probe_cell, _p_lbl):
    for _b in _m1_boxes:
        if _b.contains(pya.Point(_x, _y)):
            pads.setdefault(_name, []).append(_b)
for _need in ("S", "D", "G"):
    if _need not in pads:
        raise RuntimeError(
            f"unit {PCELL} {unit_params}: no labelled met1 {_need} pad -- the "
            f"group has nothing to strap onto (route_to_m1 skipped it?)")

S_PAD = pads["S"][0]
D_PAD = pads["D"][0]
# "alternating" gate contacts give one gate bar below the channel and one
# above; each is a separate met1 shape, both labelled G, both on the gate net
# through the poly finger itself.
G_BARS = sorted(pads["G"], key=lambda b: b.bottom)
G_BOT, G_TOP = G_BARS[0], G_BARS[-1]

# Vertical met1 stubs. The source stub drops out of the *left* edge of the S
# pad and the drain stub climbs out of the *right* edge of the D pad, each
# backed off M1_SP from the gate bar it has to run past. For a short, wide
# unit the gate bar sits between the two pads and neither stub has to move;
# for a long unit the gate bar spans the whole device and both do.
S_STUB = (S_PAD.left, min(S_PAD.right, G_BOT.left - M1_SP))
D_STUB = (max(D_PAD.left, G_TOP.right + M1_SP), D_PAD.right)
# The drain stub only exists for the mirror's diode connection; a diff pair
# never draws one, so don't fail a diff pair on a constraint it never uses.
_checks = [("source", S_STUB)]
if KIND == "current_mirror":
    _checks.append(("drain", D_STUB))
for _label, (_x0, _x1) in _checks:
    if _x1 - _x0 < M1_MIN_W:
        raise RuntimeError(
            f"unit {PCELL} w={unit_params.get('w')} l={unit_params.get('l')}: the "
            f"{_label} stub would be only {_x1 - _x0}nm wide once backed off "
            f"{M1_SP}nm from the gate bar (met1 minimum is {M1_MIN_W}nm). The pad "
            f"is too narrow to escape past the gate on met1 alone.")

PITCH = UB.width() + GUTTER

# Vertical met1 *risers* that carry a finger up to its met2 comb (diff pair
# only). The drain riser grows rightwards as far as the next unit's leftmost
# met1 allows, because a via1 needs 150 of via plus 55 of met1 either side and
# the bare pad-minus-gate-clearance width can be exactly that with no margin.
G_RISER = (G_TOP.left, G_TOP.right)
D_RISER = (max(D_PAD.left, G_TOP.right + M1_SP),
           min(S_PAD.left + PITCH - M1_SP, D_PAD.right + 400))
for _label, (_x0, _x1) in (("gate", G_RISER), ("drain", D_RISER)):
    # Checked against V1_ENC_PLAN, not the bare V1_ENC rule: at exactly
    # V1 + 2*V1_ENC the via placer's `max(1, ...)` floor would fit one via
    # anyway and land it right on the via.4a limit, defeating the margin.
    if KIND == "diff_pair" and _x1 - _x0 < V1 + 2 * V1_ENC_PLAN:
        raise RuntimeError(
            f"unit {PCELL} w={unit_params.get('w')} l={unit_params.get('l')}: the "
            f"{_label} riser is {_x1 - _x0}nm wide, too narrow to hold a via1 "
            f"with margin ({V1} + 2 x {V1_ENC_PLAN} = {V1 + 2 * V1_ENC_PLAN}nm; "
            f"the bare via.4a minimum is {V1 + 2 * V1_ENC}nm). The matched "
            f"fingers cannot be combed together on met2.")

# ------------------------------------------------------------ place the array
ly = pya.Layout()
ly.dbu = DBU
top = ly.create_cell(CELL_NAME)
M1 = ly.layer(*L_M1)
M1L = ly.layer(*L_M1_LBL)
MCON = ly.layer(*L_MCON)

for i, sym in enumerate(PATT):
    pv = ly.add_pcell_variant(LIB, _decl.id(), unit_params)    # noqa: F821
    top.insert(pya.CellInstArray(pv, pya.Trans(i * PITCH, 0)))
ly.flatten(top.cell_index(), -1, True)

N = len(PATT)
finger_x = {"A": [], "B": []}
for i, sym in enumerate(PATT):
    finger_x.setdefault(sym, []).append(i * PITCH + (UB.left + UB.right) / 2.0)

# ------------------------------------------------ (1) shared source strap
strap_top = G_BOT.bottom - STRAP_GAP
strap_bot = strap_top - STRAP_H
strap_x0 = S_STUB[0]
strap_x1 = S_STUB[1] + (N - 1) * PITCH
top.shapes(M1).insert(pya.Box(strap_x0, strap_bot, strap_x1, strap_top))
for i in range(N):
    top.shapes(M1).insert(pya.Box(S_STUB[0] + i * PITCH, strap_bot,
                                  S_STUB[1] + i * PITCH, S_PAD.top))

# ---------------------------------- (2) mirror: gate comb + diode connection
comb = None
if KIND == "current_mirror":
    comb = pya.Box(G_TOP.left, G_TOP.bottom,
                   G_TOP.right + (N - 1) * PITCH, G_TOP.top)
    top.shapes(M1).insert(comb)
    a_idx = PATT.index("A")
    top.shapes(M1).insert(pya.Box(D_STUB[0] + a_idx * PITCH, D_PAD.bottom,
                                  D_STUB[1] + a_idx * PITCH, G_TOP.top))

# ------------------------------- (2b) diff pair: met2 combs tying the fingers
# A pin whose rects are only *named* the same is not a device: `_gds2lef`
# emits one PORT per pin with every rect as a sibling, the router seeds all of
# them as sources and stops at the first target it reaches, and the rest stay
# floating. So each net that owns more than one finger gets a real met2 comb.
#
# Five nets need combing on a 4-finger pair (S, D1, D2, G1, G2) but only one
# per side fits on met1: the down-stub order is S G1 D1 | S G2 D2 | S G2 D2 |
# S G1 D1, in which no two nets nest -- they interleave, so a single layer
# cannot comb more than one of them without a short. S takes the met1 bar
# below the array; D1/D2/G1/G2 go to met2 bars above it, one per y band, each
# reached by a met1 riser and a via1. Risers of one net cross *under* another
# net's bar freely -- there is no via there, and met1/met2 do not interact.
m2_combs = []                  # (net, met2 box) for the labels further down
if KIND == "diff_pair":
    by_sym = {}
    for i, sym in enumerate(PATT):
        by_sym.setdefault(sym, []).append(i)

    nets = {}                  # net name -> (riser x-range, riser y0, [unit ix])
    for sym, idxs in by_sym.items():
        if len(idxs) < 2:
            continue           # a lone finger has nothing to tie to
        suffix = "1" if sym == "A" else "2"
        nets["D" + suffix] = (D_RISER, D_PAD.bottom, idxs)
        nets["G" + suffix] = (G_RISER, G_TOP.bottom, idxs)

    base_y = max(UB.top, G_TOP.top)
    V1_LAYER = ly.layer(*L_VIA1)
    M2 = ly.layer(*L_M2)
    for band, net in enumerate(sorted(nets)):
        (rx0, rx1), ry0, idxs = nets[net]
        by0 = base_y + COMB_BASE_GAP + band * COMB_PITCH
        by1 = by0 + COMB_H
        vy0, vy1 = by0 + (COMB_H - V1) // 2, by0 + (COMB_H + V1) // 2
        # As many via1 as fit across the riser, centred. Planned against
        # V1_ENC_PLAN rather than the bare V1_ENC minimum so no via ever lands
        # exactly on the enclosure limit.
        avail = (rx1 - rx0) - 2 * V1_ENC_PLAN
        nv = max(1, (avail + V1_SP) // (V1 + V1_SP))
        span = nv * V1 + (nv - 1) * V1_SP
        vx = rx0 + (((rx1 - rx0 - span) // 2) // 5) * 5   # centred, 5nm grid
        for i in idxs:
            dx = i * PITCH
            top.shapes(M1).insert(pya.Box(rx0 + dx, ry0, rx1 + dx, by1 + COMB_OVER))
            for k in range(nv):
                x0 = vx + dx + k * (V1 + V1_SP)
                top.shapes(V1_LAYER).insert(pya.Box(x0, vy0, x0 + V1, vy1))
        bar = pya.Box(rx0 + min(idxs) * PITCH - COMB_EXT, by0,
                      rx1 + max(idxs) * PITCH + COMB_EXT, by1)
        top.shapes(M2).insert(bar)
        m2_combs.append((net, bar))

# ------------------------------------------------------ (3) relabel the pins
# Every unit contributes its own "S"/"D"/"G" texts. Drop them all and put back
# the group's names: the source texts are replaced by a single label on the
# strap, and D/G become per-finger names.
_texts = _shape_texts(top, M1L)
for s in list(top.shapes(M1L).each()):
    if s.is_text():
        top.shapes(M1L).erase(s)

for name, x, y in _texts:
    idx = int((x - UB.left) // PITCH)
    idx = max(0, min(N - 1, idx))
    sym = PATT[idx]
    if name == "S":
        continue                       # one label goes on the strap instead
    if KIND == "diff_pair":
        new = name + ("1" if sym == "A" else "2")
    else:                              # current mirror: gates shorted to A's drain
        new = "IN" if (name == "G" or sym == "A") else "OUT"
    top.shapes(M1L).insert(pya.Text(new, pya.Trans(int(x), int(y))))

top.shapes(M1L).insert(pya.Text(
    "S", pya.Trans((strap_x0 + strap_x1) // 2, (strap_bot + strap_top) // 2)))
if comb is not None:
    top.shapes(M1L).insert(pya.Text("IN", pya.Trans(comb.center().x, comb.center().y)))
# The met2 bar is part of the same connected shape as the met1 fingers it
# combs, so labelling it too just gives the router a second access layer.
if m2_combs:
    M2L = ly.layer(*L_M2_LBL)
    for net, bar in m2_combs:
        top.shapes(M2L).insert(pya.Text(net, pya.Trans(bar.center().x, bar.center().y)))

# ---------------------------------------------------------- (4) guard ring
content = top.bbox()
hole_x0 = _round10(content.left - RING_CLEAR)
hole_y0 = _round10(content.bottom - RING_CLEAR)
hole_x1 = _round10(content.right + RING_CLEAR)
hole_y1 = _round10(content.top + RING_CLEAR)

ring_cell = ly.create_cell("_ring")
draw_gr(cell=ring_cell,
        in_w=_um(hole_x1 - hole_x0), in_l=_um(hole_y1 - hole_y0),
        grw=_um(GRW), con_lev="li", implant_type="psdm")   # nfet: p+ tap ring
top.insert(pya.CellInstArray(ring_cell.cell_index(),
                             pya.Trans(hole_x0, hole_y0)))

# B pin: a met1 pad on the ring's bottom arm, strapped to the ring li1 with an
# mcon, exactly the way draw_fet._add_bulk_m1_pin taps a single device's ring.
arm_y1, arm_y0 = hole_y0, hole_y0 - GRW
b_cx = _round10((hole_x0 + hole_x1) // 2)
b_x0, b_x1 = b_cx - B_PAD_HALF_W, b_cx + B_PAD_HALF_W
b_y0, b_y1 = arm_y0 - B_PAD_ENC, arm_y1 + B_PAD_ENC
top.shapes(M1).insert(pya.Box(b_x0, b_y0, b_x1, b_y1))
mcon_cell = ly.create_cell("_bcon")
take_component(via_generator(x_range=(_um(b_x0 + 50), _um(b_x1 - 50)),
                             y_range=(_um(arm_y0), _um(arm_y1)),
                             via_layer=L_MCON, via_size=(0.17, 0.17),
                             via_enclosure=(0.03, 0.03), via_spacing=(0.19, 0.19)),
                mcon_cell)
if mcon_cell.bbox().empty():
    raise RuntimeError("guard-ring B pad: via_generator produced no mcon")
top.insert(pya.CellInstArray(mcon_cell.cell_index(), pya.Trans()))
top.shapes(M1L).insert(pya.Text("B", pya.Trans(b_cx, (b_y0 + b_y1) // 2)))

ly.flatten(top.cell_index(), -1, True)
for _c in list(ly.each_cell()):
    if _c.cell_index() != top.cell_index():
        ly.delete_cell(_c.cell_index())

# ------------------------------------------------------- normalise and write
bb = top.bbox()
top.transform(pya.Trans(pya.Trans.R0, -bb.left, -bb.bottom))
ly.write(out_gds)

print(json.dumps({
    "cell": CELL_NAME,
    "pitch": PITCH,
    "unit_bbox": [UB.left, UB.bottom, UB.right, UB.top],
    "bbox": [top.bbox().width(), top.bbox().height()],
    "A_finger_x": [v - bb.left for v in finger_x.get("A", [])],
    "B_finger_x": [v - bb.left for v in finger_x.get("B", [])],
}))
