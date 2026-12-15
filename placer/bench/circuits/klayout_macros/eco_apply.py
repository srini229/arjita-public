"""The ECO update's decisions (ECO spec, Piece 3): what to remove, add,
rebuild or move in a linked layout, where it changed, and which nets lose
their wiring. Only klayout.db, so it runs headless (and inside KLayout,
where klayout.db and pya are the same classes).

The layout state is layout_state.read's (x/y/w/h in the placement frame,
nm = dbu); the new placement is xschem_place.py's .sfp_pcells.json with its
`eco` block. The rip-up rule is the router's (hanan_router
klayout_autocomplete.rip_up_net): only top-cell shapes carrying property 101
(net) -- router wires, hand wiring tagged by tag_hand_wiring, power-grid
straps -- never device pins (they live in the device cells)."""
import importlib
import json
import os
import shutil
import sys
from collections import Counter

import klayout.db as db

ROUTE_NET_PROP = 101          # the net a wiring shape belongs to (klayout_autocomplete.py)
PROP_ORIGIN = 102             # "hand" (tag_hand_wiring) or "pwr_grid" (Generate Power Grid)
# sky130 routing GDS layer numbers, any datatype: li1/mcon 67 ... met5 72
WIRING_LAYERS = range(67, 73)
# How far an island ring reaches past its devices' outlines: the larger of the
# n-ring (p-tap plus its implant) and the p-ring (n-tap plus its nwell) --
# island_rings.py's max(RING_N + IMP_ENC, RING_P), nm. Not imported: this
# module also loads under a stand-in pya (the link manager's tests), which
# island_rings would bind. test_eco_apply.py checks it against island_rings.
RING_GROW = 740
# The island rings' layers wiring can touch or short: licon 66/44, li1 67/20,
# mcon 67/44, met1 68/20 (island_rings.rings: LICON, LI1, MCON, MET1); checked by the tests
RING_WIRING_LAYERS = ((66, 44), (67, 20), (67, 44), (68, 20))
# The builder's label datatypes: pins (xschem_place._LABEL_LAYER, 5) and
# internal nets (_NET_LABEL_LAYER, 23), on any metal; checked by the tests
LABEL_DATATYPES = (5, 23)
# The builder's implant fills: nwell and psdm bridges (xschem_place._NWELL, _PSDM)
FILL_LAYERS = ((64, 20), (94, 20))
RING_PREFIX = "RING_"         # xschem_place._ring_cells names its cells RING_<N|P>_<net>
# What marks the builder's own decorations, so an ECO replaces exactly those and
# never a user's label, text or box: 102 = DECOR_ORIGIN on every label text and
# fill box it puts in the top cell, persisted cell meta RING_KEY (= the ring's
# name) on every ring cell
DECOR_ORIGIN = "sfp_decor"
RING_KEY = "arjita_ring"
INST_KEY = "arjita_inst"
ROUTE_GAP_KEY = "arjita_route_gap"
# texts a ripped strap takes with it: its net's labels on the strap's layer
RIP_LABEL_DATATYPES = (5, 16, 23)

_FLIP_KEYS = ("x", "y", "flip_x", "flip_y")

# fet_array parameters a canvas edit may keep (bench/circuits/live_arrays.py)
LAYOUT_ONLY = ("rows", "gate_tie", "gate_every", "gate_bottom", "sym_sd", "label_pins", "gap", "gr")


def canvas_reverts(state, data):
    """The ECO report's lines for fet_array instances whose electrical
    parameters were changed on the canvas: the placement puts the
    schematic's back. Only instances whose schematic signature and nets are
    unchanged: then a differing electrical parameter can only be a canvas edit."""
    old = state.get("instances", {})
    out = []
    for inst in data["instances"]:
        o = old.get(inst["name"])
        if inst.get("pcell") != "fet_array" or not o or o.get("pcell") != "fet_array":
            continue
        # the schematic changed since this layout was placed (its signature or
        # its nets): the ECO resizes/rewires it and eco.classify reports that;
        # not a canvas edit
        if o.get("sig") != inst.get("sig") or o.get("nodes") != inst.get("nodes"):
            continue
        op, np_ = o.get("params") or {}, inst["params"]
        for k in sorted(set(np_) - set(LAYOUT_ONLY)):
            if k in op and op[k] != np_[k]:
                out.append(f"{inst.get('display_name', inst['name'])}: {k} {op[k]} -> {np_[k]} (the schematic's)")
    return out


def _differs(old, new):
    """A wrapper that cannot stay: another device, other geometry or another name."""
    return (old.get("sig") != new.get("sig") or old.get("pcell") != new.get("pcell")
            or old.get("params") != new.get("params") or old.get("array") != new.get("array")
            # a diode's drain-gate bridge (a device rewired into a diode keeps its size)
            or old.get("bridge") != new.get("bridge")
            # the wrapper's meta carries w/h (layout_state reads x/y through them) and its
            # cell is named after display_name: either changing needs a new wrapper
            or (old.get("w"), old.get("h")) != (new.get("w"), new.get("h"))
            or (old.get("display_name") is not None
                and old["display_name"] != new.get("display_name", new["name"])))


def eco_plan(state, data):
    """{"remove", "add", "rebuild", "move": {name: (x, y, flip_x, flip_y)}, "keep"} --
    the layout `state` (layout_state.read) against the placement `data`."""
    old = state.get("instances", {})
    new = {i["name"]: i for i in data["instances"]}
    plan = {"remove": sorted(set(old) - set(new)), "add": sorted(set(new) - set(old)),
            "rebuild": [], "move": {}, "keep": []}
    for name in sorted(set(old) & set(new)):
        o, n = old[name], new[name]
        if o.get("odd") and sorted((o["w"], o["h"])) == sorted((n["w"], n["h"])):
            o = dict(o, w=n["w"], h=n["h"])      # a hand rotation turns the frame, not the cell
        if _differs(o, n):
            plan["rebuild"].append(name)
        elif o.get("odd") or tuple(o[k] for k in _FLIP_KEYS) != tuple(n[k] for k in _FLIP_KEYS):
            # moved, or turned by hand (layout_state's "odd"): back to the placement's transformation
            plan["move"][name] = tuple(n[k] for k in _FLIP_KEYS)
        else:
            plan["keep"].append(name)
    return plan


def inst_meta(inst):
    """The arjita_inst meta the builder writes for a placement instance."""
    meta = {"name": inst["name"], "display_name": inst.get("display_name", inst["name"]),
            "pcell": inst["pcell"], "params": inst["params"], "array": inst.get("array"),
            "sig": inst.get("sig"), "nodes": inst.get("nodes"),
            "w": inst["w"], "h": inst["h"]}
    if inst.get("bridge"):
        # a diode's drain-gate bridge -- only then, so a wrapper from before
        # the bridge existed still reads as current (stale_meta)
        meta["bridge"] = inst["bridge"]
    return meta


def wrapper_meta(cell):
    """A device wrapper's arjita_inst meta (dict), or None for any other cell."""
    try:
        v = cell.meta_info_value(INST_KEY)
    except Exception:
        return None
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return None
    return v if isinstance(v, dict) else None


def ring_meta(cell):
    try:
        v = cell.meta_info_value(RING_KEY)
    except Exception:
        return None
    return v if isinstance(v, str) else None


def wrappers(layout, cell):
    """{netlist name: the wrapper cell} of the device instances in `cell`."""
    out = {}
    for inst in cell.each_inst():
        c = layout.cell(inst.cell_index)
        meta = wrapper_meta(c)
        if meta is not None and "w" in meta:
            out[meta.get("name") or meta.get("display_name")] = c
    return out


def stale_meta(layout, cell, data):
    """Names whose wrapper's meta is not what the builder would write now
    (a kept device whose nets changed: the signature leaves nets out)."""
    ws = wrappers(layout, cell)
    return sorted(i["name"] for i in data["instances"]
                  if i["name"] in ws and wrapper_meta(ws[i["name"]]) != json.loads(json.dumps(inst_meta(i))))


def _ld(layout, li):
    info = layout.get_info(li)
    return (info.layer, info.datatype)


def wanted_decorations(data):
    """What the builder draws besides devices: {"texts": Counter((layer, dt,
    net, x, y)), "boxes": Counter((layer, dt, x0, y0, x1, y1)), "rings": {name:
    sorted [(layer, dt, x0, y0, x1, y1)]}}."""
    texts, boxes, rings = Counter(), Counter(), {}
    for label in data["labels"]:
        L, D = (label.get("layer") or data["label_layer"])[:2]
        texts[(L, D, label["net"], label["x"], label["y"])] += 1
    for fill in data.get("fills", []):
        boxes[tuple(fill["layer"][:2]) + tuple(fill["box"])] += 1
    for ring in data.get("rings", []):
        rings[ring["name"]] = sorted(tuple(sh) for sh in ring["shapes"])
        for lb in ring.get("labels", []):
            texts[tuple(lb["layer"][:2]) + (lb["net"], lb["x"], lb["y"])] += 1
    return {"texts": texts, "boxes": boxes, "rings": rings}


def _ring_shapes(layout, cell):
    return sorted(_ld(layout, li) + (s.box.left, s.box.bottom, s.box.right, s.box.top)
                  for li in layout.layer_indexes() for s in cell.shapes(li).each() if s.is_box())


def existing_decorations(layout, cell):
    """The builder's decorations in `cell`: {"texts": {key: [(layer index,
    Shape)]}, "boxes": likewise, "rings": [(name, cell index, shapes)]} for the
    marked ones; "legacy_texts"/"legacy_boxes"/"legacy_rings" the same for
    unmarked items a builder before the marks could have made (untagged texts
    on label datatypes, boxes on fill layers, cells named RING_*)."""
    out = {"texts": {}, "boxes": {}, "rings": [], "legacy_texts": {}, "legacy_boxes": {}, "legacy_rings": []}
    for li in layout.layer_indexes():
        ld = _ld(layout, li)
        for s in cell.shapes(li).each():
            if s.property(ROUTE_NET_PROP) is not None:
                continue
            marked = s.property(PROP_ORIGIN) == DECOR_ORIGIN
            if s.is_text():
                t = s.text
                key, kind = ld + (t.string, t.x, t.y), "texts"
                legacy = ld[1] in LABEL_DATATYPES
            elif s.is_box():
                b = s.box
                key, kind = ld + (b.left, b.bottom, b.right, b.top), "boxes"
                legacy = ld in FILL_LAYERS
            else:
                continue
            if marked:
                out[kind].setdefault(key, []).append((li, s))
            elif legacy and s.property(PROP_ORIGIN) is None:
                out["legacy_" + kind].setdefault(key, []).append((li, s))
    seen = set()
    for inst in cell.each_inst():
        c = layout.cell(inst.cell_index)
        if c.cell_index() in seen or wrapper_meta(c) is not None:
            continue
        seen.add(c.cell_index())
        name = ring_meta(c)
        if name is not None:
            out["rings"].append((name, c.cell_index(), _ring_shapes(layout, c)))
        elif c.name.startswith(RING_PREFIX):
            out["legacy_rings"].append((c.name, c.cell_index(), _ring_shapes(layout, c)))
    return out


def decorations_up_to_date(layout, cell, data, have=None):
    want = wanted_decorations(data)
    have = have or existing_decorations(layout, cell)
    if have["legacy_rings"] and any(n in want["rings"] for n, _c, _s in have["legacy_rings"]):
        return False
    return (Counter({k: len(v) for k, v in have["texts"].items()}) == want["texts"]
            and Counter({k: len(v) for k, v in have["boxes"].items()}) == want["boxes"]
            and sorted((n, sh) for n, _c, sh in have["rings"]) == sorted(want["rings"].items()))


def route_gap_of(layout):
    try:
        return layout.meta_info_value(ROUTE_GAP_KEY)
    except Exception:
        return None


def up_to_date(layout, cell, data, plan, nets_changed, supplies):
    """True when an ECO would change nothing: no device to remove, add,
    rebuild or move, no changed (non-supply) net with wiring, every wrapper's
    meta current, the same route gap, the builder's decorations as the data
    has them. Then nothing at all is done -- no Undo step, no tagging."""
    if plan["remove"] or plan["add"] or plan["rebuild"] or plan["move"]:
        return False
    if nets_to_rip(layout, cell, db.Region(), nets_changed, supplies):
        return False
    if stale_meta(layout, cell, data):
        return False
    if route_gap_of(layout) != data.get("route_gap"):
        return False
    return decorations_up_to_date(layout, cell, data)


def _box(d):
    return db.Box(int(d["x"]), int(d["y"]), int(d["x"]) + int(d["w"]), int(d["y"]) + int(d["h"]))


def changed_region(state, data, plan, grow_dbu=RING_GROW):
    """The old and new outlines of every removed, added, rebuilt and moved
    instance, each grown by `grow_dbu` (an island ring's reach), merged."""
    old = state.get("instances", {})
    new = {i["name"]: i for i in data["instances"]}
    region = db.Region()
    for name in plan["remove"] + plan["rebuild"] + list(plan["move"]):
        if name in old:
            region.insert(_box(old[name]).enlarged(grow_dbu, grow_dbu))
    for name in plan["add"] + plan["rebuild"] + list(plan["move"]):
        if name in new:
            region.insert(_box(new[name]).enlarged(grow_dbu, grow_dbu))
    return region.merged()


def ring_region(layout, cell, data, grow_dbu=RING_GROW):
    """Where the island rings change on the layers wiring touches: per layer
    of RING_WIRING_LAYERS, the XOR of the rings `cell` holds now (the
    builder's marked ones, and unmarked RING_* cells `data` names -- what an
    ECO replaces) and `data`'s rings, grown by `grow_dbu` (as changed_region
    grows the devices' outlines: the ring gap), merged. A grown
    device moves its ring's landing pads: wiring at the old or new place must
    go. Read it before the update redraws the rings."""
    want = {r["name"] for r in data.get("rings", [])}
    have = existing_decorations(layout, cell)
    olds = {ci for _n, ci, _s in have["rings"]} | {ci for n, ci, _s in have["legacy_rings"] if n in want}
    region = db.Region()
    for ld in RING_WIRING_LAYERS:
        old, new = db.Region(), db.Region()
        li = layout.find_layer(*ld)
        if li is not None:
            for inst in cell.each_inst():
                if inst.cell_index in olds:
                    old += db.Region(layout.cell(inst.cell_index).begin_shapes_rec(li)).transformed(inst.cplx_trans)
        for ring in data.get("rings", []):
            for L, D, x0, y0, x1, y1 in ring["shapes"]:
                if (L, D) == ld:
                    new.insert(db.Box(x0, y0, x1, y1))
        region += old ^ new
    return region.sized(grow_dbu).merged()


def _area_shape(s):
    return s.is_box() or s.is_polygon() or s.is_path()


def _touches(s, region):
    return _area_shape(s) and not db.Region(s.polygon).interacting(region).is_empty()


def tagged_nets(layout, cell):
    """{net: Region of its property-101 shapes} in `cell` itself (texts left out)."""
    nets = {}
    for li in layout.layer_indexes():
        for s in cell.shapes(li).each():
            net = s.property(ROUTE_NET_PROP)
            if net is None:
                continue
            reg = nets.setdefault(net, db.Region())
            if _area_shape(s):
                reg.insert(s.polygon)
    return nets


BUS_PREFIX = "bus:"           # property 102 of every shape of a drawn bus, shield lines included


def bus_of(s):
    """The name of the bus a shape belongs to -- property 102 = "bus:<name>" on
    a net-tagged shape -- else None. The bus guide (also tagged "bus:<name>")
    carries no net: it is the designer's, so it is no bus wiring."""
    origin = s.property(PROP_ORIGIN)
    if (isinstance(origin, str) and origin.startswith(BUS_PREFIX)
            and s.property(ROUTE_NET_PROP) is not None):
        return origin[len(BUS_PREFIX):]
    return None


def tagged_buses(layout, cell):
    """{bus name: {net: Region of that net's bus shapes}} in `cell` itself,
    from the layout's tags alone; a bus's shield lines are under their shield net."""
    buses = {}
    for li in layout.layer_indexes():
        for s in cell.shapes(li).each():
            name = bus_of(s)
            if name is None:
                continue
            reg = buses.setdefault(name, {}).setdefault(s.property(ROUTE_NET_PROP), db.Region())
            if _area_shape(s):
                reg.insert(s.polygon)
    return buses


def nets_to_rip(layout, cell, region, nets_changed, supplies=()):
    """The nets whose wiring must go: every net of `nets_changed` with
    property-101 shapes in the top cell -- supplies (`supplies`) excepted,
    they are listed there whenever any device on them comes or goes -- plus
    every net whose property-101 shapes interact with `region`. A bus goes as
    one: when any of its shapes (a shield line too) interacts with `region`,
    or any of its non-supply nets is ripped, all its other non-supply nets
    are listed as well (`rip` takes the whole bus, its shields included)."""
    nets = tagged_nets(layout, cell)
    supplies = set(supplies)
    out = {n for n in nets_changed if n in nets and n not in supplies}
    out |= {n for n, reg in nets.items() if not reg.interacting(region).is_empty()}
    buses = tagged_buses(layout, cell)
    hit = {b for b, regs in buses.items() if any(not r.interacting(region).is_empty() for r in regs.values())}
    while True:
        hit |= {b for b, regs in buses.items() if any(n in out and n not in supplies for n in regs)}
        more = {n for b in hit for n in buses[b] if n not in supplies} - out
        if not more:
            return sorted(out)
        out |= more


def rip(layout, cell, net, region=None):
    """Erase `net`'s property-101 shapes from `cell` itself -- all of them, or
    with `region` only those that interact with it (a supply: its wiring
    elsewhere stays). When an erased shape belongs to a bus (property 102 =
    "bus:<name>"), the whole bus goes with it: every net-tagged shape of that
    bus, shield lines too, wherever it lies -- a shield net's other wiring,
    not the bus's, stays. A local rip, and a bus's, also takes the removed
    nets' own untagged labels lying on a removed shape (same layer, a label
    datatype), or they would name whatever metal is drawn there next.
    {"removed": n, "hand": shapes tagged "hand", "pwr_grid": True if a
    power-grid strap went, "labels": n, "buses": [names of the buses ripped]}."""
    out = {"removed": 0, "hand": 0, "pwr_grid": False, "labels": 0, "buses": []}

    def mine(s):
        return s.property(ROUTE_NET_PROP) == net and (region is None or _touches(s, region))

    buses = {bus_of(s) for li in layout.layer_indexes() for s in cell.shapes(li).each() if mine(s)} - {None}
    out["buses"] = sorted(buses)
    gone = {}                         # net -> {layer number: [polygon]} removed (labels follow)
    for li in layout.layer_indexes():
        shapes = cell.shapes(li)
        doomed = [s for s in shapes.each() if mine(s) or bus_of(s) in buses]
        for s in doomed:
            origin = s.property(PROP_ORIGIN)
            out["hand"] += origin == "hand"
            out["pwr_grid"] |= origin == "pwr_grid"
            if (region is not None or bus_of(s) is not None) and _area_shape(s):
                gone.setdefault(s.property(ROUTE_NET_PROP), {}).setdefault(
                    layout.get_info(li).layer, []).append(s.polygon)
        for s in doomed:
            shapes.erase(s)
        out["removed"] += len(doomed)
    for li in layout.layer_indexes():
        info = layout.get_info(li)
        if info.datatype not in RIP_LABEL_DATATYPES:
            continue
        shapes = cell.shapes(li)
        doomed = [s for s in shapes.each()
                  if s.is_text() and s.property(ROUTE_NET_PROP) is None
                  and s.property(PROP_ORIGIN) != DECOR_ORIGIN
                  and any(p.inside(db.Point(s.text.x, s.text.y))
                          for p in gone.get(s.text.string, {}).get(info.layer, ()))]
        for s in doomed:
            shapes.erase(s)
        out["labels"] += len(doomed)
    return out


def untagged_in_region(layout, cell, region):
    """Wiring shapes in `cell` itself without a net tag (shorts, floating
    shapes, anything tag_hand_wiring could not resolve) that interact with
    `region`: left as drawn, but the user should look at them."""
    n = 0
    for li in layout.layer_indexes():
        if layout.get_info(li).layer not in WIRING_LAYERS:
            continue
        for s in cell.shapes(li).each():
            if s.property(ROUTE_NET_PROP) is None and _touches(s, region):
                n += 1
    return n


def default_layers_json():
    """$HANAN_LAYERS_JSON, else this repo's sky130 layers.json."""
    env = os.environ.get("HANAN_LAYERS_JSON")
    if env:
        return env
    bench = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(bench, "primitives", "lib", "sky130.layers.json")


# the router beside this placer in the unified Arjita repository
# (<repo>/placer/bench/circuits/klayout_macros/eco_apply.py -> <repo>/router/bin)
OWN_ROUTER_BIN = os.path.normpath(os.path.join(os.path.dirname(os.path.realpath(__file__)),
                                               "..", "..", "..", "..", "router", "bin"))


def load_router(environ=None, which=shutil.which, own=OWN_ROUTER_BIN):
    """(klayout_autocomplete module, layers.json, None), or (None, None, why).
    Found as the router macros find it: the router beside this placer (`own`)
    first -- a shell's $HANAN_ROUTER_DIR may still name an older checkout --
    then $HANAN_ROUTER_DIR/bin (or the dir itself), then next to `hanan_router`
    on PATH. Put first on sys.path; a copy loaded earlier from another
    directory is dropped."""
    environ = os.environ if environ is None else environ
    cands = [own] if own else []
    d = environ.get("HANAN_ROUTER_DIR")
    if d:
        cands += [os.path.join(d, "bin"), d]
    exe = which("hanan_router")
    if exe:
        rd = os.path.dirname(os.path.realpath(exe))
        cands += [os.path.join(rd, "bin"), rd]
    bindir = next((c for c in cands if os.path.isfile(os.path.join(c, "klayout_autocomplete.py"))), None)
    if bindir is None:
        return None, None, ("the router's klayout_autocomplete.py was not found (tried "
                            + (", ".join(cands) or "nothing: set $HANAN_ROUTER_DIR")
                            + "): hand-drawn wiring was not tagged; only already-tagged wiring was ripped up")
    layers = environ.get("HANAN_LAYERS_JSON") or default_layers_json()
    if not os.path.isfile(layers):
        return None, None, (f"layers.json not found ({layers}; set $HANAN_LAYERS_JSON): hand-drawn "
                            "wiring was not tagged; only already-tagged wiring was ripped up")
    if bindir in sys.path:
        sys.path.remove(bindir)
    sys.path.insert(0, bindir)
    try:
        old = sys.modules.get("klayout_autocomplete")
        if old is not None and os.path.dirname(os.path.realpath(getattr(old, "__file__", None) or "")) \
                != os.path.realpath(bindir):
            del sys.modules["klayout_autocomplete"]     # loaded from another checkout earlier
        ka = importlib.import_module("klayout_autocomplete")
    except Exception as e:      # a broken checkout must not stop the update
        return None, None, (f"klayout_autocomplete could not be imported from {bindir} "
                            f"({type(e).__name__}: {e}): hand-drawn wiring "
                            "was not tagged; only already-tagged wiring was ripped up")
    if not hasattr(ka, "tag_hand_wiring"):
        return None, None, ("this hanan_router has no tag_hand_wiring: hand-drawn wiring was not "
                            "tagged; only already-tagged wiring was ripped up")
    return ka, layers, None
