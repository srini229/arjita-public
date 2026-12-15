"""The router's right-click net actions -- Route and Delete routing -- free
of the GUI so they are tested headlessly (test/test_klayout_net_actions.py).
The KLayout macros (klayout/pymacros/hanan_net_context_menu.lym for the
canvas, hanan_net_panel.lym for the Nets panel) only turn a selection into
these calls; gui_run is their one entry point.

A selected shape names its net by its route tag (GDS property
ka.ROUTE_NET_PROP) when it has one -- so a routed segment cut off from every
label still resolves -- and otherwise by the net label its connected metal
reaches."""
import json
import math
import os
import tempfile

import klayout.db as db

import klayout_autocomplete as ka

_SHAPE_KINDS = ("is_box", "is_polygon", "is_path", "is_text")


def picks_from_view(view, cv_index):
    """[(shape, transformation into the top cell)] for the shapes selected in
    `view`'s cellview `cv_index`. Instances and other cellviews are skipped."""
    picks = []
    for obj in view.each_object_selected():
        if obj.is_cell_inst() or obj.cv_index != cv_index:
            continue
        picks.append((obj.shape, obj.trans()))
    return picks


def shield_picks_from_view(view, cv_index):
    """[(shape, transformation into the top cell, [cell names from the top
    down to the shape's own cell])] for the shapes selected in `view`'s
    cellview `cv_index` -- picks_from_view with the hierarchy each pick sits
    in, for Shield (the cell whose grid the net is on)."""
    out = []
    for obj in view.each_object_selected():
        if obj.is_cell_inst() or obj.cv_index != cv_index:
            continue
        layout = view.cellview(cv_index).layout()
        chain = [layout.cell(obj.top).name] + [layout.cell(e.cell_inst().cell_index).name
                                               for e in obj.each_inst()]
        out.append((obj.shape, obj.trans(), chain))
    return out


def _grid_nets(spec):
    g = (spec or {}).get("route_grid") or ()
    return set(g.get("nets", ()) if isinstance(g, dict) else g)


def shield_cell(floorplan, chain, net):
    """The cell of `chain` (cell names, top first) whose grid `net` is on --
    the deepest with it in its route_grid, where Route Hierarchy draws its
    straps -- or None."""
    for name in reversed(chain):
        if net in _grid_nets((floorplan or {}).get(name)):
            return name
    return None


def shield_targets(placement_json, net_chains):
    """({cell: [nets]}, [nets on no grid]) for Shield: each (net, cell chain)
    of the selection goes to the cell whose grid the net is on (shield_cell),
    from the placement's floorplan."""
    import klayout_hier_route as hr
    with open(placement_json) as f:
        fp = hr.placement_floorplan(json.load(f), placement_json)
    targets, off = {}, []
    for net, chain in net_chains:
        cell = shield_cell(fp, chain, net)
        if cell is None:
            if net not in off:
                off.append(net)
        elif net not in targets.setdefault(cell, []):
            targets[cell].append(net)
    return targets, off


def cells_to_reroute(hierarchy, cells):
    """`cells` and every cell above them in `hierarchy` (hier_place's), bottom
    up: a cell routed again changes its metal, which its parents' wiring was
    routed against."""
    parents = {}
    for name, c in hierarchy["cells"].items():
        for i in c.get("insts", ()):
            parents.setdefault(i["cell"], set()).add(name)
    out, todo = [], list(cells)
    while todo:
        c = todo.pop(0)
        if c not in out:
            out.append(c)
            todo += sorted(parents.get(c, ()))
    return out


def set_shields(placement_json, targets, quiet):
    """Shield `targets` ({cell: [nets]}) with `quiet` in the placement's
    floorplan (route_shield, what Route Hierarchy reads), written back to
    `placement_json`. A placement without a floorplan of its own takes the
    schematic's floorplan.json first. Returns the problems: a quiet net not
    on that cell's grid (the router would leave the shield out)."""
    import klayout_hier_route as hr
    with open(placement_json) as f:
        data = json.load(f)
    fp = hr.placement_floorplan(data, placement_json)
    problems = []
    for cell, nets in targets.items():
        spec = fp.setdefault(cell, {})
        if quiet not in _grid_nets(spec):
            problems.append(f"{cell}: {quiet} is not on its grid (route_grid: "
                            f"{', '.join(sorted(_grid_nets(spec))) or 'none'}), so the shield is left out")
        spec.setdefault("route_shield", {}).update({n: quiet for n in nets})
    data["floorplan"] = fp
    with open(placement_json, "w") as f:
        json.dump(data, f, indent=1)
    return problems


def clear_cell_routing(layout, cell):
    """Remove the router's shapes (those with a route tag: wiring, grid,
    trunks, port metal; not hand-drawn metal the audit tagged, origin "hand")
    from `cell`'s own shapes, with the labels left
    standing on nothing (a strap's or trunk's net label; a pin's label, still
    on its pin, stays), so Route Hierarchy draws the cell again; its children
    are left as they are. Returns the count."""
    removed = {}                          # GDS layer number -> Region of the removed metal
    n = 0
    for li in layout.layer_indexes():
        shapes = cell.shapes(li)
        doomed = [s for s in shapes.each() if not s.is_text() and s.property(ka.ROUTE_NET_PROP) is not None
                  and s.property(ka.PROP_ORIGIN) != "hand"]
        for s in doomed:
            removed.setdefault(layout.get_info(li).layer, db.Region()).insert(s.polygon)
            shapes.erase(s)
        n += len(doomed)
    left = {}                             # GDS layer number -> Region of the metal still there
    for li in layout.layer_indexes():
        num = layout.get_info(li).layer
        if num in removed:
            left.setdefault(num, db.Region()).insert(db.Region(cell.begin_shapes_rec(li)))
    for li in layout.layer_indexes():
        num = layout.get_info(li).layer
        if num not in removed:
            continue
        shapes = cell.shapes(li)
        doomed = []
        for s in shapes.each():
            if not s.is_text():
                continue
            at = db.Region(db.Box(s.text_pos, s.text_pos).enlarged(1))
            if removed[num].interacting(at).count() and not left[num].interacting(at).count():
                doomed.append(s)
        for s in doomed:
            shapes.erase(s)
        n += len(doomed)
    return n


def _layer_name(layout, layer_index, metals, vias):
    """The metal or via a shape on `layer_index` belongs to: its draw layer
    exactly, else any datatype (pin, label) of a metal's GDS layer; None for
    anything else (poly, diffusion, markers)."""
    info = layout.get_info(layer_index)
    key = (info.layer, info.datatype)
    for name, spec in metals.items():
        if tuple(spec) == key:
            return name
    for vname, gno, dt, _a, _b in vias:
        if (gno, dt) == key:
            return vname
    return next((name for name, spec in metals.items() if spec[0] == info.layer), None)


def nets_of_selection(layout, cell, layers_json, picks):
    """(sorted net names, number of picks that reach no net -- or more than one).

    A pick's route tag names its net. Otherwise the pick is resolved on its
    OWN layer from its own polygon: a pin with another net's wire crossing it
    on the metal above still names its own net, and an L-shaped pin or a ring
    (whose bounding-box centre is off the shape) still resolves. A label
    text names the net it spells."""
    metals, labels, vias, _draw, _widths = ka.load_layers(layers_json)
    cond = by_root = None
    names, unresolved = set(), 0
    for shape, trans in picks:
        if not any(getattr(shape, kind)() for kind in _SHAPE_KINDS):
            continue
        tag = shape.property(ka.ROUTE_NET_PROP)
        if tag is not None:
            names.add(str(tag))
            continue
        if cond is None:                  # one connectivity index for the whole selection
            cond = ka.conductor_index(layout, cell, metals, vias)
            by_root = cond.labelled(layout, cell, labels)
        if shape.is_text():
            if shape.text_string in by_root.values():
                names.add(shape.text_string)
                continue
            region = db.Region((trans * shape.bbox()).enlarged(ka.EPS))
        else:
            region = db.Region(shape.polygon.transformed(trans))
        layer = _layer_name(layout, shape.layer, metals, vias)
        found = {by_root[r] for r in cond.touching(layer, region) if r in by_root} if layer else set()
        if len(found) == 1:
            names |= found
        else:
            unresolved += 1
    return sorted(names), unresolved


def click_on_selection(picks, x, y, tol):
    """Whether (x, y) -- top-cell database units -- is on (within `tol` of) a
    selected shape. The canvas menu opens only then: a right-click elsewhere
    is KLayout's own (it recentres the view)."""
    pt = db.Point(int(round(x)), int(round(y)))
    return any((trans * shape.bbox()).enlarged(int(tol)).contains(pt) for shape, trans in picks)


def delete_routing(layout, cell, nets):
    """{net: shapes removed} -- each net's router-made shapes in `cell`."""
    return {net: ka.rip_up_net(layout, cell, net) for net in nets}


def route_nets(layout, cell, layers_json, nets, router_bin, placement_json=None, layout_path=None, **route_kw):
    """{net: result}. Broken nets are routed together in one router pass, with
    the placement's matched and self-symmetric nets; nets already in one
    piece ("already_connected") or with no label ("not_found") are left
    alone. The router's full log is kept next to `layout_path` (its file),
    see ka.route_log_dir. `route_kw` (corridor_pitch, corridor_guide_weight,
    ...) go to ka.complete_nets_on_layout."""
    metals, labels, vias, _draw, _widths = ka.load_layers(layers_json)
    results, broken = {}, []
    for net in nets:
        pieces = len(ka.net_islands(layout, cell, metals, labels, vias, net)[0])
        if pieces == 0:
            results[net] = {"status": "not_found", "net": net}
        elif pieces == 1:
            results[net] = {"status": "already_connected", "net": net}
        else:
            broken.append(net)
    if broken:
        with tempfile.TemporaryDirectory() as work_dir:
            routed = ka.complete_nets_on_layout(
                layout, cell, layers_json, broken, router_bin, work_dir,
                # no debug corridor (layer 999/0): it carries no net tag, so
                # Delete routing could never take it out again
                show_corridor=False,
                symmetric_nets=ka.symmetric_nets_from_placement(placement_json),
                self_symmetric_nets=ka.self_symmetric_nets_from_placement(placement_json),
                layout_path=layout_path, **route_kw)
        for net in broken:
            results[net] = routed.get(net, {"status": "route_failed", "net": net})
    return results


def delete_summary(removed):
    text = f"Deleted {sum(removed.values())} routed shape(s) of {', '.join(sorted(removed))}"
    empty = sorted(net for net, k in removed.items() if k == 0)
    if empty:
        text += f"; none on {', '.join(empty)} (only router-made wires carry a net tag)"
    return text


def route_summary(results):
    """(text, True when nothing failed)."""
    status = {net: r.get("status") for net, r in results.items()}
    done = sorted(n for n, s in status.items() if s == "completed")
    same = sorted(n for n, s in status.items() if s == "already_connected")
    bad = sorted(f"{n} ({s})" for n, s in status.items() if s not in ("completed", "already_connected"))
    parts = [f"{len(done)} net(s) routed"]
    if same:
        parts.append(f"already connected: {', '.join(same)}")
    if bad:
        parts.append(f"not completed: {', '.join(bad)}")
    return "; ".join(parts), not bad


def run_action(layout, cell, action, nets, router_bin, layers_json, placement_json=None,
               layout_path=None):
    """(per-net result or None, status text, ok) of `action` ("route" or
    "delete") on `nets`. An exception (a router output that can't be read,
    ...) is reported in the text, not raised: the macros call this from a
    menu, where a raised error reaches nobody."""
    try:
        if action == "delete":
            result = delete_routing(layout, cell, nets)
            return result, delete_summary(result), True
        result = route_nets(layout, cell, layers_json, nets, router_bin, placement_json, layout_path)
        text, ok = route_summary(result)
        return result, text, ok
    except Exception as exc:                      # noqa: BLE001 -- shown to the user
        verb = "Route" if action == "route" else "Delete routing"
        return None, f"{verb} of {', '.join(nets)} failed: {type(exc).__name__}: {exc}", False


def gui_run(action, nets, router_bin, layers_json, title="Nets"):
    """Run `action` ("route" or "delete") on `nets` in KLayout's current view:
    checks first (an open layout, a selection, editor mode, the router), then
    one undo step, a status message (a dialog when something failed), and the
    Nets panel refreshed. Returns the per-net result, or None when nothing ran
    or it failed."""
    import pya  # only inside KLayout; the rest of the module is headless
    app = pya.Application.instance()
    view = pya.LayoutView.current()
    cv = view.active_cellview() if view is not None else None
    problem = None
    if cv is None or not cv.is_valid():
        problem = "No layout is open."
    elif not nets:
        problem = "Select shapes on the nets (or nets in the Nets panel) first."
    elif not app.is_editable():
        problem = ("The layout is open in viewer (read-only) mode; switch to editor mode "
                   "(the toolbar's left button, or start klayout with -e).")
    elif action == "route" and router_bin is None:
        problem = "hanan_router not found: put it on $PATH or set $HANAN_ROUTER_DIR."
    if problem:
        ka.say(problem)                       # every message also on stdout (the launcher's KLayout tab)
        pya.MessageBox.warning(title, problem, pya.MessageBox.Ok)
        return None
    if action == "route":
        ka.say(f"routing {', '.join(nets)}")
    view.transaction(("route " if action == "route" else "delete routing of ") + ", ".join(nets))
    try:
        result, text, ok = run_action(cv.layout(), cv.cell, action, nets, router_bin, layers_json,
                                      getattr(app, "_sfp_placement_json", None),
                                      layout_path=cv.filename() or None)
    finally:
        view.commit()
    if action == "route" and result:
        for line in ka.result_lines(result):
            ka.say(line)
    ka.say(text)
    if ok:
        app.main_window().message(text, 8000)
    else:
        pya.MessageBox.warning(title, text, pya.MessageBox.Ok)
    dock = getattr(app, "_arjita_net_dock", None)
    if dock is not None and dock.isVisible():
        app._arjita_net_panel.refresh()
    return result


def is_flat_placement(placement_json):
    """Whether the placement is flat (no "hierarchy"): its grid is Generate
    Power Grid's, of the nets marked pwr_grid=1."""
    with open(placement_json) as f:
        return not json.load(f).get("hierarchy")


def flat_shield_split(placement_json, nets):
    """(on, off): `nets` (once each, in order) on the flat placement's grid
    (pwr_grid_nets) and not -- only a grid net has straps to shield."""
    with open(placement_json) as f:
        grid = set(json.load(f).get("pwr_grid_nets") or ())
    nets = list(dict.fromkeys(nets))
    return [n for n in nets if n in grid], [n for n in nets if n not in grid]


def _write_json(path, data):
    """`data` into `path` whole or not at all: a temporary file beside it, then renamed over it."""
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".", suffix=".tmp", dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def set_flat_shield(placement_json, nets, quiet):
    """Shield `nets` with lines of `quiet` in the flat placement
    (pwr_grid_shield, the schematic's shield= on their labels). Returns
    problems; with one nothing is written: `quiet` must be on the grid too
    (pwr_grid_nets), its lines tie into its straps, and not one of `nets`."""
    with open(placement_json) as f:
        data = json.load(f)
    if quiet not in (data.get("pwr_grid_nets") or ()):
        return [f"{quiet} is not on the grid (pwr_grid=1 on its net label), so it has no straps "
                "to tie shield lines into."]
    if quiet in nets:
        return [f"{quiet} cannot shield itself."]
    data.setdefault("pwr_grid_shield", {}).update({n: quiet for n in nets})
    _write_json(placement_json, data)
    return []


# -- buses (Route as Bus) ----------------------------------------------------------------

BUS_KEYS = ("name", "nets", "pattern", "width", "space", "layers", "tol", "shield", "room")
_BUS_TEXT_BAD = set(':;,@="{} \t\n')      # a name or net the K {} route_bus string could not carry


def flat_buses(placement_json):
    """The buses stored in the flat placement (route_bus: the schematic's
    K {} route_bus, and any set by Route as Bus), in their stored JSON form;
    [] when there are none."""
    with open(placement_json) as f:
        return [dict(b) for b in json.load(f).get("route_bus") or ()]


def _bus_label(b):
    return f"bus {b.get('name')} ({','.join(map(str, b.get('nets') or ()))}@{b.get('pattern')})"


def _bus_shape_problems(bus):
    """(the bus's stored JSON form, normalised, or None; problems): what can be
    checked without layers.json -- the name, the nets, the pattern, the
    numbers and the layer pair's form."""
    import klayout_bus as kb
    b = {k: bus.get(k) for k in BUS_KEYS}
    name = str(b["name"] or "").strip()
    pre = f"bus {name}:"
    out = []
    if not name or set(name) & _BUS_TEXT_BAD:
        out.append(f"bus {name!r}: a bus name is one word, without spaces or any of : ; , @ = \" {{ }}")
    nets = [str(n).strip() for n in b["nets"] or ()]
    if not nets:
        out.append(f"{pre} it has no nets")
    for n in nets:
        if not n or set(n) & _BUS_TEXT_BAD:
            out.append(f"{pre} net {n!r} cannot be stored in route_bus")
    for n in sorted({n for n in nets if nets.count(n) > 1}):
        out.append(f"{pre} net {n} is listed twice")
    try:
        b["pattern"] = kb.normalise_pattern("none" if b["pattern"] is None else b["pattern"], len(nets))
    except ValueError as e:
        out.append(f"{pre} {e}")
    for key, what, least in (("width", "width", 0.0), ("space", "spacing", 0.0), ("tol", "tolerance", 0.0),
                             ("room", "meander room", 0.0)):
        if b[key] is None:
            continue
        try:
            b[key] = float(b[key])
        except (TypeError, ValueError):
            out.append(f"{pre} the {what} {b[key]!r} is not a number")
            continue
        if not math.isfinite(b[key]):
            out.append(f"{pre} the {what} {b[key]:g} um is not a finite number")
        elif b[key] < least or (key in ("width", "space") and b[key] == 0):
            out.append(f"{pre} the {what} {b[key]:g} um must be {'above' if key in ('width', 'space') else 'at least'} 0")
    try:
        b["layers"] = list(kb.parse_layers(b["layers"])) if b["layers"] else None
    except ValueError as e:
        out.append(f"{pre} {e}")
    shield = str(b["shield"]).strip() if b["shield"] is not None else None
    if shield is not None and (not shield or set(shield) & _BUS_TEXT_BAD):
        out.append(f"{pre} shield net {shield!r} cannot be stored in route_bus")
    elif (shield or kb.DEFAULT_SHIELD) in nets:            # as klayout_bus.problems
        out.append(f"{pre} the shield net {shield or kb.DEFAULT_SHIELD} is also one of its nets")
    b.update(name=name, nets=nets, shield=shield or None)
    return (None if out else b), out


def check_flat_bus(data, bus_json, layers_json=None):
    """(the bus as set_flat_bus stores it, or None; problems) for storing
    `bus_json` in the flat placement `data` (its JSON) -- set_flat_bus's
    checks, nothing written."""
    import klayout_bus as kb
    if data.get("hierarchy"):
        return None, ["The placement is hierarchical: a bus there is set on its cell's schematic (route_bus "
                      "in the cell's K {}), which Route Hierarchy routes."]
    b, problems = _bus_shape_problems(bus_json)
    if problems:
        return None, problems
    shield = b["shield"] or kb.DEFAULT_SHIELD
    # what klayout_bus.problems refuses between the buses of a cell, which route_bus checks again
    for other in data.get("route_bus") or ():
        if other.get("name") == b["name"]:
            continue                                  # replaced
        theirs = [str(n) for n in other.get("nets") or ()]
        for n in b["nets"]:
            if n in theirs:
                problems.append(f"bus {b['name']}: net {n} is in {_bus_label(b)} and in {_bus_label(other)}")
        if shield in theirs:
            problems.append(f"bus {b['name']}: the shield net {shield} is a net of {_bus_label(other)}")
        their_shield = other.get("shield") or kb.DEFAULT_SHIELD
        if their_shield in b["nets"]:
            problems.append(f"bus {b['name']}: net {their_shield} is the shield net of {_bus_label(other)}")
    if not problems and layers_json:
        with open(layers_json) as f:
            js = json.load(f)
        try:
            problems = kb.problems(kb.from_json(b, js), js)
        except ValueError as e:
            problems = [str(e)]
    return (None if problems else b), problems


def set_flat_bus(placement_json, bus_json, layers_json=None):
    """Store the bus `bus_json` (its JSON form, klayout_bus.from_json's) in
    the flat placement's route_bus, replacing a bus of the same name, its
    pattern normalised. Returns problems; with one nothing is written: a
    name, net or option the K {} route_bus string could not carry, a bad
    pattern or number, a net (or the shield net) of another stored bus, a
    hierarchical placement -- and, given `layers_json`, everything
    klayout_bus.problems refuses (a width or spacing under the minimum, off
    the grid, layers that are no pair of routing metals)."""
    with open(placement_json) as f:
        data = json.load(f)
    b, problems = check_flat_bus(data, bus_json, layers_json)
    if problems:
        return problems
    stored = list(data.get("route_bus") or ())
    for i, other in enumerate(stored):
        if other.get("name") == b["name"]:
            stored[i] = b
            break
    else:
        stored.append(b)
    data["route_bus"] = stored
    _write_json(placement_json, data)
    return []


def remove_flat_bus(placement_json, name):
    """Take the bus `name` out of the flat placement's route_bus; whether
    there was one (none: nothing written)."""
    with open(placement_json) as f:
        data = json.load(f)
    stored = list(data.get("route_bus") or ())
    rest = [b for b in stored if b.get("name") != name]
    if len(rest) == len(stored):
        return False
    if rest:
        data["route_bus"] = rest
    else:
        data.pop("route_bus", None)
    _write_json(placement_json, data)
    return True


def bus_defaults(layers_json, nets, layers=None, width=None):
    """The Route as Bus dialog's prefill for a bus of `nets`, from layers.json:
    {"layers": "<bottom>-<top>" (klayout_bus.bus_layers), "width" (the larger
    minimum of the two), "space" (the least at which a line of that `width`
    can be tapped, klayout_bus.tap_spacing), "tol", "shield", "room" (the
    meander room route_bus reserves, ROOM_PITCHES x pitch)}. `layers`
    ("M2-M3") and `width` (um) override. ValueError for layers not in
    layers.json."""
    import klayout_bus as kb
    with open(layers_json) as f:
        js = json.load(f)
    b = kb.Bus("bus", list(nets), "S" * len(nets), 0.0, 0.0, kb.parse_layers(layers or None))
    pair = kb.bus_layers(b, js)
    b.width = kb.layer_minimums(b, js)[0] if width is None else float(width)
    b.space = kb.tap_spacing(b, js)
    return {"layers": "-".join(pair), "width": round(b.width, 6), "space": b.space, "tol": kb.DEFAULT_TOL,
            "shield": kb.DEFAULT_SHIELD, "room": default_room(b.width, b.space)}


def default_room(width, space):
    """um: the meander room route_bus reserves for a bus of this width and
    spacing when it sets none (ROOM_PITCHES x pitch)."""
    import klayout_bus_route as kbr
    return round(kbr.ROOM_PITCHES * (width + space), 6)


def bus_json_from_form(layers_json, form):
    """(the bus's stored JSON form, or None; problems) from the Route as Bus
    dialog's fields (`form`: "name", "nets" (in order), "pattern" (a preset
    or G/S string), and the texts of "layers", "width", "space", "tol",
    "shield", "room"). A field left empty or at its default (bus_defaults:
    the spacing and room defaults follow the width and spacing given) is
    stored as absent (None), as K {} would leave it out."""
    import klayout_bus as kb
    name = str(form.get("name") or "").strip()
    nets = [str(n).strip() for n in form.get("nets") or ()]
    pre = f"bus {name}:"
    problems = []
    try:
        pattern = kb.normalise_pattern(form.get("pattern") or "none", len(nets))
    except ValueError as e:
        pattern = None
        problems.append(f"{pre} {e}")
    val = {}
    for key, what in (("width", "width"), ("space", "spacing"), ("tol", "tolerance"), ("room", "meander room")):
        text = str(form.get(key) or "").strip()
        try:
            val[key] = float(text) if text else None
        except ValueError:
            problems.append(f"{pre} the {what} {text!r} is not a number")
            continue
        if val[key] is not None and not math.isfinite(val[key]):
            problems.append(f"{pre} the {what} {text!r} is not a finite number")
    layers = str(form.get("layers") or "").strip() or None
    shield = str(form.get("shield") or "").strip() or None
    if problems:
        return None, problems
    try:
        d0 = bus_defaults(layers_json, nets, layers)
        dw = bus_defaults(layers_json, nets, layers, val["width"])
    except ValueError as e:
        return None, [f"{pre} {e}"]

    def kept(v, default):
        return None if v is None or abs(v - default) < 1e-9 else v
    width = val["width"] if val["width"] is not None else d0["width"]
    space = val["space"] if val["space"] is not None else dw["space"]
    return {"name": name, "nets": nets, "pattern": pattern,
            "width": kept(val["width"], d0["width"]), "space": kept(val["space"], dw["space"]),
            "layers": None if layers is None or layers.replace(" ", "") == d0["layers"]
            else list(kb.parse_layers(layers)),
            "tol": kept(val["tol"], kb.DEFAULT_TOL),
            "shield": None if shield == kb.DEFAULT_SHIELD else shield,
            "room": kept(val["room"], default_room(width, space))}, []


def default_bus_name(nets, taken):
    """A name for a new bus of `nets`: their common prefix without a trailing
    index (D0, D1 -> D), else BUS; made unique against `taken` (_2, _3, ...)."""
    stem = os.path.commonprefix([str(n) for n in nets]).rstrip("0123456789_[<(")
    stem = "".join(c for c in stem if c not in _BUS_TEXT_BAD) or "BUS"
    name, k = stem, 2
    while name in set(taken):
        name, k = f"{stem}_{k}", k + 1
    return name


def bus_summary(name, res):
    """(text, True when the bus is routed in order and within its tolerance)
    for route_bus's result `res`: the status, mode and why, each net's
    length (and its note: hops routed at the bus's spacing), the mismatch
    against the tolerance and what matching did, the side of each segment
    the first net runs on, the shield lines (in hops, the share of each
    net's own drawn when short), the via stacks drawn at pins off the bus's
    layers (hops), the order problems (hops), the problems, the time and the
    router's log."""
    nets = res.get("nets") or {}
    if res.get("status") == "kept":
        return f"bus {name}: kept, drawn already as stored (Route as Bus routes it again)", True
    lines = [f"bus {name}: {res.get('status')}" + (f" ({res['mode']})" if res.get("mode") else "")
             + f" in {res.get('seconds') or 0:.1f} s"]
    if res.get("reason"):
        lines.append(f"mode: {res['reason']}")
    if any(r.get("length_um") is not None for r in nets.values()):
        lines.append("length, pin to pin:")
        for n, r in nets.items():
            if r.get("length_um") is None:
                lines.append(f"  {n}: {r.get('status')}, not measured")
            else:
                lines.append(f"  {n}: {r['length_um']:.2f} um" + (f" ({r['status']})" if r.get("status") != "routed"
                                                                  else "")
                             + (f", meanders +{r['meander_um']:.2f} um" if r.get("meander_um") else ""))
            if r.get("note"):
                lines.append(f"    {r['note']}")
    if res.get("mismatch_um") is not None:
        lines.append(f"mismatch {res['mismatch_um']:.2f} um: "
                     + ("within the tolerance" if res.get("within_tol") else "not within the tolerance")
                     + (f" (before matching {res['raw_mismatch_um']:.2f} um)"
                        if res.get("raw_mismatch_um") not in (None, res["mismatch_um"]) else ""))
    if res.get("match_note"):
        lines.append(f"matching: {res['match_note']}")
    first = next(iter(nets), None)
    for seg in res.get("segments") or ():
        (fx, fy), (tx, ty) = seg["from"], seg["to"]
        lines.append(f"({fx:.2f}, {fy:.2f}) -> ({tx:.2f}, {ty:.2f}): the first net{f' ({first})' if first else ''} "
                     f"runs on the {seg['first_net_side']}" + ("" if seg["first_net_side"] == "centre"
                                                               else " of the direction of travel"))
    sh = res.get("shields") or {}
    if sh.get("lines") or (sh.get("cover") is not None and sh["cover"] < 1):   # a G pattern with no line drawn too
        lines.append(f"{sh['lines']} shield line(s): {sh.get('tied', 0)} tied, {sh.get('untied', 0)} untied"
                     + (f", {sh['dropped']} dropped untied" if sh.get("dropped") else "")
                     + (f", {sh['fragments']} too short to draw" if sh.get("fragments") else "")
                     + (f", {100 * sh['cover']:.0f}% of the planned length drawn"
                        if sh.get("cover") is not None and sh["cover"] < 1 else ""))
    trimmed = [f"{n} {100 * c:.0f}%" for n, c in (sh.get("cover_by_net") or {}).items() if c is not None and c < 1]
    if trimmed:
        lines.append(f"shield lines drawn, of each net's planned length: {', '.join(trimmed)}")
    acc = res.get("access") or {}
    if acc.get("wanted"):
        lines.append(f"via stacks to pins off the bus's layers: {acc.get('drawn', 0)} of {acc['wanted']} drawn"
                     + "".join(f"; {a['net']} on {a['metal']} at ({a['xy'][0]:.2f}, {a['xy'][1]:.2f})"
                               for a in acc.get("at") or ()))
    if res.get("order_problems"):
        lines.append("order:")
        lines += [f"  {p}" for p in res["order_problems"]]
    if res.get("problems"):
        lines.append("problems:")
        lines += [f"  {p}" for p in res["problems"]]
    if res.get("log_path"):
        lines.append(f"router log: {res['log_path']}")
    ok = res.get("status") == "routed" and not res.get("order_problems") and res.get("within_tol") is not False
    return "\n".join(lines), ok


def route_all_with_buses(layout, cell, layers_json, nets, router_bin, placement_json, layout_path=None,
                         **route_kw):
    """Route All Nets on a flat placement with buses: the stored buses
    (flat_buses) first, as Route Hierarchy routes a cell's -- a bus the cell
    already holds as stored (klayout_hier_route.held_buses: its drawing's nets
    are the bus's nets, and its shield net when the pattern has a G, and the
    drawing carries the fingerprint of the stored definition --
    klayout_bus_route.fingerprint) is kept as drawn, never routed again; any
    other is routed (route_buses, one klayout_bus_route.route_bus each; a
    drawing that no longer matches -- a new width, spacing, layers,
    tolerance, room or pattern, the nets in another order, or a drawing from
    before the fingerprint was stored -- is removed first). Then route_nets on `nets` less
    every net a routed or partial bus routed -- a kept, refused, failed or
    pathless bus leaves its nets to that pass, as ordinary nets (a kept bus's
    are whole: "already_connected"). `route_kw` go to route_nets.
    {"buses": {name: route_bus's result, or {"status": "kept"}}, "nets":
    route_nets's result}; an exception in route_bus (which has put the cell
    back) is that bus's "status": "failed"."""
    import klayout_hier_route as hr

    def log(text):                    # route_buses' lines name Route Hierarchy; this is Route All Nets
        ka.say(text.replace("route_hierarchy: ", "", 1), "bus")
    buses = flat_buses(placement_json)
    out = {"buses": {}, "nets": {}}
    done = set()
    if buses:
        with tempfile.TemporaryDirectory() as work_dir:
            kept = hr.held_buses(cell, layers_json, buses, log=log, label=cell.name)
            out["buses"], done = hr.route_buses(layout, cell, layers_json, buses, router_bin, work_dir, kept=kept,
                                                log=log, label=cell.name, layout_path=layout_path)
    out["nets"] = route_nets(layout, cell, layers_json, [n for n in nets if n not in done], router_bin,
                             placement_json, layout_path, **route_kw)
    return out


def bus_lines(buses):
    """(a line per bus -- bus_summary's first, its problems, and which of its
    nets the ordinary pass routes -- , True when every bus is routed) for
    route_all_with_buses's "buses"."""
    lines, ok = [], True
    for name, r in buses.items():
        text, bus_ok = bus_summary(name, r)
        ok &= bus_ok
        line = text.splitlines()[0] + (f": {'; '.join(r['problems'])}" if r.get("problems") else "")
        if r["status"] == "kept":
            pass
        elif r["status"] not in ("routed", "partial"):
            line += " -- its nets route as ordinary nets"
        else:
            left = [n for n, nr in (r.get("nets") or {}).items() if nr.get("status") != "routed"]
            line += f" -- {', '.join(left)} route as ordinary nets" if left else ""
        lines.append(line)
    return lines, ok


def route_all_summary(out):
    """(text, True when every bus is routed and no net failed) for
    route_all_with_buses's result: bus_lines, then route_summary's."""
    lines, ok = bus_lines(out["buses"])
    text, nets_ok = route_summary(out["nets"])
    return "\n".join(lines + [text]), ok and nets_ok


def reroute_flat(layout, cell, layers_json, placement_json, router_bin, layout_path=None):
    """Draw a flat cell again with its shields: its routing and grid deleted
    (hand-drawn metal kept), the grid redrawn as Generate Power Grid last drew
    it (with pwr_grid_shield), then every broken net routed, as Route All Nets.
    {"cleared": n, "settings": the grid's (kpg.grid_settings), "settings_kept":
    whether they are the last run's (else the defaults), "plan": the grid's,
    "problem": why no grid was drawn (then nothing is routed), "results":
    {net: result}}."""
    import klayout_pwr_grid as kpg
    with open(placement_json) as f:
        data = json.load(f)
    with open(layers_json) as f:
        js = json.load(f)
    out = {"cleared": clear_cell_routing(layout, cell),
           "settings": kpg.grid_settings(js, placement_json),
           "settings_kept": os.path.isfile(kpg.settings_path(placement_json))}
    out["plan"], out["problem"] = kpg.draw_flat_grid(layout, cell, js, data, out["settings"])
    if out["problem"] is None:
        _m, labels, _v, _d, _w = ka.load_layers(layers_json)
        out["results"] = route_nets(layout, cell, layers_json, ka.all_net_names(layout, cell, labels),
                                    router_bin, placement_json, layout_path)
    return out


def gui_shield(layers_json, route_macro, quiet=None, reroute=None, title="Shield", router_bin=None):
    """Shield the selected nets in KLayout's current view: each goes to the
    cell whose grid it is on, with `quiet` (asked for, default VSS) beside
    its straps -- written into the placement's floorplan (route_shield).
    The shield is drawn with the cell's grid, before its other nets route, so
    the cell is re-routed: with `reroute` (asked for when None) its routing is
    deleted (one undo step) and Route Hierarchy (`route_macro`, its .lym) runs.
    A flat placement's grid is Generate Power Grid's: gui_shield_flat.
    Returns (targets, problems), or None when nothing was set."""
    import pya  # only inside KLayout
    app = pya.Application.instance()
    view = pya.LayoutView.current()
    cv = view.active_cellview() if view is not None else None
    pj = getattr(app, "_sfp_placement_json", None)

    def warn(text):
        ka.say(text)
        pya.MessageBox.warning(title, text, pya.MessageBox.Ok)

    if cv is None or not cv.is_valid():
        return warn("No layout is open.")
    if not pj or not os.path.isfile(pj):
        return warn("No placement for this layout: Shield sets the shield in the placement "
                    "(Place & Legalize in xschem first).")
    if is_flat_placement(pj):
        return gui_shield_flat(layers_json, router_bin, quiet, reroute, title)
    picks = shield_picks_from_view(view, cv.index())
    pairs = []
    for shape, trans, chain in picks:
        nets, _u = nets_of_selection(cv.layout(), cv.cell, layers_json, [(shape, trans)])
        pairs += [(n, chain) for n in nets]
    if not pairs:
        return warn("Select shapes on the nets to shield first.")
    targets, off = shield_targets(pj, pairs)
    if not targets:
        return warn(f"{', '.join(off)}: on no cell's grid (route_grid), so there are no straps to shield. "
                    "Add the net to the route_grid of the cell it reaches every unit of.")
    what = "; ".join(f"{', '.join(n)} in {c}" for c, n in targets.items())
    if quiet is None:
        quiet = pya.InputDialog.ask_string(title, f"Shield {what} with lines of net:", "VSS")
        if not quiet:
            return None
    problems = set_shields(pj, targets, quiet.strip())
    lines = [f"shield: {what}, with {quiet}"] + problems + \
            ([f"not shielded (on no grid): {', '.join(off)}"] if off else [])
    for line in lines:
        ka.say(line)
    redo = cells_to_reroute(json.load(open(pj))["hierarchy"], list(targets))
    if reroute is None:
        reroute = pya.MessageBox.question(
            title, "\n".join(lines) + f"\n\nThe shields go in with the grid, before the other nets route. "
            f"Re-route now? The routing of {', '.join(redo)} (the cell and those above it) is deleted, "
            "then Route Hierarchy runs.",
            pya.MessageBox.Yes | pya.MessageBox.No) == pya.MessageBox.Yes
    if not reroute:
        app.main_window().message("Shield set; it takes effect at the next Route Hierarchy of a cell "
                                  "without routing.", 8000)
        return targets, problems
    view.transaction("delete routing of " + ", ".join(redo))
    try:
        for c in redo:
            ka.say(f"{c}: deleted {clear_cell_routing(cv.layout(), cv.layout().cell(c))} routed shape(s)")
    finally:
        view.commit()
    run_macro(route_macro)
    return targets, problems


def gui_shield_flat(layers_json, router_bin, quiet=None, reroute=None, title="Shield"):
    """gui_shield on a flat placement: the selected nets on its grid (the nets
    marked pwr_grid=1) get `quiet` lines beside their straps, set in the
    placement (pwr_grid_shield). With `reroute` (asked for when None) the cell
    is drawn again in one undo step (reroute_flat): routing and grid deleted,
    the grid redrawn with the shields, every net routed. Returns (nets,
    problems), or None when nothing was set."""
    import pya  # only inside KLayout
    app = pya.Application.instance()
    view = pya.LayoutView.current()
    cv = view.active_cellview()
    pj = app._sfp_placement_json

    def warn(text):
        ka.say(text)
        pya.MessageBox.warning(title, text, pya.MessageBox.Ok)

    nets, _u = nets_of_selection(cv.layout(), cv.cell, layers_json, picks_from_view(view, cv.index()))
    if not nets:
        return warn("Select shapes on the nets to shield first.")
    on, off = flat_shield_split(pj, nets)
    if not on:
        return warn(f"{', '.join(off)}: not on the grid, so there are no straps to shield. Put pwr_grid=1 "
                    "on the net's label in xschem (with shield=<quiet net>, which keeps the shield), "
                    "place again, then Generate Power Grid.")
    if quiet is None:
        quiet = pya.InputDialog.ask_string(title, f"Shield {', '.join(on)} with lines of net:", "VSS")
        if not quiet:
            return None
    problems = set_flat_shield(pj, on, quiet.strip())
    if problems:
        return warn("\n".join(problems))
    lines = [f"shield: {', '.join(on)}, with {quiet}"] + \
            ([f"not shielded (not on the grid): {', '.join(off)}"] if off else []) + \
            [f"kept until the next placement; shield={quiet} on the net's label in xschem keeps it"]
    for line in lines:
        ka.say(line)
    if reroute is None:
        reroute = pya.MessageBox.question(
            title, "\n".join(lines) + "\n\nThe shield lines go in with the grid, before the other nets "
            f"route. Re-route now? The routing and grid of {cv.cell.name} are deleted (hand-drawn metal is "
            "kept), the grid is drawn again with the shields, then every net routes (Route All Nets).",
            pya.MessageBox.Yes | pya.MessageBox.No) == pya.MessageBox.Yes
    if not reroute:
        app.main_window().message("Shield set; Generate Power Grid draws it -- before Route All Nets.", 8000)
        return on, []
    if router_bin is None:
        return warn("Shield set, but hanan_router was not found to route again: put it on $PATH or set "
                    "$HANAN_ROUTER_DIR, then delete the routing, Generate Power Grid, Route All Nets.")
    ka.say(f"{cv.cell.name}: re-routing with the shield")
    view.transaction(f"shield {', '.join(on)}")
    try:
        out = reroute_flat(cv.layout(), cv.cell, layers_json, pj, router_bin, cv.filename() or None)
    finally:
        view.commit()
    ka.say(f"{cv.cell.name}: deleted {out['cleared']} routed shape(s)")
    st = out["settings"]
    ka.say(f"grid {st['bottom']}..{st['top']}, stride {','.join(map(str, st['strides']))}, widen {st['widen']} "
           f"({'as Generate Power Grid last drew it' if out['settings_kept'] else 'the defaults: no grid drawn before'})")
    if out["problem"]:
        return warn(f"Grid not drawn: {out['problem']}\nUndo (Ctrl+Z) brings the routing back.")
    plan = out["plan"]
    ka.say(f"grid: {plan['shields']} shield line(s), {100 * plan['shield_cover']:.0f}% of their length kept")
    for line in ka.result_lines(out["results"]):
        ka.say(line)
    text, ok = route_summary(out["results"])
    ka.say(text)
    if ok:
        app.main_window().message(f"Shield {', '.join(on)}: {text}", 8000)
    else:
        pya.MessageBox.warning(title, text, pya.MessageBox.Ok)
    dock = getattr(app, "_arjita_net_dock", None)
    if dock is not None and dock.isVisible():
        app._arjita_net_panel.refresh()
    return on, []


def _qget(obj, name):
    """A Qt getter through KLayout's binding, which serves some as attributes
    and some as methods."""
    v = getattr(obj, name)
    return v() if callable(v) else v


def _guide_picks(layout, cell, picks):
    """The selected paths on the guide layer (ka.WAYPOINT_LAYER) of `cell` itself."""
    idx = layout.find_layer(*ka.WAYPOINT_LAYER)
    return [shape for shape, _t in picks
            if idx is not None and shape.is_path() and shape.layer == idx and shape.cell == cell]


def _bus_dialog(pya, title, nets, values, defaults, guide_text, note):
    """The Route as Bus dialog: `nets` in order (reorderable), `values` the
    fields' prefill ({"name", "pattern", "layers", "width", "space", "tol",
    "shield", "room"}), `defaults(layers, width)` bus_defaults for the width
    and spacing that follow the layers and width typed, `guide_text` the
    guide check box's text (None: no path selected), `note` shown under the
    fields."""

    class BusDialog(pya.QDialog):
        def __init__(self):
            pya.QDialog.__init__(self)
            self.setWindowTitle(title)
            self.nets = list(nets)
            # the fields still at their default follow the layers and width typed
            self.auto = {k: True for k in ("width", "space", "room")}
            lay = pya.QVBoxLayout()
            lay.addWidget(pya.QLabel("Nets, in order across the bus (the first is the pattern's first S):"))
            row = pya.QHBoxLayout()
            self.list = pya.QListWidget()
            row.addWidget(self.list)
            buttons = pya.QVBoxLayout()
            for text, step in (("Up", -1), ("Down", 1)):
                b = pya.QPushButton(text)
                b.clicked(lambda checked=False, step=step: self.move(step))
                buttons.addWidget(b)
            buttons.addStretch(1)
            row.addLayout(buttons)
            lay.addLayout(row)
            grid = pya.QGridLayout()
            self.edits = {}
            r = 0
            for key, label in (("name", "Name"), ("pattern", "Pattern"), ("layers", "Layers"),
                               ("width", "Width (um)"), ("space", "Spacing (um)"), ("tol", "Tolerance (um)"),
                               ("shield", "Shield net"), ("room", "Meander room (um)")):
                grid.addWidget(pya.QLabel(label), r, 0)
                if key == "pattern":
                    w = pya.QComboBox()
                    w.setEditable(True)
                    for preset in ("none", "edges", "every"):
                        w.addItem(preset)
                    w.setEditText(str(values[key]))
                    w.editTextChanged(lambda text: self.preview())
                    self.preview_label = pya.QLabel("")
                    grid.addWidget(self.preview_label, r, 2)
                else:
                    w = pya.QLineEdit("" if values.get(key) is None else f"{values[key]:g}"
                                      if isinstance(values[key], float) else str(values[key]))
                    if key in self.auto:
                        w.textEdited(lambda text, key=key: self.edited(key))
                    if key in ("layers", "width", "space"):
                        w.editingFinished(lambda: self.follow())
                grid.addWidget(w, r, 1)
                self.edits[key] = w
                r += 1
            grid.addWidget(pya.QLabel("presets: none S..S, edges GS..SG, every GSGS..SG; or type G and S"), r, 1, 1, 2)
            lay.addLayout(grid)
            self.guide = pya.QCheckBox(guide_text or "Use the selected guide path (none selected on layer "
                                       f"{ka.WAYPOINT_LAYER[0]}/{ka.WAYPOINT_LAYER[1]})")
            self.guide.setEnabled(guide_text is not None)
            self.guide.setChecked(guide_text is not None)
            lay.addWidget(self.guide)
            info = pya.QLabel(note)
            info.setWordWrap(True)
            lay.addWidget(info)
            box = pya.QDialogButtonBox(self)
            ok = box.addButton(pya.QDialogButtonBox.Ok)
            cancel = box.addButton(pya.QDialogButtonBox.Cancel)
            ok.clicked(lambda checked=False: self.accept())
            cancel.clicked(lambda checked=False: self.reject())
            lay.addWidget(box)
            self.setLayout(lay)
            self.show_nets(0)
            self.preview()

        def show_nets(self, current):
            self.list.clear()
            for n in self.nets:
                self.list.addItem(n)
            self.list.setCurrentRow(current)

        def move(self, step):
            i = _qget(self.list, "currentRow")
            j = i + step
            if 0 <= i < len(self.nets) and 0 <= j < len(self.nets):
                self.nets[i], self.nets[j] = self.nets[j], self.nets[i]
                self.show_nets(j)

        def text(self, key):
            w = self.edits[key]
            return str(_qget(w, "currentText" if key == "pattern" else "text")).strip()

        def preview(self):
            import klayout_bus as kb
            try:
                self.preview_label.setText("= " + kb.normalise_pattern(self.text("pattern") or "none",
                                                                       len(self.nets)))
            except ValueError as e:
                self.preview_label.setText(str(e))

        def edited(self, key):
            self.auto[key] = False

        def follow(self):
            """The width, spacing and room still at their defaults follow the
            layers and the width (the tappable spacing depends on it)."""
            try:
                w = None if self.auto["width"] else float(self.text("width"))
                d = defaults(self.text("layers") or None, w)
                if self.auto["width"]:
                    self.edits["width"].setText(f"{d['width']:g}")
                if self.auto["space"]:
                    self.edits["space"].setText(f"{d['space']:g}")
                if self.auto["room"]:
                    room = default_room(float(self.text("width")), float(self.text("space")))
                    self.edits["room"].setText(f"{room:g}")
            except (ValueError, KeyError):
                pass                              # a half-typed value: set_flat_bus names it on OK

        def form(self):
            out = {k: self.text(k) for k in self.edits}
            out["nets"] = list(self.nets)
            return out

        def use_guide(self):
            return bool(_qget(self.guide, "isChecked")) and _qget(self.guide, "isEnabled")

    return BusDialog()


def gui_route_bus(layers_json, router_bin, title="Route as Bus"):
    """Route as Bus in KLayout's current view: the nets of the selected
    shapes (two or more) as one bus. The dialog lists them (reorderable) and
    asks the name, pattern, layers, width, spacing, tolerance, shield net and
    meander room, prefilled from a stored bus of the same nets, else from
    layers.json (bus_defaults); a selected path on the guide layer can become
    the bus's guide (ka.tag_guide: an earlier guide of the bus is retired,
    another bus's guide is refused). OK stores the bus in the flat placement
    (set_flat_bus) -- lost at the next placement unless the schematic sets
    route_bus too -- routes it (klayout_bus_route.route_bus, one undo step)
    and shows the result (bus_summary). Without a placement the bus is routed
    but not stored. On no_path it offers to route the nets one at a time
    without shields (route_nets), which is no bus. Returns route_bus's
    result, or None when nothing was routed."""
    import pya  # only inside KLayout
    import klayout_bus_route as kbr
    app = pya.Application.instance()
    view = pya.LayoutView.current()
    cv = view.active_cellview() if view is not None else None
    pj = getattr(app, "_sfp_placement_json", None)

    def warn(text):
        ka.say(text, "bus")
        pya.MessageBox.warning(title, text, pya.MessageBox.Ok)

    if cv is None or not cv.is_valid():
        return warn("No layout is open.")
    if not app.is_editable():
        return warn("The layout is open in viewer (read-only) mode; switch to editor mode "
                    "(the toolbar's left button, or start klayout with -e).")
    if router_bin is None:
        return warn("hanan_router not found: put it on $PATH or set $HANAN_ROUTER_DIR.")
    layout, cell = cv.layout(), cv.cell
    picks = picks_from_view(view, cv.index())
    guides = _guide_picks(layout, cell, picks)
    nets, _u = nets_of_selection(layout, cell, layers_json,
                                 [(s, t) for s, t in picks if not any(s == g for g in guides)])
    if len(nets) < 2:
        return warn("Select shapes on two or more nets first (and, to steer the bus, a guide path on layer "
                    f"{ka.WAYPOINT_LAYER[0]}/{ka.WAYPOINT_LAYER[1]}).")
    store = bool(pj) and os.path.isfile(pj)
    data = {}
    if store:
        with open(pj) as f:
            data = json.load(f)
        if data.get("hierarchy"):
            return warn("This placement is hierarchical: set the bus on its cell's schematic (route_bus in the "
                        "cell's K {}, Arjita > Define Bus...); Route Hierarchy routes it.")
    stored = list(data.get("route_bus") or ())
    same = next((b for b in stored if set(map(str, b.get("nets") or ())) == set(nets)), None)
    try:
        d = bus_defaults(layers_json, nets, (same or {}).get("layers") and "-".join(same["layers"]),
                         (same or {}).get("width"))
    except ValueError as e:
        return warn(str(e))
    values = dict(d, name=default_bus_name(nets, [b.get("name") for b in stored]), pattern="every")
    if same:
        nets = [str(n) for n in same["nets"]]
        values.update({k: same[k] for k in ("name", "pattern", "width", "space", "tol", "shield", "room")
                       if same.get(k) is not None})
        if same.get("room") is None:
            values["room"] = default_room(values["width"], values["space"])
    note = ("Stored with this layout's placement: it is lost when the schematic is placed again, unless the "
            "schematic sets it too (route_bus in its K {}, Arjita > Define Bus...). Route All Nets routes it "
            "before the other nets." if store else
            "No placement for this layout: the bus is routed but not stored, so Route All Nets will not route "
            "it again.")
    if len(guides) > 1:
        guide_text = None
        note += f"\n{len(guides)} guide paths are selected: select one to use it."
    elif guides:
        owner = guides[0].property(ka.PROP_ORIGIN)
        guide_text = "Use the selected guide path" + (f" (now {owner})" if isinstance(owner, str) and owner else "")
    else:
        guide_text = None
    retired = None
    dlg = _bus_dialog(pya, title, nets, values, lambda layers, width: bus_defaults(layers_json, nets, layers, width),
                      guide_text, note)
    while True:
        if not dlg.exec_():
            return None
        bj, problems = bus_json_from_form(layers_json, dlg.form())
        if not problems:
            b, problems = check_flat_bus(data, bj, layers_json)
        if problems:
            warn("\n".join(problems))
            continue
        name = b["name"]
        view.transaction(f"route bus {name}")
        if dlg.use_guide():
            try:
                retired = ka.tag_guide(layout, cell, guides[0], name)
            except ValueError as e:               # not a guide path of this cell, or another bus's guide
                view.commit()
                warn(str(e))
                continue
        break
    lines = []
    if dlg.use_guide():
        lines.append(f"guide: the selected path steers bus {name}"
                     + (f"; its earlier guide is retired (tagged {ka.OLD_GUIDE_PREFIX}{name}, it steers "
                        f"nothing -- delete it from layer {ka.WAYPOINT_LAYER[0]}/{ka.WAYPOINT_LAYER[1]} when "
                        "no longer wanted)" if retired is not None else ""))
    try:
        if store:
            problems = set_flat_bus(pj, b, layers_json)
            lines += problems or [f"bus {name} stored in the placement ({os.path.basename(pj)})"]
        all_buses = [x for x in stored if x.get("name") != name] + [b]
        ka.say(f"routing bus {name}: {', '.join(b['nets'])} @ {b['pattern']}", "bus")
        with tempfile.TemporaryDirectory() as wd:
            res = kbr.route_bus(layout, cell, layers_json, b, router_bin, wd, layout_path=cv.filename() or None,
                                all_buses=all_buses)
    except Exception as exc:                      # noqa: BLE001 -- route_bus has put the cell back
        return warn(f"Route as Bus {name} failed: {type(exc).__name__}: {exc}")
    finally:
        view.commit()
    text, ok = bus_summary(name, res)
    text = "\n".join([text] + lines)
    ka.say(text, "bus")
    if res["status"] == "no_path":
        if pya.MessageBox.question(
                title, text + "\n\nNo path for the bus. Route its nets one at a time instead, as Route Selected "
                "Nets does, without shields? The result is not a bus: no shield lines, no length matching, "
                "and their order across is not kept.",
                pya.MessageBox.Yes | pya.MessageBox.No) == pya.MessageBox.Yes:
            view.transaction(f"route {', '.join(b['nets'])} (not as a bus)")
            try:
                result = route_nets(layout, cell, layers_json, b["nets"], router_bin, pj if store else None,
                                    cv.filename() or None)
            finally:
                view.commit()
            for line in ka.result_lines(result):
                ka.say(line)
            summary, nets_ok = route_summary(result)
            summary = f"Not a bus: {', '.join(b['nets'])} routed one at a time, without shields. {summary}"
            ka.say(summary, "bus")
            if store:
                # the stored bus would be refused at every later Route All Nets: its nets are whole now
                if pya.MessageBox.question(
                        title, summary + f"\n\nBus {name} is still stored in the placement, so every later "
                        "Route All Nets will report it (refused: its nets are whole now). Remove it from the "
                        "placement?", pya.MessageBox.Yes | pya.MessageBox.No) == pya.MessageBox.Yes:
                    remove_flat_bus(pj, name)
                    text = f"bus {name} removed from the placement"
                    ka.say(text, "bus")
                    app.main_window().message(text, 8000)
                else:
                    text = (f"Bus {name} stays stored in the placement; later Route All Nets runs will report it "
                            "(refused while its nets are whole).")
                    ka.say(text, "bus")
                    pya.MessageBox.info(title, text, pya.MessageBox.Ok)
            else:
                (pya.MessageBox.info if nets_ok else pya.MessageBox.warning)(title, summary, pya.MessageBox.Ok)
    elif ok:
        pya.MessageBox.info(title, text, pya.MessageBox.Ok)
    else:
        pya.MessageBox.warning(title, text, pya.MessageBox.Ok)
    dock = getattr(app, "_arjita_net_dock", None)
    if dock is not None and dock.isVisible():
        app._arjita_net_panel.refresh()
    return res


GUIDE = f"{ka.WAYPOINT_LAYER[0]}/{ka.WAYPOINT_LAYER[1]}"
CORRIDOR_POLL_MS = 200


def corridor_keys(layout, cell):
    """The geometry (a string each) of every path on the guide layer
    (ka.WAYPOINT_LAYER) of `cell`: what is there before the designer draws."""
    idx = layout.find_layer(*ka.WAYPOINT_LAYER)
    return set() if idx is None else {str(s.path) for s in cell.shapes(idx).each() if s.is_path()}


def drawn_corridors(layout, cell, seen):
    """The free paths on the guide layer of `cell` that `seen` (corridor_keys,
    taken earlier) lacks: what was drawn since, in drawing order. A path drawn
    exactly over one of `seen` is not told apart from it."""
    idx = layout.find_layer(*ka.WAYPOINT_LAYER)
    if idx is None:
        return []
    return [s for s in cell.shapes(idx).each()
            if s.is_path() and s.property(ka.PROP_ORIGIN) is None and str(s.path) not in seen]


def corridor_net(selected):
    """(net, problem) for Create Corridor: the one net selected in the Nets
    panel, None for a free corridor when none is; several are a problem."""
    if len(selected) > 1:
        return None, (f"{len(selected)} nets are selected in the Nets panel ({', '.join(selected)}). "
                      "A corridor is drawn for one net: select that one, or none for a free corridor "
                      "that the nearest net takes.")
    return (selected[0] if selected else None), None


def claim_corridor(layout, cell, shapes, net):
    """Create Corridor's last step, on the paths just drawn (drawn_corridors):
    the last of them becomes the corridor of `net` (ka.tag_corridor); with
    `net` None they stay free. ({"net", "paths", "retired"}, the message)."""
    res = {"net": net, "paths": len(shapes), "retired": False}
    if net is None:
        return res, ("Free corridor drawn (no net was selected in the Nets panel): the nearest broken "
                     "net without a corridor of its own routes along it.")
    res["retired"] = ka.tag_corridor(layout, cell, shapes[-1], net) is not None
    text = f"Corridor drawn for {net}: {net} routes along it, and no other net does."
    if res["retired"]:
        text += (f" The earlier corridor of {net} is retired (tagged {ka.OLD_NET_PREFIX}{net}, it steers "
                 f"nothing -- delete it from layer {GUIDE} when it is no longer wanted).")
    if len(shapes) > 1:
        text += f" The {len(shapes) - 1} other new path(s) stay free."
    return res, text


def _guide_entry(view, cv_index, idx):
    """The layer list's entry (an iterator) of layer index `idx` in cellview
    `cv_index`, None when it has none."""
    it = view.begin_layers()
    while not it.at_end():
        node = it.current()
        if not node.has_children() and node.cellview() == cv_index and node.layer_index() == idx:
            return it
        it.next()
    return None


def gui_create_corridor(title="Create Corridor"):
    """Start drawing a corridor in KLayout's current view: the guide layer is
    made the current one (created, listed and shown when it was not) and the
    path tool started. The path the designer then draws becomes the corridor
    of the net selected in the Nets panel when this was run -- a free corridor
    when none was -- and the tool goes back to Select (_corridor_tick).
    Returns the net, None for a free corridor or when nothing was started."""
    import pya  # only inside KLayout; the rest of the module is headless
    app = pya.Application.instance()
    view = pya.LayoutView.current()
    cv = view.active_cellview() if view is not None else None
    dock = getattr(app, "_arjita_net_dock", None)
    selected = list(app._arjita_net_panel.selected()) if dock is not None and dock.isVisible() else []
    net, problem = corridor_net(selected)
    if cv is None or not cv.is_valid():
        problem = "No layout is open."
    elif not app.is_editable():
        problem = ("The layout is open in viewer (read-only) mode; switch to editor mode "
                   "(the toolbar's left button, or start klayout with -e).")
    if problem:
        ka.say(problem)
        pya.MessageBox.warning(title, problem, pya.MessageBox.Ok)
        return None
    layout, cell = cv.layout(), cv.cell
    idx = layout.layer(*ka.WAYPOINT_LAYER)
    entry = _guide_entry(view, cv.index(), idx)
    if entry is None:
        view.add_missing_layers()
        entry = _guide_entry(view, cv.index(), idx)
    if entry is None:
        problem = f"Layer {GUIDE} could not be added to the layer list."
        ka.say(problem)
        pya.MessageBox.warning(title, problem, pya.MessageBox.Ok)
        return None
    if not entry.current().visible:
        entry.current().visible = True
    view.current_layer = entry
    view.switch_mode("path")
    old = getattr(app, "_arjita_corridor_timer", None)
    if old is not None:
        old.stop()
    app._arjita_corridor_watch = {"view": view, "cv": cv.index(), "cell": cell.cell_index(), "layer": idx,
                                  "net": net, "seen": corridor_keys(layout, cell)}
    # a timer of its own each time: this module is loaded anew on every run
    timer = pya.QTimer(app.main_window())
    timer.timeout(_corridor_tick)
    app._arjita_corridor_timer = timer
    timer.start(CORRIDOR_POLL_MS)
    text = ((f"Draw the corridor of {net}" if net else
             "No net is selected in the Nets panel: draw a free corridor (the nearest net takes it)")
            + f" on layer {GUIDE} -- click its points, double-click the last.")
    ka.say(text)
    app.main_window().message(text, 15000)
    return net


def _corridor_drawn(pya, watch):
    """One look at what Create Corridor waits for: False while the designer may
    still draw; True once the watch is over -- a path was drawn (claimed here,
    as one undo step, and the tool set back to Select), or the designer left
    the path tool, the guide layer, the cell or the view."""
    view = watch["view"]
    if view._destroyed() or view.mode_name() != "path":
        return True
    cv = view.cellview(watch["cv"])
    current = view.current_layer
    if (not cv.is_valid() or cv.cell is None or cv.cell.cell_index() != watch["cell"]
            or current.is_null() or current.current().layer_index() != watch["layer"]):
        return True
    shapes = drawn_corridors(cv.layout(), cv.cell, watch["seen"])
    if not shapes:
        return False
    net = watch["net"]
    if net is not None:
        view.transaction(f"corridor of {net}")
    try:
        _res, text = claim_corridor(cv.layout(), cv.cell, shapes, net)
    finally:
        if net is not None:
            view.commit()
    view.switch_mode("select")
    ka.say(text)
    pya.Application.instance().main_window().message(text, 10000)
    return True


def _corridor_tick():
    """gui_create_corridor's timer: stops itself when the watch is over, or failed."""
    import pya
    app = pya.Application.instance()
    watch = getattr(app, "_arjita_corridor_watch", None)
    try:
        over = watch is None or _corridor_drawn(pya, watch)
    except Exception as e:      # a timer must not raise into Qt
        ka.say(f"Create Corridor stopped: {type(e).__name__}: {e}")
        over = True
    if over:
        app._arjita_corridor_watch = None
        timer = getattr(app, "_arjita_corridor_timer", None)
        if timer is not None:
            timer.stop()


def run_macro(path):
    """Run the KLayout Python macro at `path` (.lym) in a namespace of its
    own, as if run from its menu: pya.Macro.run would run it in the caller's
    globals, where its top-level names (_warn, ROUTER_MODULES, res, ...)
    replace the caller's."""
    import pya
    code = pya.Macro(path).text
    exec(compile(code, path, "exec"), {"__file__": path, "__name__": "__arjita_macro__",
                                      "__builtins__": __builtins__})
