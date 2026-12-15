#!/usr/bin/env python3
"""Hierarchical placement: leaf cells (sub-circuits of transistors only) are
placed by xschem_place, each with the symmetry/interleave properties of its
own schematic; composite cells (sub-circuits of sub-circuit instances) are
tiled from a floorplan spec; the result is one hierarchical GDS, each
sub-circuit a cell, instanced where the netlist instances it.

    python3 -m bench.circuits.hier_place <netlist.sp> <top> <floorplan.json> <workdir> [--sch-dir DIR]

Floorplan spec, per leaf (optional; xschem_place's own defaults otherwise):
    {"<leaf>": {"placer": "pythonic-cpsat" | "analytical" | ..., "aspect": [lo, hi],
                "cell_choice": "search" | "continuous" | "continuous+search"}}
per composite sub-circuit (default: a row, netlist order):
    {"<subckt>": {"tile": "row" | "column", "order": [instances], "gap": um}}
    {"<subckt>": {"columns": [[inst, ...], ...], "gap": um}}
"row" puts the instances left to right, "column" bottom to top; "columns"
lists columns left to right, each bottom to top, left-aligned. Regular
structures are tiled, not placed -- what ALIGN's AlignInOrder did for the
6-bit DAC's rows and array.
"""
import argparse
import json
import logging
import math
import pathlib
import re
import sys

import klayout.db as db

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from bench.circuits import xschem_place as xp  # noqa: E402
from bench.circuits.circuit_classes import k_props  # noqa: E402
from bench.circuits.sp2sch import parse_text  # noqa: E402

log = logging.getLogger(__name__)

SIDECAR_KEYS = ("symm", "interleave")          # per-instance properties the leaves' placement reads


def schematic_props(sch_path, key):
    """{netlist instance name: value} of property `key` in an xschem
    schematic (netlist name = spiceprefix + name; sky130_fd_pr symbols'
    spiceprefix is X)."""
    text = pathlib.Path(sch_path).read_text()
    out = {}
    for m in re.finditer(r"^C \{([^}]*)\} \S+ \S+ \S+ \S+ \{", text, re.M):
        depth, i = 1, m.end()
        while depth and i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        props = dict(re.findall(r'(\w+)=("[^"]*"|\S+)', text[m.end():i - 1]))
        if key not in props or "name" not in props:
            continue
        prefix = props.get("spiceprefix", "X" if m.group(1).startswith("sky130_fd_pr/") else "")
        out[prefix + props["name"]] = props[key].strip('"')
    return out


def _blocks(text):
    """{subckt name: its .subckt ... .ends text}"""
    out, cur, name = {}, None, None
    for line in text.splitlines():
        t = line.split()
        if t and t[0].lower() == ".subckt":
            name, cur = t[1], [line]
        elif cur is not None:
            cur.append(line)
            if t and t[0].lower() == ".ends":
                out[name] = "\n".join(cur) + "\n"
                cur = None
    return out


def top_subckt(subckts):
    """The sub-circuit no other one instances (the first, if several)."""
    used = {i["ref"] for sc in subckts.values() for i in sc["insts"]}
    return next(n for n in subckts if n not in used)


def hierarchical_top(netlist):
    """The netlist's top sub-circuit if it instances other sub-circuits of
    the netlist (a hierarchical schematic), else None."""
    subckts = parse_text(pathlib.Path(netlist).read_text())
    if not subckts:
        return None
    top = top_subckt(subckts)
    return top if any(i["ref"] in subckts for i in subckts[top]["insts"]) else None


# floorplan.json's per-cell keys, also read from each cell's own schematic (schematic_floorplan)
FLOORPLAN_KEYS = ("style", "rows", "placer", "aspect", "cell_choice", "tile", "gap", "order", "columns",
                  "route_grid", "route_merge", "route_margin", "route_shield", "route_trunk", "route_bus")


def _floorplan_value(key, text):
    """A schematic property's text as the floorplan.json value: numbers for rows, gap,
    route_merge, route_margin; lists (comma or space separated) for aspect and order;
    columns split by ';' into lists; route_grid "VDD,VSS" or "VDD,VSS@M3-M4"; route_shield
    "BIAS1:VSS, BIAS0:VSS" ({net: quiet net}); route_trunk "DE0,DEB0" or "DE0,DEB0@left";
    route_bus "D:D0,D1@GSGSG,w=0.4,tol=0.5;C:C0,C1@SS" (_route_bus_value: a list of bus dicts)."""
    def items(t):
        return [x for x in re.split(r"[,\s]+", t.strip()) if x]
    if key in ("rows",):
        return int(text)
    if key in ("gap", "route_merge", "route_margin"):
        return float(text)
    if key == "aspect":
        return [float(x) for x in items(text)]
    if key == "order":
        return items(text)
    if key == "columns":
        return [items(c) for c in text.split(";") if c.strip()]
    if key == "route_grid":
        nets, _, layers = text.partition("@")
        return {"nets": items(nets), "layers": layers.split("-")} if layers else items(nets)
    if key == "route_shield":
        pairs = [x.split(":") for x in re.split(r"[,\s]+", text.strip()) if x]
        if any(len(p) != 2 or not all(p) for p in pairs):
            raise ValueError("want net:quiet net pairs, e.g. BIAS1:VSS")
        return dict(pairs)
    if key == "route_trunk":
        nets, _, side = text.partition("@")
        return {"nets": items(nets), "side": side.strip()} if side.strip() else items(nets)
    if key == "route_bus":
        return _route_bus_value(text)
    return text


# route_bus's options -> the JSON keys; the pattern itself is stored as typed (the router validates it)
BUS_OPTIONS = {"w": "width", "s": "space", "layers": "layers", "tol": "tol", "shield": "shield", "room": "room"}


def _route_bus_value(text):
    """route_bus "<name>:<net>,<net>,...@<pattern>[,w=<um>][,s=<um>][,layers=<bottom>-<top>][,tol=<um>][,shield=<net>]
    [,room=<um>]", several buses separated by ';', as [{"name", "nets", "pattern", "width", "space", "layers",
    "tol", "shield", "room"}] -- width, space, tol, room in um (room: the meander room, default 2 x pitch,
    0 turns matching jogs off), layers ["M2", "M3"], an absent option None."""
    buses = []
    for spec in (x.strip() for x in text.split(";")):
        if not spec:
            continue
        name, colon, rest = spec.partition(":")
        if not colon or not name.strip():
            raise ValueError(f"bus '{spec}': want <name>:<nets>@<pattern>, missing the ':' after a name")
        name = name.strip()
        nets, at, opts = rest.partition("@")
        nets = [n for n in re.split(r"[,\s]+", nets.strip()) if n]
        if not at:
            raise ValueError(f"bus '{name}': missing the '@' before the pattern")
        if not nets:
            raise ValueError(f"bus '{name}': no nets before the '@'")
        pattern, *options = [o.strip() for o in opts.split(",")]
        if not pattern:
            raise ValueError(f"bus '{name}': no pattern after the '@'")
        bus = {"name": name, "nets": nets, "pattern": pattern,
               "width": None, "space": None, "layers": None, "tol": None, "shield": None, "room": None}
        for opt in options:
            key, _, val = (x.strip() for x in opt.partition("="))
            if key not in BUS_OPTIONS:
                raise ValueError(f"bus '{name}': unknown option '{key}' (want {', '.join(BUS_OPTIONS)})")
            if not val:
                raise ValueError(f"bus '{name}': option '{key}' needs a value")
            try:
                if key == "layers":
                    layers = val.split("-")
                    if len(layers) != 2 or not all(layers):
                        raise ValueError
                    bus["layers"] = layers
                elif key == "shield":
                    bus["shield"] = val
                else:
                    bus[BUS_OPTIONS[key]] = float(val)
                    if not math.isfinite(bus[BUS_OPTIONS[key]]):    # inf would reach the JSON as Infinity
                        raise ValueError
            except ValueError:
                want = "<bottom>-<top>, e.g. M2-M3" if key == "layers" else "a finite number in um"
                raise ValueError(f"bus '{name}': option '{key}={val}' wants {want}") from None
        buses.append(bus)
    return buses


# a label or pin symbol's lab=<net> with shield=<quiet net>: that cell shields the net (route_shield)
LABEL_SYMS = ("lab_pin.sym", "lab_wire.sym", "ipin.sym", "opin.sym", "iopin.sym")


def schematic_shields(text, sch_path=""):
    """{net: quiet net} from the shield= attribute of the schematic's net labels and pins; a net
    given two different quiet nets is an error naming the schematic."""
    out = {}
    for sym, props in re.findall(r"^C \{([^}]*)\}[^{\n]*\{([^}]*)\}", text, re.M):
        if pathlib.PurePosixPath(sym.strip()).name not in LABEL_SYMS:
            continue
        p = {k: v.strip('"') for k, v in re.findall(r'(\w+)=("[^"]*"|\S+)', props)}
        net, quiet = p.get("lab"), p.get("shield")
        if not (net and quiet):
            continue
        if out.get(net, quiet) != quiet:
            raise ValueError(f"{sch_path}: net {net} has shield={out[net]} and shield={quiet}")
        out[net] = quiet
    return out


def schematic_floorplan(sch_path):
    """{key: value} of floorplan.json's keys (FLOORPLAN_KEYS) set as the schematic's own
    properties -- its K {} block, xschem's schematic (symbol) property string, which the
    SPICE netlist does not carry -- e.g. K {style=stdcell rows=3} on a leaf's schematic, or
    route_grid="VDD,VSS,BIAS0" on an array's -- and route_shield from its net labels' and pins'
    shield= attribute (schematic_shields), over a route_shield property."""
    text = pathlib.Path(sch_path).read_text()
    shields = schematic_shields(text, sch_path)
    props = k_props(text)
    if not props:
        return {"route_shield": shields} if shields else {}
    out = {}
    for k in FLOORPLAN_KEYS:
        if k in props:
            try:
                out[k] = _floorplan_value(k, props[k])
            except ValueError as exc:
                raise ValueError(f"{sch_path}: property {k}={props[k]}: {exc}") from None
    if shields:
        out["route_shield"] = {**out.get("route_shield", {}), **shields}
    return out


def load_floorplan(sch_dir, top):
    """The hierarchy's floorplan: <top>.floorplan.json or floorplan.json from the schematic's
    directory (else {}: rows), with each cell's own schematic properties
    (schematic_floorplan of <cell>.sch there) over it -- the schematic wins, key by key."""
    plan = {}
    for f in (pathlib.Path(sch_dir) / f"{top}.floorplan.json", pathlib.Path(sch_dir) / "floorplan.json"):
        if f.is_file():
            plan = json.loads(f.read_text())
            break
    for sch in sorted(pathlib.Path(sch_dir).glob("*.sch")):
        props = schematic_floorplan(sch)
        if props:
            cell = plan.setdefault(sch.stem, {})
            for k, v in props.items():
                if k in cell and cell[k] != v:
                    log.info("floorplan: %s %s=%r from its schematic (floorplan.json: %r)", sch.stem, k, v, cell[k])
                cell[k] = v
    return plan


def place_hierarchy(netlist, top, floorplan, workdir, sch_dir=None, cache=None, out_gds=None, leaf_opts=None):
    """{"gds": path, "leaves": {name: xschem_place result}, "cells": {name: (w, h) nm},
    "hierarchy": {"top": top, "cells": {name: {"placement": leaf placement JSON} |
    {"insts": [{"name", "cell", "x", "y"}]}}}} -- x, y: the displacement (nm) each child
    is inserted with, so a builder can rebuild the tiling. `leaf_opts`: place()
    options for every leaf, under the floorplan's own; its "effort" (an
    xschem_place --effort level) is resolved per leaf, "auto" by its device count."""
    text = pathlib.Path(netlist).read_text()
    subckts, blocks = parse_text(text), _blocks(text)
    workdir = pathlib.Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    manifest, lib = xp.user_primitive_cache(cache) if cache else xp.user_primitive_cache()
    out = db.Layout()
    out.dbu = 0.001
    leaves, cells, tree = {}, {}, {}

    def build(name):
        if name in cells:
            return out.cell(name)
        sc = subckts[name]
        if all(i["ref"].startswith("sky130_fd_pr") for i in sc["insts"]):
            d = workdir / name
            d.mkdir(exist_ok=True)
            sp = d / f"{name}.sp"
            sp.write_text(blocks[name])
            sch = pathlib.Path(sch_dir) / f"{name}.sch" if sch_dir else None
            for key in SIDECAR_KEYS:
                props = schematic_props(sch, key) if sch and sch.exists() else {}
                (d / f"{name}.{key}.json").write_text(json.dumps(props))
            opts = dict(leaf_opts or {}, **{k: (tuple(v) if k == "aspect" else v)
                                            for k, v in floorplan.get(name, {}).items()
                                            if k in ("placer", "aspect", "cell_choice", "style", "rows")})
            effort = opts.pop("effort", None)
            # an --effort level's starts / repack for this leaf (auto: by its device count); given ones win
            opts = dict(xp.effort_options(effort, len(sc["insts"])), **opts)
            r = xp.place(str(sp), manifest_path=manifest, lib_dir=lib, out_path=str(d / f"{name}_placed.gds"), **opts)
            leaves[name] = r
            tree[name] = {"placement": r["placement_json"]}
            src = db.Layout()
            src.read(r["gds"])
            cell = out.create_cell(name)
            cell.copy_tree(src.top_cell())
        else:
            spec = floorplan.get(name, {})
            order = spec.get("order") or [i["name"] for i in sc["insts"]]
            if "columns" in spec:
                columns = spec["columns"]
            elif spec.get("tile", "row") == "column":
                columns = [order]
            else:
                columns = [[i] for i in order]
            ref = {i["name"]: i["ref"] for i in sc["insts"]}
            listed = [n for col in columns for n in col]
            if sorted(listed) != sorted(ref):
                raise ValueError(f"{name}: the floorplan places {sorted(listed)}, the netlist has {sorted(ref)}")
            gap = int(round(float(spec.get("gap", 0.0)) * 1000))
            kids = {n: build(r) for n, r in ref.items()}
            cell = out.create_cell(name)
            insts = tree[name] = {"insts": []}
            x = 0
            for col in columns:
                y, width = 0, 0
                for n in col:
                    child = kids[n]
                    bb = child.bbox()
                    dx, dy = x - bb.left, y - bb.bottom
                    cell.insert(db.CellInstArray(child.cell_index(), db.Trans(dx, dy)))
                    insts["insts"].append({"name": n, "cell": ref[n], "x": dx, "y": dy})
                    y += bb.height() + gap
                    width = max(width, bb.width())
                x += width + gap
        bb = cell.bbox()
        cells[name] = (bb.width(), bb.height())
        return cell

    build(top)
    gds = pathlib.Path(out_gds) if out_gds else workdir / f"{top}_placed.gds"
    out.write(str(gds))
    return {"gds": str(gds), "leaves": leaves, "cells": cells, "hierarchy": {"top": top, "cells": tree}}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("netlist")
    ap.add_argument("top")
    ap.add_argument("floorplan")
    ap.add_argument("workdir")
    ap.add_argument("--sch-dir", help="the schematics: each leaf's symm=/interleave= come from its .sch")
    a = ap.parse_args(argv)
    r = place_hierarchy(a.netlist, a.top, json.loads(pathlib.Path(a.floorplan).read_text()), a.workdir,
                        sch_dir=a.sch_dir)
    for n, (w, h) in r["cells"].items():
        print(f"{n:16s} {w / 1000:8.2f} x {h / 1000:8.2f} um")
    print("gds:", r["gds"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
