"""Guard-ring geometry shared by the placer's island rings
(placer/bench/circuits/island_rings.py) and the PCells that draw a ring of
their own (fet_array's guard ring, guard_ring_gen's polygon outline): a
p-tap/n-tap band at a fixed distance from an outline of any rectilinear
shape, its implant band, licon on a lattice along it, met1 landing pads on
its long horizontal runs, the gaps under the layer spacing inside one ring
closed, and for an n-tap ring its nwell.

Standalone (no package-relative imports): the placer loads it by file path
outside KLayout, like interleave_plan.py. All distances in nm (dbu = 1 nm).
"""
try:
    import pya as db
except ImportError:  # pragma: no cover - plain klayout.db outside KLayout
    import klayout.db as db


# --- layers (sky130 GDS layer, datatype) ---
NWELL, DIFF, TAP = (64, 20), (65, 20), (65, 44)
PSDM, NSDM = (94, 20), (93, 44)
LICON, LI1, MCON, MET1 = (66, 44), (67, 20), (67, 44), (68, 20)

# --- ring geometry (sky130 rules; every value checked by Magic + KLayout DRC) ---
C_IN = 270          # device outline -> inner tap edge (difftap.3, clears li/implants)
TAP_W = 290         # tap/li1 ring width: a 0.17 contact + 0.06 each side
IMP_ENC = 125       # psdm/nsdm enclosure of the tap
NW_ENC = 180        # nwell enclosure of the n-tap
CUT, CUT_SP, CUT_ENC = 170, 190, 60   # licon: size, spacing, enclosure across the ring
CUT_ENC_ALONG = 120                   # tap past a licon along the ring (licon.7); covers li.5's 0.08
PAD_ENC = 60                          # met1 landing pad around its mcon (m1.4/m1.5; 0.29^2 > m1.6 area)
PAD_MIN_RUN = 3 * (CUT + CUT_SP)      # only runs at least this long get a pad
NWELL_MERGE = 635                     # nwells closer than 1.27 um (nwell.2a) are joined
NWELL_W = 840                         # nwell.1: min width


def _cut_lattice(region, ox, oy, tap=None):
    """CUT-sized contacts along a ring band `region` (already eroded by the
    enclosure, so about one contact wide): per straight segment, centred
    across it and stepped along it on a pitch-(CUT+CUT_SP) lattice through
    (ox, oy) -- anchored on the symmetry axis, so a symmetric band gets a
    symmetric row. Where two segments meet at a corner, contacts closer than
    CUT_SP are BOTH dropped, which keeps the set symmetric too."""
    pitch = CUT + CUT_SP
    g = 5
    cands = []
    for poly in region.decompose_trapezoids_to_region().each():
        b = poly.bbox()
        if min(b.width(), b.height()) < CUT:
            continue
        if b.width() >= b.height():           # horizontal run
            y = (b.bottom + b.top - CUT) // 2 // g * g
            x = b.left + ((ox - b.left) % pitch)
            while x + CUT <= b.right:
                cands.append((db.Box(x, y, x + CUT, y + CUT), "h"))
                x += pitch
        else:                                  # vertical run
            x = (b.left + b.right - CUT) // 2 // g * g
            y = b.bottom + ((oy - b.bottom) % pitch)
            while y + CUT <= b.top:
                cands.append((db.Box(x, y, x + CUT, y + CUT), "v"))
                y += pitch
    if tap is not None:
        # licon.7: the tap must reach CUT_ENC_ALONG past the contact along its
        # own run (and CUT_ENC across it) -- near a corner or a ring end the
        # band-centred contact can have only the across enclosure
        def ok(c, run):
            ax, ay = (CUT_ENC_ALONG, CUT_ENC) if run == "h" else (CUT_ENC, CUT_ENC_ALONG)
            return db.Region(c.enlarged(ax, ay)).inside(tap).count() == 1
        cands = [(c, run) for c, run in cands if ok(c, run)]
    cands = [c for c, _run in cands]
    cands = sorted(set((c.left, c.bottom, c.right, c.top) for c in cands))
    keep = []
    for i, a in enumerate(cands):
        clash = any(j != i and max(b[0] - a[2], a[0] - b[2], b[1] - a[3], a[1] - b[3]) < CUT_SP
                    for j, b in enumerate(cands))
        if not clash:
            keep.append(db.Box(*a))
    return db.Region(keep).inside(region)


def _pad_contacts(band, licon):
    """Contacts that get an mcon + met1 landing pad: on every HORIZONTAL run
    of the (eroded) ring band at least PAD_MIN_RUN long (or else the longest
    one), the licon(s) nearest the run's midpoint -- ALL of those tied for
    nearest, so a symmetric ring gets symmetric pads. Returns the pad regions
    (tied neighbours merged into one pad) and their mcons.

    Horizontal runs only: the router's met1 is horizontal, so a pin inside
    the island escapes sideways through the VERTICAL sides on met1 -- a pad
    there sat within met1 spacing of inv's NMOS gate pin track -- while
    vertical crossings of the top and bottom sides go on met2 anyway."""
    cuts = [p.bbox() for p in licon.each()]
    pads, mcons = db.Region(), db.Region()
    runs = [p.bbox() for p in band.decompose_trapezoids_to_region().each()]
    runs = [b for b in runs if b.width() >= b.height()
            and any(b.contains(c.center()) for c in cuts)]
    long_runs = [b for b in runs if b.width() >= PAD_MIN_RUN]
    if not long_runs and runs:
        widest = max(b.width() for b in runs)
        long_runs = [b for b in runs if b.width() == widest]
    for b in long_runs:
        mid = (b.left + b.right) / 2
        inside = [c for c in cuts if b.contains(c.center())]
        dist = lambda c: abs((c.left + c.right) / 2 - mid)
        best = min(dist(c) for c in inside)
        chosen = [c for c in inside if dist(c) - best < 1]
        mcons.insert(chosen)
        pads.insert(db.Region(chosen).sized(PAD_ENC).merged().hulls())
    return pads.merged(), mcons


def _fatten_necks(region, width, rounds=50):
    """Widen every neck of `region` narrower than `width` to exactly `width`
    (centred, snapped outward to the 5 nm grid). An implant band bent around
    two staggered notches can pinch below its minimum width (psdm.1 on the
    sweep); the fix is at most (width - neck) / 2 per side."""
    g = 5
    for _ in range(rounds):
        wc = region.width_check(width)
        if wc.is_empty():
            break
        add = db.Region()
        for ep in wc.each():
            b = ep.bbox()
            if b.height() < b.width():
                cy, half = (b.bottom + b.top) / 2, width / 2
                add.insert(db.Box(b.left // g * g, int((cy - half) // g * g),
                                  -(-b.right // g) * g, -int(-(cy + half) // g) * g))
            else:
                cx, half = (b.left + b.right) / 2, width / 2
                add.insert(db.Box(int((cx - half) // g * g), b.bottom // g * g,
                                  -int(-(cx + half) // g) * g, -(-b.top // g) * g))
        region = (region + add).merged()
    return region


def _join_nwell(nw, ko):
    """One body net's nwell: its pieces closer than nwell.2a joined, and the
    joins as wide as nwell.1 -- a closing alone joins two nwells meeting
    corner to corner with a sliver (the comparator: 70 nm). What is added
    keeps out of `ko` (foreign devices)."""
    nw = nw.merged()
    closed = nw.sized(NWELL_MERGE).merged().sized(-NWELL_MERGE).merged()
    nw = (nw + (closed - nw - ko)).merged()
    for _ in range(4):
        fixed = _close_own_gaps(_fatten_necks(nw, NWELL_W), 2 * NWELL_MERGE)
        add = (fixed - nw - ko).merged()
        if add.is_empty():
            break
        nw = (nw + add).merged()
    return nw


def _close_own_gaps(region, space, rounds=50):
    """Fill every gap narrower than `space` inside one ring's own shapes on
    one layer (snapped outward to the 5 nm grid). Where a keep-out stopped the
    outline from filling a notch, the ring runs down both sides of it, closer
    to itself than the layer spacing; both sides are the same net, so the gap
    is simply closed. A deep slot fills one facing stretch per round."""
    g = 5
    for _ in range(rounds):
        sp = region.space_check(space)
        if sp.is_empty():
            break
        add = db.Region()
        for ep in sp.each():
            b = ep.bbox()
            add.insert(db.Box(b.left // g * g, b.bottom // g * g, -(-b.right // g) * g, -(-b.top // g) * g))
        region = (region + add).merged()
    return region


def ring_band(outline, ox=0, oy=0):
    """(tap, implant, licon) of the ring around `outline` (a Region holding
    one polygon): the tap band C_IN outside it, TAP_W wide; its implant
    band; contacts on the lattice through (ox, oy)."""
    tap = outline.sized(C_IN + TAP_W) - outline.sized(C_IN)
    imp = outline.sized(C_IN + TAP_W + IMP_ENC) - outline.sized(C_IN - IMP_ENC)
    return tap, imp, _cut_lattice(tap.sized(-CUT_ENC), ox, oy, tap)


def ring_shapes(parts, implant_layer):
    """[{layer: Region}], one per ring of one body net, from their
    ring_band() parts."""
    # each lattice drops its own clashes; two rings of the group can still
    # bring contacts closer than licon spacing where their taps run side
    # by side (the gap fill below joins them) -- drop both, as within one
    # ring, so a symmetric pair of rings stays symmetric
    out = []
    for k, (tap, imp, licon) in enumerate(parts):
        others = db.Region()
        for k2, (_t, _i, lic2) in enumerate(parts):
            if k2 != k:
                others += lic2
        if not others.is_empty():
            licon = licon - licon.interacting(others.sized(CUT_SP - 1))
        # tap + li1, met1 only as landing pads: a closed met1 band boxed
        # in pins whose only escape is sideways on met1 (inv's NMOS gate
        # pin, under its own met2 drain strap), and an li1-only ring has
        # no pin the router can reach (it routes on met1 and up)
        pads, mcon = _pad_contacts(tap.sized(-CUT_ENC), licon)
        out.append({TAP: tap, LI1: tap, LICON: licon, MCON: mcon, MET1: pads, implant_layer: imp})
    return out


def own_gap_fill(shape_sets, implant_layer):
    """({layer: Region} to add, every tap of the set merged with its fill)
    for the rings `shape_sets` (ring_shapes) of one body net."""
    # Gaps under the layer spacing between this group's own ring shapes --
    # across rings too (two islands of one net whose bridge a keep-out
    # blocked), and where one ring runs down both sides of a notch: same
    # net, so close them. The implant then re-covers every tap
    # (implant fill without its tap left 35 nm bare tap slivers).
    union = {L: db.Region() for L in (TAP, LI1, implant_layer)}
    for shapes in shape_sets:
        for L in union:
            union[L].insert(shapes[L])
    tap_all = _close_own_gaps(union[TAP].merged(), 270)                     # difftap.3
    imp_all = (union[implant_layer] + tap_all.sized(IMP_ENC)).merged()
    for _ in range(10):                                  # n/psd.1 space and n/psd.2 width
        imp_all = _close_own_gaps(_fatten_necks(imp_all, 380), 380)
        if imp_all.space_check(380).is_empty() and imp_all.width_check(380).is_empty():
            break
    fill = {TAP: tap_all - union[TAP],
            LI1: _close_own_gaps(union[LI1].merged() + tap_all, 170) - union[LI1],
            implant_layer: imp_all - union[implant_layer]}
    fill = {L: reg.merged() for L, reg in fill.items() if not reg.is_empty()}
    return fill, tap_all


def island_ring(outline, kind, ox=0, oy=0):
    """{layer: Region}: the ring the placer draws round an island, round
    `outline` (a Region) alone -- kind "n": a p-tap ring in psdm; "p": an
    n-tap ring in nsdm, with the nwell over the outline and the ring."""
    implant_layer = PSDM if kind == "n" else NSDM
    sets = ring_shapes([ring_band(db.Region(poly), ox, oy) for poly in outline.merged().each()],
                       implant_layer)
    fill, tap_all = own_gap_fill(sets, implant_layer)
    out = {}
    for shapes in sets + [fill]:
        for L, reg in shapes.items():
            out.setdefault(L, db.Region()).insert(reg)
    if kind == "p":
        out[NWELL] = _join_nwell(outline.sized(C_IN + TAP_W + NW_ENC) + tap_all.sized(NW_ENC), db.Region())
    return {L: reg.merged() for L, reg in out.items() if not reg.is_empty()}


def outline_ring(inner, grw, con_lev="li", implant=None):
    """{layer: Region}: guard_ring_gen's ring along `inner` (a Region: the
    ring's opening, any rectilinear shape): a tap band `grw` wide outside
    it; with con_lev "li" or "metal1", li1 over the band and licon on a
    lattice along it anchored on the opening's centre (and for "metal1" a
    met1 band with an mcon over every licon); `implant` ((layer, datatype)
    or None) round the tap. Gaps under a layer's spacing inside the ring --
    a notch narrower than that -- are closed."""
    bb = inner.bbox()
    ox = (bb.left + bb.right) // 10 * 5 - CUT // 2
    oy = (bb.bottom + bb.top) // 10 * 5 - CUT // 2
    tap = _close_own_gaps((inner.sized(grw) - inner).merged(), 270)       # difftap.3
    out = {TAP: tap}
    if con_lev in ("li", "metal1"):
        licon = _cut_lattice(tap.sized(-CUT_ENC), ox, oy, tap)
        out[LI1] = _close_own_gaps(tap, 170)                               # li.3
        out[LICON] = licon
        if con_lev == "metal1":
            out[MET1] = _close_own_gaps(tap, 140)                          # m1.2
            out[MCON] = licon
    if implant is not None:
        imp = (inner.sized(grw + IMP_ENC) - inner.sized(-IMP_ENC) + tap.sized(IMP_ENC)).merged()
        for _ in range(10):                              # n/psd.1 space and n/psd.2 width
            imp = _close_own_gaps(_fatten_necks(imp, 380), 380)
            if imp.space_check(380).is_empty() and imp.width_check(380).is_empty():
                break
        out[implant] = imp
    return {L: reg.merged() for L, reg in out.items() if not reg.is_empty()}
