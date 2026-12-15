"""An interleaved FET group drawn as one cell: several devices sharing a
source (a differential pair, a current mirror) as one array of units in the
order cells/interleave_plan.py planned. Shared by the placer's klrun script
(bench/primitives/_klayout_interleave.py) and the fet_array PCell's
interleaved arrangements.

build(lib, pcell, base, grid, labels, sym=False, name="INTERLEAVE")
  lib     the skywater130 pya.Library
  pcell   "nfet" or "pfet"
  base    the PCell parameters of one finger (type, w per finger, l, bulk ...)
  grid    rows (bottom first) of device indices, None for a dummy unit
  labels  {"s": label, "devices": [{"d": label, "g": label}, ...]} -- the pin
          text of every net; equal labels are one net (a mirror's common
          gate, a diode's gate and drain)
  sym     matched devices (see below)

A unit is two fingers of one device, S D S; a row is ONE PCell of 2C fingers
(route_to_m1 off: it draws diffusion, poly with a contact head per finger on
top, and an li1 stripe on every S/D), so neighbouring units share their
source diffusion. The wiring is drawn, not routed:

  below a row   a met2 track per net that lands there -- the source, then each
                drain -- and on every S/D li1 stripe an mcon, a met1 drop to
                its net's track, a via1 there
  above a row   a met2 track per gate net; every finger's poly-contact pad an
                mcon, a met1 riser to its device's track, a via1
  left          a met1 strap per net with more than one track (several rows, a
                diode's gate and drain), a via1 on each of its tracks
  dummies       a dummy unit's drain and gates go to the source: off, and in
                the LVS netlist as source-shorted devices

sym (matched devices): the top half of the rows is drawn as the mirror
image of the bottom half -- rows, bands and wiring reflected top to bottom,
each net renamed by the device permutation that reflects the grid (A<->B in a
pair). Needs an even row count and such a permutation (interleave_plan.mirror_map);
then mirrored devices see the very same wiring: GA = GB, DA = DB, except the
met1 straps left of the array, which can't mirror (their order is fixed).

Returns the flat cell (lower-left at 0,0, pins labelled on their met2 tracks)
and the sidecar dict in the multiplier arrays' format, which sfp_build_pcells.py
rebuilds from live PCells: {"rows": [{"nf", "trans", "gate_con_pos",
"params"}], "shapes", "labels", "w", "h"} plus "grid", "dummies" and "sym";
(layout, top cell, sidecar).
"""
import pya

DIFF, POLY = (65, 20), (66, 20)
LI, MCON, M1, VIA1, M2 = (67, 20), (67, 44), (68, 20), (68, 44), (69, 20)
M2_LBL = (69, 5)
PR_BOUNDARY = (235, 4)
MCON_SZ = 170
VIA1_SZ = 150
M1_W = 260                 # via1 150 + 55 each side (via.5a); mcon 170 + 45
M1_END = 85                # met1 past a via1 / mcon at a line end (via.5a, m1.5)
M1_SP = 140                # m1.2
M2_W = 280                 # via1 150 + 65 (via.4a 55)
# between tracks: m2.2 (0.14) plus room for the router's via pad where it
# lands on a track end -- an off-centre pad hung 135 nm past its track and
# came 25 nm from the next one (m2.2, the comparator's cross-coupled pair)
M2_SP = 320
M2_END = 85                # met2 past a via1 at a track end (m2.5... via.4a)
G = 5


def build(lib, pcell, base, grid, labels, sym=False, name="INTERLEAVE"):
    S = labels["s"]
    DEV = labels["devices"]
    ly = pya.Layout()
    ly.dbu = 0.001
    top = ly.create_cell(name)
    decl = lib.layout().pcell_declaration(pcell)
    cols = len(grid[0])
    if any(len(r) != cols for r in grid):
        raise ValueError("every row of the grid needs the same length")


    def _params(nf):
        p = dict(base)
        p.update(nf=nf, route_to_m1=False, label_pins=False, gate_con_pos="top")
        p.setdefault("inter_sd_l", 0.49)
        return p


    def _probe(nf):
        """(bbox, diff box, [S/D li1 stripes] left to right, [gate pad li1 boxes]
        left to right) of one row, in its own frame."""
        pv = ly.add_pcell_variant(lib, decl.id(), _params(nf))
        tmp = ly.create_cell("_probe")
        tmp.insert(pya.CellInstArray(pv, pya.Trans()))
        ly.flatten(tmp.cell_index(), -1, False)
        diff = pya.Region(tmp.begin_shapes_rec(ly.layer(*DIFF))).bbox()
        li = [p.bbox() for p in pya.Region(tmp.begin_shapes_rec(ly.layer(*LI))).merged().each()]
        sd = sorted((b for b in li if b.bottom < diff.top and b.top > diff.bottom), key=lambda b: b.left)
        pads = sorted((b for b in li if b.bottom >= diff.top), key=lambda b: b.left)
        bb = tmp.bbox()
        ly.delete_cell(tmp.cell_index())
        if len(sd) != nf + 1 or len(pads) != nf:
            raise RuntimeError(f"row nf={nf}: {len(sd)} S/D stripes, {len(pads)} gate pads")
        return bb, diff, sd, pads


    nf_row = 2 * cols
    bb, diff0, sd0, pads0 = _probe(nf_row)


    def snap(v):
        return v // G * G


    def up(v):
        return -(-v // G) * G


    # labels per row: below the row the source and the drains in it, above the gates
    def row_labels(row):
        below, above = [S], []
        for d in row:
            if d is None:
                continue
            if DEV[d]["d"] not in below:
                below.append(DEV[d]["d"])
            if DEV[d]["g"] not in above:
                above.append(DEV[d]["g"])
        if None in row and S not in above:             # a dummy's gates go to the source
            above.append(S)
        return below, above


    shapes = []                                        # (layer, box) in the array frame
    tracks = {}                                        # label -> [(y0, y1)] of its met2 tracks
    rows_out = []
    x_lo = bb.left                                     # track extent, set after the straps
    x_hi = bb.right


    def add(layer, box):
        shapes.append((layer, box))


    def via1(cx, cy):
        add(VIA1, pya.Box(cx - VIA1_SZ // 2, cy - VIA1_SZ // 2, cx + VIA1_SZ // 2, cy + VIA1_SZ // 2))


    def mcon(cx, cy):
        add(MCON, pya.Box(cx - MCON_SZ // 2, cy - MCON_SZ // 2, cx + MCON_SZ // 2, cy + MCON_SZ // 2))


    if sym:
        # the device permutation that reflects the grid top to bottom; its nets
        rows_n = len(grid)
        if rows_n % 2:
            raise ValueError(f"sym needs an even row count, not {rows_n}")
        perm = {}
        for r in range(rows_n):
            for a, b in zip(grid[r], grid[rows_n - 1 - r]):
                if (a is None) != (b is None) or perm.setdefault(a, b) != b:
                    raise ValueError(f"sym: the grid has no top-bottom reflection: {grid}")
        net_map = {S: S}
        for a, b in perm.items():
            if a is None:
                continue
            for k in ("d", "g"):
                if net_map.setdefault(DEV[a][k], DEV[b][k]) != DEV[b][k]:
                    raise ValueError(f"sym: nets don't reflect consistently ({DEV[a][k]})")
        drawn = grid[:rows_n // 2]                     # the bottom half; the top is its mirror
    else:
        drawn = grid

    y = 0
    for r, row in enumerate(drawn):
        below, above = row_labels(row)
        # tracks below: the first (the source) nearest the row
        nb = len(below)
        y_rows_bottom = y                              # bottom of the lowest track
        track_y = {}
        for k, label in enumerate(reversed(below)):
            y0 = y + k * (M2_W + M2_SP)
            track_y.setdefault(label, []).append((y0, y0 + M2_W))
        y_after = y + nb * (M2_W + M2_SP)
        # the row: its diff bottom a met1 drop's length above the source track
        drop_clear = M1_SP + MCON_SZ                   # room between the top track and the diff
        ty = y_after + drop_clear - diff0.bottom
        tr = pya.Trans(-bb.left, ty)
        diff = tr * diff0
        sd = [tr * b for b in sd0]
        pads = [tr * b for b in pads0]
        rows_out.append({"nf": nf_row, "trans": [tr.disp.x, tr.disp.y], "gate_con_pos": "top",
                         "params": {"route_to_m1": False, "label_pins": False}})
        # tracks above, from the gate pads up
        pad_top = max(p.top for p in pads)
        ya = up(pad_top + M1_END + M1_SP)
        for k, label in enumerate(above):
            y0 = ya + k * (M2_W + M2_SP)
            track_y.setdefault(label, []).append((y0, y0 + M2_W))
        y_top = ya + len(above) * (M2_W + M2_SP)
        for label, spans in track_y.items():
            tracks.setdefault(label, []).extend(spans)
        # S/D stripes: stripe 2u+1 is unit u's drain, the even ones sources
        for i, stripe in enumerate(sd):
            unit = (i - 1) // 2 if i % 2 else None
            dev = row[unit] if unit is not None else None
            label = S if (i % 2 == 0 or dev is None) else DEV[dev]["d"]
            y0, y1 = [t for t in track_y[label] if t[1] <= diff.bottom][0]
            cx = (stripe.left + stripe.right) // 2
            cy = up(max(stripe.bottom, diff.bottom) + MCON_SZ // 2 + 40)
            mcon(cx, cy)
            tc = (y0 + y1) // 2
            add(M1, pya.Box(cx - M1_W // 2, tc - VIA1_SZ // 2 - M1_END, cx + M1_W // 2, cy + MCON_SZ // 2 + 60))
            via1(cx, tc)
        # gate pads: finger f belongs to unit f // 2
        for f, pad in enumerate(pads):
            dev = row[f // 2]
            label = S if dev is None else DEV[dev]["g"]
            y0, y1 = [t for t in track_y[label] if t[0] >= pad.top][0]
            cx = (pad.left + pad.right) // 2
            cy = (pad.bottom + pad.top) // 2
            mcon(cx, cy)
            tc = (y0 + y1) // 2
            add(M1, pya.Box(cx - M1_W // 2, cy - MCON_SZ // 2 - 60, cx + M1_W // 2, tc + VIA1_SZ // 2 + M1_END))
            via1(cx, tc)
        y = y_top + M2_SP

    if sym:
        # reflect about the axis M2_SP/2 above the last track: the mirrored
        # half's first track then sits M2_SP above it
        axis2 = 2 * (y - M2_SP) - M2_SP                # twice the axis: last track top + M2_SP/2
        refl = pya.Trans(pya.Trans.M0, 0, axis2)
        shapes += [(layer, refl * box) for layer, box in list(shapes)]
        mirrored = {}                                  # a track of L reflects to one of net_map[L]
        for label, spans in tracks.items():
            for y0, y1 in spans:
                mirrored.setdefault(net_map[label], []).append((axis2 - y1, axis2 - y0))
        for label, spans in mirrored.items():
            tracks.setdefault(label, []).extend(spans)
        for ro in list(rows_out):
            t = refl * pya.Trans(*ro["trans"])
            rows_out.append(dict(ro, trans=[t.disp.x, t.disp.y], mirror=True))

    # --- straps: every label with more than one track, left of the array --------
    row_left = min(b.left for _l, b in shapes if _l == M1)
    strapped = [l for l in tracks if len(tracks[l]) > 1]
    order = strapped
    if sym:
        # full-height straps can't mirror (a strap's x is its own reflection), so
        # sandwich every mirrored pair between source straps, outward from the
        # rows: S | X, X' | S | Y, Y' | S ... -- each of a pair then has the
        # source on one side and its partner on the other
        pairs, fixed, seen = [], [l for l in strapped if net_map.get(l, l) == l and l != S], set()
        for l in strapped:
            m = net_map.get(l, l)
            if m != l and l not in seen:
                pairs.append((l, m))
                seen |= {l, m}
        order = [S] if S in strapped else []
        for a, b in pairs:
            order += [a, b, S]
        order += fixed
    strap_x = {}
    x = snap(row_left - M1_SP - M1_W)
    for label in order:
        strap_x[label] = x                             # (the source: its outermost strap)
        ys = [(a + b) // 2 for a, b in tracks[label]]
        add(M1, pya.Box(x, min(ys) - VIA1_SZ // 2 - M1_END, x + M1_W, max(ys) + VIA1_SZ // 2 + M1_END))
        for yc in ys:
            via1(x + M1_W // 2, yc)
        x = snap(x - M1_SP - M1_W)
    vias = [b for _l, b in shapes if _l == VIA1]
    via_lo = min(v.left for v in vias) - M2_END        # tracks reach M2_END past their end vias
    right = max(v.right for v in vias) + M2_END
    for label, spans in tracks.items():
        x0 = strap_x[label] + M1_W // 2 - VIA1_SZ // 2 - M2_END if label in strap_x else via_lo
        for y0, y1 in spans:
            add(M2, pya.Box(x0, y0, right, y1))

    # --- the cell: rows + drawn wiring, pins labelled on their first track -------
    def row_trans(ro):
        return pya.Trans(pya.Trans.M0 if ro.get("mirror") else pya.Trans.R0, *ro["trans"])


    for ro in rows_out:
        pv = ly.add_pcell_variant(lib, decl.id(), _params(ro["nf"]))
        top.insert(pya.CellInstArray(pv, row_trans(ro)))
    # outline: a prBoundary rounded up to 2 grid steps, so the cell's width and
    # height are even on the 5 nm grid and a self-symmetric placement (2x + w on
    # the axis) stays on it
    pre = pya.Box()
    for ro in rows_out:
        pre += row_trans(ro) * bb
    for _layer, box in shapes:
        pre += box
    step = 2 * G
    pr = pya.Box(pre.left, pre.bottom, pre.left + -(-pre.width() // step) * step,
                 pre.bottom + -(-pre.height() // step) * step)
    shapes.append((PR_BOUNDARY, pr))
    for layer, box in shapes:
        top.shapes(ly.layer(*layer)).insert(box)
    labels = []
    for label, spans in tracks.items():
        y0, y1 = spans[0]
        labels.append((label, M2_LBL, snap((right + row_left) // 2), snap((y0 + y1) // 2)))

    ly.flatten(top.cell_index(), -1, True)
    bbox = top.bbox()
    home = pya.Trans(-bbox.left, -bbox.bottom)
    top.transform(home)
    for text, layer, lx, lyy in labels:
        p = home * pya.Point(lx, lyy)
        top.shapes(ly.layer(*layer)).insert(pya.Text(text, p.x, p.y))

    side = {"rows": [dict(ro, trans=[(home * row_trans(ro)).disp.x, (home * row_trans(ro)).disp.y])
                     for ro in rows_out],
            "shapes": [[layer[0], layer[1], *(lambda b: [b.left, b.bottom, b.right, b.top])(home * box)]
                       for layer, box in shapes],
            "labels": [[text, layer[0], layer[1], *(lambda p: [p.x, p.y])(home * pya.Point(lx, lyy))]
                       for text, layer, lx, lyy in labels],
            "grid": grid, "dummies": sum(r.count(None) for r in grid), "sym": sym,
            "w": bbox.width(), "h": bbox.height()}
    return ly, top, side
