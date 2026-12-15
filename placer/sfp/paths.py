"""Derive system signal flow and current flow paths from the netlist.

The netlist carries no port directions, so roles come from the device
abstractions' formal pin names. Note that D and S are BOTH bidirectional
channel terminals: MOS source and drain are symmetric, and stacked/cascode
structures route signal through a source pin (see the module docstring note
in the plan, and spec section 6.1 as corrected).
"""
import json
import logging
from collections import deque
from dataclasses import dataclass

log = logging.getLogger(__name__)

ATN = "abstract_template_name"

# A derived signal path must span at least this many distinct modules: the
# straightness cost scores module triples (j, l, k), so anything less carries
# no placement information. See derive_signal_paths / _shortest_path.
_MIN_SIGNAL_PATH_MODULES = 3

GATE_PINS = {"G", "GA", "GB", "I", "IN", "A"}
DRIVER_OUT_PINS = {"ZN", "Z", "Y", "OUT", "ZP", "Q"}
CHANNEL_PINS = {"D", "DA", "DB", "S", "SA", "SB"}


def pin_role(formal):
    if formal in GATE_PINS:
        return "gate"
    if formal in DRIVER_OUT_PINS:
        return "driver_out"
    if formal in CHANNEL_PINS:
        return "channel"
    return "unknown"


@dataclass
class PortClasses:
    power: set
    ground: set
    clock: set
    signal: set


def classify_ports(module):
    power, ground, clock = set(), set(), set()
    for c in module.get("constraints", []):
        name = c.get("constraint")
        if name == "PowerPorts":
            power.update(c.get("ports", []))
        elif name == "GroundPorts":
            ground.update(c.get("ports", []))
        elif name == "ClockPorts":
            clock.update(c.get("ports", []))
    params = set(module.get("parameters", []) or [])
    return PortClasses(power, ground, clock,
                       params - power - ground - clock)


def _side(formal):
    """The A/B differential-side suffix of a formal pin name, or None.

    GA/DA/SA -> 'A', GB/DB/SB -> 'B'. A bare single-letter pin like the gate
    pin literally named 'A' is NOT a side-suffixed pin (len == 1), so
    libraries without A/B naming are unaffected.
    """
    if len(formal) > 1 and formal[-1] in ("A", "B"):
        return formal[-1]
    return None


@dataclass
class PortInfo:
    """How a hierarchical module's own ports behave, seen from outside.

    `roles` maps each port to the set of device-pin roles it reaches inside.
    A port can hold several: in a cross-coupled pair one port is a drain on
    one transistor AND a gate on the other, which is a real connection, not
    an ambiguity to collapse.

    `transfers` holds ORDERED port pairs `(from, to)` a signal can actually
    cross through one device. Direction matters: a gate drives its channel
    but is not driven by it. This is also stricter than the flat role rule,
    which would let a gate reach EVERY channel pin of the module including
    ones on unrelated transistors.
    """
    roles: dict
    transfers: set


def _traversable(roles_a, roles_b):
    """Can signal cross between two pins of the SAME device?"""
    ok = {"channel", "driver_out"}
    return any((a == "gate" and b in ok) or (a == "channel" and b in ok)
               for a in roles_a for b in roles_b)


def resolve_port_roles(module_def, submodules, _seen=None):
    """Resolve a hierarchical module's ports down to real device pins.

    Libraries may expose blocks whose ports carry no electrical meaning in
    their names (`P1`, `P2`, ...). `pin_role` then classifies every pin
    `unknown` and no path is derivable at all. Descending one level (or
    several) recovers the `G`/`D`/`S` pins those ports actually land on.

    Recursive; `_seen` guards a module that (illegally) contains itself.
    """
    _seen = set() if _seen is None else _seen
    name = module_def.get("name")
    if name in _seen:
        return PortInfo({}, set())
    _seen = _seen | {name}

    ports = set(module_def.get("parameters") or [])
    roles = {port: set() for port in ports}
    transfers = set()

    for inst in module_def.get("instances", []):
        fa = {e["formal"]: e["actual"] for e in inst["fa_map"]}
        template = inst.get(ATN)
        sub = (resolve_port_roles(submodules[template], submodules, _seen)
               if template in submodules else None)

        if sub is None:
            local = {f: {pin_role(f)} for f in fa}
        else:
            local = {f: set(sub.roles.get(f, ())) or {"unknown"} for f in fa}

        for formal, actual in fa.items():
            if actual in roles:
                roles[actual] |= {r for r in local[formal] if r != "unknown"}

        for fa_ in sorted(fa):
            for fb in sorted(fa):
                if fa_ == fb:
                    continue
                linked = ((fa_, fb) in sub.transfers if sub
                          else _traversable(local[fa_], local[fb]))
                if not linked:
                    continue
                pa, pb = fa[fa_], fa[fb]
                if pa in roles and pb in roles and pa != pb:
                    transfers.add((pa, pb))

    return PortInfo(roles, transfers)


def _adjacency(problem, blocked_nets, port_info=None):
    """Directed pin graph: within-module hops plus cross-net hops.

    `port_info` maps an instance index to its `PortInfo` when that instance
    is a hierarchical block; those instances use resolved roles and the
    device-accurate transfer relation instead of the flat name-based rule.
    """
    port_info = port_info or {}

    def roles_of(k, f):
        if k in port_info:
            return set(port_info[k].roles.get(f, ())) or {"unknown"}
        return {pin_role(f)}

    def hops(k, f, g):
        if k in port_info:
            return (f, g) in port_info[k].transfers
        return _traversable({pin_role(f)}, {pin_role(g)})

    adj = {}
    pins_of_module = {}
    for net, pins in problem.nets.items():
        for k, f in pins:
            pins_of_module.setdefault(k, set()).add(f)
            adj.setdefault((k, f), set())

    # within a module: gate -> channel/driver_out, channel -> other channel
    for k, formals in pins_of_module.items():
        for f in formals:
            side = _side(f)
            candidates = []
            for g in formals:
                if g == f:
                    continue
                if hops(k, f, g):
                    candidates.append(g)
            if side is not None:
                same_side = [g for g in candidates if _side(g) == side]
                if same_side:
                    candidates = same_side
            for g in candidates:
                adj[(k, f)].add((k, g))

    # across a net: anything that can drive -> anything that can receive
    for net, pins in problem.nets.items():
        if net in blocked_nets:
            continue
        for a in pins:
            if roles_of(*a) == {"gate"}:
                continue                      # a gate does not drive its net
            for b in pins:
                if a == b or b[0] == a[0]:
                    continue
                if roles_of(*b) == {"unknown"}:
                    continue
                adj[a].add(b)
    return adj


def _shortest_path(adj, sources, sinks, max_len, min_modules=1):
    """BFS from any source to the nearest sink; returns the pin list or None.

    `min_modules` rejects a sink whose reconstructed path touches fewer than
    that many distinct module indices, and keeps searching. A single net hop
    into a device (`src -> sink.gate -> sink.channel`) is three pins but only
    two modules; the signal-flow straightness cost needs three distinct
    modules per triple to measure anything, so `derive_signal_paths` asks for
    `min_modules=3`. Current-flow derivation keeps the default of 1.
    """
    prev, seen = {}, set(sources)
    q = deque((s, 1) for s in sources)
    while q:
        node, depth = q.popleft()
        if node in sinks and depth >= 3:
            path = [node]
            while path[-1] in prev:
                path.append(prev[path[-1]])
            path.reverse()
            if len({k for k, _ in path}) >= min_modules:
                return path
        if depth >= max_len:
            continue
        for nxt in sorted(adj.get(node, ())):
            if nxt not in seen:
                seen.add(nxt)
                prev[nxt] = node
                q.append((nxt, depth + 1))
    return None


def _port_info_by_index(problem, module, submodules):
    """Resolve every hierarchical instance of `module` to its PortInfo."""
    if not submodules:
        return {}
    index = {n: i for i, n in enumerate(problem.names)}
    out = {}
    for inst in module.get("instances", []):
        template = inst.get(ATN)
        if template in submodules:
            k = index.get(inst["instance_name"])
            if k is not None:
                out[k] = resolve_port_roles(submodules[template], submodules)
    return out


def derive_signal_paths(problem, module, ports, max_paths=8, max_len=24,
                        submodules=None):
    """One path per (signal input terminal, nearest signal output terminal).

    Only paths spanning >= `_MIN_SIGNAL_PATH_MODULES` distinct modules are
    kept. A single net hop into a device -- `src -> sink.gate -> sink.channel`
    -- is three pins but two modules; the straightness cost then scores a real
    inter-cell vector against the sink device's fixed internal pin geometry,
    which is noise, not signal flow. Such a hop is dropped and the search
    continues past it for a genuine multi-stage path.

    `submodules` (name -> module definition) enables hierarchical port
    resolution: blocks whose ports are named generically (`P1`, `P2`, ...)
    carry no role in their names, so without it every pin reads `unknown`
    and no path exists. See `resolve_port_roles`.
    """
    blocked = set(ports.power) | set(ports.ground) | set(problem.pg_nets)
    port_info = _port_info_by_index(problem, module, submodules)
    adj = _adjacency(problem, blocked, port_info)

    def roles_of(k, f):
        if k in port_info:
            return set(port_info[k].roles.get(f, ())) or {"unknown"}
        return {pin_role(f)}

    inputs, outputs = {}, set()
    for net in ports.signal:
        pins = problem.nets.get(net)
        if not pins:
            continue
        # A terminal net drives gates (an input) or is itself driven from a
        # channel / driver_out (an output). Naming alone cannot tell them
        # apart once hierarchical ports are resolved: an inverter's output
        # port lands on the DRAINS of its two devices, so it reads "channel",
        # not "driver_out". Absence of any gate pin is what marks an output.
        driven = any("driver_out" in roles_of(k, f) for k, f in pins)
        drives_a_gate = any("gate" in roles_of(k, f) for k, f in pins)
        if driven or not drives_a_gate:
            outputs.update(p for p in pins if roles_of(*p) != {"gate"})
        else:
            for pin in pins:
                if roles_of(*pin) & {"gate", "channel"}:
                    inputs.setdefault(net, []).append(pin)

    paths = []
    for net in sorted(inputs):
        for src in sorted(inputs[net]):
            found = _shortest_path(adj, [src], outputs, max_len,
                                   min_modules=_MIN_SIGNAL_PATH_MODULES)
            found = found[:max_len] if found else None
            if found and len({k for k, _ in found}) >= _MIN_SIGNAL_PATH_MODULES:
                paths.append((1.0, found))
            if len(paths) >= max_paths:
                return paths

    lengths = {len(p) for _, p in paths}
    if len(lengths) > 1:
        log.warning("derived signal paths differ in length %s; check pin roles",
                    sorted(lengths))
    return paths


def derive_current_paths(problem, module, ports, max_paths=32, max_len=12,
                         submodules=None):
    """Channel paths from a VCC-connected module down to a VSS-connected one."""
    power_nets = set(ports.power) or {n for n in problem.pg_nets if "CC" in n or "DD" in n}
    ground_nets = set(ports.ground) | (problem.pg_nets - power_nets)

    def touching(nets):
        out = set()
        for net in nets:
            for k, f in problem.nets.get(net, []):
                if pin_role(f) == "channel":
                    out.add((k, f))
        return out

    sources, sinks = touching(power_nets), touching(ground_nets)
    if not sources or not sinks:
        # PG nets are usually global and stripped from problem.nets; fall back
        # to the module's own instance map
        sources, sinks = set(), set()
        index = {n: i for i, n in enumerate(problem.names)}
        for inst in module["instances"]:
            k = index[inst["instance_name"]]
            for fa in inst["fa_map"]:
                if pin_role(fa["formal"]) != "channel":
                    continue
                if fa["actual"] in power_nets:
                    sources.add((k, fa["formal"]))
                elif fa["actual"] in ground_nets:
                    sinks.add((k, fa["formal"]))

    adj = _adjacency(problem, power_nets | ground_nets,
                     _port_info_by_index(problem, module, submodules))
    paths = []
    for src in sorted(sources):
        found = _shortest_path(adj, [src], sinks, max_len)
        if found is None:
            # a device sitting directly between the rails is a valid 2-pin path
            same = [p for p in sorted(sinks) if p[0] == src[0]]
            found = [src, same[0]] if same else None
        if found and len(found) >= 2:
            paths.append((1.0, found[:max_len]))
        if len(paths) >= max_paths:
            break
    return paths


def _resolve(pin_name, problem, index):
    if "/" not in pin_name:
        log.debug("dropping bare terminal %r from override path", pin_name)
        return None
    inst, formal = pin_name.split("/", 1)
    if inst not in index:
        raise KeyError(f"unknown instance {inst!r} in signal-flow override")
    k = index[inst]
    if (k, formal) not in problem.pin_offsets:
        raise KeyError(f"unknown pin {pin_name!r} in signal-flow override")
    return (k, formal)


def load_path_overrides(json_path, problem):
    """Read a --signal-flow file. A missing key means 'keep the derived paths'."""
    with open(json_path) as fp:
        doc = json.load(fp)
    index = {n: i for i, n in enumerate(problem.names)}

    def convert(entries, default_weight):
        out = []
        for entry in entries:
            pins = [q for q in (_resolve(p, problem, index)
                                for p in entry["pins"]) if q is not None]
            out.append((float(entry.get("weight", default_weight)), pins))
        return out

    ssf = convert(doc["signal_flow"], 1.0) if "signal_flow" in doc else None
    crf = convert(doc["current_flow"], 1.0) if "current_flow" in doc else None
    return ssf, crf
