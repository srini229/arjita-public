"""Ingest ALIGN-style netlist JSON into flat arrays for analytical placement."""
import json
import logging
import math
from dataclasses import dataclass, field

import numpy as np

log = logging.getLogger(__name__)

ATN = "abstract_template_name"
CTN = "concrete_template_name"


def _pin_bbox(terminals):
    """Bounding box per pin net name, from a leaf's terminal rectangles."""
    bbox = {}
    for term in terminals or []:
        if term.get("netType") != "pin":
            continue
        name, r = term["netName"], term["rect"]
        if name not in bbox:
            bbox[name] = list(r)
        else:
            b = bbox[name]
            b[0], b[1] = min(b[0], r[0]), min(b[1], r[1])
            b[2], b[3] = max(b[2], r[2]), max(b[3], r[3])
    return bbox


def load_input_data(verilog_path, map_path, inputs_dir):
    """Build the wrapper's `input_data` dict, with `leaves` filled from the map."""
    with open(verilog_path) as fp:
        input_data = json.load(fp)
    input_data.setdefault("leaves", [])
    with open(map_path) as fp:
        for line in fp:
            parts = line.split()
            if not parts:
                continue
            abstract, gds = parts[0], parts[1]
            concrete = gds.replace(".gds", "")
            with open(f"{inputs_dir}/{concrete}.json") as lf:
                leaf_json = json.load(lf)
            terminals = [t for t in leaf_json.get("terminals", [])
                         if t.get("netType") == "pin"]
            input_data["leaves"].append({
                ATN: abstract,
                CTN: concrete,
                "abstract_name": abstract,
                "concrete_name": concrete,
                "bbox": leaf_json.get("bbox"),
                "terminals": terminals,
                "pin_bbox": _pin_bbox(terminals),
                "constraints": [],
            })
    return input_data


@dataclass
class SymGroup:
    pairs: list           # [(i, j)] indices into names
    selfsym: list         # [i]
    direction: str        # 'V' (vertical axis) or 'H'


@dataclass
class ModuleProblem:
    names: list
    W: np.ndarray
    H: np.ndarray
    pin_offsets: dict     # (instance_index, formal) -> (dx, dy) from module origin
    nets: dict            # net name -> [(instance_index, formal)]
    pg_nets: set
    sym_groups: list
    constraints: list = field(default_factory=list)
    scale: float = 1.0
    # [(direction, [index, ...]), ...] -- parsed from a "DeviceCluster"
    # constraint (see build_module_problem), consumed by
    # sfp.costs.DeviceCluster when NLPConfig.use_cluster is on. Added at
    # the end with a default so existing positional ModuleProblem(...)
    # construction elsewhere keeps working unchanged.
    cluster_groups: list = field(default_factory=list)
    # {frozenset((i, j)): minimum gap} between two instances, in library
    # units -- honoured by sfp.legalize on every separating row. Empty =
    # plain non-overlap (the default, unchanged behaviour).
    pair_gaps: dict = field(default_factory=dict)

    @property
    def n(self):
        return len(self.names)


def _pg_net_names(constraints):
    pg = set()
    for c in constraints:
        if c.get("constraint") in ("PowerPorts", "GroundPorts"):
            pg.update(c.get("ports", []))
    return pg


def build_module_problem(module, variant_index, variant_map, global_signals):
    """Flatten one module into arrays, given a chosen variant per instance."""
    instances = module["instances"]
    names = [i["instance_name"] for i in instances]
    index = {name: k for k, name in enumerate(names)}

    W = np.zeros(len(names))
    H = np.zeros(len(names))
    pin_offsets = {}
    nets = {}

    for k, inst in enumerate(instances):
        template = variant_map[inst[ATN]][variant_index[inst["instance_name"]]]
        bbox = template["bbox"]
        W[k] = bbox[2] - bbox[0]
        H[k] = bbox[3] - bbox[1]
        pb = template.get("pin_bbox", {})
        # Net/pin names are conventionally unique up to case, but a netlist's
        # fa_map formal can disagree in case with the leaf's own terminal
        # netName -- confirmed on two real circuits (KRYPTON's
        # CONTROLLER_PWMCOMPARATOR_PCH_X4, LM5156's BIAS_V3P5REGULATOR):
        # fa_map says NET9, the leaf's pin is net9. An exact-string `pb.get`
        # miss on a case difference used to silently fall back to a
        # fabricated instance-center guess, corrupting wirelength/signal-flow
        # for every net touching that pin. Case-insensitive fallback recovers
        # the real geometry instead.
        pb_ci = {name.casefold(): rect for name, rect in pb.items()}
        for fa in inst["fa_map"]:
            formal, actual = fa["formal"], fa["actual"]
            rect = pb.get(formal)
            if rect is None:
                rect = pb_ci.get(formal.casefold())
            if rect:
                # Pin rects live in the template's own coordinate frame, whose
                # origin need NOT be (0,0) -- LM5156's leaves all start
                # negative, e.g. [-3500, -1765, 12700, 21035]. Offsets are
                # measured from the module's LOWER-LEFT corner, so subtract it.
                pin_offsets[(k, formal)] = (
                    (rect[0] + rect[2]) / 2.0 - bbox[0],
                    (rect[1] + rect[3]) / 2.0 - bbox[1])
            else:
                # Genuinely missing (not just a case difference): no known
                # geometry to place at. Keeping the instance-center fallback
                # (rather than dropping the pin from `nets` too) preserves
                # net CONNECTIVITY/topology -- signal-flow-path derivation
                # and hierarchical port-role resolution depend on knowing
                # which instances share a net even with zero real geometry
                # (see tests/test_paths.py's generic-P1..Pn fixtures). Not
                # observed on any real circuit so far (every case checked on
                # KRYPTON's CONTROLLER_PWMCOMPARATOR_PCH_X4 and LM5156's
                # BIAS_V3P5REGULATOR was a case mismatch, recovered above) --
                # this warning exists to surface it if one ever is.
                pin_offsets[(k, formal)] = (W[k] / 2.0, H[k] / 2.0)
                log.warning(
                    "%s.%s: no pin geometry for formal '%s' (net '%s') in "
                    "template '%s', even case-insensitively -- using the "
                    "instance center as a placeholder position",
                    module.get("name", "?"), inst["instance_name"], formal,
                    actual, inst[ATN])
            # PG nets stay in `nets` so PowerWirelength can reach their pins;
            # they are marked in pg_nets so SignalWirelength excludes them.
            nets.setdefault(actual, []).append((k, formal))

    sym_groups = []
    cluster_groups = []
    for c in module.get("constraints", []):
        kind = c.get("constraint")
        if kind == "SymmetricBlocks":
            pairs, selfsym = [], []
            for pair in c["pairs"]:
                if len(pair) == 1:
                    selfsym.append(index[pair[0]])
                else:
                    pairs.append((index[pair[0]], index[pair[1]]))
            sym_groups.append(SymGroup(pairs, selfsym, c.get("direction", "V")))
        elif kind == "DeviceCluster":
            direction = c.get("direction", "V")
            for group in c["groups"]:
                cluster_groups.append((direction, [index[n] for n in group]))

    # PG membership is the union of two independent sources, and BOTH are
    # needed: the top module learns VCC/VSS from its PowerPorts/GroundPorts
    # constraints, while a submodule like INV_81199326_PG0 has no such
    # constraint and learns them only from the propagated global signals.
    # Using either alone leaves one of the two cases with an empty pg_nets.
    pg = _pg_net_names(module.get("constraints", [])) | set(global_signals)
    return ModuleProblem(
        names=names, W=W, H=H, pin_offsets=pin_offsets, nets=nets,
        pg_nets={n for n in pg if n in nets},
        sym_groups=sym_groups, constraints=module.get("constraints", []),
        scale=1.0, cluster_groups=cluster_groups,
    )


def scale_problem(p, area_total=100.0):
    """Scale geometry so total cell area is `area_total` (paper section 4.1)."""
    total = float(np.sum(p.W * p.H))
    assert total > 0, "module has zero total cell area"
    s = math.sqrt(area_total / total)
    return ModuleProblem(
        names=p.names, W=p.W * s, H=p.H * s,
        pin_offsets={k: (v[0] * s, v[1] * s) for k, v in p.pin_offsets.items()},
        nets=p.nets, pg_nets=p.pg_nets, sym_groups=p.sym_groups,
        constraints=p.constraints, scale=s, cluster_groups=p.cluster_groups,
        pair_gaps={k: g * s for k, g in getattr(p, "pair_gaps", {}).items()},
    )
