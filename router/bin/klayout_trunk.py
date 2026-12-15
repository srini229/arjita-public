"""Trunks: one straight line per net on a routing metal along a side of an
upper cell, for nets that fan out across it (the DAC's bit lines, each to its
rows of units). They are drawn before those nets route, so the router only
taps each pin to its net's trunk, and the parent meets the net at the cell's
edge rather than at a pin deep inside it.

plan_trunks decides, for one cell:
- the side: the one facing the nets' pins outside the cell (in its parent),
  else the given default;
- the metal: the topmost routing metal that runs along that side;
- each net's span: from its first to its last pin along the side, the
  outside pins included (clamped to the cell), so the parent's hop is straight;
- each net's track: the free one nearest the edge, in the given net order (a
  differential pair stays side by side), clear of that metal's shapes.
"""
import json

import klayout.db as db

ROUTE_NET_PROP, PROP_ORIGIN = 101, 102      # as in klayout_autocomplete
ORIGIN = "trunk"
SIDES = ("left", "right", "bottom", "top")


def trunk_metal(js, vertical):
    """The topmost signal-routing metal of layers.json `js` running vertically
    (or horizontally)."""
    metals = [e for e in js["Abstraction"] if e.get("Direction") in ("H", "V")]
    names = [e["Layer"] for e in metals]
    di = js.get("design_info", {})
    lo = names.index(di["bottom_signal_routing_layer"]) if di.get("bottom_signal_routing_layer") in names else 0
    hi = names.index(di["top_signal_routing_layer"]) if di.get("top_signal_routing_layer") in names else len(names) - 1
    for e in reversed(metals[lo:hi + 1]):
        if e["Direction"] == ("V" if vertical else "H"):
            return e["Layer"]
    raise ValueError("no routing metal runs " + ("vertically" if vertical else "horizontally"))


def trunk_width(js, metal):
    """(width, spacing) of a trunk on `metal`: wide enough for a via from the
    metal below (the taps) to land on it with its full enclosure."""
    e = next(x for x in js["Abstraction"] if x.get("Layer") == metal)
    w = e["Width"]
    for v in js["Abstraction"]:
        st = v.get("Stack") or []
        if len(st) == 2 and st[1] == metal:
            w = max(w, max(v.get("WidthX", 0), v.get("WidthY", 0)) + 2 * v.get("VencP_H", 0))
    g = int(js.get("ManufacturingGrid") or 5)
    return -(-w // (2 * g)) * 2 * g, e.get("MinSpacing") or e["Pitch"] - e["Width"]


def facing_side(box, outside, default="left"):
    """The side of `box` that the points `outside` ({net: [(x, y)]}) lie
    beyond, by how far beyond each side they lie in total; `default` when none
    lie outside."""
    far = dict.fromkeys(SIDES, 0)
    for pts in outside.values():
        for x, y in pts:
            far["left"] += max(0, box.left - x)
            far["right"] += max(0, x - box.right)
            far["bottom"] += max(0, box.bottom - y)
            far["top"] += max(0, y - box.top)
    side = max(SIDES, key=lambda s: far[s])
    return side if far[side] > 0 else default


def plan_trunks(layout, cell, js, pins, outside=None, side=None, metal=None, default_side="left"):
    """{"side", "metal", "width", "trunks": {net: (metal, (x0, y0, x1, y1))},
    "length_um": {net: um}, "skipped": [nets with no pins in `cell`]}.

    `pins` {net: [(x, y)]}: the net's pins in `cell`; `outside` {net: [(x, y)]}:
    its other pins in the parent, in `cell`'s coordinates. The trunks lie
    inside the box of `cell`'s instances."""
    outside = outside or {}
    box = db.Box()
    for inst in cell.each_inst():
        box += inst.bbox()
    if box.empty():
        box = cell.bbox()
    side = side or facing_side(box, outside, default_side)
    vertical = side in ("left", "right")
    metal = metal or trunk_metal(js, vertical)
    w, s = trunk_width(js, metal)
    g = int(js.get("ManufacturingGrid") or 5)
    e = next(x for x in js["Abstraction"] if x.get("Layer") == metal)
    li = layout.find_layer(e["GdsLayerNo"], (e.get("GdsDatatype") or {}).get("Draw", 0))
    taken = db.Region(cell.begin_shapes_rec(li)) if li is not None else db.Region()
    lo_b, hi_b = (box.bottom, box.top) if vertical else (box.left, box.right)
    trunks, skipped, length = {}, [], {}
    for net, pts in pins.items():
        along = [(y if vertical else x) for x, y in pts]
        if not along:
            skipped.append(net)
            continue
        along += [min(max(y if vertical else x, lo_b), hi_b) for x, y in outside.get(net, ())]
        a0 = max(lo_b, (min(along) - w // 2) // g * g)
        a1 = min(hi_b, -(-(max(along) + w // 2) // g) * g)
        for k in range(10 * len(pins) + 50):
            off = w // 2 + k * (w + s)
            c = {"left": box.left + off, "right": box.right - off,
                 "bottom": box.bottom + off, "top": box.top - off}[side]
            c = c // g * g
            if not (box.left <= c - w // 2 and c + w // 2 <= box.right if vertical
                    else box.bottom <= c - w // 2 and c + w // 2 <= box.top):
                break
            r = (c - w // 2, a0, c + w // 2, a1) if vertical else (a0, c - w // 2, a1, c + w // 2)
            if not taken.interacting(db.Region(db.Box(*r)).sized(s - 1)).is_empty():
                continue
            trunks[net] = (metal, r)
            taken.insert(db.Box(*r))
            length[net] = round((a1 - a0) * layout.dbu, 2)
            break
        else:
            skipped.append(net)
    return {"side": side, "metal": metal, "width": w, "trunks": trunks, "length_um": length,
            "skipped": skipped}


def draw_trunks(layout, cell, js, plan, label_kind=lambda net: "Label"):
    """Draw `plan` into `cell`: each trunk tagged with its net (origin
    "trunk") and labelled at its middle on its layer's `label_kind(net)`
    datatype ("Label": an LVS pin; "Net": x/23, read only by these tools)."""
    for net, (metal, r) in plan["trunks"].items():
        e = next(x for x in js["Abstraction"] if x.get("Layer") == metal)
        dt = e.get("GdsDatatype") or {}
        sh = cell.shapes(layout.layer(e["GdsLayerNo"], dt.get("Draw", 0))).insert(db.Box(*r))
        sh.set_property(ROUTE_NET_PROP, net)
        sh.set_property(PROP_ORIGIN, ORIGIN)
        kind = dt.get(label_kind(net), dt.get("Label"))
        cell.shapes(layout.layer(e["GdsLayerNo"], kind)).insert(
            db.Text(net, db.Trans((r[0] + r[2]) // 2, (r[1] + r[3]) // 2)))


def has_trunks(cell):
    """Whether `cell`'s own shapes already hold trunks (a cell routed before)."""
    layout = cell.layout()
    for li in layout.layer_indexes():
        for sh in cell.shapes(li).each():
            if sh.property(PROP_ORIGIN) == ORIGIN:
                return True
    return False


def build_trunks(layout, cell, layers_json, pins, outside=None, label_kind=lambda net: "Label", **kw):
    """plan_trunks + draw_trunks; the plan."""
    js = json.load(open(layers_json)) if isinstance(layers_json, str) else layers_json
    plan = plan_trunks(layout, cell, js, pins, outside, **kw)
    draw_trunks(layout, cell, js, plan, label_kind)
    return plan
