"""Interleaved groups in the xschem flow.

Devices the schematic marks `interleave=<name>` (sfp_place.tcl writes them
to <stem>.interleave.json) are drawn as ONE cell -- two-finger units of every
member, in a common-centroid order (bench/primitives/interleave.py,
gen_interleave.py) -- and placed as one instance. merge() replaces the
members by that synthetic instance:

  name       "XILV_<name>"
  formals    its pins: the source, then each member's drain and gate, each
             net once (a mirror's common gate, a diode's gate and drain are
             one pin); the pin text in the cell is the net's own name
  nodes      the same nets (formal == actual)
  body       the members' body net
  members, units ({member: two-finger units}), labels (gen_interleave's),
  pin_mirror {formal: formal}: a symmetric pair now inside the cell maps its
             members' drains onto each other, and gates, so the nets still
             pair up as mirror images (net_symmetry)

A symmetric pair inside one group becomes that group's self-symmetric
instance (its units are centred on its axis); a pair split by a group is an
error, as is a group whose members cannot share a row: different model, L or
finger width, different sources or bodies, an odd finger count.
"""
import hashlib
import json
import pathlib


def read_groups(sp_path):
    """{instance: group name} from <stem>.interleave.json, {} if absent."""
    p = pathlib.Path(sp_path)
    p = p.with_name(f"{p.stem}.interleave.json")
    if not p.exists():
        return {}
    return {k: str(v).strip() for k, v in json.loads(p.read_text()).items() if str(v).strip()}


def read_sym(sp_path):
    """Instances marked interleave_sym (matched devices) -- from
    <stem>.interleave_sym.json, written by sfp_place.tcl; empty if absent."""
    p = pathlib.Path(sp_path)
    p = p.with_name(f"{p.stem}.interleave_sym.json")
    if not p.exists():
        return set()
    return {k for k, v in json.loads(p.read_text()).items() if v}


def _fingers(inst):
    return inst.get("nf", 1) * inst.get("m", 1)


def merge(instances, marks, symmetry):
    """(instances with each marked group merged, symmetry rewritten)."""
    by_name = {i["name"]: i for i in instances}
    groups = {}
    for inst in instances:                                  # members in netlist order
        g = marks.get(inst["name"])
        if g:
            groups.setdefault(g, []).append(inst)
    if not groups:
        return instances, symmetry
    unknown = set(marks) - set(by_name)
    if unknown:
        raise ValueError(f"interleave= on unknown instance(s) {sorted(unknown)}")

    # terminals per net, to tell an unwired pin (a net of its own) from a real mismatch
    uses = {}
    for inst in instances:
        for n in inst["nodes"]:
            uses[n] = uses.get(n, 0) + 1

    def why(term, a, b):
        for m in (a, b):
            net = m["nodes"][{"source": 2, "body": 3}[term]]
            if uses.get(net, 0) <= 1:
                pin = "S" if term == "source" else "B"
                return (f"{m['name']}'s {term} is on {net}, which connects to nothing else -- is its "
                        f"{pin} pin wired in the schematic?")
        return None

    synth = {}
    for g, members in groups.items():
        names = [m["name"] for m in members]
        if len(members) < 2:
            raise ValueError(f"interleave group {g!r} ({names}) needs at least two devices")
        if any("fet" not in m.get("type", "") or len(m["nodes"]) != 4 for m in members):
            raise ValueError(f"interleave group {g!r}: only FETs interleave")
        ref = members[0]
        for m in members[1:]:
            if m["type"] != ref["type"]:
                raise ValueError(f"interleave group {g!r}: {m['name']} is a {m['type']}, "
                                 f"{ref['name']} a {ref['type']} -- one model per group")
            if m["l"] != ref["l"] or m["w"] != ref["w"]:
                raise ValueError(f"interleave group {g!r}: {m['name']} has L={m['l']} finger width "
                                 f"W/nf={m['w']}, {ref['name']} L={ref['l']} W/nf={ref['w']} -- "
                                 f"units must be alike")
            if m["nodes"][2] != ref["nodes"][2]:
                raise ValueError(f"interleave group {g!r}: " + (why("source", m, ref) or
                                 f"{m['name']} and {ref['name']} do not share a source "
                                 f"({m['nodes'][2]} vs {ref['nodes'][2]})"))
            if m["nodes"][3] != ref["nodes"][3]:
                raise ValueError(f"interleave group {g!r}: " + (why("body", m, ref) or
                                 f"different body nets ({m['name']}: {m['nodes'][3]}, "
                                 f"{ref['name']}: {ref['nodes'][3]})"))
        for m in members:
            if _fingers(m) % 2:
                raise ValueError(f"interleave group {g!r}: {m['name']} has {_fingers(m)} fingers "
                                 f"(nf*m); units are two fingers, so it needs an even count")
        src = ref["nodes"][2]
        formals = [src]
        for m in members:
            for net in (m["nodes"][0], m["nodes"][1]):
                if net not in formals:
                    formals.append(net)
        name = f"XILV_{g}"
        if name in by_name:
            raise ValueError(f"interleave group {g!r}: {name} is already an instance name")
        synth[g] = {
            "name": name, "type": ref["type"], "l": ref["l"], "w": ref["w"],
            "formals": formals, "nodes": list(formals), "body": ref["nodes"][3],
            "members": names, "units": {m["name"]: _fingers(m) // 2 for m in members},
            "labels": {"s": src, "devices": [{"d": m["nodes"][0], "g": m["nodes"][1]} for m in members]},
            "pin_mirror": {f: f for f in formals},
            "group": g,
        }

    # symmetry: pairs inside one group -> that group's self-symmetric instance
    group_of = {m: g for g, ms in groups.items() for m in (x["name"] for x in ms)}
    new_symm = []
    for grp in symmetry:
        pairs, selfsym = [], []
        for s in grp.get("selfsym", []):
            s2 = synth[group_of[s]]["name"] if s in group_of else s
            if s2 not in selfsym:
                selfsym.append(s2)
        for a, b in grp.get("pairs", []):
            ga, gb = group_of.get(a), group_of.get(b)
            if ga is None and gb is None:
                pairs.append((a, b))
                continue
            if ga != gb:
                raise ValueError(f"interleave group {ga or gb!r} splits the symmetric pair ({a}, {b}): "
                                 f"mark both or neither")
            s = synth[ga]
            for t in (0, 1):                               # drains onto drains, gates onto gates
                na, nb = by_name[a]["nodes"][t], by_name[b]["nodes"][t]
                s["pin_mirror"][na], s["pin_mirror"][nb] = nb, na
            if s["name"] not in selfsym:
                selfsym.append(s["name"])
        new_symm.append(dict(grp, pairs=pairs, selfsym=selfsym))

    out, placed = [], set()
    for inst in instances:
        g = group_of.get(inst["name"])
        if g is None:
            out.append(inst)
        elif g not in placed:
            out.append(synth[g])
            placed.add(g)
    return out, new_symm


def abstract_name(inst):
    """Abstract cell name of a synthetic instance: its model, finger W/L and
    a digest of what decides the cell (units, nets)."""
    from bench.primitives.gen_interleave import GEN_VERSION
    key = [GEN_VERSION, inst["type"], inst["w"], inst["l"], list(inst["units"].values()), inst["labels"]]
    if inst.get("sym"):
        key.append("sym")
    key = json.dumps(key)
    kind = "PFET" if "pfet" in inst["type"] else "NFET"
    return f"ILV_{kind}_{hashlib.sha1(key.encode()).hexdigest()[:10]}"


RING_PIN = "GR_B"          # a ringed group's ring pads (formals are otherwise net names)


def resolve(inst, lib_dir, want_rows=None, want_gr=False):
    """cells()' record, the cells it finds missing drawn now."""
    from bench.pdk import klrun
    record, jobs = cells(inst, lib_dir, want_rows=want_rows, want_gr=want_gr)
    klrun.draw_cells(jobs)
    return record


def cells(inst, lib_dir, want_rows=None, want_gr=False):
    """(record, cell jobs for klrun.draw_cells).

    build_outputs' device record for a synthetic instance: its cells -- one
    per row count interleave.plans() offers, `<abstract>_R<rows>` -- generated
    into `lib_dir` (GDS, sidecar, abstract JSON, LEF) on first use.
    `want_rows` (a canvas edit an incremental placement adopts): only that
    row count's cell, when it is offered. `want_gr` (a designer's own guard
    ring, also a canvas edit): every cell `<abstract>_R<rows>_GR`, ringed,
    its ring's pads the pin RING_PIN on the body net -- added to the group's
    formals and nodes (in place)."""
    from bench.primitives import gen_interleave, gen_layers, abstract as _abstract
    from bench.primitives.interleave import plans, plans_sym

    lib_dir = pathlib.Path(lib_dir)
    abstract = abstract_name(inst)
    pcell = "pfet" if "pfet" in inst["type"] else "nfet"
    params = {"type": inst["type"], "w": inst["w"], "l": inst["l"], "bulk": "None"}
    index = {m: k for k, m in enumerate(inst["members"])}
    concretes = []
    sym = bool(inst.get("sym"))
    offered = plans_sym(inst["units"]) if sym else plans(inst["units"])
    if not offered:
        raise ValueError(f"interleave group {inst['group']}: no arrangement of its units "
                         f"{dict(inst['units'])} mirrors top to bottom, so it can't be drawn with "
                         f"matched devices (interleave_sym) -- equal unit counts need an even "
                         f"number of rows; unset interleave_sym")
    if want_rows in offered:
        offered = {want_rows: offered[want_rows]}
    if want_gr and RING_PIN not in inst["formals"]:
        # the ring's pads: a pin of their own on the body net -- under the body
        # net's name they would be one pin with the source's track when the
        # source is the body (a mirror on VSS), and the placement labels one
        # shape per pin: the router left the other unconnected
        inst["formals"].append(RING_PIN)            # not in pin_mirror: its keys are net names
        inst["nodes"].append(inst["body"])
    jobs = []

    def job(concrete, gds, grid):
        g = [[index[d] if d is not None else None for d in row] for row in grid]
        labels, formals = inst["labels"], set(inst["formals"])

        def draw():
            gen_interleave.generate(pcell, params, g, labels, gds, sym=sym,
                                    ring_net=RING_PIN if want_gr else None)

        def finish():
            layers = gen_layers.build()
            leaf = _abstract.abstract_gds(str(gds), layers, formals)
            (lib_dir / f"{concrete}.json").write_text(json.dumps(leaf, indent=1))
            _abstract.write_lef(str(gds), layers, str(lib_dir / f"{concrete}.lef"))

        return concrete, draw, finish

    for rows, grid in sorted(offered.items()):
        concrete = f"{abstract}_R{rows}{'_GR' if want_gr else ''}"
        gds = lib_dir / f"{concrete}.gds"
        if not gds.exists() or not gen_interleave.sidecar_path(gds).exists():
            jobs.append(job(concrete, gds, grid))
        concretes.append(concrete)
    return ({"abstract": abstract, "pcell": pcell, "kind": "fet", "nf": 2,
             "pins": {f: f for f in inst["formals"]}, "concretes": concretes}, jobs)
