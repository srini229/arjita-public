"""Centre-tapped octagonal spiral inductor for sky130: the geometry, shared
by the KLayout PCell (ind_spiral.py, library skywater130) and
bench/primitives/gen_inductor.py (FastHenry model, SPICE subckt, CLI) --
imports only klayout.db, which inside KLayout is pya itself.

  - N concentric octagonal met5 rings (`outer` = the outer edge's size
    across flats), each split on the vertical axis;
  - neighbouring rings change sides through an X of two 45-degree traces,
    alternately at the top and the bottom: one stays on met5, the other
    drops to met4 through via4 arrays set back from the X (which one
    alternates from crossing to crossing);
  - a and b leave the outer ring at the bottom; the centre tap (the middle
    of the innermost ring) goes out along the axis on met3, under every
    crossing, to a via stack outside the spiral;
  - pins a, b, ct: met4 pads (the router's top layer), labelled on met4;
  - the PDK's inductor marker (82/24) over the spiral.
Every edge is 0/45/90 degrees and every vertex on the 5 nm grid; DRC-clean
with the sky130B deck from 2 to 6 turns, 60 to 250 um, widths 1.6 to 10 um.
"""
import math

import klayout.db as db

GRID = 5                      # nm
M3, V3, M4, V4, M5 = (70, 20), (70, 44), (71, 20), (71, 44), (72, 20)
M4_PIN, M4_LABEL, IND = (71, 16), (71, 5), (82, 24)
# sky130 rules (nm)
M5_SPACE, M4_SPACE = 1600, 300
V4_SIZE, V4_SPACE, V4_ENC_M4, V4_ENC_M5 = 800, 800, 190, 310
V3_SIZE, V3_SPACE, V3_ENC_M3, V3_ENC_M4 = 200, 200, 90, 65
PIN_W = 2900                  # met3/met4 pads: under the deck's 3 um "huge metal" width
# sheet resistance (ohm/sq) and thickness (um) for the FastHenry model
SHEET = {"m3": 0.047, "m4": 0.047, "m5": 0.0285}
THICK = {"m3": 0.845, "m4": 0.845, "m5": 1.26}
ZMID = {"m3": 3.2, "m4": 4.4, "m5": 6.0}           # um, approximate layer centres
# met5 to substrate (Magic's sky130B extraction, nominal): aF/um^2, aF/um
M5_AREA_CAP, M5_FRINGE_CAP = 5.99, 36.83


def g(v):
    """nm, snapped to the 5 nm grid"""
    return int(round(v / GRID)) * GRID


def g2(v):
    """nm, snapped to 10 nm (so that half of it is on the 5 nm grid)"""
    return int(round(v / (2 * GRID))) * 2 * GRID


def g_up(v):
    """nm, rounded UP to the 5 nm grid"""
    return int(math.ceil(v / GRID - 1e-9)) * GRID


def g2_up(v):
    """nm, rounded UP to 10 nm -- for widths/spacings that must not shrink"""
    return int(math.ceil(v / (2 * GRID) - 1e-9)) * 2 * GRID


def octagon(a, b=None):
    """Octagon with edges x, y = +-a and 45-degree chamfers |x| + |y| = b
    (default: regular, b = a*sqrt(2)); a and b on the grid, so every vertex
    is and every chamfer is exactly 45 degrees."""
    c = (b if b is not None else g(a * math.sqrt(2))) - a
    pts = [(a, -c), (a, c), (c, a), (-c, a), (-a, c), (-a, -c), (-c, -a), (c, -a)]
    return db.Polygon([db.Point(x, y) for x, y in pts])


def diag(x1, y1, x2, y2, w):
    """45-degree link (|dx| == |dy|) between two horizontal traces of width w,
    one ending at (x1, y1) and running away from (x2, y2), the other starting
    at (x2, y2): a hexagon whose 45-degree edges leave the traces' edges at
    -+e from the joints, e = ceil(w*(sqrt(2) - 1)/2), so the diagonal is at
    least w wide and merges into both traces with no step. (A w*sqrt(2)-tall
    band left slivers -- m5.1/m4.1 -- and clipping it a notch -- m4.5ab.)"""
    d = abs(x2 - x1)
    assert d == abs(y2 - y1) and d > 0
    sx, sy = (1 if x2 > x1 else -1), (1 if y2 > y1 else -1)
    e, h = g_up(w * (math.sqrt(2) - 1) / 2), w // 2
    canon = [(-e, h), (d - e, d + h), (d + e, d + h), (d + e, d - h), (e, -h), (-e, -h)]   # up-right
    return db.Region(db.Polygon([db.Point(x1 + sx * u, y1 + sy * v) for u, v in canon]))


def _ends_of(under_lr, p, yk, yk1):
    """the met4 trace of a crossing: (x1, y1, x2, y2)"""
    return (-p // 2, yk, p // 2, yk1) if under_lr else (p // 2, yk, -p // 2, yk1)


def box(x1, y1, x2, y2):
    return db.Box(min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))


def via_array(region_box, size, space, enc):
    """Vias filling `region_box` with enclosure `enc` from its edges, centred."""
    out = []
    w = region_box.width() - 2 * enc
    h = region_box.height() - 2 * enc
    nx = max(1, (w + space) // (size + space))
    ny = max(1, (h + space) // (size + space))
    # centred, snapped to the grid (a box an odd 5 nm wide has its centre
    # half a grid step off: via4_OFFGRID)
    x0 = g(region_box.left + (region_box.width() - (nx * size + (nx - 1) * space)) / 2)
    y0 = g(region_box.bottom + (region_box.height() - (ny * size + (ny - 1) * space)) / 2)
    for i in range(nx):
        for j in range(ny):
            x, y = x0 + i * (size + space), y0 + j * (size + space)
            out.append(db.Box(x, y, x + size, y + size))
    return out


def draw(ly, top, turns, outer, width, space, lead=None, label_pins=True):
    """Draw the inductor into `top` of `ly` (dbu 1 nm; dimensions in um;
    `lead`: how far a, b and the centre tap reach beyond the spiral, default
    max(10, 2 * width); `label_pins`: text labels a/b/ct on the pins -- the
    placer flow turns them off and stamps net names). Returns
    (pins {name: met4 Box}, info, centreline)."""
    if turns < 2:
        raise ValueError("turns >= 2 (a centre tap needs two halves crossing at least once)")
    w, s = g2(width * 1000), g2(space * 1000)     # p/2 on the grid
    p = w + s                                  # ring pitch
    half = g(outer * 1000 / 2)
    # crossing clearance: the met5 ends beside the X are set back by q from
    # the X (its diagonals reach to x = +-p/2) so that the other diagonal
    # clears them by the met5 spacing (+ margin)
    q = max(0, g(math.sqrt(2) * (w / 2 + M5_SPACE + 200) - p + w / 2))
    lv_min = 2 * V4_SIZE + V4_SPACE + 2 * V4_ENC_M5          # a 2-via landing
    lv = max(w, lv_min)                                         # via landing length (may shrink below)
    lead = g((lead if lead is not None else max(10, width * 2)) * 1000)
    r = [half - w // 2 - k * p for k in range(turns)]          # ring centrelines (half size)
    # chamfers: each ring's built from the one outside it, rounded up by
    # w*sqrt(2) and s*sqrt(2) -- rounding each octagon on its own left the
    # diagonal width/spacing a few nm short (m5.1 at w = 1.6)
    bo, bi = [], []
    b = g((r[0] + w // 2) * math.sqrt(2))
    for k in range(turns):
        bo.append(b)
        bi.append(b - g2_up(w * math.sqrt(2)))
        b = bi[-1] - g2_up(s * math.sqrt(2))
    cw = g2(max(2 * V4_SIZE + V4_SPACE + 2 * V4_ENC_M5, 2.0 * 1000))   # centre-tap via stack size
    # met3/met4 pads stay under 3 um across: the sky130B deck's wide-metal
    # rule (m4.5ab) treats >= 3 um met4 as "huge", and a route ending a few
    # nm off a huge pad's edge then reads as huge-to-narrow spacing
    pw = PIN_W
    gap = g2_up(max(w, cw) + 2 * (M5_SPACE + 200))     # between the a and b leads: the ct pad fits
    # a crossing's set-back and via landing must stay on the flat part of
    # the ring it sits on, or its corner reaches toward the neighbouring
    # ring's chamfer: a ring with one inside it is limited by its inner
    # edge (ring N-2 is the tightest), the innermost ring by its outer edge.
    # The landing shrinks (down to two vias) before the spiral is refused.
    # The centre-tap stack sits on the innermost ring's flat edge.
    flat = [bi[k] - (r[k] - w // 2) for k in range(turns)]     # half-length of each inner flat edge
    flat_out_last = bo[-1] - (r[-1] + w // 2)                    # ... the innermost ring's outer one
    room = min(flat[-2], flat_out_last) - (p // 2 + q)
    lv = min(lv, room // (2 * GRID) * (2 * GRID))
    if lv < lv_min or flat[-1] < cw // 2:
        raise ValueError(f"{turns} turns of {width}+{space} um don't fit in {outer} um: the crossings need "
                         f"{2 * (p // 2 + q + lv_min) / 1000:.1f} um of flat edge, the inner rings have "
                         f"{2 * min(flat[-2], flat_out_last) / 1000:.1f}")
    # met4 underpass width: the sky130B deck's wide-met4 rule (m4.5ab) opens
    # met4 by 1.5 um, so a trace of just 3 um splits into "wide" fragments
    # that it then reports at 0 um from the rest -- step under it
    w4 = 2900 if 3000 <= w < 3300 else w

    reg = {k: db.Region() for k in ("m3", "v3", "m4", "v4", "m5")}
    segs = []                                  # FastHenry: (layer, (x,y), (x,y)) in nm, or ('via', ...)

    # which side each crossing is on (top for even j), and which trace is on met4
    cross_side = [1 if j % 2 == 0 else -1 for j in range(turns - 1)]
    ct_side = -cross_side[-1]
    # per ring and side: (left end x, right end x) of its met5 cut, or None
    cuts = {}
    cuts[(0, -1)] = (-gap // 2, gap // 2)                        # the leads
    for j, sg in enumerate(cross_side):
        under_lr = (j % 2 == 1)        # the left(k)->right(k+1) trace on met4?
        # ring j at side sg; ring j+1 at side sg
        if under_lr:
            cuts[(j, sg)] = (-(p // 2 + q), p // 2)
            cuts[(j + 1, sg)] = (-p // 2, p // 2 + q)
        else:
            cuts[(j, sg)] = (-p // 2, p // 2 + q)
            cuts[(j + 1, sg)] = (-(p // 2 + q), p // 2)

    # rings
    for k, rk in enumerate(r):
        ring = db.Region(octagon(rk + w // 2, bo[k])) - db.Region(octagon(rk - w // 2, bi[k]))
        for sg in (1, -1):
            if (k, sg) in cuts:
                xl, xr = cuts[(k, sg)]
                ring -= db.Region(box(xl, 0, xr, sg * (half + 10 * w)))
        reg["m5"] += ring

    # crossings
    for j, sg in enumerate(cross_side):
        yk, yk1 = sg * r[j], sg * r[j + 1]
        lr = diag(-p // 2, yk, p // 2, yk1, w)       # ring j left -> ring j+1 right
        rl = diag(p // 2, yk, -p // 2, yk1, w)       # ring j right -> ring j+1 left
        under_lr = (j % 2 == 1)
        over, under = (rl, lr) if under_lr else (lr, rl)
        reg["m5"] += over
        reg["m4"] += under if w4 == w else diag(*_ends_of(under_lr, p, yk, yk1), w4)
        # the under trace's ends: met4 runs out under the set-back met5 ends,
        # via4 array where they overlap
        ends = [(-p // 2, yk1), (p // 2, yk)] if not under_lr else [(-p // 2, yk), (p // 2, yk1)]
        for x, y in ends:
            sx = 1 if x > 0 else -1
            m4bar = box(x, y - w4 // 2, x + sx * (q + lv), y + w4 // 2)
            reg["m4"] += db.Region(m4bar)
            land = box(x + sx * q, y - w // 2, x + sx * (q + lv), y + w // 2)
            reg["m5"] += db.Region(land)
            for v in via_array(land, V4_SIZE, V4_SPACE, max(V4_ENC_M4, V4_ENC_M5)):
                reg["v4"].insert(v)

    # leads a (left) and b (right) at the bottom of the outer ring
    ybot = -(half + lead)
    la = box(-gap // 2 - w, -r[0] + w // 2, -gap // 2, ybot)
    lb = box(gap // 2, -r[0] + w // 2, gap // 2 + w, ybot)
    reg["m5"] += db.Region(la) + db.Region(lb)

    # centre tap: via stack at the middle of the innermost ring, met3 out
    # along the axis, via stack up to a met5 pad outside the spiral
    yc = ct_side * r[-1]
    yout = ct_side * (half + lead)
    for yy in (yc, yout):
        # on the ring, the stack stays within its width (a square pad stuck
        # out toward the next ring: m5.2 at small widths)
        hh = min(cw, w) // 2 if yy == yc else cw // 2
        pad = box(-pw // 2, yy - hh, pw // 2, yy + hh)
        reg["m4"] += db.Region(pad)
        reg["m3"] += db.Region(pad)
        reg["m5"] += db.Region(pad)
        for v in via_array(pad, V4_SIZE, V4_SPACE, max(V4_ENC_M4, V4_ENC_M5)):
            reg["v4"].insert(v)
        for v in via_array(pad, V3_SIZE, V3_SPACE, max(V3_ENC_M3, V3_ENC_M4)):
            reg["v3"].insert(v)
    reg["m3"] += db.Region(box(-pw // 2, yc, pw // 2, yout))

    layers = {"m3": M3, "v3": V3, "m4": M4, "v4": V4, "m5": M5}
    for k, region in reg.items():
        top.shapes(ly.layer(*layers[k])).insert(region.merged())
    top.shapes(ly.layer(*IND)).insert(octagon(half + 1000))
    # pins: met4 pads under the ends of the a/b leads (the router's top layer
    # is met4), via4 up to the met5 lead; the centre tap's outer stack has one
    pins = {}
    for name, lead_box in (("a", la), ("b", lb)):
        xc, half_w = lead_box.center().x, min(w, pw) // 2
        pad = box(xc - half_w, lead_box.bottom, xc + half_w, lead_box.bottom + max(w, cw))
        reg_pin = db.Region(pad)
        top.shapes(ly.layer(*M4)).insert(reg_pin)
        for v in via_array(pad, V4_SIZE, V4_SPACE, max(V4_ENC_M4, V4_ENC_M5)):
            top.shapes(ly.layer(*V4)).insert(v)
        pins[name] = pad
    pins["ct"] = box(-pw // 2, yout - cw // 2, pw // 2, yout + cw // 2)
    for name, pad in pins.items():
        top.shapes(ly.layer(*M4_PIN)).insert(pad)
        if label_pins:
            top.shapes(ly.layer(*M4_LABEL)).insert(db.Text(name, db.Trans(pad.center().x, pad.center().y)))

    # FastHenry centreline: a -> ... -> ct and b -> ... -> ct
    segs = _centreline(r, w, p, q, lv, gap, half, lead, cross_side, ct_side, cw)
    info = {"turns": turns, "outer_um": outer, "width_um": w / 1000, "space_um": s / 1000,
            "setback_q_um": q / 1000, "inner_opening_um": 2 * (r[-1] - w // 2) / 1000,
            "ct_side": "top" if ct_side > 0 else "bottom"}
    return pins, info, segs


def _octagon_path(rk, x_start, x_end, side_start, side_end, left):
    """Centreline of one ring half from its end at side_start (y = side*rk,
    x = x_start) round the left (or right) side to its end at side_end."""
    c = g(rk * (math.sqrt(2) - 1))
    sx = -1 if left else 1
    pts = [(x_start, side_start * rk), (sx * c, side_start * rk), (sx * rk, side_start * c),
           (sx * rk, side_end * c), (sx * c, side_end * rk), (x_end, side_end * rk)]
    return pts


def _centreline(r, w, p, q, lv, gap, half, lead, cross_side, ct_side, cw):
    """[(layer, p1, p2)] -- met5/met4/met3 segments and 'via' (p1 == p2 in xy,
    between layers given as ('via', (x, y), (from, to)))."""
    turns = len(r)
    segs = []

    def poly(layer, pts):
        for a, b in zip(pts, pts[1:]):
            if a != b:
                segs.append((layer, a, b))

    for start_left in (True, False):            # a, then b (mirror)
        sgn = -1 if start_left else 1
        # lead up to the outer ring's bottom end
        x_end0 = sgn * (gap // 2 + w // 2)
        pts = [(x_end0, -(half + lead)), (x_end0, -r[0])]
        poly("m5", pts)
        side_from, x_from, left = -1, x_end0, start_left
        for k in range(turns):
            if k < turns - 1:
                sg = cross_side[k]
                under_lr = (k % 2 == 1)
                mine_under = (under_lr == left)    # my trace leaves ring k from the left?
                # end of ring k at the crossing side
                xe = (-1 if left else 1) * (p // 2 + (q + lv // 2 if mine_under else 0))
                poly("m5", _octagon_path(r[k], x_from, xe, side_from, sg, left))
                yk, yk1 = sg * r[k], sg * r[k + 1]
                x0, x1 = (-1 if left else 1) * (p // 2), (1 if left else -1) * (p // 2)
                if mine_under:
                    xv0 = xe
                    xv1 = (1 if left else -1) * (p // 2 + q + lv // 2)
                    segs.append(("via", (xv0, yk), ("m5", "m4")))
                    poly("m4", [(xv0, yk), (x0, yk), (x1, yk1), (xv1, yk1)])
                    segs.append(("via", (xv1, yk1), ("m4", "m5")))
                    x_from = xv1
                else:
                    poly("m5", [(xe, yk), (x1, yk1)])
                    x_from = x1
                side_from, left = sg, not left
            else:
                # innermost ring: to its middle on the ct side
                poly("m5", _octagon_path(r[k], x_from, 0, side_from, ct_side, left))
    # the centre tap lead (met3), from the ring middle to the outside pad
    yc, yout = ct_side * r[-1], ct_side * (half + lead)
    segs.append(("via", (0, yc), ("m5", "m3")))
    poly("m3", [(0, yc), (0, yout)])
    segs.append(("via", (0, yout), ("m3", "m5")))
    return segs, (gap, w, half, lead)
