"""Island body-contact rings for the xschem placer flow.

Instead of every FET carrying its own guard ring, FETs are generated ring-less
(``bulk="None"``, ``_NR`` primitives) and every *island* -- the devices of one
well/body group that the placer packed together -- gets one shared ring
following the island's outline: p-tap + psdm around NMOS islands, n-tap +
nsdm inside an nwell around PMOS islands, contacted through licon to an li1
ring. No closed met1 band -- it would box in pins whose only escape is
sideways on met1 -- only small met1 landing pads (mcon) mid-way along each long
side, where the router connects the body net and the body-net label sits.

* Groups: NMOS share the p-substrate, so they form one group (body net from
  the netlist, warned if NMOS disagree); PMOS group by body net (separate
  nwells). Non-FET devices (res/cap keep their own guard ring) are no group.
* pair_gaps(): what the legalizer must keep between two devices -- tight
  inside a group, room for two rings + well spacing between groups.
* rings(): the ring geometry for every island of every group, made
  symmetric about the axis of any symmetry group the island contains, with
  contacts on a lattice centred on that axis.
* lu_violations(): the course deck's LU.2/LU.3 (sky130B_mr.drc, ported from
  Magic): N-diff must lie within 15 um of a contacted p-tap and P-diff within
  15 um of a contacted n-tap, reach grown in 0.75 um steps that may not
  cross into an nwell (p-tap) / out of it (n-tap).

All distances in nm (layout dbu = 1 nm).
"""
import importlib.util
import logging
import pathlib
import re

try:
    import pya as db
except ImportError:  # pragma: no cover - plain klayout.db outside KLayout
    import klayout.db as db

log = logging.getLogger(__name__)

# The ring itself (layers, widths, contacts, pads, gap closing) is in the sky130
# PCell package, shared with the PCells that draw their own ring. Loaded by file
# path: importing the `cells` package needs KLayout's pya and registers the library.
_spec = importlib.util.spec_from_file_location(
    "sky130_cells_ring_geom",
    pathlib.Path(__file__).resolve().parents[1] / "pdk" / "sky130_klayout_pdk" / "python" / "cells" / "ring_geom.py")
_rg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_rg)
NWELL, DIFF, TAP, PSDM, NSDM = _rg.NWELL, _rg.DIFF, _rg.TAP, _rg.PSDM, _rg.NSDM
LICON, LI1, MCON, MET1 = _rg.LICON, _rg.LI1, _rg.MCON, _rg.MET1
C_IN, TAP_W, IMP_ENC, NW_ENC = _rg.C_IN, _rg.TAP_W, _rg.IMP_ENC, _rg.NW_ENC
CUT, CUT_SP, CUT_ENC, CUT_ENC_ALONG = _rg.CUT, _rg.CUT_SP, _rg.CUT_ENC, _rg.CUT_ENC_ALONG
PAD_ENC, PAD_MIN_RUN, NWELL_MERGE, NWELL_W = _rg.PAD_ENC, _rg.PAD_MIN_RUN, _rg.NWELL_MERGE, _rg.NWELL_W
_cut_lattice, _pad_contacts, _fatten_necks = _rg._cut_lattice, _rg._pad_contacts, _rg._fatten_necks
_join_nwell, _close_own_gaps = _rg._join_nwell, _rg._close_own_gaps

# Two separate rings of one group need their implants 0.38 um apart (n/psd.2):
# same-group devices closer than this are bridged into ONE island instead.
MERGE_D = 2 * (C_IN + TAP_W + IMP_ENC) + 380
# Closing radius for an island's outline: any notch or channel narrower than
# MERGE_D is filled, or the ring would run down both sides of it with its own
# implant bands closer than 0.38 um (psdm.1 inside one ring on the sweep).
MERGE = -(-MERGE_D // 10) * 5

# --- legalizer gaps between device outlines ---
GAP_NN = 380        # NMOS in one island: nsdm/npc at their outlines (n/psd.2 0.38, npc.2 0.27)
GAP_PP = 0          # PMOS in one island abut; the island nwell covers them anyway
# Routing room inside an island: same-island pairs keep max(GAP_NN/GAP_PP,
# route_gap). Device rings used to leave ~1.2 um between device bodies; at
# 0 / 0.38 um the narrow-finger cells' gate pins (met2 straps on top or right
# beside them) had no column to drop a via in (strong_arm_latch CLK/OUTN on
# the solver-fallback placement). Must stay below MERGE_D or same-island
# devices stop bridging and each gets its own ring.
ROUTE_GAP = 300
# The exact (pythonic CP-SAT/ILP) placers pack right down to the gap, so
# they need more: strong_arm_latch with CP-SAT left OUTN unroutable at 300,
# 400, 500 nm, and at 700 for the packing CP-SAT found in the image (its
# parallel search differs between machines); 800 routed in both (82.1 um2,
# still 17% under the analytical placer's 99.2 at 300).
EXACT_ROUTE_GAP = 800
RING_N = C_IN + TAP_W                 # NMOS outline -> p-tap outer edge
RING_P = C_IN + TAP_W + NW_ENC        # PMOS outline -> nwell outer edge
GAP_NP = RING_N + 130 + RING_P + 20   # + p-tap to nwell 0.13 + margin
NWELL_SPACE = 1270                    # nwell.2a
GAP_PP_OTHER_BODY = 2 * RING_P + NWELL_SPACE  # two nwells must be >= 1.27 um apart (nwell.2a)
GAP_SPLIT = MERGE_D                   # sub-islands of one group: two rings side by side
GAP_FET_OTHER = GAP_NP                # a res/cap (own guard ring) next to an island
GAP_OTHER = 80                        # res/cap next to res/cap: the per-device halo
GAP_IND = 10000                       # round a spiral inductor: routing room to its met4
                                      # pins, and distance from its field
# round a MIM capacitor (cap_mim_m3_*): its met3 plate reaches the cell outline and its met4 comes
# within 20 nm, both wider than 3 um (m3.3ab/m4.5ab: 0.4 um), and its capm can sit 0.2 um inside
# (capm.2a: 0.84 um between two caps -> 0.44 um). At GAP_OTHER's 80 nm sc_filter's caps broke
# m3.2/m4.2 (18 in its final layout, more once packed tighter).
GAP_CAP = 450
CAP_MODEL_RE = re.compile(r"cap_mim_m\d_\d")

LU_REACH_STEPS, LU_STEP = 20, 750     # 15 um in 0.75 um steps, as the deck grows it


def device_groups(parsed, names, symmetric=None):
    """[group key or None] per instance in `names` order:
    (kind, body net, sub-island, flavour) -- kind "n"/"p", the sub-island index
    split_group() bumps, and the model's flavour ("01v8", "01v8_lvt",
    "g5v0d10v5", ...): devices of different Vt/oxide never share an island,
    since their implant/well layers need the spacing a ring gap gives them.
    None for anything that isn't a FET, and for a FET with its own guard ring
    (inst["own_ring"]: a designer's fet_array gr, see own_rings).

    `symmetric` (instance names in a symmetry group): an island holding both
    symmetric and other devices puts the others in a sub-island of their own.
    Its ring is drawn symmetric about the axis, so a non-symmetric device in
    it was mirrored too -- an LDO's pass PMOS left an empty pocket of ring as
    big as itself (1346 vs 884 um2); on a ring of its own it leaves none."""
    by_name = {inst["name"]: inst for inst in parsed["instances"]}
    keys, nbody = [], set()
    for n in names:
        inst = by_name[n]
        t = inst.get("type", "")
        if "fet" not in t or inst.get("own_ring"):      # own_ring: its own guard ring, no island
            keys.append(None)
            continue
        body = inst.get("body", inst["nodes"][3] if len(inst["nodes"]) == 4 else None)
        flavour = t.split("fet_", 1)[1] if "fet_" in t else t
        if "pfet" in t:
            keys.append(("p", body, flavour))
        else:
            nbody.add(body)
            keys.append(("n", "SUB", flavour))
    if len(nbody) > 1:
        log.warning("NMOS body nets differ (%s) but share the p-substrate; "
                    "one p-tap ring per island ties them together", sorted(nbody))
    nbody_net = sorted(nbody)[0] if nbody else None
    # third field: sub-island index, bumped by split_group() for LU reach
    out = [(k[0], nbody_net if k[0] == "n" else k[1], 0, k[2]) if k else None for k in keys]
    if symmetric is not None:
        sym = [n in symmetric for n in names]
        for key in set(k for k in out if k):
            idx = [i for i, k in enumerate(out) if k == key]
            if any(sym[i] for i in idx) and not all(sym[i] for i in idx):
                for i in idx:
                    if not sym[i]:
                        out[i] = (key[0], key[1], 1, key[3])
    return out


def split_group(groups, key, problem, legal):
    """A copy of `groups` with group `key`'s devices halved at the median of
    their centres along the island's longer side -- each half then gets its
    own ring, bringing every device nearer a tap (LU.2/LU.3)."""
    idx = [i for i, g in enumerate(groups) if g == key]
    cx = [legal.x[i] + problem.W[i] / 2.0 for i in idx]
    cy = [legal.y[i] + problem.H[i] / 2.0 for i in idx]
    along = cx if (max(cx) - min(cx)) >= (max(cy) - min(cy)) else cy
    cut = sorted(along)[len(along) // 2]
    used = {g[2] for g in groups if g and g[:2] == key[:2] and g[3] == key[3]}
    new_part = max(used) + 1
    out = list(groups)
    for i, c in zip(idx, along):
        if c >= cut:
            out[i] = (key[0], key[1], new_part, key[3])
    return out


def own_rings(parsed, names):
    """Per instance in `names`: "n"/"p" for a FET with its own guard ring
    (inst["own_ring"]: a fet_array a designer gave one on the canvas, kept by
    the placement -- its cell holds the ring, and for a pfet the nwell round
    it), else None."""
    by_name = {inst["name"]: inst for inst in parsed["instances"]}
    return [("p" if "pfet" in by_name[n].get("type", "") else "n") if by_name[n].get("own_ring") else None
            for n in names]


def _own_gap(kind, other_group, other_own, route_gap):
    """The gap between a FET with its own ring (`kind` "n"/"p"; its cell's
    outline is its implant, a pfet's its nwell) and another device: an island
    (`other_group`), another own-ring FET (`other_own`), or a res/cap."""
    if other_own is not None:
        if kind == other_own == "p":
            return NWELL_SPACE                    # two nwells (nwell.2a)
        return max(GAP_OTHER, route_gap)          # implants; p-tap to nwell 0.13 inside the n cell's psdm
    if other_group is not None and kind == "p" and other_group[0] == "p":
        return RING_P + NWELL_SPACE               # the island's nwell reaches RING_P out
    return GAP_FET_OTHER                          # an island ring, or a res/cap's ring


def pair_gaps(groups, route_gap=None, keepout=None, own=None):
    """{frozenset((i, j)): gap} for every pair (legalizer ModuleProblem.pair_gaps).
    Same-island pairs get at least `route_gap` (default ROUTE_GAP); `keepout`
    (per instance, nm) raises every gap of that instance to at least it.
    `own` (own_rings): the FETs with their own guard ring (group None)."""
    route_gap = ROUTE_GAP if route_gap is None else route_gap
    if not 0 <= route_gap < MERGE_D:
        raise ValueError(f"route_gap {route_gap} nm must be in [0, MERGE_D={MERGE_D})")
    out = {}
    n = len(groups)
    for i in range(n):
        for j in range(i + 1, n):
            a, b = groups[i], groups[j]
            oa, ob = (own[i], own[j]) if own else (None, None)
            if oa is not None:
                g = _own_gap(oa, b, ob, route_gap)
            elif ob is not None:
                g = _own_gap(ob, a, oa, route_gap)
            elif a is None and b is None:
                g = GAP_OTHER
            elif a is None or b is None:
                g = GAP_FET_OTHER
            elif a == b:
                g = max(GAP_NN if a[0] == "n" else GAP_PP, route_gap)
            elif a[0] != b[0]:
                g = GAP_NP
            elif a[0] == "p" and (a[1] != b[1] or a[3] != b[3]):
                g = GAP_PP_OTHER_BODY  # separate nwells: other body net or other flavour
            else:
                g = GAP_SPLIT          # two rings side by side: LU sub-islands, NMOS flavours
            if keepout:
                g = max(g, keepout[i], keepout[j])
            out[frozenset((i, j))] = float(g)
    return out


def keepouts(parsed, names):
    """Per instance in `names`: GAP_IND for a spiral inductor, GAP_CAP for a MIM capacitor, else 0."""
    from bench.circuits.sp2placement import IND_MODEL_RE
    by_name = {inst["name"]: inst for inst in parsed["instances"]}
    out = []
    for n in names:
        t = by_name[n].get("type", "")
        out.append(GAP_IND if IND_MODEL_RE.match(t) else GAP_CAP if CAP_MODEL_RE.search(t) else 0)
    return out


def _boxes(problem, legal, idx):
    return [db.Box(int(round(legal.x[i])), int(round(legal.y[i])),
                   int(round(legal.x[i] + problem.W[i])), int(round(legal.y[i] + problem.H[i])))
            for i in idx]


def symmetry_axes(problem, legal):
    """[(direction, twice-the-axis-coordinate, {instance indices})] per symmetry
    group: "V" mirrors in x about x = c/2, "H" mirrors in y about y = c/2."""
    out = []
    for g in problem.sym_groups:
        v = g.direction == "V"
        pos, size = (legal.x, problem.W) if v else (legal.y, problem.H)
        twice = None
        for i, j in g.pairs:
            twice = int(round(pos[i] + pos[j] + (size[i] + size[j]) / 2.0))
            break
        if twice is None:
            for i in g.selfsym:
                twice = int(round(2 * pos[i] + size[i]))
                break
        if twice is not None:
            # on the 5 nm grid: a mirror image about x = twice/2 and the contact lattice anchored there
            # (_cut_lattice's ox/oy) are on the grid only if twice is a multiple of 10. A pair the
            # legalizer left one grid step off its mirror put the axis 2.5 nm off the grid, and every
            # ring contact with it (bias_mirror_bank: 812 licon.OFFGRID).
            twice = int(round(twice / 10.0)) * 10
            members = {k for p in g.pairs for k in p} | set(g.selfsym)
            out.append(("V" if v else "H", twice, members))
    return out


def _mirror(region, direction, twice):
    t = db.Trans(db.Trans.M90, twice, 0) if direction == "V" else db.Trans(db.Trans.M0, 0, twice)
    return region.transformed(t)


def _bridges(boxes, max_d):
    """Rectangles joining every pair of boxes closer than `max_d` (Chebyshev).
    Side-by-side neighbours (their projections overlap on one axis): just the
    gap, across the span they share -- anything wider overhangs the devices
    and the ring bulges out there (strong_arm_latch's rows 0.38 um apart).
    Diagonal neighbours (no projection overlap): the overlap of both boxes
    grown by their distance -- closing alone never joins boxes that only
    meet corner to corner, which left one PMOS group as three colliding
    rings."""
    out = []
    for a in range(len(boxes)):
        for b in range(a + 1, len(boxes)):
            A, B = boxes[a], boxes[b]
            dx = max(B.left - A.right, A.left - B.right)
            dy = max(B.bottom - A.top, A.bottom - B.top)
            d = max(dx, dy)
            if not 0 < d < max_d:
                continue
            if dx < 0:        # stacked: the vertical gap over the shared x span
                out.append(db.Box(max(A.left, B.left), min(A.top, B.top),
                                  min(A.right, B.right), max(A.bottom, B.bottom)))
            elif dy < 0:      # side by side: the horizontal gap over the shared y span
                out.append(db.Box(min(A.right, B.right), max(A.bottom, B.bottom),
                                  max(A.left, B.left), min(A.top, B.top)))
            else:             # diagonal
                out.append(A.enlarged(d, d) & B.enlarged(d, d))
    return out


def rings(problem, legal, groups, axes=()):
    """[{"group", "kind", "net", "shapes": {(layer, dt): Region}}]: one ring
    per island, plus one nwell entry (kind "nwell", no ring) per PMOS body
    net covering all of its islands.

    An island: a group's device boxes -- plus their mirror images about the
    axis of every symmetry group they belong to, so the ring is symmetric --
    bridged wherever two are closer than MERGE_D, closed by MERGE, one ring
    around each resulting polygon. Everything ADDED to the device boxes
    (mirror images, bridges, closing fill, the merged nwell) is kept out of a
    keep-out around every device of another group, each grown by that pair's
    legalizer gap: the legalizer only guaranteed the gap from device to
    device, and an outline filled into a concave corner would otherwise put
    this ring on top of the device sitting in that corner. Groups are built
    one after another, and the keep-out also covers every island already
    built, grown by the same gap: two groups each clipped only against the
    other's DEVICES could both grow into the free space between them (a
    p-tap and an n-tap ring overlapping on the solver-fallback sweep)."""
    out = []
    by_group = {}
    for i, g in enumerate(groups):
        if g is not None:
            by_group.setdefault(g, []).append(i)
    all_boxes = _boxes(problem, legal, range(len(groups)))
    gaps = pair_gaps(groups)

    built = {}                                # group key -> its island outline

    def keepout(idx, less=0, friends=()):
        # friends: devices that are not foreign to what is being grown (another
        # sub-island of the same well and body, for the merged nwell)
        members = set(idx) | set(friends)
        k = db.Region()
        for j in range(len(groups)):
            if j in members:
                continue
            g = min(gaps[frozenset((i, j))] for i in idx)
            if g - less > 0:
                k.insert(all_boxes[j].enlarged(int(g - less), int(g - less)))
        for other, outline in built.items():
            if set(by_group[other]) & members:
                continue
            g = min(gaps[frozenset((i, j))] for i in idx for j in by_group[other])
            if g - less > 0:
                k.insert(outline.sized(int(g - less)))
        return k.merged()

    nwells = {}
    for key, idx in sorted(by_group.items(), key=lambda kv: str(kv[0])):
        kind, net = key[0], key[1]
        boxes = [all_boxes[i] for i in idx]
        dev = db.Region(boxes).merged()
        ko = keepout(idx)
        ox = oy = 0
        extra = db.Region()
        in_a_group = set().union(*(m for _d, _t, m in axes)) if axes else set()
        for direction, twice, members in axes:
            if members & set(idx):
                # not another group's devices: mirrored about this axis they became empty ring
                # loops wherever it reflects them (sc_filter: two groups, two axes, one NMOS and
                # one PMOS island; 9554 -> 8199 um2 with nothing else changed)
                own = db.Region([all_boxes[i] for i in idx
                                 if i in members or i not in in_a_group]).merged()
                extra.insert(_mirror(own, direction, twice))
                if direction == "V":
                    ox = twice // 2 - CUT // 2
                else:
                    oy = twice // 2 - CUT // 2
        extra = (extra - ko).merged()
        base = (dev + extra).merged()
        # bridge between the device boxes and the (kept) mirror images, as boxes
        bridge_boxes = boxes + [p.bbox() for p in extra.each() if p.is_box()]
        bridges = db.Region(_bridges(bridge_boxes, MERGE_D)) - ko
        region = (base + bridges).merged()
        closed = region.sized(MERGE).merged().sized(-MERGE).merged()
        region = (region + (closed - region - ko)).merged()
        # an enclosed pocket holding no foreign device is just part of the
        # island; only a pocket around another group's device keeps a hole
        # (and so an inner ring) -- a needless inner loop crowded the outer
        # ring on the sweep
        region = (region + (region.hulls() - region - ko)).merged()
        built[key] = region
        implant_layer = PSDM if kind == "n" else NSDM
        parts = [_rg.ring_band(db.Region(poly), ox, oy) for poly in region.each()]
        group_rings = [{"group": key, "kind": kind, "net": net, "shapes": shapes}
                       for shapes in _rg.ring_shapes(parts, implant_layer)]
        out += group_rings
        fill, tap_all = _rg.own_gap_fill([r["shapes"] for r in group_rings], implant_layer)
        if fill:
            out.append({"group": key, "kind": kind, "net": net, "shapes": fill, "label": False})
        if kind == "p":
            w = nwells.setdefault((net, key[3]), [db.Region(), db.Region()])
            w[0].insert(region.sized(C_IN + TAP_W + NW_ENC))
            w[0].insert(tap_all.sized(NW_ENC))           # the n-tap, incl. any gap fill
            # nwell may only grow toward a foreign device until it is RING_P
            # short of that pair's gap (what the island outline had); another
            # sub-island on this body net is not foreign -- one nwell joins them
            same_well = [j for j, g in enumerate(groups)
                         if g and g[0] == "p" and g[1] == net and g[3] == key[3]]
            w[1].insert(keepout(idx, less=RING_P, friends=same_well))

    for (net, _flavour), (nw, ko) in sorted(nwells.items()):
        nw = _join_nwell(nw, ko.merged())
        out.append({"group": ("p", net, "nwell"), "kind": "nwell", "net": net,
                    "shapes": {NWELL: nw}})
    return out


def lu_violations(layout, cell):
    """(n-diff not reached by a p-tap, p-diff not reached by an n-tap) as
    Regions, per the course deck's LU.2 / LU.3 (15 um, 0.75 um growth steps
    that do not cross wells)."""
    def flat(spec):
        li = layout.find_layer(*spec)
        return db.Region(cell.begin_shapes_rec(li)).merged() if li is not None else db.Region()
    diff, tap, nw = flat(DIFF), flat(TAP), flat(NWELL)
    psdm, nsdm, licon, li = flat(PSDM), flat(NSDM), flat(LICON), flat(LI1)
    contacted = licon.interacting(li)
    ptap = (tap & psdm).interacting(contacted)
    ntap = (tap & nsdm).interacting(contacted)
    reach = ptap.dup()
    for _ in range(LU_REACH_STEPS):
        reach = reach.sized(LU_STEP) - nw
    lu2 = ((diff & nsdm) - nw) - reach
    reach = ntap & nw
    for _ in range(LU_REACH_STEPS):
        reach = reach.sized(LU_STEP) & nw
    lu3 = ((diff & psdm) & nw) - reach
    return lu2, lu3
