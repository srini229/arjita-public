"""One FET multiplier array -- R stacked rows of the same ring-less FET PCell
(nfet/pfet), wired into one device by drawn stripes (no routing). Shared by
the placement flow's generator (bench/primitives/_klayout_array.py) and the
fet_array PCell (fet_array.py), so a hand layout and a placed one are the
same cell.

  rows        [fingers per row, bottom row first]; every row >= 2 fingers.
              Short rows (at the top) get the missing fingers as a separate,
              unconnected dummy at their right end.
  gap         row clearance for gate_tie "metal" (the island's DRC gap)
  diode       gate and drain tied (the G bars run on to the D stripe)
  gate_tie    "poly" (default): every other row is mirrored, so neighbours
                face each other with the same net. Where the S/D bars sit
                outside the diffusion (narrow fingers) the two rows share one
                bar. Fingers that line up are joined by straight poly, row to
                row, so rows sit at diffusion spacing (difftap.3). Where
                they can't line up (a short row's dummy), a poly bar in the
                gap ties every finger of both rows. Only gate-contact rows
                (gate_every) have contacts, on their upper edge.
              "metal": every row has its gate contacts and met1 G bar, tied
                by an li1 stripe; rows stacked bbox + gap (for when poly
                resistance matters more than height)
  gate_every  gate_tie "poly": gate contacts on every N-th row, counted from
              the top (0: the top row only). Each contact row tops a segment
              of N rows joined by straight poly; the segments' G bars are tied
              by the li1 stripe -- for when a long poly column's resistance
              is a bottleneck.
  gate_bottom gate_tie "poly": the bottom row gets gate contacts too, on
              its lower edge (unless it already is a contact row), tied by
              the li1 stripe -- the poly columns then fed from both ends.
  sym_sd      gate_tie "poly": gate coupling the same to S and D (Cgs = Cgd
              from the wiring, exact for an even row count). Gate contacts
              at both ends; alternate rows swap which of their bars is S and
              which D, so the rows' end columns (S in an even-finger row)
              alternate S/D; the stack breaks bar sharing once, in the
              middle, so the bottom contact strip faces S and the top one D;
              and a second gate li1 stripe on the drain side. 180-degree
              symmetric -- at one extra bar's height (narrow fingers) and a
              stripe's width. Ignores gate_every.

The rows are tied beside the array:
  G   li1 stripe left of the rows (metal tie, or several contact rows), an
      mcon on each row's met1 G bar (no DC current: li1's 12.8 ohm/sq is
      harmless)
  S   met1 stripe further left, each S bar run out to it (a via1 + met2 pad
      where the bar is met2)
  D   met1 stripe right of the rows, likewise

build() returns the flat, labelled array (lower-left at 0,0) in a scratch
layout, and its sidecar: {"rows": [{"nf", "trans": [x, y], "mirror"?,
"gate_con_pos", "dummy"?}], "gate_tie", "shapes": [[layer, dt, x0, y0, x1,
y1]], "labels": [[text, layer, dt, x, y]], "w", "h"} -- what sfp_build_pcells
needs to rebuild the same array from live PCells.
"""
import pya

LI, MCON, M1, VIA1, M2 = (67, 20), (67, 44), (68, 20), (68, 44), (69, 20)
M1_LBL, M2_LBL = (68, 5), (69, 5)
DIFF, POLY, LICON = (65, 20), (66, 20), (66, 44)
NSDM, PSDM = (93, 44), (94, 20)
LI_W, LI_SP = 230, 170          # li1 stripe: an mcon (170) + 30 each side; li.3
M1_W, M1_SP = 320, 140          # met1 stripe: via1 (150) + 85 each side (via.5a); m1.2
MCON_SZ, MCON_IN = 170, 60      # mcon size; inset from the stripe edge = met1 past it (m1.5)
VIA1_SZ, M2_PAD = 150, 320      # via1 size; met2 landing pad, 85 past it (m2.5)
VIA_SP = 170                    # via.2
VIA_END = VIA1_SZ // 2 + 85     # a stripe runs on this far past its end vias (via.4a/5a)
DIFF_SP = 270                   # difftap.3
POLY_BAR = 170                  # poly gate-tie bar width (poly.1a 0.15)
POLY_DIFF = 75                  # poly.4: poly (off-gate) to diff
POLY_SP = 210                   # poly.2: the bar to a dummy's own (floating) poly
LICON_DIFF = 235                # a poly licon to diff: licon.14 0.19, to p-diff 0.235 (licon.9 + psdm.5a)
SPACING = {LI: LI_SP, M1: M1_SP, M2: 140, DIFF: DIFF_SP}
G = 5                           # manufacturing grid


def _up(v):
    return -(-v // G) * G


def _dn(v):
    return v // G * G


def _runs(ys, pitch):
    """Sorted `ys` cut into runs whose neighbours are closer than `pitch`."""
    runs = []
    for y in ys:
        if runs and y - runs[-1][-1] < pitch:
            runs[-1].append(y)
        else:
            runs.append([y])
    return runs


def plan(nrows, gate_tie="poly", gate_every=0, gate_bottom=False):
    """(gate_con_pos per row, mirrored per row, segment-top per row), bottom
    row first. gate_tie "poly": a segment top has gate contacts on its upper
    edge and is never mirrored; the rows below it alternate. gate_bottom: the
    bottom row's contacts on its lower edge -- "bottom" in its own frame, or
    "top" when it is mirrored (the flip puts them below)."""
    if gate_tie == "metal":
        return ["top"] * nrows, [False] * nrows, [True] * nrows
    n = gate_every if 0 < gate_every < nrows else 0
    dist = [(nrows - 1 - k) % n if n else nrows - 1 - k for k in range(nrows)]
    tops = [d == 0 for d in dist]
    flips = [d % 2 == 1 for d in dist]
    gcps = ["top" if t else "none" for t in tops]
    if gate_bottom and not tops[0]:
        gcps[0] = "top" if flips[0] else "bottom"
    return gcps, flips, tops


def plan_sym(nrows):
    """sym_sd's (gate_con_pos, mirrored, S/D swapped, segment-top) per row,
    bottom row first. The bottom bar's net alternates up the stack, so
    neighbours share -- except once in the middle of an even stack, so the
    bottom (contact) bar is S and the top one D; alternate rows swap roles;
    mirrored = (bottom bar is D) xor swapped. Contacts at both ends, each on
    the array's outside (in a mirrored row's own frame the other edge)."""
    h = nrows // 2
    if nrows % 2 == 0:
        bottom_d = [(k if k < h else nrows - 1 - k) % 2 == 1 for k in range(nrows)]
    else:
        bottom_d = [(nrows - 1 - k) % 2 == 1 for k in range(nrows)]
    swaps = [k % 2 == 1 for k in range(nrows)]
    flips = [bd != sw for bd, sw in zip(bottom_d, swaps)]
    gcps = ["none"] * nrows
    gcps[-1] = "bottom" if flips[-1] else "top"
    if nrows > 1:
        gcps[0] = "top" if flips[0] else "bottom"
    tops = [False] * (nrows - 1) + [True]
    return gcps, flips, swaps, tops


def build(lib, pcell, base, rows, gap=0, diode=False, gate_tie="poly", gate_every=0, gate_bottom=False,
          sym_sd=False, name="FET_ARRAY"):
    if gate_tie not in ("poly", "metal"):
        raise ValueError(f"gate_tie {gate_tie!r}: 'poly' or 'metal'")
    if any(nf < 2 for nf in rows):
        raise ValueError(f"rows {rows}: every row needs >= 2 fingers")
    sym_sd = sym_sd and gate_tie == "poly"
    if sym_sd:
        gcps, flips, swaps, seg_top = plan_sym(len(rows))
    else:
        gcps, flips, seg_top = plan(len(rows), gate_tie, gate_every, gate_bottom)
        swaps = [False] * len(rows)
    ly = pya.Layout()
    ly.dbu = 0.001
    top = ly.create_cell(name)
    decl = lib.layout().pcell_declaration(pcell)
    full = max(rows)

    def params(nf, labels, gcp="top"):
        p = dict(base)
        p.update(nf=nf, route_to_m1=True, label_pins=labels, gate_con_pos=gcp)
        p.setdefault("inter_sd_l", 0.49)
        return p

    def dummy_params(nf):
        """A dummy: same device, no met1 (nothing may land on it), no labels,
        no gate contact (poly tie: no room for its head) -- its terminals stay
        unconnected; the schematic gets a matching device on floating nets."""
        p = params(nf, False, "none" if gate_tie == "poly" else "top")
        p["route_to_m1"] = False
        return p

    def flat_probe(p):
        """A throwaway cell holding one flattened variant `p` (caller deletes)."""
        pv = ly.add_pcell_variant(lib, decl.id(), p)
        tmp = ly.create_cell("_probe")
        tmp.insert(pya.CellInstArray(pv, pya.Trans()))
        ly.flatten(tmp.cell_index(), -1, False)
        return tmp

    def bbox_of(cell, layer):
        reg = pya.Region(cell.begin_shapes_rec(ly.layer(*layer)))
        return reg.bbox() if not reg.is_empty() else None

    def runout_band(tmp, term, bar, layer, pt, nf):
        """The part of an S/D `bar` its run-out may sweep out to a stripe:
        the y-range, around the label at `pt`, clear (by the layer's spacing)
        of every other shape on `layer` beside the bar. A 2-finger row's D
        is one drop between the S drops, no bar over them -- run out at the
        drop's full height, it would cross the S drop beside it."""
        reg = pya.Region(tmp.begin_shapes_rec(ly.layer(*layer))).merged()
        own = pya.Region([p for p in reg.each() if p.inside(pt)])
        far = 10 * (tmp.bbox().width() + tmp.bbox().height())
        beside = pya.Region(pya.Box(bar.left - far, bar.bottom - far, bar.left, bar.top + far))
        beside.insert(pya.Box(bar.right, bar.bottom - far, bar.right + far, bar.top + far))
        lo, hi, sp = bar.bottom, bar.top, SPACING[layer]
        for p in ((reg - own) & beside).decompose_trapezoids_to_region().each():
            b = p.bbox()
            if b.bottom - sp < pt.y < b.top + sp:
                raise RuntimeError(f"row nf={nf}: no clear run-out for {term} at y={pt.y}")
            if b.top + sp <= pt.y:
                lo = max(lo, _up(b.top + sp))
            else:
                hi = min(hi, _dn(b.bottom - sp))
        if hi - lo < sp:
            raise RuntimeError(f"row nf={nf}: {term} run-out band {lo}..{hi} too narrow")
        return pya.Box(bar.left, lo, bar.right, hi)

    def probe(nf, gcp):
        """(bbox, {term: (bar box, layer)}, {layer: extent}, [finger poly
        boxes]) of one row variant in its own frame. A bar is the horizontal
        band of the terminal's labelled shape that holds the label: met2 for
        S/D when the PCell labelled them there (narrow fingers), else met1.
        No G bar on a row without gate contacts."""
        tmp = flat_probe(params(nf, True, gcp))
        labels = {}
        for lbl_layer, bar_layer in ((M2_LBL, M2), (M1_LBL, M1)):
            li = ly.find_layer(*lbl_layer)
            if li is None:
                continue
            for sh in tmp.shapes(li).each():
                if sh.is_text() and sh.text.string in ("S", "D", "G"):
                    t = sh.text.string
                    if t == "G" and bar_layer != M1:            # G only ever on met1
                        continue
                    labels.setdefault(t, (pya.Point(sh.text.x, sh.text.y), bar_layer))
        bars = {}
        for t, (pt, layer) in labels.items():
            reg = pya.Region(tmp.begin_shapes_rec(ly.layer(*layer))).merged()
            band = [p.bbox() for p in reg.decompose_trapezoids_to_region().each() if p.bbox().contains(pt)]
            if not band:
                raise RuntimeError(f"no {t} bar under its label at {pt} (nf={nf})")
            bars[t] = (band[0], layer)
        for t in ("S", "D"):
            if t in bars:
                bars[t] = (runout_band(tmp, t, *bars[t], labels[t][0], nf), bars[t][1])
        need = {"S", "D"} | ({"G"} if gcp != "none" else set())
        if not need <= set(bars):
            raise RuntimeError(f"row nf={nf} ({gcp}): found bars {sorted(bars)}, need {sorted(need)}")
        bars = {t: b for t, b in bars.items() if t in need}
        diff = pya.Region(tmp.begin_shapes_rec(ly.layer(*DIFF)))
        fingers = sorted((p.bbox() for p in pya.Region(tmp.begin_shapes_rec(ly.layer(*POLY))).merged().each()
                          if not pya.Region(p).interacting(diff).is_empty()), key=lambda b: b.left)
        if len(fingers) != nf:
            raise RuntimeError(f"row nf={nf} ({gcp}): {len(fingers)} poly fingers over diff")
        ext = {layer: bbox_of(tmp, layer) for layer in (LI, M1, M2, DIFF, POLY, LICON, NSDM, PSDM)}
        bb = tmp.bbox()
        ly.delete_cell(tmp.cell_index())
        return bb, bars, ext, fingers

    probes = {(nf, gcp): probe(nf, gcp) for nf, gcp in set(zip(rows, gcps))}

    # --- stack the rows bottom-up, left-aligned on their bboxes ---------------
    placed = []          # (nf, trans, bars, ext) in array frame
    fingers_of = []      # finger poly boxes per row, array frame
    bridges = []         # (term, layer, y0, y1, pad_only): between same-net facing bars that can't share
    for k, (nf, gcp) in enumerate(zip(rows, gcps)):
        bb0, bars0, ext0, fingers0 = probes[(nf, gcp)]
        if swaps[k]:                    # this row's S bar carries D and vice versa
            bars0 = dict(bars0, S=bars0["D"], D=bars0["S"])
        m = pya.Trans(pya.Trans.M0, 0, 0) if flips[k] else pya.Trans()
        bb = m * bb0
        bars = {t: (m * b, layer) for t, (b, layer) in bars0.items()}
        ext = {layer: (m * e if e else None) for layer, e in ext0.items()}
        fingers = [m * f for f in fingers0]
        if not placed:
            ty = -bb.bottom
        elif gate_tie == "metal":
            ty = placed[-1][4].top + gap - bb.bottom
        else:
            p_nf, _p_tr, p_bars, p_ext, _p_bb = placed[-1]
            if seg_top[k - 1]:
                # segment boundary: the row below's gate contacts face this
                # row; its fingers join them straight up (same net). Keep the
                # layer spacings, and the contact heads clear of this row's
                # diffusion (poly.4, licon.14) -- and of a dummy's poly
                ty = max(p_ext[L].top + sp - ext[L].bottom for L, sp in SPACING.items()
                         if p_ext[L] and ext[L])
                ty = max(ty, p_ext[POLY].top + POLY_DIFF - ext[DIFF].bottom,
                         p_ext[LICON].top + LICON_DIFF - ext[DIFF].bottom)
                if nf < full:
                    ty = max(ty, p_ext[POLY].top + POLY_SP - ext[POLY].bottom)
                # met2 bars facing across the contacts: their via1 pads at the
                # stripes stand out of the bars -- same net: fill between the
                # pads; another net: keep the pads apart
                p_m2 = [(t, b) for t, (b, layer) in p_bars.items() if layer == M2]
                n_m2 = [(t, b) for t, (b, layer) in bars.items() if layer == M2]
                if p_m2 and n_m2:
                    p_term, p_bar = max(p_m2, key=lambda tb: tb[1].top)
                    n_term, n_bar = min(n_m2, key=lambda tb: tb[1].bottom)
                    if p_term == n_term:
                        ty = _up(ty)
                        bridges.append((p_term, M2, p_bar.top, n_bar.bottom + ty, True))
                    else:
                        over = sum(max(0, (M2_PAD - b.height()) // 2) for b in (p_bar, n_bar))
                        ty = max(ty, p_bar.top + SPACING[M2] + over - n_bar.bottom)
            else:
                straight = nf == full and p_nf == full     # fingers line up: poly straight across
                endcap = ext[DIFF].bottom - min(f.bottom for f in fingers)
                clear = POLY_DIFF + POLY_SP + endcap if nf < full else POLY_DIFF
                ty = p_ext[DIFF].top + (DIFF_SP if straight else POLY_DIFF + POLY_BAR + clear) - ext[DIFF].bottom
                # the facing bars: the row below's topmost, this row's bottommost
                p_term, (p_bar, p_layer) = max(p_bars.items(), key=lambda kv: kv[1][0].top)
                n_term, (n_bar, n_layer) = min(bars.items(), key=lambda kv: kv[1][0].bottom)
                if p_term == n_term and p_layer == n_layer and p_bar.bottom >= p_ext[DIFF].top:
                    ty = _up(max(ty, p_bar.bottom - n_bar.bottom))          # one bar for both rows
                    if n_bar.bottom + ty > p_bar.top:                      # pushed apart: fill between
                        bridges.append((p_term, p_layer, p_bar.top, n_bar.bottom + ty, False))
                else:
                    ty = max([ty] + [p_ext[L].top + sp - ext[L].bottom for L, sp in SPACING.items()
                                     if L != DIFF and p_ext[L] and ext[L]])
        ty = _up(ty)
        tr = pya.Trans(-bb.left, ty) * m
        placed.append((nf, tr,
                       {t: (tr * b, layer) for t, (b, layer) in bars0.items()},
                       {layer: (tr * e if e else None) for layer, e in ext0.items()},
                       tr * bb0))
        fingers_of.append([tr * f for f in fingers0])

    # --- dummies: a short row's missing fingers, unconnected, at its right end
    dummies = []         # (nf, trans) in array frame
    shapes = []          # (layer, box)
    imp_boxes = {NSDM: [], PSDM: []}
    for (nf, tr, _bars, ext, _bb), fl in zip(placed, flips):
        for L in (NSDM, PSDM):
            if ext[L]:
                imp_boxes[L].append(ext[L])
        short = full - nf
        if not short:
            continue
        tmp = flat_probe(dummy_params(short))
        d_diff = bbox_of(tmp, DIFF)
        d_imp = {L: bbox_of(tmp, L) for L in (NSDM, PSDM)}
        ly.delete_cell(tmp.cell_index())
        dm = pya.Trans(pya.Trans.M0, 0, 0) if fl else pya.Trans()
        d_diff = dm * d_diff
        dtr = pya.Trans(ext[DIFF].right + DIFF_SP - d_diff.left, ext[DIFF].bottom - d_diff.bottom) * dm
        dummies.append((short, dtr))
        for L in (NSDM, PSDM):
            if d_imp[L] is None:
                continue
            di = dtr * d_imp[L]
            imp_boxes[L].append(di)
            # the row's and the dummy's implants end a few nm apart (n/psd
            # spacing 0.38): same implant, so bridge them
            if ext[L] is not None:
                lo, hi = max(ext[L].bottom, di.bottom), min(ext[L].top, di.top)
                if di.left > ext[L].right and hi > lo:
                    shapes.append((L, pya.Box(ext[L].right, lo, di.left, hi)))
    if gate_tie == "poly":
        # rows this close leave implant slivers between them: one rectangle
        for L, boxes in imp_boxes.items():
            if boxes:
                shapes.append((L, pya.Box(min(b.left for b in boxes), min(b.bottom for b in boxes),
                                          max(b.right for b in boxes), max(b.top for b in boxes))))

    def add(layer, box):
        shapes.append((layer, box))

    def lo_x(layer):
        return min(e[layer].left for *_x, e, _b in placed if e[layer])

    def hi_x(layer):
        return max(e[layer].right for *_x, e, _b in placed if e[layer])

    # --- x positions of the stripes ---------------------------------------
    g_stripe = gate_tie == "metal" or sum(1 for g in gcps if g != "none") > 1
    g_x0 = _dn(lo_x(LI) - LI_SP - LI_W)                                   # G li1 stripe
    s_x0 = _dn(min(g_x0 if g_stripe else lo_x(M1), lo_x(M1)) - M1_SP - M1_W)  # S met1 stripe
    d_x0 = _up(hi_x(M1) + M1_SP)                                          # D met1 stripe
    dummy_li = []
    for short, dtr in dummies:                                             # ...beyond the dummies too
        pv = ly.add_pcell_variant(lib, decl.id(), dummy_params(short))
        tmp = ly.create_cell("_dprobe")
        tmp.insert(pya.CellInstArray(pv, dtr))
        ly.flatten(tmp.cell_index(), -1, False)
        d_li = bbox_of(tmp, LI)
        ly.delete_cell(tmp.cell_index())
        if d_li:
            dummy_li.append(d_li)
            d_x0 = max(d_x0, _up(d_li.right + LI_SP))
    if any(e[M2] for *_x, e, _b in placed):                               # met2 pads clear the rows' met2
        s_x0 = min(s_x0, _dn(lo_x(M2) - M1_SP - M2_PAD + (M2_PAD - M1_W) // 2))
        d_x0 = max(d_x0, _up(hi_x(M2) + M1_SP + (M2_PAD - M1_W) // 2))
    # sym_sd: a second G li1 stripe on the drain side -- the D run-outs cross
    # a gate stripe, and the D stripe runs beside one, as the S ones do
    gr_x0 = None
    if sym_sd and g_stripe and not diode:
        gr_x0 = _up(max([hi_x(LI)] + [b.right for b in dummy_li]) + LI_SP)
        d_x0 = max(d_x0, _up(gr_x0 + LI_W + M1_SP))

    def span(term):
        """y extent of a terminal's stripe: its bars, and VIA_END past the
        centre of an end bar that lands through a via1."""
        lo = hi = None
        for _nf, _tr, bars, _e, _b in placed:
            if term not in bars:
                continue
            b, layer = bars[term]
            ym = _dn((b.bottom + b.top) // 2)
            b_lo, b_hi = (min(b.bottom, ym - VIA_END), max(b.top, ym + VIA_END)) if layer == M2 else (b.bottom, b.top)
            lo = b_lo if lo is None else min(lo, b_lo)
            hi = b_hi if hi is None else max(hi, b_hi)
        return lo, hi

    def via1(x0, w, ymid):
        """via1 centred in a met1 stripe at x0..x0+w, with a met2 landing pad."""
        cx = x0 + w // 2
        add(VIA1, pya.Box(cx - VIA1_SZ // 2, ymid - VIA1_SZ // 2, cx + VIA1_SZ // 2, ymid + VIA1_SZ // 2))
        add(M2, pya.Box(cx - M2_PAD // 2, ymid - M2_PAD // 2, cx + M2_PAD // 2, ymid + M2_PAD // 2))

    # --- G: li1 stripe, each G bar run left onto it, an mcon each ----------
    if g_stripe:
        lo, hi = span("G")
        add(LI, pya.Box(g_x0, lo, g_x0 + LI_W, hi))
        for _nf, _tr, bars, _e, _b in placed:
            if "G" not in bars:
                continue
            b, _layer = bars["G"]
            add(M1, pya.Box(g_x0, b.bottom, b.left, b.top))
            ym = _dn((b.bottom + b.top) // 2)
            add(MCON, pya.Box(g_x0 + MCON_IN, ym - MCON_SZ // 2, g_x0 + MCON_IN + MCON_SZ, ym + MCON_SZ // 2))
            if gr_x0 is not None:                   # and right, onto the drain-side stripe
                add(M1, pya.Box(b.right, b.bottom, gr_x0 + LI_W, b.top))
                add(MCON, pya.Box(gr_x0 + LI_W - MCON_IN - MCON_SZ, ym - MCON_SZ // 2,
                                  gr_x0 + LI_W - MCON_IN, ym + MCON_SZ // 2))
        if gr_x0 is not None:
            add(LI, pya.Box(gr_x0, lo, gr_x0 + LI_W, hi))

    # --- G, poly tie: straight poly finger to finger, or a bar in the gap ---
    if gate_tie == "poly":
        for k in range(1, len(placed)):
            below, above = fingers_of[k - 1], fingers_of[k]
            if seg_top[k - 1] or (placed[k][0] == full and placed[k - 1][0] == full):
                for fa in above:
                    fb = next((f for f in below if f.left < fa.right and fa.left < f.right), None)
                    if fb is not None and fa.bottom > fb.top:
                        add(POLY, pya.Box(max(fb.left, fa.left), fb.top, min(fb.right, fa.right), fa.bottom))
                continue
            yb0 = placed[k - 1][3][DIFF].top + POLY_DIFF
            yb1 = yb0 + POLY_BAR
            add(POLY, pya.Box(min(f.left for f in below + above), yb0, max(f.right for f in below + above), yb1))
            for f in below:
                if f.top < yb1:
                    add(POLY, pya.Box(f.left, f.top, f.right, yb1))
            for f in above:
                if f.bottom > yb0:
                    add(POLY, pya.Box(f.left, yb0, f.right, f.bottom))

    if diode:                                       # gate on to the drain stripe
        for _nf, _tr, bars, _e, _b in placed:
            if "G" in bars:
                b, _layer = bars["G"]
                add(M1, pya.Box(b.right, b.bottom, d_x0, b.top))

    # --- S (left) and D (right): met1 stripes, bars run out to them ---------
    for term, x0 in (("S", s_x0), ("D", d_x0)):
        lo, hi = span(term)
        if term == "D" and diode:                   # the G bars land on it too
            g_lo, g_hi = span("G")
            lo, hi = min(lo, g_lo), max(hi, g_hi)
        add(M1, pya.Box(x0, lo, x0 + M1_W, hi))
        ymids = []
        for _nf, _tr, bars, _e, _b in placed:
            b, layer = bars[term]
            add(layer, pya.Box(x0, b.bottom, b.left, b.top) if term == "S" else pya.Box(b.right, b.bottom, x0 + M1_W, b.top))
            if layer == M2:
                ymids.append(_dn((b.bottom + b.top) // 2))
        # one via1 per bar -- but bars a bridge joins (rows pushed apart by
        # diffusion spacing) can sit a few nm apart: pads that would leave a
        # gap under met2 spacing (m2.2) become one pad, and vias that would
        # overlap (via.1a) or crowd (via.2) one via in the middle
        cx = x0 + M1_W // 2
        for g in _runs(sorted(set(ymids)), M2_PAD + SPACING[M2]):
            add(M2, pya.Box(cx - M2_PAD // 2, g[0] - M2_PAD // 2, cx + M2_PAD // 2, g[-1] + M2_PAD // 2))
            for v in _runs(g, VIA1_SZ + VIA_SP):
                via1(x0, M1_W, _dn((v[0] + v[-1]) // 2))
    # bars pushed apart (a short row): the fill runs out to their stripe too,
    # so the two via pads there merge
    # (pad_only: just between the pads, not over the gate contacts)
    for term, layer, y0, y1, pad_only in bridges:
        if y1 <= y0:
            continue
        x0 = s_x0 if term == "S" else d_x0
        if pad_only:
            add(layer, pya.Box(x0, y0, x0 + M1_W, y1))
            continue
        xs = [bars[term][0] for _nf, _tr, bars, _e, _b in placed]
        add(layer, pya.Box(s_x0, y0, min(b.right for b in xs), y1) if term == "S"
            else pya.Box(max(b.left for b in xs), y0, d_x0 + M1_W, y1))

    # --- the array cell: label-free rows + stripes, then pin labels ---------
    for (nf, tr, _bars, _e, _b), gcp in zip(placed, gcps):
        top.insert(pya.CellInstArray(ly.add_pcell_variant(lib, decl.id(), params(nf, False, gcp)), tr))
    for short, dtr in dummies:
        top.insert(pya.CellInstArray(ly.add_pcell_variant(lib, decl.id(), dummy_params(short)), dtr))
    for layer, box in shapes:
        top.shapes(ly.layer(*layer)).insert(box)

    labels = []
    s_lo, s_hi = span("S")
    d_lo, d_hi = span("D")
    labels.append(("S", M1_LBL, s_x0 + M1_W // 2, _dn((s_lo + s_hi) // 2)))
    gb = next(bars["G"][0] for _nf, _tr, bars, _e, _b in placed if "G" in bars)
    labels.append(("G", M1_LBL, _dn((gb.left + gb.right) // 2), _dn((gb.bottom + gb.top) // 2)))
    if not diode:
        labels.append(("D", M1_LBL, d_x0 + M1_W // 2, _dn((d_lo + d_hi) // 2)))

    ly.flatten(top.cell_index(), -1, True)
    bb = top.bbox()
    home = pya.Trans(-bb.left, -bb.bottom)
    top.transform(home)
    for text, layer, x, y in labels:
        p = home * pya.Point(x, y)
        top.shapes(ly.layer(*layer)).insert(pya.Text(text, p.x, p.y))

    def row_entry(nf, tr, gcp, mirror, dummy=False, swap=False):
        t = home * tr
        e = {"nf": nf, "trans": [t.disp.x, t.disp.y], "gate_con_pos": gcp}
        if mirror:
            e["mirror"] = True
        if swap:
            e["swap"] = True            # its S bar wired to D, its D bar to S
        if dummy:
            e["dummy"] = True
        return e

    side = {"rows": [row_entry(nf, tr, gcp, fl, swap=sw)
                     for (nf, tr, _b, _e, _bb), gcp, fl, sw in zip(placed, gcps, flips, swaps)]
                    + [row_entry(short, dtr, "none" if gate_tie == "poly" else "top", dtr.is_mirror(), True)
                       for short, dtr in dummies],
            "gate_tie": gate_tie, "gate_every": gate_every, "gate_bottom": bool(gate_bottom),
            "sym_sd": sym_sd,
            "shapes": [[layer[0], layer[1], *(lambda b: [b.left, b.bottom, b.right, b.top])(home * box)]
                       for layer, box in shapes],
            "labels": [[text, layer[0], layer[1], *(lambda p: [p.x, p.y])(home * pya.Point(x, y))]
                       for text, layer, x, y in labels],
            "w": bb.width(), "h": bb.height()}
    return ly, top, side
