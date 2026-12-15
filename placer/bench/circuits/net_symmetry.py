"""Symmetric nets from symmetric devices.

A symmetry group mirrors devices about an axis: each pair (A, B) maps onto
the other, a self-symmetric device onto itself. A net is matched by its
CONNECTIONS, not its name:

  pair (n1, n2)   mirroring every (device, terminal) n1 touches gives exactly
                  the set n2 touches -- e.g. OUTN on XMPL1.D/XMNL1.D/... and
                  OUTP on XMPL2.D/XMNL2.D/...
  self-symmetric  mirroring the net's connections gives the net itself --
                  e.g. TAIL on XMNR1.S, XMNR2.S and the self-symmetric XMTAIL1.D

Candidates come from the terminals of every device pair (A.t's net against
B.t's), and each is kept only if that check passes: a net that also touches
a device outside the group (no mirror), whose partner's connections differ
(an extra device on one side), or whose devices sit in groups with different
axes is rejected, with the reason. Supply nets are skipped (they are global
and routed by the power grid). A FET's body terminal is not used.
"""
import logging

log = logging.getLogger(__name__)


def _terminals(nodes):
    """(terminal index, net) of a device's signal terminals: a 4-terminal
    FET's D, G, S (not the body); every node of a 2-terminal device."""
    idx = range(3) if len(nodes) == 4 else range(len(nodes))
    return [(t, nodes[t]) for t in idx]


def _terms(inst):
    """(terminal, net) of an instance's signal terminals: an interleaved
    group's pins (interleave_groups: formals), else _terminals(nodes)."""
    if "formals" in inst:
        return list(zip(inst["formals"], inst["nodes"]))
    return _terminals(inst["nodes"])


def match_symmetric_nets(instances, groups, skip_nets=()):
    """(pairs, self_symmetric, rejected) for parsed `instances`
    ([{"name", "nodes"}]) and symmetry `groups` ([{"pairs": [(a, b)],
    "selfsym": [s], "axis": "V"|"H"}]).

    pairs           [(net1, net2, axis)], net1 < net2
    self_symmetric  [(net, axis)]
    rejected        [(net or "net1/net2", reason)]
    """
    skip = set(skip_nets)
    mirror, group_of = {}, {}
    for gi, g in enumerate(groups):
        for a, b in g.get("pairs", []):
            mirror[a], mirror[b] = b, a
            group_of[a] = group_of[b] = gi
        for s in g.get("selfsym", []):
            mirror[s] = s
            group_of[s] = gi
    conn = {}
    by_name = {inst["name"]: inst for inst in instances}
    for inst in instances:
        for t, net in _terms(inst):
            conn.setdefault(net, set()).add((inst["name"], t))
    # a self-symmetric interleaved group maps its own pins onto each other
    pin_mirror = {inst["name"]: inst.get("pin_mirror", {}) for inst in instances}

    def mirrored(net):
        """(mirrored connection set, group indices) or (None, reason)."""
        out, gis = set(), set()
        for name, t in conn[net]:
            if name not in mirror:
                return None, f"touches {name}, which has no mirror"
            out.add((mirror[name], pin_mirror.get(mirror[name], {}).get(t, t)))
            gis.add(group_of[name])
        return out, gis

    cand_pairs, cand_self = set(), set()
    for g in groups:                     # an interleaved group's mirrored pins
        for s in g.get("selfsym", []):
            for f, f2 in pin_mirror.get(s, {}).items():
                if f in skip or f2 in skip:
                    continue
                if f == f2:
                    cand_self.add(f)
                else:
                    cand_pairs.add(tuple(sorted((f, f2))))
    for g in groups:
        for a, b in g.get("pairs", []):
            if a not in by_name or b not in by_name:
                continue
            na, nb = dict(_terms(by_name[a])), dict(_terms(by_name[b]))
            for t in na.keys() & nb.keys():
                n1, n2 = na[t], nb[t]
                if n1 in skip or n2 in skip:
                    continue
                if n1 == n2:
                    cand_self.add(n1)
                else:
                    cand_pairs.add(tuple(sorted((n1, n2))))

    pairs, self_sym, rejected = [], [], []
    for n1, n2 in sorted(cand_pairs):
        m1, why = mirrored(n1)
        if m1 is None:
            rejected.append((f"{n1}/{n2}", f"{n1} {why}"))
            continue
        m2, why2 = mirrored(n2)
        if m2 is None:
            rejected.append((f"{n1}/{n2}", f"{n2} {why2}"))
            continue
        if len(why | why2) != 1:
            rejected.append((f"{n1}/{n2}", "its devices are in groups with different axes"))
            continue
        if m1 != conn[n2]:
            extra = sorted(m1 ^ conn[n2])
            rejected.append((f"{n1}/{n2}", f"connections don't mirror (e.g. {extra[:2]})"))
            continue
        pairs.append((n1, n2, groups[next(iter(why))].get("axis", "V")))
    paired = {n for p in pairs for n in p[:2]}
    for n in sorted(cand_self):
        m, why = mirrored(n)
        if m is None:
            rejected.append((n, why))
        elif len(why) != 1:
            rejected.append((n, "its devices are in groups with different axes"))
        elif m != conn[n]:
            rejected.append((n, "connections don't mirror onto themselves"))
        elif n not in paired:
            self_sym.append((n, groups[next(iter(why))].get("axis", "V")))
    for net, reason in rejected:
        log.info("symmetric nets: %s not matched -- %s", net, reason)
    return pairs, self_sym, rejected


def self_symmetric_axis(net, axis, instances, centres):
    """Axis coordinate (x for "V", y for "H") of the self-symmetric `net`:
    the mean centre of the devices on its signal terminals, each counted once
    -- they are mirrored pairs or centred on the axis, so the mean is exact.
    `centres`: {instance: (cx, cy)} as placed; None if no placed device is on
    the net."""
    k = 0 if axis == "V" else 1
    names = {inst["name"] for inst in instances
             if inst["name"] in centres and any(n == net for _t, n in _terms(inst))}
    if not names:
        return None
    return sum(centres[n][k] for n in names) / len(names)
