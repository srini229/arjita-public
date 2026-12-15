"""A power grid on a KLayout cell: straps for the given nets on two routing
metals, carved around the metal already there, stitched where they cross --
what Arjita > Generate Power Grid draws, as a function (that macro and
Route Hierarchy both call it). The router then taps each supply pin to the
nearest strap: the straps carry the net's label, so they are islands of it.
"""
import json
import os

import klayout.db as db

import gen_pwr_grid as gpg

DEFAULT_STRIDE = (4,)
# 1.0 (the bare layer width) leaves no room for a via cut and its enclosure
# at a strap crossing, and stitch() then skips every crossing
DEFAULT_WIDEN = 3.0
ROUTE_NET_PROP, PROP_ORIGIN = 101, 102      # as in klayout_autocomplete
SUPPLY_NAMES = {"VDD", "VSS", "GND", "VCC", "AVDD", "AVSS", "DVDD", "DVSS", "VDDA", "VSSA"}


def default_layers(js, layers_table):
    """layers.json's power-grid range if it names one, else the top two
    signal-routing metals (on sky130: M3/M4; an M1/M2 grid starves local
    routing)."""
    routable = [e["Layer"] for e in js.get("Abstraction", [])
                if layers_table.get(e.get("Layer"), {}).get("dir") in ("H", "V")]
    di = js.get("design_info", {})
    bot, top = di.get("bottom_power_grid_layer"), di.get("top_power_grid_layer")
    if bot and top:
        return bot, top
    top = di.get("top_signal_routing_layer")
    if top in routable and routable.index(top) >= 1:
        return routable[routable.index(top) - 1], top
    return (routable[-2], routable[-1]) if len(routable) >= 2 else (None, None)


def shield_width(js, layer):
    """(width, spacing) of a shield line on `layer`: wide enough across for a
    cut of each via onto it with its enclosure, so the stitch can tie it to its
    net's crossing straps."""
    e = next(x for x in js["Abstraction"] if x.get("Layer") == layer)
    w = e["Width"]
    for v in js["Abstraction"]:
        st = v.get("Stack") or []
        if len(st) == 2 and layer in st:
            enc = v.get("VencA_L" if st[0] == layer else "VencA_H") or 0
            w = max(w, max(v.get("WidthX") or 0, v.get("WidthY") or 0) + 2 * enc)
    g = int(js.get("ManufacturingGrid") or 5)
    return -(-w // (2 * g)) * 2 * g, e.get("MinSpacing") or e["Pitch"] - e["Width"]


def add_shields(pins, js, table, shield, bbox):
    """For each strap of a net in `shield` ({net: quiet net}), add a strap of
    the quiet net on each side of it, on its layer and as long, at the layer's
    MinSpacing: a quiet line between the shielded net and whatever routes
    beside it. A side that would leave `bbox` or come within spacing of
    another strap is left out. Returns the lines added, [(layer, rect)]."""
    added = []
    for net, quiet in (shield or {}).items():
        if net not in pins or quiet not in pins:
            continue
        for layer, r in list(pins[net]):
            w, s = shield_width(js, layer)
            vertical = table[layer]["dir"] == "V"
            lo, hi = (r[0], r[2]) if vertical else (r[1], r[3])
            for a in (lo - s - w, hi + s):
                q = (a, r[1], a + w, r[3]) if vertical else (r[0], a, r[2], a + w)
                if q[0] < bbox[0] or q[1] < bbox[1] or q[2] > bbox[2] or q[3] > bbox[3]:
                    continue
                if all(l2 != layer or max(o[0] - q[2], q[0] - o[2], o[1] - q[3], q[1] - o[3]) >= s
                       for rs in pins.values() for l2, o in rs):
                    pins[quiet].append((layer, q))
                    added.append((layer, q))
    return added


def plan_grid(layout, cell, js, nets, bottom=None, top=None, strides=DEFAULT_STRIDE, widen=DEFAULT_WIDEN,
              shield=None):
    """{"pins": {net: [(layer, rect)]}, "cuts": {net: [...]}, "layers": [...],
    "trimmed", "dropped", "stranded", "shields", "shield_cover"}: the straps
    over the extent of `cell`'s instances, carved around every shape on the
    grid layers below `cell`. `shield` ({net: quiet net}, both among `nets`)
    puts a strap of the quiet net beside each of the net's straps (add_shields),
    before the carve; "shields" counts those lines, "shield_cover" the share of
    their length left after the carve and the single-mesh cleanup (1.0 when
    none was asked for). Shields are only whole when the metal beside the
    straps is not there yet: draw such a grid before the signals route."""
    table = gpg.layer_table(js)
    if bottom is None or top is None:
        db_, dt_ = default_layers(js, table)
        bottom, top = bottom or db_, top or dt_
    gl = gpg.grid_layers(js, table, bottom, top)
    bb = db.Box()
    for inst in cell.each_inst():
        bb += inst.bbox()
    if bb.empty():
        bb = cell.bbox()
    g = int(js.get("ManufacturingGrid") or 1)
    bbox = (-(-bb.left // g) * g, -(-bb.bottom // g) * g, (bb.right // g) * g, (bb.top // g) * g)
    pins = {n: [] for n in nets}
    for name in gl:
        st = strides[min(gl.index(name), len(strides) - 1)]
        for net, r in gpg.straps(bbox, table[name], list(nets), st, widen):
            pins[net].append((name, r))
    shields = add_shields(pins, js, table, shield, bbox)
    by_gds = {}
    for e in js["Abstraction"]:
        if e.get("Layer") in gl:
            by_gds[(e["GdsLayerNo"], (e.get("GdsDatatype") or {}).get("Draw", 0))] = e["Layer"]
    blockers = []
    for li in layout.layer_indexes():
        info = layout.get_info(li)
        lname = by_gds.get((info.layer, info.datatype))
        if lname is None:
            continue
        it = cell.begin_shapes_rec(li)
        while not it.at_end():
            s = it.shape()
            if not s.is_text():
                b = s.bbox().transformed(it.trans())
                blockers.append((lname, (b.left, b.bottom, b.right, b.top)))
            it.next()
    keep_min = min(table[l]["pitch"] or 0 for l in gl) * 2
    trimmed, dropped = gpg.carve(pins, blockers, table, keep_min)
    cuts = gpg.stitch(pins, gpg.via_layers(js, table), table, 0, grid=g)
    stranded = gpg.single_mesh(pins, cuts, table)
    return {"pins": pins, "cuts": cuts, "layers": gl, "trimmed": trimmed, "dropped": dropped,
            "stranded": stranded, "shields": len(shields), "shield_cover": cover(shields, pins, shield)}


def cover(lines, pins, shield):
    """The share of the shield `lines`' length that `pins` (carved) still hold."""
    def length(r):
        return max(r[2] - r[0], r[3] - r[1])
    total = sum(length(r) for _l, r in lines)
    if not total:
        return 1.0
    kept = 0
    for quiet in set((shield or {}).values()):
        for l, r in pins.get(quiet, ()):
            if any(l == ll and q[0] <= r[0] and r[2] <= q[2] and q[1] <= r[1] and r[3] <= q[3]
                   for ll, q in lines):
                kept += length(r)
    return round(kept / total, 3)


def has_grid(cell):
    """Whether `cell`'s own shapes already hold a grid (a cell routed before)."""
    layout = cell.layout()
    return any(sh.property(PROP_ORIGIN) == "pwr_grid"
               for li in layout.layer_indexes() for sh in cell.shapes(li).each())


def draw_grid(layout, cell, js, plan, label_kind=lambda net: "Label"):
    """Draw `plan` into `cell`: straps and stitch cuts tagged with their net
    (and origin "pwr_grid"), one net label per strap on the strap's own
    layer's `label_kind(net)` datatype ("Label": an LVS pin; "Net": x/23, a
    name only these tools read). Returns {net: shapes drawn}."""
    gds, lbl = {}, {}
    for e in js["Abstraction"]:
        name, dt = e.get("Layer"), e.get("GdsDatatype") or {}
        if name:
            gds[name] = (e["GdsLayerNo"], dt.get("Draw", 0))
            lbl[name] = {k: (e["GdsLayerNo"], dt[k]) for k in ("Label", "Net") if k in dt}
    added = {}
    for net, straps in plan["pins"].items():
        cuts = plan["cuts"].get(net, [])
        for lname, r in straps + cuts:
            s = cell.shapes(layout.layer(*gds[lname])).insert(db.Box(*r))
            s.set_property(ROUTE_NET_PROP, net)
            s.set_property(PROP_ORIGIN, "pwr_grid")
        for lname, r in straps:
            spec = lbl[lname].get(label_kind(net)) or lbl[lname].get("Label")
            cell.shapes(layout.layer(*spec)).insert(db.Text(net, (r[0] + r[2]) // 2, (r[1] + r[3]) // 2))
        added[net] = len(straps) + len(cuts)
    return added


def build_grid(layout, cell, layers_json, nets, label_kind=lambda net: "Label", **kw):
    """plan_grid + draw_grid; the plan, with "added" {net: shapes}."""
    js = json.load(open(layers_json)) if isinstance(layers_json, str) else layers_json
    plan = plan_grid(layout, cell, js, nets, **kw)
    plan["added"] = draw_grid(layout, cell, js, plan, label_kind)
    return plan


# ---- a flat placement's grid (Arjita > Generate Power Grid, right-click Shield) ----

def flat_shield(data):
    """({net: quiet net}, problems) of a flat placement (its JSON, `data`):
    the schematic's shield= pairs (pwr_grid_shield) whose two nets are both on
    the grid (pwr_grid_nets) -- a shield is a strap of the quiet net beside the
    net's straps -- and a line for each pair left out."""
    nets = set(data.get("pwr_grid_nets") or ())
    shield, problems = {}, []
    for net, quiet in (data.get("pwr_grid_shield") or {}).items():
        off = [n for n in (net, quiet) if n not in nets]
        if off:
            problems.append(f"{net}: shield={quiet} left out -- {' and '.join(off)} "
                            f"{'is' if len(off) == 1 else 'are'} not on the grid "
                            "(pwr_grid=1 on its net label)")
        else:
            shield[net] = quiet
    return shield, problems


def label_kind(data):
    """net -> "Label" or "Net": a grid net that is a pin of the block gets pin
    labels (x/5, an LVS port in Magic), an internal one "<metal>.net" (x/23),
    which Magic ignores -- the split xschem_place.py made for the device labels
    in the placement JSON `data`."""
    pin_dt = data["label_layer"][1]

    def kind(net):
        dts = {tuple(l.get("layer", data["label_layer"]))[1] for l in data["labels"] if l["net"] == net}
        return "Label" if not dts or pin_dt in dts else "Net"
    return kind


def settings_path(placement_json):
    """<stem>.pwr_grid_settings.json beside the placement <stem>.sfp_pcells.json:
    a file of its own, as every new placement (each xschem save) rewrites the
    placement JSON."""
    base = placement_json[:-len(".sfp_pcells.json")] if placement_json.endswith(".sfp_pcells.json") \
        else os.path.splitext(placement_json)[0]
    return base + ".pwr_grid_settings.json"


def grid_settings(js, placement_json=None):
    """{"bottom", "top", "strides", "widen"}: what Generate Power Grid last ran
    with on this placement (save_grid_settings), else the defaults."""
    bottom, top = default_layers(js, gpg.layer_table(js))
    out = {"bottom": bottom, "top": top, "strides": list(DEFAULT_STRIDE), "widen": DEFAULT_WIDEN}
    try:
        with open(settings_path(placement_json)) as f:
            out.update({k: v for k, v in json.load(f).items() if k in out})
    except (TypeError, OSError, ValueError, AttributeError):
        pass
    return out


def save_grid_settings(placement_json, settings):
    """Keep `settings` beside the placement (settings_path), so the next grid
    -- a redraw for a shield -- is the same grid."""
    path = settings_path(placement_json)
    with open(path + ".tmp", "w") as f:
        json.dump(dict(settings), f, indent=1)
    os.replace(path + ".tmp", path)


def draw_flat_grid(layout, cell, js, data, settings=None):
    """(plan, problem): the grid of a flat placement (its JSON, `data`) drawn
    into `cell` -- its nets, its shields (flat_shield) and `settings`
    (the defaults when None: grid_settings). With a problem (a string) nothing is drawn: no
    such layer range, no strap fits, or no via fits at a crossing (the
    layers would float)."""
    st = settings or grid_settings(js)
    nets = list(data.get("pwr_grid_nets") or ())
    shield, _problems = flat_shield(data)
    try:
        plan = plan_grid(layout, cell, js, nets, st["bottom"], st["top"], st["strides"], st["widen"],
                         shield=shield)
    except SystemExit:
        return None, f"'{st['bottom']}'..'{st['top']}' is not a range of routable metals."
    gl = plan["layers"]
    if not sum(len(v) for v in plan["pins"].values()):
        return plan, (f"No straps left for {', '.join(nets)} on {', '.join(gl)}: either none fit this "
                      "block's extent at this stride, or every one collides with metal already on those "
                      "layers (a grid generated earlier?).")
    if len(gl) > 1 and not sum(len(v) for v in plan["cuts"].values()):
        return plan, (f"No stitch vias fit at any {'/'.join(gl)} crossing -- the straps would NOT be "
                      "connected to each other, so nothing was drawn. Increase 'Widen' and try again.")
    plan["added"] = draw_grid(layout, cell, js, plan, label_kind(data))
    return plan, None
