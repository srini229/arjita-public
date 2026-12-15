#!/usr/bin/env python3
"""Route Hierarchy: a hierarchical layout (the xschem flow's hier_place
result, built live by the KLayout link) routed bottom-up, every cell once.

Route All Nets finds a net by its labels through the whole hierarchy below
one cell. In a hierarchy that is wrong twice over: every instance of a cell
carries the same internal labels (net1, DE, ...), so routing from above would
join them, and the upper levels' nets (DE3, D0, ...) exist only in the
netlist. Here each upper cell is routed in a scratch view: its subtree
flattened, every label renamed to what it is in that cell -- a port label
becomes the net its instance's pin meets in the parent, any other label a
unique <inst>/.../<label> that joins nothing -- and only the new wiring is
copied back into the cell. Leaf cells route as flat designs do.

    klayout_hier_route.py <layout.gds> <placement.json> <netlist.sp> <out.gds>
"""
import json
import os
import sys
import tempfile
import time

import klayout.db as db

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import klayout_autocomplete as ka  # noqa: E402
import klayout_bus as kb  # noqa: E402
import klayout_bus_route as kbr  # noqa: E402
import klayout_bus_split as ks  # noqa: E402
import klayout_pwr_grid as kpg  # noqa: E402
import klayout_trunk as kt  # noqa: E402

SEP = "/"


def parse_netlist(sp_path):
    """{subckt: {"ports": [...], "insts": {name: (cell, [net per port])}}} for
    every .subckt; device lines (no subckt of that name) are not instances."""
    lines, cur = [], None
    for raw in open(sp_path, encoding="utf-8", errors="replace"):
        line = raw.rstrip("\n")
        if line.startswith("+") and lines:
            lines[-1] += " " + line[1:]
        elif line.strip() and not line.lstrip().startswith("*"):
            lines.append(line)
    out, body = {}, {}
    for line in lines:
        t = line.split()
        if t[0].lower() == ".subckt":
            cur = t[1]
            out[cur] = {"ports": [p for p in t[2:] if "=" not in p], "insts": {}}
            body[cur] = []
        elif t[0].lower() == ".ends":
            cur = None
        elif cur and t[0][0] in "Xx":
            body[cur].append([x for x in t if "=" not in x])
    for name, rows in body.items():
        for t in rows:
            if t[-1] in out:
                out[name]["insts"][t[0]] = (t[-1], t[1:-1])
    return out


def cell_order(hierarchy):
    """The hierarchy's cells, children before parents, each once."""
    cells, order = hierarchy["cells"], []

    def visit(n):
        if n in order:
            return
        for i in cells[n].get("insts", ()):
            visit(i["cell"])
        order.append(n)
    visit(hierarchy["top"])
    return order


def rename(netlist, cell, chain, label):
    """What `label` is in `cell`, for a label of the block at the end of
    `chain` ([(inst, block), ...] from `cell` down): walking up, a port of the
    block becomes the net its instance's pin connects to; anything else is
    <inst>/.../<label>, a name no net of `cell` has."""
    name = label
    for depth in range(len(chain) - 1, -1, -1):
        inst, block = chain[depth]
        ports = netlist[block]["ports"]
        if name not in ports:
            return SEP.join([i for i, _b in chain[:depth + 1]] + [name])
        parent = cell if depth == 0 else chain[depth - 1][1]
        _c, nets = netlist[parent]["insts"][inst]
        name = nets[ports.index(name)]
    return name


def _inst_names(hierarchy):
    """{(parent, child cell, x, y): instance name} from the hierarchy's insts."""
    out = {}
    for parent, c in hierarchy["cells"].items():
        for i in c.get("insts", ()):
            out[(parent, i["cell"], int(i["x"]), int(i["y"]))] = i["name"]
    return out


def _label_layers(layout, labels):
    return [(lname, spec, layout.find_layer(*spec)) for lname, spec in ka._label_specs(labels)
            if layout.find_layer(*spec) is not None]


def renamed_labels(layout, cell, netlist, hierarchy, labels):
    """[(layer spec, new text, x, y)] for every label in `cell`'s subtree,
    renamed into `cell` (see rename); world coordinates of `cell`."""
    blocks = set(hierarchy["cells"])
    names = _inst_names(hierarchy)
    out = []
    for _lname, spec, idx in _label_layers(layout, labels):
        it = db.RecursiveShapeIterator(layout, cell, idx)
        while not it.at_end():
            s = it.shape()
            if s.is_text():
                chain, parent = [], cell.name
                for el in it.path():
                    child = layout.cell(el.inst().cell_index).name
                    if parent not in blocks or child not in blocks:
                        break
                    d = el.inst().trans.disp
                    key = (parent, child, d.x, d.y)
                    if key not in names:
                        raise ValueError(f"{parent}: no instance of {child} at ({d.x}, {d.y}) in the hierarchy")
                    chain.append((names[key], child))
                    parent = child
                p = it.trans() * db.Point(s.text.x, s.text.y)
                out.append((spec, rename(netlist, cell.name, chain, s.text_string), p.x, p.y))
            it.next()
    return out


def scratch_view(layout, cell, texts, labels):
    """(scratch layout, its top): `cell`'s subtree flattened into a child
    cell FLAT, its labels replaced by `texts`; the top itself is empty, so
    whatever is routed into it is new wiring."""
    sl = db.Layout()
    sl.dbu = layout.dbu
    flat = sl.create_cell("FLAT")
    flat.copy_tree(cell)
    flat.flatten(True)
    for _lname, spec, _idx in _label_layers(layout, labels):
        li = sl.find_layer(*spec)
        if li is not None:
            for s in [s for s in flat.shapes(li).each() if s.is_text()]:
                flat.shapes(li).erase(s)
    for spec, text, x, y in texts:
        flat.shapes(sl.layer(*spec)).insert(db.Text(text, db.Trans(x, y)))
    top = sl.create_cell("SCRATCH_" + cell.name)
    top.insert(db.CellInstArray(flat.cell_index(), db.Trans()))
    return sl, top


def copy_back(scratch, stop, layout, cell):
    """The scratch top's own shapes (the new wiring, net tags kept) into `cell`."""
    n = 0
    for li in scratch.layer_indexes():
        info = scratch.get_info(li)
        dst = cell.shapes(layout.layer(info.layer, info.datatype))
        for s in stop.shapes(li).each():
            new = dst.insert(s)
            net = s.property(ka.ROUTE_NET_PROP)
            if net is not None:
                new.set_property(ka.ROUTE_NET_PROP, net)
            n += 1
    return n


def _point_inside(region):
    """A point inside the first polygon of `region` (a vertex of it shrunk by 1)."""
    for p in region.merged().each():
        inner = db.Region(p).sized(-1)
        for q in inner.each():
            return next(q.each_point_hull())
        return next(p.each_point_hull())
    return None


def label_ports(layout, cell, scratch, stop, netlist, layers_json):
    """A label for each of `cell`'s ports, so LVS names the pins: on the port
    net's topmost metal in the scratch view, at the centre of its largest
    rectangle -- and a copy of that rectangle in `cell` itself, under the
    label (tagged with the net, origin "port"). Magic attaches a label only to
    metal of its own cell when it extracts a hierarchy: a port whose metal is
    all in a child (the DAC's BIAS2, on the array's grid) was left floating."""
    metals, labels, vias, _d, _w = ka.load_layers(layers_json)
    spec_of = {}
    for lname, spec in ka._label_specs(labels):
        spec_of.setdefault(lname, spec)
    order = list(metals)
    added = []
    for port in netlist[cell.name]["ports"]:
        islands, _ = ka.net_islands(scratch, stop, metals, labels, vias, port)
        if not islands:
            continue
        isl = islands[0]
        for lname in reversed(order):
            if lname in isl and lname in spec_of and not isl[lname].is_empty():
                rects = [p.bbox() for p in isl[lname].merged().decompose_trapezoids_to_region().each()]
                box = max(rects, key=lambda b: b.area())
                c = box.center()
                cell.shapes(layout.layer(*spec_of[lname])).insert(db.Text(port, db.Trans(c.x, c.y)))
                pin = cell.shapes(layout.layer(*metals[lname])).insert(box)
                pin.set_property(ka.ROUTE_NET_PROP, port)
                pin.set_property(ka.PROP_ORIGIN, "port")
                added.append(port)
                break
    return added


def outside_pins(layout, name, netlist, hierarchy, labels, ports):
    """{port: [(x, y)]}: for each of `ports` of cell `name`, the labels of the
    net it meets in its parent that lie outside the instance -- the pins the
    parent will join to it -- in `name`'s coordinates. Only for a cell placed
    once, in one parent; else {}."""
    uses = [(p, i) for p, c in hierarchy["cells"].items() for i in c.get("insts", ()) if i["cell"] == name]
    if len(uses) != 1:
        return {}
    parent, inst = uses[0]
    pcell = layout.cell(parent)
    child = layout.cell(name)
    if pcell is None or child is None:
        return {}
    pos = [i for i in pcell.each_inst() if i.cell_index == child.cell_index()
           and (i.trans.disp.x, i.trans.disp.y) == (int(inst["x"]), int(inst["y"]))]
    if len(pos) != 1:
        return {}
    box, back = pos[0].bbox(), pos[0].trans.inverted()
    _c, nets = netlist[parent]["insts"][inst["name"]]
    plist = netlist[name]["ports"]
    want = {nets[plist.index(p)]: p for p in ports if p in plist}
    out = {}
    for _spec, text, x, y in renamed_labels(layout, pcell, netlist, hierarchy, labels):
        if text in want and not box.contains(db.Point(x, y)):
            q = back * db.Point(x, y)
            out.setdefault(want[text], []).append((q.x, q.y))
    return out


def net_contacts(layout, cell):
    """[(layer, net, net)] where wiring of two different nets in `cell`'s own
    shapes touches on one metal -- a short the router or a fill drew."""
    regs = {}
    for li in layout.layer_indexes():
        info = layout.get_info(li)
        for sh in cell.shapes(li).each():
            n = sh.property(ka.ROUTE_NET_PROP)
            if n and not sh.is_text():
                regs.setdefault((info.layer, info.datatype), {}).setdefault(n, db.Region()).insert(sh.polygon)
    out = []
    for (lay, dt), nets in regs.items():
        names = sorted(nets)
        merged = {n: nets[n].merged() for n in names}
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                if merged[a].interacting(merged[b]).count():
                    out.append((f"{lay}/{dt}", a, b))
    return out


def joined_labels(layout, cell, layers_json):
    """[sorted labels] of every conductor of `cell`'s view that carries two
    different labels -- two nets joined, through any layer or via. In a
    scratch view a renamed internal label (<inst>/.../<net>) joined to
    anything is a short too."""
    metals, labels, vias, _d, _w = ka.load_layers(layers_json)
    cond = ka.conductor_index(layout, cell, metals, vias)
    by_root = {}
    for lname, spec in ka._label_specs(labels):
        for (t, x, y) in ka.all_label_hits(layout, cell, spec):
            for r in (cond.at(x, y, lname) or cond.at(x, y)[:1]):
                by_root.setdefault(r, set()).add(t)
    return [sorted(v) for v in by_root.values() if len(v) > 1]


def floorplan_hints(floorplan, log=None):
    """(grid, obstacle_closing) for route_hierarchy from a hierarchy's
    floorplan.json (hier_place's): per cell, "route_grid": [nets] or
    {"nets": [...], "layers": [bottom, top]}, "route_shield": {net: quiet net}
    (a schematic's shield= on a net's label) and "route_merge": um. A shield
    works only on a grid net with a grid quiet net; any other is named to `log`
    and left out."""
    grid, closing = {}, {}
    for cell, spec in (floorplan or {}).items():
        if not isinstance(spec, dict):
            continue
        if spec.get("route_grid"):
            g = spec["route_grid"]
            grid[cell] = g if isinstance(g, dict) else {"nets": list(g)}
            if isinstance(g, dict) and g.get("layers"):
                grid[cell] = dict(g, layers=tuple(g["layers"]))
        shield = spec.get("route_shield") or {}
        nets = set(grid.get(cell, {}).get("nets", ()))
        ok = {n: q for n, q in shield.items() if n in nets and q in nets}
        if ok:
            grid[cell] = dict(grid[cell], shield={**grid[cell].get("shield", {}), **ok})
        bad = sorted(f"{n} (by {q})" for n, q in shield.items() if n not in ok)
        if bad and log:
            log(f"{cell}: not shielded: {', '.join(bad)} -- a shield needs the net and its quiet net "
                f"in the cell's route_grid ({', '.join(sorted(nets)) or 'none'})")
        if spec.get("route_merge"):
            closing[cell] = float(spec["route_merge"])
    return grid, (closing or True)


def floorplan_trunks(floorplan):
    """{cell: {"nets": [...], "side": ...}} for route_hierarchy's `trunk` from a
    hierarchy's floorplan.json: per cell, "route_trunk": [nets] or {"nets": [...],
    "side": "left"|"right"|"bottom"|"top"}."""
    out = {}
    for cell, spec in (floorplan or {}).items():
        t = spec.get("route_trunk") if isinstance(spec, dict) else None
        if t:
            out[cell] = dict(t) if isinstance(t, dict) else {"nets": list(t)}
    return out


def floorplan_buses(floorplan):
    """{cell: [bus]} for route_hierarchy's `bus` from a hierarchy's floorplan.json:
    per cell, "route_bus": a list of buses in their stored JSON form ({"name", "nets",
    "pattern", "width", "space", "layers", "tol", "shield", "room"}; hier_place's
    _route_bus_value) -- klayout_bus.from_json fills what is null or absent."""
    out = {}
    for cell, spec in (floorplan or {}).items():
        b = spec.get("route_bus") if isinstance(spec, dict) else None
        if b:
            out[cell] = [dict(x) for x in b]
    return out


def _held_nets(cell, name):
    """The nets (property 101) of the bus `name`'s drawing in `cell`'s own
    shapes (a cell routed before), its guide path left out; None when there
    is none."""
    layout = cell.layout()
    guide = layout.find_layer(*ka.WAYPOINT_LAYER)
    tag = kb.ORIGIN_PREFIX + name
    nets = {sh.property(ka.ROUTE_NET_PROP) for li in layout.layer_indexes() if li != guide
            for sh in cell.shapes(li).each() if sh.property(ka.PROP_ORIGIN) == tag}
    return nets or None


def remove_bus(cell, name):
    """Remove the bus `name`'s drawing from `cell` (klayout_bus_split.remove)
    and the port wiring label_ports drew on it: each shape of origin "port"
    of one of the drawing's nets touching the drawing's metal on its layer,
    and the untagged label of that net lying on it (same layer number, as an
    ECO rip takes labels). label_ports copies a port net's topmost metal --
    on a bus net, a rectangle of its bus line -- into the cell on each run of
    the top; left behind, the copy is an island of the net that the bus's
    next route counts as an extra station. The next run draws it again. The
    number of shapes removed."""
    layout = cell.layout()
    guide = layout.find_layer(*ka.WAYPOINT_LAYER)
    tag = kb.ORIGIN_PREFIX + name
    drawn, nets = {}, set()
    for li in layout.layer_indexes():
        if li == guide:
            continue
        for sh in cell.shapes(li).each():
            if sh.property(ka.PROP_ORIGIN) == tag:
                nets.add(sh.property(ka.ROUTE_NET_PROP))
                if not sh.is_text():
                    drawn.setdefault(li, db.Region()).insert(sh.polygon)
    count = ks.remove(layout, cell, name)
    gone = {}                                             # (layer number, net) -> [polygon]
    for li, region in drawn.items():
        shapes = cell.shapes(li)
        doomed = [sh for sh in shapes.each() if sh.property(ka.PROP_ORIGIN) == "port" and not sh.is_text()
                  and sh.property(ka.ROUTE_NET_PROP) in nets and not region.interacting(db.Region(sh.polygon)).is_empty()]
        for sh in doomed:
            gone.setdefault((layout.get_info(li).layer, sh.property(ka.ROUTE_NET_PROP)), []).append(sh.polygon)
            shapes.erase(sh)
        count += len(doomed)
    if gone:
        for li in layout.layer_indexes():
            number = layout.get_info(li).layer
            shapes = cell.shapes(li)
            doomed = [sh for sh in shapes.each() if sh.is_text() and sh.property(ka.ROUTE_NET_PROP) is None
                      and sh.property(ka.PROP_ORIGIN) is None
                      and any(p.inside(db.Point(sh.text.x, sh.text.y)) for p in gone.get((number, sh.text_string), ()))]
            for sh in doomed:
                shapes.erase(sh)
            count += len(doomed)
    return count


def held_buses(cell, layers_json, buses, trunk_nets=(), log=print, label=""):
    """{name: {"status": "kept", ...}} for each of `buses` that `cell` already
    holds as asked: its drawing's nets are the bus's nets and, when the
    pattern has a G, its shield net (or the bus's nets alone: hops whose
    shield conductors were all trimmed draw none); every shape of it carries the
    fingerprint of the bus's definition as it is now (klayout_bus_route.
    fingerprint: the nets in order, pattern, width, spacing, layers,
    tolerance, shield and room, defaults filled from `layers_json`); and
    klayout_bus.problems (against the cell's other buses and `trunk_nets`)
    finds nothing. Any other bus held there -- changed in the floorplan (a
    new spacing, the nets in another order, ...), drawn before the
    fingerprint was stored, short of a net on the earlier run, or refused
    now -- is removed from `cell` with the port wiring drawn on it
    (remove_bus) and logged, to be routed again (route_buses; a refused one
    then draws nothing)."""
    layout = cell.layout()
    with open(layers_json) as f:
        js = json.load(f)
    out = {}
    for spec in buses:
        name = str(spec.get("name") or "")
        held = _held_nets(cell, name)
        if held is None:
            continue
        try:
            b = kb.from_json(spec, js)
            bad = kb.problems(b, js, all_buses=[b] + kbr.other_buses(buses, spec, js), trunk_nets=trunk_nets)
            want = set(b.nets) | ({b.shield} if "G" in b.pattern else set())
            fp = None if bad else kbr.fingerprint(spec, js)
        except ValueError as e:
            bad, want, fp = [str(e)], None, None
        drawn = kbr.drawn_fingerprints(cell, name)
        # a drawing with no shield shape (hops whose shield conductors were all trimmed) holds the nets alone
        if not bad and held in (want, set(b.nets)) and drawn == {fp}:
            out[name] = {"status": "kept", "problems": [], "nets": {}}
            continue
        remove_bus(cell, name)
        if bad:
            why = "it is refused now"
        elif held not in (want, set(b.nets)):
            why = f"its nets ({', '.join(sorted(map(str, held)))}) are not the floorplan's ({', '.join(sorted(want))})"
        elif None in drawn:
            why = "it was drawn before its definition was stored with it (a definition changed since cannot be told)"
        else:
            why = "its definition (nets in order, pattern, width, spacing, layers, tolerance, shield or room) " \
                  "changed since it was drawn"
        log(f"route_hierarchy: {label}: bus {name}: the drawing in the cell is removed, {why}; routed again")
    return out


def route_buses(layout, cell, layers_json, buses, router_bin, work_dir, trunk_nets=(), guides_from=None,
                later=(), kept=None, log=print, label="", layout_path=None):
    """Route `buses` (stored JSON forms) in `cell`, one klayout_bus_route.route_bus
    each, in order. Returns ({bus name: its result, without the layout}, the
    nets the buses routed -- each net whose own status is "routed", of a bus
    routed or partial). `kept` (held_buses', run on the real cell first):
    those buses are not routed again. `guides_from`: the real cell, which
    holds the guide paths, when `cell` is a scratch view. A
    refusal (a net also in `trunk_nets`, ...), no path or a partial bus is
    logged with its problems, and a bus outside its tolerance with its match_note; an exception in route_bus (which has put the
    cell back) is logged and gives "status": "failed". The nets of a bus that
    is kept, refused, failed or short of a net are not counted: the cell's
    net pass routes them as ordinary nets. Two buses of one name share one
    entry of the result (both are refused). Every bus is checked against the
    others (a name used twice, a net in two buses: refused). A bus whose
    shield net is in `later` (the cell's supplies, routed after its signals)
    is drawn without its shield ties (route_bus tie_shields=False; "ties":
    "later" in its result): the supply pass joins the lines, and
    count_shield_ties recounts them after it. `layout_path`: the layout's
    file, beside which the router's logs are kept (ka.route_log_dir)."""
    out, done = {}, set()
    for spec in buses:
        name = str(spec.get("name") or "")
        if name in (kept or {}):
            out[name] = kept[name]
            continue
        # the real cell's guide, read with its own layout's layer index
        guide = ka.bus_guide(guides_from.layout(), guides_from, name) if guides_from is not None else None
        wd = tempfile.mkdtemp(prefix=f"bus_{kbr.safe_name(name)}_", dir=work_dir)
        try:
            r = kbr.route_bus(layout, cell, layers_json, spec, router_bin, wd, guide=guide, layout_path=layout_path,
                              trunk_nets=tuple(trunk_nets), room=spec.get("room"), all_buses=buses,
                              tie_shields=_shield_net(spec) not in later)
        except Exception as e:    # route_bus has taken back what it drew; its nets route as ordinary ones
            r = {"status": "failed", "problems": [f"bus {name}: {type(e).__name__}: {e}"], "nets": {}}
        r = {k: v for k, v in r.items() if k != "layout"}
        if _shield_net(spec) in later and r["status"] in ("routed", "partial"):
            r["ties"] = "later"
        out[name] = r
        routed = {n for n, nr in r.get("nets", {}).items() if nr.get("status") == "routed"} \
            if r["status"] in ("routed", "partial") else set()
        done |= routed
        left = [str(n) for n in spec.get("nets") or () if n not in routed]
        if r["status"] != "routed":
            log(f"route_hierarchy: {label}: bus {name} {r['status']}"
                + (f": {'; '.join(r['problems'])}" if r.get("problems") else "")
                + (f" -- {', '.join(left)} route as ordinary nets" if left else ""))
        if r.get("within_tol") is False:
            log(f"route_hierarchy: {label}: bus {name}: outside its tolerance: "
                + (r.get("match_note") or f"mismatch {r.get('mismatch_um')} um"))
    return out, done


def _shield_net(spec):
    return spec.get("shield") or kb.DEFAULT_SHIELD


def count_shield_ties(layout, cell, layers_json, buses, results, log=print, label=""):
    """After the cell's supply pass: for each bus drawn with its ties left to
    it ("ties": "later" in `results`, route_buses'), count the shield lines
    joined to the net (klayout_bus_route.shield_ties) into its "shields"; an
    untied line is a problem of the bus (a routed bus becomes partial) and is
    logged."""
    for spec in buses:
        r = results.get(str(spec.get("name") or ""))
        if not r or r.get("ties") != "later":
            continue
        counts, short = kbr.shield_ties(layout, cell, layers_json, spec)
        r["shields"] = dict(r.get("shields") or {}, **counts)
        r["ties"] = "supply pass"
        if short:
            r["problems"] = list(r.get("problems") or []) + short
            r["status"] = "partial"
            log(f"route_hierarchy: {label}: {'; '.join(short)}")


def floorplan_margins(floorplan):
    """{cell: um}: how far outside its own box a leaf's wiring may go, from floorplan.json's
    "route_margin"; a "style": "stdcell" cell defaults to 0 (its neighbours sit right
    beside it, and its rows leave room inside)."""
    out = {}
    for cell, spec in (floorplan or {}).items():
        if not isinstance(spec, dict):
            continue
        if "route_margin" in spec:
            out[cell] = float(spec["route_margin"])
        elif spec.get("style") == "stdcell":
            out[cell] = 0.0
    return out


def placement_floorplan(data, placement_json, path=None):
    """The hierarchy's floorplan for the routing hints: `path` if given, else the one the
    placement carries (hier_place: floorplan.json with the cells' schematic properties
    over it), else the floorplan.json beside the schematic (find_floorplan); {} if none."""
    if path:
        return json.load(open(path))
    if isinstance(data.get("floorplan"), dict):
        return data["floorplan"]
    fp = find_floorplan(placement_json, data["hierarchy"]["top"])
    return json.load(open(fp)) if fp else {}


def find_floorplan(placement_json, top):
    """The floorplan.json of the schematic the placement came from (its work
    folder's parent): <top>.floorplan.json, else floorplan.json; None."""
    sch = os.path.dirname(os.path.dirname(os.path.abspath(placement_json)))
    for f in (os.path.join(sch, f"{top}.floorplan.json"), os.path.join(sch, "floorplan.json")):
        if os.path.isfile(f):
            return f
    return None


def route_hierarchy(layout, top, netlist, hierarchy, layers_json, router_bin, work_dir,
                    leaf_symmetry=None, obstacle_closing=True, rsmt=True, grid=None, upper_top_layer=None,
                    margin=None, trunk=None, bus=None, verbose=None, log=print):
    """Route `top`'s hierarchy bottom-up. Returns {cell: {net: result}} (the
    results of complete_nets_on_layout, with "open" and "seconds" added).
    `grid` ({cell: [nets]} or {cell: {"nets": [...], "layers": (bottom, top)}}):
    in those upper cells the other nets route first, then a grid for those nets
    (supplies, and nets that reach every unit of an array, such as biases) is
    drawn around that wiring (klayout_pwr_grid; default layers: the top two
    signal metals), then they route -- each pin tapped to the grid -- as
    ALIGN's flow and pwr_flow.py order it. The dict may add "shield" ({net:
    quiet net}, both grid nets): a strap of the quiet net (VSS) on each side of
    each of the net's straps, so nothing routes beside a slow node such as a
    current-mirror bias; such a grid is drawn before the other nets route. A
    cell that already has a grid (routed before) gets none again. `obstacle_closing`: True
    (lossless), False, a merge distance in um, or {cell: one of those}
    (default True per cell) -- a merge for a cell whose long nets cross dense
    children (the DAC's top). `upper_top_layer` (e.g. "M5"):
    upper cells may route up to that metal, above the layers.json's top signal
    layer (sky130: M4) -- long connections across an array of leaf cells. `margin` ({cell: um}):
    how far outside its box a leaf's wiring may go (default the router's 5 um).
    `trunk` ({cell: [nets]} or {cell: {"nets": [...], "side": ..., "metal": ...}}):
    in those upper cells a trunk per net is drawn before the nets route
    (klayout_trunk: along the side facing the parent's other pins of the net),
    and each pin is tapped to it. `bus` ({cell: [bus]}, the stored JSON forms of
    floorplan_buses): in those cells the buses are routed (route_buses:
    klayout_bus_route.route_bus each) after the trunks and before the other
    nets, which then leave out every net a bus routed; a bus net that is also
    a trunk net, or in two buses, is refused and logged. A bus whose shield
    net is one of the cell's grid nets gets its shield lines tied by the
    supply pass, not its own (route_buses). A bus the cell already holds
    keeps its drawing when it is as the floorplan asks, else the drawing is
    removed and the bus routed again (held_buses). In upper cells the buses take
    upper_json, so with `upper_top_layer` their default layers (the two
    below the top signal metal) move up with it. res[cell]["bus"] = {name:
    route_bus's result}."""
    _m, labels, _v, _d, _w = ka.load_layers(layers_json)
    leaf_symmetry = leaf_symmetry or {}
    upper_json = layers_json
    if upper_top_layer:
        js = json.load(open(layers_json))
        js.setdefault("design_info", {})["top_signal_routing_layer"] = upper_top_layer
        upper_json = os.path.join(work_dir, f"layers_upper_{upper_top_layer}.json")
        json.dump(js, open(upper_json, "w"))
    out = {}
    for name in cell_order(hierarchy):
        cell = top if name == hierarchy["top"] else layout.cell(name)
        if cell is None:
            raise ValueError(f"no cell {name} in the layout")
        t0 = time.perf_counter()
        wd = tempfile.mkdtemp(prefix=f"hier_{name}_", dir=work_dir)
        buses = (bus or {}).get(name) or []
        tspec = (trunk or {}).get(name)
        tspec = tspec if isinstance(tspec, dict) or not tspec else {"nets": list(tspec)}
        bres, bnets = None, set()
        if "placement" in hierarchy["cells"][name]:
            nets = ka.all_net_names(layout, cell, labels)
            if buses:
                kept = held_buses(cell, layers_json, buses, log=log, label=name)
                bres, bnets = route_buses(layout, cell, layers_json, buses, router_bin, wd, kept=kept, log=log,
                                          label=name)
            rest = [n for n in nets if n not in bnets]
            res = ka.complete_nets_on_layout(layout, cell, layers_json, rest, router_bin, wd, rsmt=rsmt,
                                             show_corridor=False, symmetric_nets=leaf_symmetry.get(name),
                                             verbose=verbose, margin_um=(margin or {}).get(name, 5.0))
            n_copied = None
            joined = joined_labels(layout, cell, layers_json)
        else:
            # a bus held in the cell that is no longer as asked goes before the scratch view is made
            kept = held_buses(cell, upper_json, buses, trunk_nets=(tspec or {}).get("nets", ()), log=log,
                              label=name) if buses else {}
            texts = renamed_labels(layout, cell, netlist, hierarchy, labels)
            own = set(netlist[name]["ports"]) | {n for _c, ns in netlist[name]["insts"].values() for n in ns}
            nets = sorted({t for _s, t, _x, _y in texts if SEP not in t and t in own})
            sl, stop = scratch_view(layout, cell, texts, labels)
            spec = (grid or {}).get(name, ())
            spec = spec if isinstance(spec, dict) else {"nets": list(spec)}
            supplies = [n for n in spec.get("nets", ()) if n in nets]
            g_bottom, g_top = (spec.get("layers") or (None, None))
            first = [n for n in nets if n not in supplies]
            tplan = None
            if tspec and not kt.has_trunks(cell):
                tnets = [n for n in tspec["nets"] if n in nets]
                pin = set(netlist[name]["ports"]) if name == hierarchy["top"] else set()
                tplan = kt.build_trunks(sl, stop, upper_json, {n: [(x, y) for _s, t, x, y in texts if t == n]
                                                               for n in tnets},
                                        outside_pins(layout, name, netlist, hierarchy, labels, tnets),
                                        side=tspec.get("side"), metal=tspec.get("metal"),
                                        label_kind=lambda n: "Label" if n in pin else "Net")
            shield = {n: q for n, q in (spec.get("shield") or {}).items() if n in supplies and q in supplies}
            gpin = set(netlist[name]["ports"]) if name == hierarchy["top"] else set()

            def draw_grid():
                return kpg.build_grid(sl, stop, upper_json, supplies, bottom=g_bottom, top=g_top, shield=shield,
                                      label_kind=lambda n: "Label" if n in gpin else "Net")
            # a cell routed before keeps its grid; a shielded grid goes in before the signals, which
            # would otherwise take the tracks beside its straps (where the carve then drops the shields)
            gplan = draw_grid() if supplies and shield and not kpg.has_grid(cell) else None
            if buses:
                # after the trunks (a net in both is refused) and a shielded grid, before the other nets
                bres, bnets = route_buses(sl, stop, upper_json, buses, router_bin, wd,
                                          trunk_nets=(tspec or {}).get("nets", ()), guides_from=cell,
                                          later=supplies, kept=kept, log=log, label=name)
                first = [n for n in first if n not in bnets]
            closing = obstacle_closing.get(name, True) if isinstance(obstacle_closing, dict) else obstacle_closing
            res = ka.complete_nets_on_layout(sl, stop, upper_json, first, router_bin, wd, rsmt=rsmt,
                                             show_corridor=False, obstacle_closing=closing,
                                             verbose=verbose) if first else {}
            if tplan:
                res["trunk"] = {k: tplan[k] for k in ("side", "metal", "width", "length_um", "skipped")}
            if supplies:
                if gplan is None and not kpg.has_grid(cell):
                    gplan = draw_grid()
                if gplan:
                    res["grid"] = {"layers": gplan["layers"], "shapes": gplan["added"],
                                   "trimmed": gplan["trimmed"], "dropped": gplan["dropped"],
                                   "shields": gplan["shields"], "shield_cover": gplan["shield_cover"]}
                wd2 = tempfile.mkdtemp(prefix=f"hier_{name}_pwr_", dir=work_dir)
                more = ka.complete_nets_on_layout(sl, stop, upper_json, supplies, router_bin, wd2, rsmt=rsmt,
                                                  show_corridor=False, obstacle_closing=closing,
                                                  verbose=verbose)
                res.update({k: v for k, v in more.items() if k in supplies})
                if bres:
                    count_shield_ties(sl, stop, upper_json, buses, bres, log=log, label=name)
            joined = joined_labels(sl, stop, upper_json)
            n_copied = copy_back(sl, stop, layout, cell)
            if name == hierarchy["top"]:
                res["port_labels"] = label_ports(layout, cell, sl, stop, netlist, layers_json)
        res = {k: v for k, v in res.items() if k not in ("layout", "log")}
        if bres is not None:
            res["bus"] = bres
        res["open"] = sorted(n for n, r in res.items()
                             if isinstance(r, dict) and r.get("status") in ("still_broken", "route_failed", "not_found"))
        res["shorts"] = net_contacts(layout, cell) + [("joined",) + tuple(j) for j in joined]
        res["seconds"] = round(time.perf_counter() - t0, 2)
        res["shapes_copied"] = n_copied
        out[name] = res
        log(f"route_hierarchy: {name}: {len(nets)} nets, open {res['open']}, {res['seconds']} s"
            + (f", SHORTS {res['shorts']}" if res["shorts"] else ""))
    return out


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("gds")
    ap.add_argument("placement_json", help="the hierarchical placement (its 'hierarchy' block)")
    ap.add_argument("netlist")
    ap.add_argument("out")
    ap.add_argument("--layers", default=os.environ.get("HANAN_LAYERS_JSON"))
    ap.add_argument("--router", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hanan_router"))
    ap.add_argument("--no-closing", action="store_true", help="route upper cells against the exact obstacles only")
    ap.add_argument("--merge", action="append", default=[], metavar="CELL:UM",
                    help="that cell's first pass with dense obstacles merged over UM um (kept off pins), "
                         "then exact for what it leaves open; repeatable")
    ap.add_argument("--no-rsmt", action="store_true")
    ap.add_argument("--floorplan", default=None, metavar="JSON",
                    help="per-cell routing hints (route_grid, route_merge, route_trunk, route_bus); "
                         "default: the floorplan.json beside the schematic the placement came from")
    ap.add_argument("--upper-top", default=None, metavar="METAL",
                    help="upper cells route up to this metal (e.g. M5), above layers.json's top signal layer")
    ap.add_argument("--grid", action="append", default=[], metavar="CELL:NET,NET[@BOTTOM-TOP]",
                    help="a grid for these nets in that cell, before they route; layers e.g. @M4-M5 "
                         "(default: the top two signal metals); repeatable")
    a = ap.parse_args(argv)
    data = json.load(open(a.placement_json))
    ly = db.Layout()
    ly.read(a.gds)
    top = ly.cell(data["hierarchy"]["top"]) or ly.top_cell()
    base = os.path.dirname(os.path.abspath(a.placement_json))
    sym = {}
    for name, c in data["hierarchy"]["cells"].items():
        if "placement" in c:
            p = c["placement"] if os.path.isabs(c["placement"]) else os.path.join(base, c["placement"])
            sym[name] = [tuple(x[:2]) for x in ka.symmetric_nets_from_placement(p)]
    fjs = placement_floorplan(data, a.placement_json, a.floorplan)
    fgrid, fclosing = floorplan_hints(fjs, log=lambda m: print(m, file=sys.stderr))
    with tempfile.TemporaryDirectory() as wd:
        res = route_hierarchy(ly, top, parse_netlist(a.netlist), data["hierarchy"], a.layers, a.router, wd,
                              leaf_symmetry=sym, upper_top_layer=a.upper_top, margin=floorplan_margins(fjs),
                              obstacle_closing=(False if a.no_closing else
                                                {c: float(u) for c, u in (m.split(":") for m in a.merge)} or fclosing), rsmt=not a.no_rsmt,
                              grid={c: {"nets": n.split("@")[0].split(","),
                                        "layers": tuple(n.split("@")[1].split("-")) if "@" in n else None}
                                    for c, n in (g.split(":", 1) for g in a.grid)} or fgrid,
                              trunk=floorplan_trunks(fjs), bus=floorplan_buses(fjs))
    ly.write(a.out)
    print(json.dumps({c: {"open": r["open"], "shorts": r["shorts"], "seconds": r["seconds"]} for c, r in res.items()}))
    return 1 if any(r["open"] or r["shorts"] for r in res.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
