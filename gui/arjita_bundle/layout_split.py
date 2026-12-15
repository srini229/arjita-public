"""A design's layout per level: each design cell's own geometry, its design
children replaced by abstracts (outline on 235/4 + top pin texts + meta), and
the reverse: reassembling the full layout from the levels.

`layout_digest` says whether two levels hold the same layout, independent of
cell indexes, OASIS byte order, the names KLayout gives clashing device cells
and the `arjita_link` record."""
import hashlib
import json
import os
import re
import tempfile

import klayout.db as db

BOUNDARY = (235, 4)
PIN_DATATYPES = (5, 16)
ABSTRACT_META = "arjita_abstract"
LINK_META = "arjita_link"          # rebased on unpack, carried apart from the layout


def _oas_bytes(layout, cell_name):
    opts = db.SaveLayoutOptions()
    opts.format = "OASIS"
    opts.write_context_info = True
    opts.select_cell(layout.cell(cell_name).cell_index())
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "x.oas")
        layout.write(p, opts)
        with open(p, "rb") as f:
            return f.read()


def read_oas_bytes(data, into=None, rename=False):
    """Read OASIS bytes into a new layout (or `into`); with `into`, returns
    (layout, the cell indexes the read created)."""
    ly = into if into is not None else db.Layout()
    before = {c.cell_index() for c in ly.each_cell()}
    opts = db.LoadLayoutOptions()
    if rename:
        opts.cell_conflict_resolution = db.LoadLayoutOptions.RenameCell
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "x.oas")
        with open(p, "wb") as f:
            f.write(data)
        ly.read(p, opts)
    created = [c.cell_index() for c in ly.each_cell() if c.cell_index() not in before]
    return (ly, created) if into is not None else ly


def _rec(bbox):
    return [bbox.left, bbox.bottom, bbox.right, bbox.top] if not bbox.empty() else [0, 0, 0, 0]


def _make_abstract(ly, cell):
    bbox = cell.bbox()
    pins = []
    for li in ly.layer_indexes():
        if ly.get_info(li).datatype in PIN_DATATYPES:
            for s in cell.shapes(li).each(db.Shapes.STexts):
                pins.append((li, s.text, s.prop_id))
    cell.clear()                                         # shapes and instances
    cell.clear_meta_info()                               # only the abstract record stays
    if not bbox.empty():
        cell.shapes(ly.layer(*BOUNDARY)).insert(bbox)
    for li, t, pid in pins:
        if pid:
            cell.shapes(li).insert(t, pid)
        else:
            cell.shapes(li).insert(t)
    cell.add_meta_info(db.LayoutMetaInfo(ABSTRACT_META, {"cell": cell.name, "bbox": _rec(bbox)},
                                         "", True))


def _design_children(ly, top, design):
    """Design cells this level instantiates itself: reached from `top` through
    non-design cells only (a design cell below another design child belongs to
    that child's level)."""
    found, seen, stack = set(), {top.cell_index()}, [top.cell_index()]
    while stack:
        for ci in ly.cell(stack.pop()).each_child_cell():
            if ly.cell(ci).name in design:
                found.add(ci)
            elif ci not in seen:
                seen.add(ci)
                stack.append(ci)
    return found


def split_level(full, cell, design_cells):
    """OASIS bytes of `cell` with its subtree, every design child replaced by an
    abstract; plus {"top": cell, "abstracts": [sorted names]}. `full` is left
    untouched; the layout meta `arjita_link` is dropped."""
    ly = full.dup()
    top = ly.cell(cell)
    if top is None:
        raise KeyError(f"no cell {cell!r} in the layout")
    if ly.meta_info(LINK_META) is not None:
        ly.remove_meta_info(LINK_META)
    children = _design_children(ly, top, set(design_cells) - {cell})
    for ci in children:
        _make_abstract(ly, ly.cell(ci))
    keep = {top.cell_index()} | set(top.called_cells())  # what the abstracts no longer reach
    drop = [c.cell_index() for c in ly.each_cell() if c.cell_index() not in keep]
    if drop:
        ly.delete_cells(drop)
    abstracts = sorted(ly.cell(ci).name for ci in children)
    return _oas_bytes(ly, cell), {"top": cell, "abstracts": abstracts}


def _abstracts(ly):
    return [c for c in ly.each_cell() if isinstance(c.meta_info_value(ABSTRACT_META), dict)]


def _persisted_meta(obj):
    return [db.LayoutMetaInfo(m.name, m.value, m.description, True)
            for m in obj.each_meta_info() if m.is_persisted()]


def _set_layout_meta(ly, metas):
    ly.clear_meta_info()
    for m in metas:
        ly.add_meta_info(m)


def _proxy_key(cell):
    """What a library proxy stands for -- (library, PCell or library cell,
    PCell parameters) -- or None for a cell of the layout's own, or when this
    KLayout cannot say (< 0.30.8: no Cell.library_name & co.; never merged)."""
    if not cell.is_proxy():
        return None
    calls = [getattr(cell, n, None) for n in ("library_name", "pcell_name", "library_cell_name")]
    if None in calls:
        return None
    lib, pcell, lib_cell = (f() for f in calls)
    if not lib:
        return None
    if pcell:
        return (lib, "pcell", pcell, _json(cell.pcell_parameters_by_name()))
    return (lib, "cell", lib_cell) if lib_cell else None   # unidentified: never merged


def _is_live(cell):
    """Regenerated from a loaded library (so two with one key are the same),
    not a cold proxy holding whatever geometry it was saved with."""
    cold = getattr(cell, "is_cold_proxy", None)
    return cold is not None and not cold()


def _redirect(ly, old, new):
    """Every instance of cell `old` now places `new`."""
    for p in list(ly.cell(old).each_parent_cell()):
        for inst in list(ly.cell(p).each_inst()):
            if inst.cell_index == old:
                inst.cell_index = new


def _merge_proxies(ly, created, proxies, level, warnings):
    """A level's layout carries its own copy of each library proxy it uses: a
    copy of one already in `ly` (`proxies`: key -> [(cell index, level)]) is
    replaced by it and deleted. A live proxy is regenerated from its library,
    so one key is one cell; a cold one (library not installed) merges only
    when its content is equal -- else both stay, with a warning. Cells of the
    layout's own stay apart, same name or not."""
    for ci in created:
        if not ly.is_valid_cell_index(ci):
            continue
        cell = ly.cell(ci)
        key = _proxy_key(cell)
        if key is None:
            continue
        have = [(i, lv) for i, lv in proxies.get(key, []) if ly.is_valid_cell_index(i)]
        target = None
        if have and _is_live(cell) and _is_live(ly.cell(have[0][0])):
            target = have[0][0]
        elif have:
            memo = {}
            mine = _cell_hash(ly, ci, set(), memo)
            target = next((i for i, _lv in have if _cell_hash(ly, i, set(), memo) == mine), None)
            if target is None:
                warnings.append(f"{cell.name}: the library cell {key[0]}.{key[2]} differs between "
                                f"{have[0][1]} and {level}; kept both")
        if target is None:
            proxies[key] = have + [(ci, level)]
            continue
        _redirect(ly, ci, target)
        ly.delete_cell(ci)


def reassemble(top_oas, child_oas, allow_missing=False):
    """The full layout from the top level's OASIS and `child_oas(name)` for each
    design child (None when it is missing). Returns (layout, warnings, missing)."""
    ly = read_oas_bytes(top_oas)
    top_meta = _persisted_meta(ly)                       # children carry their own copies
    built, warnings, missing, proxies = {}, [], [], {}
    top_name = [c.name for c in ly.top_cells()]
    _merge_proxies(ly, [c.cell_index() for c in ly.each_cell()], proxies,
                   top_name[0] if len(top_name) == 1 else "the top level", warnings)
    while True:
        todo = [c for c in _abstracts(ly) if c.meta_info_value(ABSTRACT_META)["cell"] not in missing]
        if not todo:
            break
        a = todo[0]
        name = a.meta_info_value(ABSTRACT_META)["cell"]
        rec = a.meta_info_value(ABSTRACT_META)["bbox"]
        if name not in built:
            data = child_oas(name)
            if data is None:
                missing.append(name)
                continue
            _ly, created = read_oas_bytes(data, into=ly, rename=True)
            _set_layout_meta(ly, top_meta)
            # a live library cell with cells of its own is pointed at the
            # ones `ly` already has: the read's copies of those go unused
            for i in created:
                if ly.is_valid_cell_index(i) and ly.cell(i).is_top() and ly.cell(i).is_proxy():
                    ly.prune_cell(i, -1)
            created = [i for i in created if ly.is_valid_cell_index(i)]
            new_top = [i for i in created if ly.cell(i).is_top()]
            if len(new_top) != 1:
                raise ValueError(f"{name}: its layout has {len(new_top)} top cells, expected 1")
            new = ly.cell(new_top[0])
            built[name] = new.cell_index()
            got = new.bbox()                             # as packed: before any proxy is shared
            if _rec(got) != list(rec):
                warnings.append(f"{name}: outline changed since its parent was packed "
                                f"(was {rec[2] - rec[0]} x {rec[3] - rec[1]}, "
                                f"now {got.width()} x {got.height()} dbu)")
            _merge_proxies(ly, created, proxies, name, warnings)
        target = built[name]
        _redirect(ly, a.cell_index(), target)
        ly.delete_cell(a.cell_index())
        if ly.cell(target).name != name:
            ly.rename_cell(target, name)
    if missing and not allow_missing:
        raise FileNotFoundError("missing child bundles: " + ", ".join(sorted(missing)))
    return ly, warnings, sorted(missing)


# --- digest -----------------------------------------------------------------

_UNIQUE_SUFFIX = re.compile(r"\$\d+$")


def _json(v):
    return json.dumps(v, sort_keys=True, default=str)


def _props(ly, pid):
    if not pid:
        return ""
    return _json(sorted((_json(k), _json(v)) for k, v in ly.properties_hash(pid).items()))


def _geometry(s):
    if s.is_box():
        return "box " + s.box.to_s()
    if s.is_path():
        return "path " + s.path.to_s()
    if s.is_polygon() or s.is_simple_polygon():
        return "polygon " + s.polygon.to_s()
    if s.is_text():
        return "text " + s.text.to_s()
    if s.is_edge():
        return "edge " + s.edge.to_s()
    if s.is_edge_pair():
        return "edge_pair " + s.edge_pair.to_s()
    if s.is_point():
        return "point " + s.point.to_s()
    return "other " + s.to_s()


def _inst_entry(inst, child_hash):
    trans = inst.cplx_trans.to_s() if inst.is_complex() else inst.trans.to_s()
    ca = inst.cell_inst
    if inst.is_regular_array():
        array = f"a={inst.a.to_s()} b={inst.b.to_s()} na={inst.na} nb={inst.nb}"
    elif ca.size() > 1:                                  # an irregular array
        array = "at " + ";".join(sorted(t.to_s() for t in ca.each_cplx_trans()))
    else:
        array = ""
    return f"{child_hash}|{trans}|{array}|{_props(inst.layout(), inst.prop_id)}"


def _cell_hash(ly, ci, tops, memo):
    if ci in memo:
        return memo[ci]
    c = ly.cell(ci)
    # A top cell is the level itself: its name is its identity. Below it the
    # content decides; a "$N" KLayout appends to keep clashing names apart is
    # not a change (abstracts carry their exact name in their meta).
    name = c.name if ci in tops else _UNIQUE_SUFFIX.sub("", c.name)
    lines = ["cell " + name]
    for m in sorted((m for m in c.each_meta_info() if m.is_persisted()), key=lambda m: m.name):
        lines.append(f"meta {m.name}={_json(m.value)}")
    layers = []
    for li in ly.layer_indexes():
        shapes = c.shapes(li)
        if shapes.is_empty():
            continue
        info = ly.get_info(li)
        layers.append(((info.layer, info.datatype),
                       sorted(f"{_geometry(s)}|{_props(ly, s.prop_id)}" for s in shapes.each())))
    for (ln, dt), shapes in sorted(layers):
        lines.append(f"layer {ln}/{dt}")
        lines.extend(shapes)
    insts = sorted(_inst_entry(i, _cell_hash(ly, i.cell_index, tops, memo)) for i in c.each_inst())
    lines.extend("inst " + i for i in insts)
    memo[ci] = hashlib.sha256("\n".join(lines).encode()).hexdigest()
    return memo[ci]


def layout_digest(oas_bytes):
    """sha256 over a canonical text of the layout in `oas_bytes`: dbu, persisted
    layout meta except `arjita_link`, and per top cell a content hash over its
    tree (persisted cell meta, shapes with properties per layer, instances with
    transformation and array parameters). Independent of cell indexes, OASIS
    byte order and clash-renamed cell names."""
    ly = read_oas_bytes(oas_bytes)
    lines = [f"dbu {ly.dbu!r}"]
    for m in sorted((m for m in ly.each_meta_info() if m.is_persisted() and m.name != LINK_META),
                    key=lambda m: m.name):
        lines.append(f"meta {m.name}={_json(m.value)}")
    tops = {c.cell_index() for c in ly.top_cells()}
    memo = {}
    lines.extend(sorted("top " + _cell_hash(ly, ci, tops, memo) for ci in tops))
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()
