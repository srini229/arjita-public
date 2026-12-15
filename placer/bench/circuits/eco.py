"""What changed between a linked layout and a new netlist (the ECO /
incremental-placement spec, Piece 3): device signatures, the previous state
KLayout wrote (link/layout_state-<stem>.json), the kept / resized / added /
removed classes, the nets whose pins changed, and where each device starts."""
import json


def device_signature(inst):
    """A parsed netlist instance's identity apart from its name and nets."""
    return json.dumps({k: v for k, v in inst.items() if k not in ("name", "nodes")},
                      sort_keys=True, separators=(",", ":"))


def group_signature(member_sigs):
    return json.dumps(list(member_sigs), separators=(",", ":"))


def read_layout_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        return None
    return st if isinstance(st, dict) and isinstance(st.get("instances"), dict) else None


def state_from_placement(placement_json):
    with open(placement_json, encoding="utf-8") as f:
        data = json.load(f)
    keys = ("display_name", "x", "y", "w", "h", "flip_x", "flip_y", "pcell", "params", "array", "sig", "nodes")
    return {"version": 1, "top": data.get("top"), "route_gap": data.get("route_gap"),
            "instances": {i["name"]: {k: i.get(k) for k in keys} for i in data.get("instances", [])}}


def classify(prev_instances, current):
    kept, resized, added = [], [], []
    for name, cur in current.items():
        p = prev_instances.get(name)
        if p is None:
            added.append(name)
        elif p.get("sig") == cur["sig"]:
            kept.append(name)
        else:
            resized.append(name)
    removed = [n for n in prev_instances if n not in current]
    return {"kept": sorted(kept), "resized": sorted(resized), "added": sorted(added), "removed": sorted(removed)}


def expand_groups(classes, groups):
    kept, resized = set(classes["kept"]), set(classes["resized"])
    for g in groups:
        if g & resized:
            moved = g & kept
            kept -= moved
            resized |= moved
    return dict(classes, kept=sorted(kept), resized=sorted(resized))


def _pins(instances):
    pins = {}
    for name, d in instances.items():
        for k, net in enumerate(d.get("nodes") or []):
            pins.setdefault(net, set()).add((name, k))
    return pins


def nets_changed(prev_instances, current):
    a, b = _pins(prev_instances), _pins(current)
    return sorted(n for n in set(a) | set(b) if a.get(n) != b.get(n))


def _centre(d):
    return (d["x"] + d["w"] / 2.0, d["y"] + d["h"] / 2.0)


def _span(d, axis):
    return (d["x"], d["x"] + d["w"]) if axis == 0 else (d["y"], d["y"] + d["h"])


def resize_alignment(prev_instances, classes, symmetry=()):
    """{resized device: (fx, fy)}: where its new cell goes on its previous
    one, per axis -- 0: their low edges together, 1: their high edges, 0.5:
    their centres -- so that it stays beside what it was beside. About its
    old centre, a device that shrinks is left in the middle of the room its
    larger cell took, away from its neighbours on every side.

    Per axis, the fraction is where the middle of the devices beside it (the
    kept and resized ones whose previous outline overlaps its own on the
    other axis; all of them when none does) lies along its previous outline:
    devices on one side only keep the edge that faces them. A symmetric pair
    counts as one outline, and on the axis its symmetry mirrors a device
    keeps its centre (the legalizer holds it to the axis)."""
    mirrored, partner = {}, {}
    for g in symmetry:
        axis = 1 if g.get("axis", "V") == "H" else 0
        for a, b in g.get("pairs", []):
            mirrored[a] = mirrored[b] = axis
            partner[a], partner[b] = b, a
        for s in g.get("selfsym", []):
            mirrored[s] = axis
    present = [n for n in classes["kept"] + classes["resized"] if n in prev_instances]
    out = {}
    for n in classes["resized"]:
        unit = [prev_instances[m] for m in (n, partner.get(n)) if m in prev_instances]
        own = {n, partner.get(n)}
        others = [prev_instances[m] for m in present if m not in own]
        frac = []
        for axis in (0, 1):
            lo, hi = min(_span(d, axis)[0] for d in unit), max(_span(d, axis)[1] for d in unit)
            if mirrored.get(n) == axis or not others or hi <= lo:
                frac.append(0.5)
                continue
            olo, ohi = min(_span(d, 1 - axis)[0] for d in unit), max(_span(d, 1 - axis)[1] for d in unit)
            beside = [d for d in others if _span(d, 1 - axis)[0] < ohi and olo < _span(d, 1 - axis)[1]] or others
            middle = (min(_span(d, axis)[0] for d in beside) + max(_span(d, axis)[1] for d in beside)) / 2.0
            frac.append(min(1.0, max(0.0, (middle - lo) / (hi - lo))))
        out[n] = tuple(frac)
    return out


def aligned_centre(prev_inst, w, h, frac):
    """The centre of a w x h cell put on `prev_inst`'s outline at `frac`
    (resize_alignment)."""
    return (prev_inst["x"] + frac[0] * (prev_inst["w"] - w) + w / 2.0,
            prev_inst["y"] + frac[1] * (prev_inst["h"] - h) + h / 2.0)


def start_centres(prev_instances, classes, current_nets, supplies=()):
    out = {n: _centre(prev_instances[n]) for n in classes["kept"] + classes["resized"]}
    placed = [prev_instances[n] for n in classes["kept"] + classes["resized"]] or list(prev_instances.values())
    if placed:
        x0 = min(d["x"] for d in placed); x1 = max(d["x"] + d["w"] for d in placed)
        y0 = min(d["y"] for d in placed); y1 = max(d["y"] + d["h"] for d in placed)
        middle = ((x0 + x1) / 2.0, (y0 + y1) / 2.0)
    else:
        middle = (0.0, 0.0)
    supplies = set(supplies)
    for n in classes["added"]:
        mine = set(current_nets.get(n, [])) - supplies
        near = [out[m] for m in out if mine & (set(current_nets.get(m, [])) - supplies)]
        out[n] = (sum(c[0] for c in near) / len(near), sum(c[1] for c in near) / len(near)) if near else middle
    return out
