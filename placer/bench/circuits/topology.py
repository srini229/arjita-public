#!/usr/bin/env python3
"""Detect analog topologies in a SPICE subckt by pattern.

    python3 bench/circuits/topology.py <netlist.sp>                 # JSON report
    python3 bench/circuits/topology.py --tcl <netlist.sp>           # lines for xschem
    python3 bench/circuits/topology.py --patterns my.yaml <netlist.sp>
    python3 bench/circuits/topology.py --save-pattern TAG [--name NAME] --out my.yaml template.sp

Topologies are patterns over FET terminals (d g s b), not code: the built-in
ones -- current mirror, cross-coupled pair, differential pair, matched
common-gate/source group, diode-connected FET -- are in topologies.yaml next
to this file, which also documents the format. load_patterns() adds a user's
on top: ~/.config/sfp/topologies.yaml, then every file in $SFP_TOPOLOGIES
(os.pathsep-separated), then the given paths; an entry with an existing tag
replaces it. A pattern can also be drawn: pattern_from_netlist() turns a
template schematic's netlist into an entry (--save-pattern).

Each group says whether its devices can be interleaved (common-centroid /
ABBA) and in how many units -- the finger-array generators build on that.

An entry may carry a `symmetry` (by role; a saved template takes its
symm= properties); every group it finds then carries it by instance, and
the xschem macro writes it into the instances' symm=.

Per-instance annotation: comma-separated "<TAG><n>:<role>" (e.g. "CM1:ref,
DIO"), the value the xschem macro writes into each instance's `topo`
property.
"""
import json
import math
import os
import re
import sys
from pathlib import Path

import yaml

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from bench.circuits.sp2placement import parse_subckt   # noqa: E402

BUILTIN = Path(__file__).resolve().with_name("topologies.yaml")
USER = Path.home() / ".config" / "sfp" / "topologies.yaml"
SUPPLY_RE = re.compile(r"^(v(dd|cc|pwr|dda|ss|ssa|ee)|d?gnd|a?gnd|0|vss.*|vdd.*|dvdd|dvss|avdd|avss)$",
                       re.IGNORECASE)
TERMINALS = ("d", "g", "s", "b")
_ROLE_KEYS = set(TERMINALS) | {"type", "count"}
_CONSTRAINTS = {"matched", "same", "distinct", "supply", "not_supply", "not_diode", "excluded_by",
                "min_devices", "ratio"}
_COUNT_RE = re.compile(r"^(\d+)(\+?)$")
_SYMM_RE = re.compile(r"^([VH])(\d+):(.+)$")         # an instance's symm= (xschem_place.py)


# ---------------------------------------------------------------- patterns
def _check(entry, where):
    tag = entry.get("tag")
    if not tag or not isinstance(tag, str):
        raise ValueError(f"{where}: a topology needs a tag")
    if entry.get("enabled", True) is False:
        return
    devices = entry.get("devices")
    if not isinstance(devices, dict) or not devices:
        raise ValueError(f"{where}: {tag}: devices must map roles to patterns")
    for role, pat in devices.items():
        if not isinstance(pat, dict):
            raise ValueError(f"{where}: {tag}.{role}: a pattern is a mapping")
        bad = set(pat) - _ROLE_KEYS
        if bad:
            raise ValueError(f"{where}: {tag}.{role}: unknown key(s) {sorted(bad)}")
        if not _COUNT_RE.match(str(pat.get("count", 1))):
            raise ValueError(f"{where}: {tag}.{role}: count {pat['count']!r} (1, 2, 1+, 0+ ...)")
    bad = set(entry.get("constraints") or {}) - _CONSTRAINTS
    if bad:
        raise ValueError(f"{where}: {tag}: unknown constraint(s) {sorted(bad)}")
    for axis in entry.get("symmetry") or []:
        if not isinstance(axis, dict) or axis.get("axis") not in ("V", "H"):
            raise ValueError(f"{where}: {tag}: a symmetry is {{axis: V|H, pairs: [[role, role]], selfsym: [role]}}")
        pairs = axis.get("pairs") or []
        if any(not isinstance(p, list) or len(p) != 2 for p in pairs):
            raise ValueError(f"{where}: {tag}: a symmetry pair is two roles")
        for role in [r for p in pairs for r in p] + list(axis.get("selfsym") or []):
            if role not in devices:
                raise ValueError(f"{where}: {tag}: symmetry names unknown role {role!r}")
            if str(devices[role].get("count", 1)) != "1":
                raise ValueError(f"{where}: {tag}: symmetric role {role!r} must be one device (count 1)")


def load_patterns(paths=(), user=True):
    """Topology entries: the built-ins, then (user=True) the user's file and
    $SFP_TOPOLOGIES, then `paths`; a later entry replaces an earlier one with
    its tag ({tag, enabled: false} removes it). Missing files are skipped."""
    files = [BUILTIN]
    if user:
        files.append(USER)
        files += [Path(p) for p in os.environ.get("SFP_TOPOLOGIES", "").split(os.pathsep) if p]
    files += [Path(p) for p in paths]
    out = {}
    for f in files:
        if not f.is_file():
            continue
        data = yaml.safe_load(f.read_text()) or {}
        entries = data.get("topologies", []) if isinstance(data, dict) else data
        for entry in entries or []:
            _check(entry, f)
            out.pop(entry["tag"], None)            # a redefinition takes the new position
            if entry.get("enabled", True) is not False:
                out[entry["tag"]] = entry
    return list(out.values())


# ---------------------------------------------------------------- devices
def _fets(instances):
    out = []
    for inst in instances:
        t = inst.get("type", "")
        if "fet" not in t or len(inst["nodes"]) != 4:
            continue
        d, g, s, b = inst["nodes"]
        fingers = inst.get("nf", 1) * inst.get("m", 1)
        out.append({"name": inst["name"], "d": d, "g": g, "s": s, "b": b, "type": t,
                    "l": inst["l"], "w": inst["w"], "fingers": fingers,
                    "width": inst["w"] * fingers})
    return out


def _match_key(f):
    return (f["type"], f["l"], f["w"], f["fingers"])


def _interleave(devices):
    """Interleaving hint for matched or ratioed devices: the finger unit they
    share and each one's count of it."""
    unit = 0
    for f in devices:
        unit = math.gcd(unit, f["fingers"])
    counts = {f["name"]: f["fingers"] // unit for f in devices}
    return {"interleavable": len(devices) >= 2 and len({(f["type"], f["l"], f["w"]) for f in devices}) == 1,
            "unit_fingers": unit, "units": counts}


def _type_ok(pat, f):
    t = pat.get("type")
    if t is None:
        return True
    return f["type"] == t or (t in ("nfet", "pfet") and t in f["type"])


def _bind(pat, f, binding):
    """`binding` extended by device `f` filling role pattern `pat`, or None.
    Per-device variables ($X*) are returned under their own key."""
    if not _type_ok(pat, f):
        return None
    new, own = dict(binding), {}
    for t in TERMINALS:
        p = pat.get(t)
        if p is None or p == "*":
            continue
        p, net = str(p), f[t]
        if p.startswith("$") and p.endswith("*"):
            own[p] = net
        elif p.startswith("$"):
            if new.setdefault(p, net) != net:
                return None
        elif p != net:
            return None
    return new, own


def _count(pat):
    m = _COUNT_RE.match(str(pat.get("count", 1)))
    return int(m.group(1)), m.group(2) == "+"


def _matches(entry, fets, is_supply, claimed):
    """Every distinct device set that fills `entry`'s roles: [(roles, binding,
    per_device_vars)] with roles = [(role, device), ...] in role order."""
    roles = list(entry["devices"].items())
    c = entry.get("constraints") or {}
    banned = set().union(*(claimed.get(t, set()) for t in c.get("excluded_by", [])))
    pool = [f for f in fets if f["name"] not in banned]
    same = c.get("same", [])
    seen, out = set(), []

    def fits(f, anchor):
        if c.get("not_diode") and f["d"] == f["g"]:
            return False
        if anchor is not None:
            if c.get("matched") is True and _match_key(f) != _match_key(anchor):
                return False
            if any(f[k] != anchor[k] for k in same):
                return False
        return True

    def walk(i, binding, chosen, own):
        if i == len(roles):
            key = frozenset(f["name"] for _r, f in chosen)
            if key not in seen and _accept(c, binding, chosen, own, is_supply):
                seen.add(key)
                out.append((list(chosen), binding, own))
            return
        role, pat = roles[i]
        lo, more = _count(pat)
        used = {f["name"] for _r, f in chosen}
        anchor = chosen[0][1] if chosen else None
        cands = [f for f in pool if f["name"] not in used and fits(f, anchor)]
        if not more:                                   # exactly `lo` devices, one at a time
            def pick(k, b, ch, ow, start):
                if k == lo:
                    walk(i + 1, b, ch, ow)
                    return
                for j in range(start, len(cands)):
                    f = cands[j]
                    if f["name"] in {x["name"] for _r, x in ch}:
                        continue
                    if ch and not fits(f, ch[0][1]):
                        continue
                    r = _bind(pat, f, b)
                    if r is not None:
                        pick(k + 1, r[0], ch + [(role, f)], _merge(ow, r[1]), j + 1)
            pick(0, binding, chosen, own, 0)
            return
        # counted: a seed binds the role's variables, then every other device that fits joins
        seeds = [f for f in cands if _bind(pat, f, binding) is not None] or [None]
        for seed in seeds:
            if seed is None:
                if lo == 0:
                    walk(i + 1, binding, chosen, own)
                continue
            b, ow0 = _bind(pat, seed, binding)
            anchor2 = anchor or seed
            group = [(role, seed)]
            ow = _merge(own, ow0)
            for f in cands:
                if f is seed or not fits(f, anchor2):
                    continue
                r = _bind(pat, f, b)
                if r is not None and r[0] == b:        # adds no new binding: same shared nets
                    group.append((role, f))
                    ow = _merge(ow, r[1])
            if len(group) >= lo:
                walk(i + 1, b, chosen + group, ow)

    walk(0, {}, [], {})
    return out


def _merge(own, more):
    out = {k: list(v) for k, v in own.items()}
    for k, v in more.items():
        out.setdefault(k, []).append(v)
    return out


def _accept(c, binding, chosen, own, is_supply):
    val = lambda v: own.get(v) if v.endswith("*") else [binding.get(v)]
    if isinstance(c.get("matched"), list):           # [[role, role], ...]: each list matched
        for grp in c["matched"]:
            keys = {_match_key(f) for r, f in chosen if r in grp}
            if len(keys) > 1:
                return False
    for grp in c.get("distinct", []):
        if isinstance(grp, str):                       # [$D*]: all of one per-device variable
            vals = own.get(grp, [])
        else:
            vals = [x for v in grp for x in val(v)]
        if len(set(vals)) != len(vals):
            return False
    for v in c.get("not_supply", []):
        if any(is_supply(n) for n in val(v)):
            return False
    for v in c.get("supply", []):
        if not all(is_supply(n) for n in val(v)):
            return False
    if len(chosen) < c.get("min_devices", 1):
        return False
    return True


# ---------------------------------------------------------------- templates
def _symmetry_by_role(symm_by_name, role_of):
    """{instance: "V1:in", ...} (xschem's symm= values) -> the entry's
    symmetry, by role: per axis its pairs (two devices sharing a label) and
    self-symmetric devices (one alone)."""
    axes = {}
    for name, val in symm_by_name.items():
        m = _SYMM_RE.match(str(val).strip())
        if name not in role_of or not m:
            continue
        axes.setdefault((m.group(1), m.group(2)), {}).setdefault(m.group(3), []).append(role_of[name])
    out = []
    for (direction, _n), labels in sorted(axes.items()):
        pairs = [roles for roles in labels.values() if len(roles) == 2]
        selfsym = [roles[0] for roles in labels.values() if len(roles) == 1]
        bad = [lab for lab, roles in labels.items() if len(roles) > 2]
        if bad:
            raise ValueError(f"symm label(s) {bad} on more than two devices")
        out.append({"axis": direction, "pairs": pairs, "selfsym": selfsym})
    return out


def pattern_from_netlist(sp_path, tag, name=None, symm=None):
    """A topology entry from a template subckt -- a schematic drawn as the
    topology: every FET a role (its instance name, less the X prefix), every
    net a variable, all distinct; supply ports (bidirectional, or supply-like
    names) must meet supplies and the other nets must not; devices drawn
    alike (model, L, finger width, fingers) must be matched. A body tied to
    its source or to a supply is left out.

    `symm` ({instance: "V1:label"}, default the <stem>.symm.json the xschem
    macro writes beside the netlist): the template's symmetry, kept by role,
    for detection to give every match. Its pairs are then what must be
    matched, in place of devices drawn alike -- a quick template leaves
    every FET at the symbol's default size. A pair the template itself draws
    unlike (an inverter's pfet and nfet, two widths) is symmetric only: asked
    to match, the pattern would not find its own template. Alike devices that
    touch no symmetric role (a mirror left unmarked) still have to match."""
    sp_path = Path(sp_path)
    if symm is None:
        sidecar = sp_path.with_name(f"{sp_path.stem}.symm.json")
        symm = json.loads(sidecar.read_text()) if sidecar.is_file() else {}
    parsed = parse_subckt(str(sp_path))
    supplies = set()
    for line in sp_path.read_text().splitlines():
        if line.startswith("*.PININFO"):
            supplies |= {p.split(":")[0] for p in line.split()[1:] if p.endswith(":B")}
    is_supply = lambda n: n in supplies or bool(SUPPLY_RE.match(n))
    var = lambda n: "$" + re.sub(r"[^A-Za-z0-9_]", "_", n)
    devices, nets, alike, role_of = {}, [], {}, {}
    for f in _fets(parsed["instances"]):
        role = f["name"][1:] if f["name"][:1] in "Xx" and len(f["name"]) > 1 else f["name"]
        role = role.lower()
        role_of[f["name"]] = role
        pat = {"type": "pfet" if "pfet" in f["type"] else "nfet" if "nfet" in f["type"] else f["type"]}
        for t in ("d", "g", "s"):
            pat[t] = var(f[t])
            nets.append(f[t])
        if f["b"] != f["s"] and not is_supply(f["b"]):
            pat["b"] = var(f["b"])
            nets.append(f["b"])
        devices[role] = pat
        alike.setdefault(_match_key(f), []).append(role)
    if not devices:
        raise ValueError(f"{sp_path}: no FET in the template")
    uniq = list(dict.fromkeys(nets))
    constraints = {"distinct": [[var(n) for n in uniq]] if len(uniq) > 1 else [],
                   "supply": [var(n) for n in uniq if is_supply(n)],
                   "not_supply": [var(n) for n in uniq if not is_supply(n)]}
    symmetry = _symmetry_by_role(symm, role_of)
    matched = [roles for roles in alike.values() if len(roles) > 1]
    if symmetry:
        sym_roles = {r for axis in symmetry for r in [x for p in axis["pairs"] for x in p] + axis["selfsym"]}
        drawn = {role: key for key, roles in alike.items() for role in roles}
        matched = ([list(p) for axis in symmetry for p in axis["pairs"] if drawn[p[0]] == drawn[p[1]]]
                   + [roles for roles in matched if not sym_roles & set(roles)])
    if matched:
        constraints["matched"] = matched
    entry = {"tag": tag, "name": name or parsed["top"], "devices": devices, "constraints": constraints}
    if symmetry:
        entry["symmetry"] = symmetry
    return entry


def save_pattern(entry, path):
    """Add `entry` to the pattern file `path` (created if missing), replacing
    an entry with its tag."""
    path = Path(path)
    _check(entry, path)
    data = (yaml.safe_load(path.read_text()) if path.is_file() else None) or {}
    entries = [e for e in data.get("topologies", []) if e.get("tag") != entry["tag"]]
    entries.append(entry)
    path.write_text(yaml.safe_dump({"topologies": entries}, sort_keys=False, default_flow_style=None))


# ---------------------------------------------------------------- detection
def detect(instances, supplies=(), patterns=None):
    """{"groups": [...], "annotations": {instance: "TAG1:role,..."}} for the
    `patterns` (load_patterns(); default the built-ins and the user's)."""
    if patterns is None:
        patterns = load_patterns()
    fets = _fets(instances)
    supply = set(supplies)
    is_supply = lambda n: n in supply or bool(SUPPLY_RE.match(n))
    groups, tags, claimed, counter = [], {}, {}, {}
    for entry in patterns:
        tag = entry["tag"]
        c = entry.get("constraints") or {}
        for chosen, _binding, _own in _matches(entry, fets, is_supply, claimed):
            names = [f["name"] for _r, f in chosen]
            if any(n in claimed.get(tag, set()) for n in names) and tag in c.get("excluded_by", []):
                continue                               # an earlier match of this tag took one
            claimed.setdefault(tag, set()).update(names)
            if entry.get("group", True) is False:
                for n in names:
                    tags.setdefault(n, []).append(tag)
                continue
            counter[tag] = counter.get(tag, 0) + 1
            gtag = f"{tag}{counter[tag]}"
            roles = {f["name"]: r for r, f in chosen}
            g = {"tag": gtag, "kind": tag, "name": entry.get("name", tag), "devices": roles,
                 **_interleave([f for _r, f in chosen])}
            if entry.get("symmetry"):
                inst = {r: f["name"] for r, f in chosen}
                g["symmetry"] = [{"axis": a["axis"], "pairs": [[inst[x], inst[y]] for x, y in a.get("pairs") or []],
                                  "selfsym": [inst[x] for x in a.get("selfsym") or []]}
                                 for a in entry["symmetry"]]
            ref_role = c.get("ratio")
            if ref_role:
                ref = next(f for r, f in chosen if r == ref_role)
                g["ratio"] = {f["name"]: round(f["width"] / ref["width"], 3) for _r, f in chosen}
            groups.append(g)
            for n, r in roles.items():
                tags.setdefault(n, []).append(f"{gtag}:{r}")
    return {"groups": groups, "annotations": {n: ",".join(v) for n, v in tags.items()}}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    tcl = "--tcl" in argv
    argv = [a for a in argv if a != "--tcl"]
    extra = []
    while "--patterns" in argv:
        k = argv.index("--patterns")
        extra.append(argv[k + 1])
        del argv[k:k + 2]
    if "--save-pattern" in argv:
        # --save-pattern TAG [--name NAME] [--out FILE] template.sp
        opts = {}
        for k in ("--save-pattern", "--name", "--out"):
            if k in argv:
                i = argv.index(k)
                opts[k] = argv[i + 1]
                del argv[i:i + 2]
        out = opts.get("--out", "topologies.yaml")
        entry = pattern_from_netlist(argv[0], opts["--save-pattern"], opts.get("--name"))
        save_pattern(entry, out)
        print(f"saved {entry['tag']} ({len(entry['devices'])} devices) to {out}")
        return 0
    parsed = parse_subckt(argv[0])
    # bidirectional subckt ports (xschem's iopin) are the supplies
    supplies = set()
    for line in Path(argv[0]).read_text().splitlines():
        if line.startswith("*.PININFO"):
            supplies |= {p.split(":")[0] for p in line.split()[1:] if p.endswith(":B")}
    report = detect(parsed["instances"], supplies, load_patterns(extra))
    if not tcl:
        print(json.dumps(report, indent=1))
        return 0
    # one record per line, tab-separated -- xschem's Tcl has no JSON parser
    for name, value in sorted(report["annotations"].items()):
        print(f"topo\t{name}\t{value}")
    for g in report["groups"]:
        print(f"group\t{g['tag']}\t{g['kind']}\t{' '.join(g['devices'])}\t{g['name']}")
    # the group's symmetry, one device a line: group, axis (1.. within the
    # group; the macro gives it a free number), direction, and a label the two
    # halves of a pair share -- together the instance's symm= value
    for g in report["groups"]:
        role = g["devices"]
        for k, axis in enumerate(g.get("symmetry", []), 1):
            for a, b in axis["pairs"]:
                for n in (a, b):
                    print(f"symm\t{n}\t{g['tag']}\t{k}\t{axis['axis']}\t{role[a]}_{role[b]}")
            for n in axis["selfsym"]:
                print(f"symm\t{n}\t{g['tag']}\t{k}\t{axis['axis']}\t{role[n]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
