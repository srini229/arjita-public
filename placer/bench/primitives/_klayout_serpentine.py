"""Runs inside `klrun`: one serpentine (meander) poly resistor, drawn by
cells/draw_res_serpentine.py -- the res_serpentine PCell's own drawing, so
the placer's cell and a PCell of the same parameters are the same.

argv = [type, w_um, leg_len_um, legs, space_nm, ring_clear_nm, out_gds, out_side]
  leg_len_um  each leg's straight body length (gen_serpentine.leg_length
              turns the device's total L into this)

Writes the flat, labelled GDS, lower-left at (0, 0), and prints its size.
`out_side`: the sidecar in the finger arrays' format (gen_array), so the
live KLayout build draws the same cell -- no PCell rows, every shape as a
box: {"rows": [], "shapes": [[layer, datatype, x0, y0, x1, y1], ...],
"serpentine": {"legs", "leg_nm", "space_nm", "rev"}} -- rev: serpentine_plan.REV, the
drawing's revision (an older cell in a primitive cache is drawn again).
"""
import json
import os

import pya

from cells.draw_res_serpentine import draw
from cells.serpentine_plan import REV

rtype, w_um, leg_um, legs, space, ring_clear, out_gds, out_side = argv  # noqa: F821
w_um, leg_um, legs, space, ring_clear = float(w_um), float(leg_um), int(legs), int(space), int(ring_clear)
NAME = os.path.splitext(os.path.basename(out_gds))[0]

ly, top, info = draw(LIB, rtype, w_um, leg_um, legs, space, ring_clear, name=NAME)  # noqa: F821
bb = top.bbox()
top.write(out_gds)

boxes = []
for li in ly.layer_indexes():
    info_l = ly.get_info(li)
    for p in pya.Region(top.shapes(li)).merged().decompose_trapezoids_to_region().each():
        if not p.is_box():
            raise RuntimeError(f"serpentine: a non-rectangular piece on {info_l}: {p}")
        b = p.bbox()
        boxes.append([info_l.layer, info_l.datatype, b.left, b.bottom, b.right, b.top])
with open(out_side, "w") as f:
    json.dump({"rows": [], "shapes": boxes,
               "serpentine": {"legs": legs, "leg_nm": info["leg_nm"], "space_nm": space, "rev": REV}}, f)
print(json.dumps({"w": bb.width(), "h": bb.height(), "legs": legs, "leg_nm": info["leg_nm"],
                  "pitch": info["pitch"]}))
