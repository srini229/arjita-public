"""One serpentine (meander) poly resistor -- `legs` vertical poly legs at
`space` apart, joined by poly U-turns at alternating ends into ONE continuous
resistor body, contact heads only on the first leg (PLUS) and the last
(MINUS), optionally one guard ring around the lot. Drawn by the
res_serpentine PCell and by the placer's generator
(bench/primitives/_klayout_serpentine.py), so both give the same cell.

The heads are cut from a live res_poly PCell leg (gr=0) of the same type and
width, so every head shape is the PCell's own; only the legs, the U-turns,
the body marker and the ring are drawn here.
"""
import pya

from .draw_guard_ring import draw_gr
from .serpentine_plan import RES_TAP_NM, gaps

POLY, MARK, LBL = (66, 20), (66, 13), (68, 5)
GRW = 170


def draw(lib, rtype, w_um, leg_um, legs, space, ring_clear, gr=True, name="res_serpentine"):
    """(layout, cell, {"leg_nm", "pitch"}): the flat, labelled serpentine in
    a new layout (dbu 1 nm), lower-left at (0, 0). leg_um: each leg's
    straight body length (serpentine_plan.leg_length); space, ring_clear in
    nm."""
    ly = pya.Layout()
    ly.dbu = 0.001
    L = {k: ly.layer(*k) for k in (POLY, MARK, LBL)}

    # --- one PCell leg, for its heads
    probe = ly.create_cell("_leg")
    decl = lib.layout().pcell_declaration("res_poly")
    probe.insert(pya.CellInstArray(ly.add_pcell_variant(lib, decl.id(), {
        "type": rtype, "len": leg_um, "w": w_um, "gr": 0, "label_pins": True}), pya.Trans()))
    ly.flatten(probe.cell_index(), -1, True)
    mark = pya.Region(probe.begin_shapes_rec(L[MARK])).bbox()
    x0, x1, y0, y1 = mark.left, mark.right, mark.bottom, mark.top
    w = x1 - x0
    BIG = 10 ** 7

    def head(side):
        """{layer index: Region} and [(text, x, y)] of the head beyond the body
        end `side` ("bottom" | "top"), x relative to the leg's left edge."""
        clip = pya.Region(pya.Box(-BIG, -BIG, BIG, y0) if side == "bottom" else pya.Box(-BIG, y1, BIG, BIG))
        shapes, texts = {}, []
        for li in ly.layer_indexes():
            reg = pya.Region(probe.begin_shapes_rec(li)) & clip
            if not reg.is_empty():
                shapes[li] = reg.moved(-x0, 0)
            for s in probe.shapes(li).each():
                if s.is_text() and clip.bbox().contains(pya.Point(s.text.x, s.text.y)):
                    texts.append((li, s.text.x - x0, s.text.y))
        return shapes, texts

    heads = {"bottom": head("bottom"), "top": head("top")}

    top = ly.create_cell(name)
    pitch = w + space
    xs = [0]                                               # each leg's left edge
    for g in gaps(legs, space):
        xs.append(xs[-1] + w + g)
    body = pya.Region()
    for i in range(legs):
        lx = xs[i]
        body.insert(pya.Box(lx, y0, lx + w, y1))
        if i + 1 < legs:                                   # U-turn to the next leg: top after an even leg
            if i % 2 == 0:
                body.insert(pya.Box(lx, y1, xs[i + 1] + w, y1 + w))
            else:
                body.insert(pya.Box(lx, y0 - w, xs[i + 1] + w, y0))
    body.merge()
    top.shapes(L[POLY]).insert(body)
    top.shapes(L[MARK]).insert(body)

    last = legs - 1
    ends = [(0, "bottom", "PLUS"), (last, "bottom" if last % 2 else "top", "MINUS")]
    for i, side, pin in ends:
        shapes, texts = heads[side]
        for li, reg in shapes.items():
            top.shapes(li).insert(reg.moved(xs[i], 0))
        for li, tx, ty in texts:
            top.shapes(li).insert(pya.Text(pin, pya.Trans(xs[i] + tx, ty)))
    poly = pya.Region(top.shapes(L[POLY])).merged()
    top.shapes(L[POLY]).clear()
    top.shapes(L[POLY]).insert(poly)

    # --- guard ring (no pin, like the single res_poly's own gr=1 ring)
    if gr:
        # ring_clear round everything, RES_TAP_NM round the resistor body (poly.9)
        content = top.bbox().enlarged(ring_clear, ring_clear) + body.bbox().enlarged(RES_TAP_NM, RES_TAP_NM)
        hx0, hy0 = content.left // 10 * 10, content.bottom // 10 * 10          # outward to 10 nm
        hx1, hy1 = -(-content.right // 10) * 10, -(-content.top // 10) * 10
        hx0, hy0, hx1, hy1 = (int(round(v / 10.0)) * 10 for v in (hx0, hy0, hx1, hy1))
        ring = ly.create_cell("_ring")
        draw_gr(cell=ring, in_w=(hx1 - hx0) * 0.001, in_l=(hy1 - hy0) * 0.001, grw=GRW * 0.001,
                con_lev="li", implant_type="psdm")
        top.insert(pya.CellInstArray(ring.cell_index(), pya.Trans(hx0, hy0)))
    ly.flatten(top.cell_index(), -1, True)
    for c in list(ly.each_cell()):
        if c.cell_index() != top.cell_index():
            ly.delete_cell(c.cell_index())
    bb = top.bbox()
    top.transform(pya.Trans(pya.Trans.R0, -bb.left, -bb.bottom))
    return ly, top, {"leg_nm": y1 - y0, "pitch": pitch}
