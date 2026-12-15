"""The Nets panel's data (klayout/pymacros/hanan_net_panel.lym), free of the
GUI so it is tested headlessly (test/test_klayout_net_cache.py).

* A trace of every net (ka.trace_nets' rule, ka.NetTraceRule) is summarised
  per net as its fragment count, bounding box and labels, and kept in the
  layout as persisted meta info CACHE_KEY -- written into the GDS / OASIS on
  the next save, and never marking the layout modified:

      {"version": 1, "fingerprint": "...", "top": <cell name>,
       "nets": {name: {"fragments": n, "bbox": [l, b, r, t] (dbu) or None,
                       "labels": [[metal, x, y], ...]}}}

  Opening a layout whose cache matches its fingerprint lists the nets
  without tracing. Polygons are not stored: net_polygons() traces one net
  from its labels when it is highlighted.
* fingerprint(): cheap, from the conductor, via and label layers of
  layers.json -- per layer the shape count over the hierarchy and the
  hierarchical bounding box -- plus every cell's instance placements, the
  cell's name and the dbu. A shape moved inside the layer's bounding box
  without changing any count is not seen by it; the panel also watches
  edit_digest() of the cells being edited and KLayout's undo history for
  that (and drops the cache while an edit settles, so a save in between
  never keeps a stale one).
* update(): after an edit, the conductor and via layers are compared with
  the snapshot of the last trace (XOR) and only the nets whose bbox (or
  polygons, when known) or labels touch the changed area -- or whose labels
  changed -- are traced again; a large change (LARGE_CHANGE of the cell's
  area) traces everything."""
import hashlib
import json

import klayout.db as db

import klayout_autocomplete as ka

CACHE_KEY = "hanan_nets_cache"
VERSION = 1
LARGE_CHANGE = 0.30     # changed area / cell bbox area beyond which update() traces everything
MARGIN = 10             # dbu the changed area is grown by before nets are tested against it


def _layers(layers_json):
    """(conductor + via (gds, dt) specs, label specs), each sorted."""
    metals, labels, vias, _draw, _widths = ka.load_layers(layers_json)
    cond = set(map(tuple, metals.values())) | {(g, d) for _n, g, d, _a, _b in vias}
    lab = {tuple(s) for _l, s in ka._label_specs(labels)}
    return sorted(cond), sorted(lab)


def _box(b):
    return None if b.empty() else [b.left, b.bottom, b.right, b.top]


def _hier_cells(layout, cell):
    """{cell_index: how many times it is placed under `cell`} (`cell`: 1), top down."""
    called = set(cell.called_cells()) | {cell.cell_index()}
    mult = {cell.cell_index(): 1}
    for ci in layout.each_cell_top_down():
        if ci not in called or ci not in mult:
            continue
        for inst in layout.cell(ci).each_inst():
            mult[inst.cell_index] = mult.get(inst.cell_index, 0) + mult[ci] * inst.size()
    return mult


_DISTINCT = {}


def _distinct(layout, cell, li):
    """The number of distinct shapes on layer `li` of `cell` itself: the OASIS writer drops exact
    duplicates (the placer's cells carry a few), so a plain count would not survive a round trip.
    Counted once per (cell, layer, shape count, bbox) -- a tick costs only the cells that changed."""
    shapes = cell.shapes(li)
    size = shapes.size()
    if size < 2:
        return size
    info = layout.get_info(li)
    key = (cell.name, info.layer, info.datatype, size, str(cell.bbox(li)))
    n = _DISTINCT.get(key)
    if n is None:
        if len(_DISTINCT) > 200000:
            _DISTINCT.clear()
        n = len({s.text.to_s() if s.is_text() else s.polygon.to_s() if s.polygon else s.to_s()
                 for s in shapes.each()})
        _DISTINCT[key] = n
    return n


def fingerprint(layout, cell, layers_json):
    """A short hex digest of what the nets depend on (see the module doc)."""
    cond, lab = _layers(layers_json)
    mult = _hier_cells(layout, cell)
    per_layer = []
    for spec in sorted(set(cond) | set(lab)):
        li = layout.find_layer(*spec)
        if li is None:
            per_layer.append([list(spec), 0, None])
            continue
        n = sum(k * _distinct(layout, layout.cell(ci), li) for ci, k in mult.items())
        per_layer.append([list(spec), n, _box(cell.bbox(li))])
    insts = []
    for ci in sorted(mult, key=lambda c: layout.cell(c).name):
        c = layout.cell(ci)
        rows = sorted(f"{layout.cell(i.cell_index).name} {i.dcplx_trans} "
                      f"{i.a if i.is_regular_array() else ''} {i.b if i.is_regular_array() else ''} "
                      f"{i.na if i.is_regular_array() else 1} {i.nb if i.is_regular_array() else 1}"
                      for i in c.each_inst())
        if rows:
            insts.append([c.name, rows])
    data = {"top": cell.name, "dbu": repr(layout.dbu), "layers": per_layer, "insts": insts}
    return hashlib.sha1(json.dumps(data, sort_keys=True).encode()).hexdigest()


def edit_digest(layout, cells, layers_json):
    """A digest of `cells`' own shapes on the conductor, via and label
    layers -- what the fingerprint cannot see (a shape moved inside its
    layer's extent, a label renamed). Its cost grows with those shapes (dac6
    routed, 100k top-cell shapes: ~0.2 s), so the panel spaces it out."""
    cond, lab = _layers(layers_json)
    h = hashlib.sha1()
    for cell in cells:
        h.update(cell.name.encode())
        for spec in sorted(set(cond) | set(lab)):
            li = layout.find_layer(*spec)
            if li is None or cell.shapes(li).is_empty():
                continue
            h.update(repr(spec).encode())
            h.update(db.Region(cell.shapes(li)).to_s(1 << 30).encode())
            h.update(db.Texts(cell.shapes(li)).to_s(1 << 30).encode())
    return h.hexdigest()


def ordered_names(nets):
    """Broken nets (more than one fragment) first, then by name."""
    return sorted(nets, key=lambda n: (nets[n]["fragments"] < 2, n))


class NetState:
    """What the panel knows of one cell's nets.

    nets: {name: {"fragments": n, "bbox": db.Box, "labels": [(metal, x, y), ...],
    and "polygons": [(layer_index, Polygon), ...] once traced}}; snapshot:
    {(gds, dt): Region} of the conductor and via layers as of the last
    trace, or None until take_snapshot()."""

    def __init__(self, top, fingerprint, nets, snapshot=None):
        self.top, self.fingerprint, self.nets, self.snapshot = top, fingerprint, nets, snapshot

    def names(self):
        return ordered_names(self.nets)

    def to_meta(self):
        return {"version": VERSION, "fingerprint": self.fingerprint, "top": self.top,
                "nets": {n: {"fragments": v["fragments"], "bbox": _box(v["bbox"]),
                             "labels": [[l, x, y] for l, x, y in v["labels"]]}
                         for n, v in self.nets.items()}}


def _net_entry(fragments, polygons, labels):
    box = db.Box()
    for _li, p in polygons:
        box += p.bbox()
    return {"fragments": fragments, "bbox": box, "labels": list(labels), "polygons": polygons}


def take_snapshot(layout, cell, layers_json):
    """{(gds, dt): Region} of every conductor and via layer, flattened."""
    cond, _lab = _layers(layers_json)
    snap = {}
    for spec in cond:
        li = layout.find_layer(*spec)
        region = db.Region()
        if li is not None:
            # inserted, not Region(iterator): that one reads the layout lazily, so
            # it would follow the very edits it is meant to be compared with
            region.insert(cell.begin_shapes_rec(li))
        snap[spec] = region
    return snap


def full_trace(layout, cell, layers_json, snapshot=True):
    """A NetState from tracing every net (polygons kept); with the snapshot
    unless snapshot=False."""
    fp = fingerprint(layout, cell, layers_json)
    rule = ka.NetTraceRule(layout, cell, layers_json)
    nets = {}
    for net, labels in ka.labels_by_net(rule.labels()).items():
        fragments, polygons = rule.trace(labels)
        nets[net] = _net_entry(fragments, polygons, labels)
    snap = take_snapshot(layout, cell, layers_json) if snapshot else None
    return NetState(cell.name, fp, nets, snap)


def write_cache(layout, state):
    """Store `state` (no polygons) as persisted meta info; never marks the layout modified."""
    layout.add_meta_info(db.LayoutMetaInfo(CACHE_KEY, state.to_meta(), "", True))


def invalidate_cache(layout):
    """Keep the cache's shape but no fingerprint: an edit is settling, and a
    save now must not keep nets of the layout before it."""
    value = _meta(layout)
    if isinstance(value, dict) and value.get("fingerprint"):
        value = dict(value)
        value["fingerprint"] = ""
        layout.add_meta_info(db.LayoutMetaInfo(CACHE_KEY, value, "", True))


def _meta(layout):
    try:
        value = layout.meta_info_value(CACHE_KEY)
    except Exception:          # noqa: BLE001 -- no such entry on some versions
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def has_cache(layout):
    return _meta(layout) is not None


def read_cache(layout, cell, layers_json, fp=None):
    """The NetState the layout's cache holds, if it is of `cell` and still
    matches the fingerprint (`fp`, computed when not given); else None."""
    value = _meta(layout)
    if not value or value.get("version") != VERSION or value.get("top") != cell.name:
        return None
    fp = fp if fp is not None else fingerprint(layout, cell, layers_json)
    if not value.get("fingerprint") or value.get("fingerprint") != fp:
        return None
    nets = {}
    try:
        for name, v in value.get("nets", {}).items():
            b = v.get("bbox")
            nets[str(name)] = {"fragments": int(v["fragments"]),
                               "bbox": db.Box(*b) if b else db.Box(),
                               "labels": [(str(l), int(x), int(y)) for l, x, y in v.get("labels", [])]}
    except (KeyError, TypeError, ValueError):
        return None
    return NetState(cell.name, fp, nets)


def net_polygons(layout, cell, layers_json, state, name, rule=None):
    """The polygons of net `name` (traced from its labels on first use, then kept in `state`)."""
    net = state.nets.get(name)
    if net is None:
        return []
    if "polygons" not in net:
        rule = rule or ka.NetTraceRule(layout, cell, layers_json)
        fragments, polygons = rule.trace(net["labels"])
        net["polygons"] = polygons
    return net["polygons"]


def update(layout, cell, layers_json, state):
    """(new NetState, info) after an edit. info: {"mode": "none" | "incremental" | "full",
    "retraced": [names], "dropped": [names], "changed_area": dbu^2}. The new
    state carries the current snapshot and fingerprint; nets not affected keep
    their entries (and polygons)."""
    fp = fingerprint(layout, cell, layers_json)
    if state is None or state.snapshot is None or state.top != cell.name:
        return full_trace(layout, cell, layers_json), {"mode": "full", "reason": "no snapshot"}
    now = take_snapshot(layout, cell, layers_json)
    by_spec = {}                         # (gds, dt) -> the changed area on that layer, grown by MARGIN
    for spec, region in now.items():
        diff = region ^ state.snapshot.get(spec, db.Region())
        if not diff.is_empty():
            by_spec[spec] = diff.sized(MARGIN)
    changed = db.Region()
    for region in by_spec.values():
        changed += region
    changed.merge()
    full_area = cell.bbox().area()
    area = changed.area()
    if full_area > 0 and area > LARGE_CHANGE * full_area:
        st = full_trace(layout, cell, layers_json, snapshot=False)
        st.snapshot = now
        return st, {"mode": "full", "reason": "large change", "changed_area": area}

    rule = ka.NetTraceRule(layout, cell, layers_json)
    new_labels = ka.labels_by_net(rule.labels())
    affected = set()
    for name, labels in new_labels.items():
        old = state.nets.get(name)
        if old is None or list(old["labels"]) != labels:
            affected.add(name)
    if by_spec:
        # a net's shape on layer K is reached by a change on K itself or on a
        # layer K connects to (a via and the metals it joins)
        near = {}
        for _vname, gno, dt, a, b in rule.vias:
            if a in rule.metals and b in rule.metals:
                va, vb, vv = tuple(rule.metals[a]), tuple(rule.metals[b]), (gno, dt)
                for x, y in ((va, vv), (vb, vv), (vv, va), (vv, vb)):
                    near.setdefault(x, set()).add(y)
        reach = {}                       # layer index -> the changes that can reach it
        for name, old in state.nets.items():
            if name in affected or name not in new_labels:
                continue
            if "polygons" in old:
                per_li = {}
                for li, p in old["polygons"]:
                    per_li.setdefault(li, []).append(p)
                touched = False
                for li, polys in per_li.items():
                    if li not in reach:
                        info = layout.get_info(li)
                        k = (info.layer, info.datatype)
                        r = db.Region()
                        for spec in {k} | near.get(k, set()):
                            if spec in by_spec:
                                r += by_spec[spec]
                        reach[li] = r
                    if not reach[li].is_empty() and not reach[li].interacting(_region(polys)).is_empty():
                        touched = True
                        break
            else:
                touched = not old["bbox"].empty() and not changed.interacting(db.Region(old["bbox"])).is_empty()
            if not touched:              # a label on (or by) the change may start elsewhere now
                touched = any(not changed.interacting(db.Region(db.Box(x - ka.EPS, y - ka.EPS,
                                                                       x + ka.EPS, y + ka.EPS))).is_empty()
                              for _l, x, y in old["labels"])
            if touched:
                affected.add(name)
    dropped = sorted(n for n in state.nets if n not in new_labels)
    nets = {}
    for name, labels in new_labels.items():
        if name in affected:
            fragments, polygons = rule.trace(labels)
            nets[name] = _net_entry(fragments, polygons, labels)
        else:
            nets[name] = state.nets[name]
    mode = "incremental" if affected or dropped else "none"
    return (NetState(cell.name, fp, nets, now),
            {"mode": mode, "retraced": sorted(affected), "dropped": dropped, "changed_area": area})


def _region(polygons):
    r = db.Region()
    r.merged_semantics = False
    for p in polygons:
        r.insert(p)
    return r
