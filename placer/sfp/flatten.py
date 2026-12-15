"""Flatten a hierarchical netlist.json-style input_data down to one module
containing every leaf instance directly.

Confirmed on a real design (BIAS_V3P5REGULATOR, 5 hierarchy levels, 72 leaf
instances): the analytical placer's bottom-up composition of fixed-shape
sub-block rectangles can leave substantial whitespace that no amount of
downstream compaction within a level can undo, because once a submodule's
own bbox shape is fixed, the parent has no freedom to reshape it -- only to
place it. Flattening removes that restriction by handing the placer every
leaf at once.

Net names are resolved through the full fa_map chain from every level down
to the leaves, so connectivity is preserved exactly. Instance names (and any
net name purely internal to a submodule) are made unique via a "/"-joined
instance-path prefix.

Deliberate simplification: `Order`/`Align`/`Spread`/`SymmetricBlocks`
constraints declared at any hierarchy level are DROPPED. They reference
instance names in that level's own local namespace, and a constraint
between two sub-hierarchies that each expand into many leaves (e.g. an
`Order` between two submodule instances) has no well-defined leaf-level
translation. Since additional constraints can only hold area equal or
increase it, never decrease it, dropping them makes a flattened run a
best-case, unconstrained-relative-ordering comparison against the original
hierarchical one -- not a legality-preserving re-synthesis of the original
design. `PowerPorts`/`GroundPorts` (net-name declarations, unaffected by
flattening) ARE preserved, since without them PG net classification breaks
entirely (see controller ruling F referenced throughout sfp/placer.py).
"""
import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)

_DROPPED_CONSTRAINT_KINDS = ("Order", "Align", "Spread", "SymmetricBlocks")


@dataclass
class FlattenResult:
    input_data: dict
    leaf_count: int
    dropped_constraints: int


def flatten_input_data(input_data, top_name):
    """Flatten `input_data["modules"]` under `top_name` into a single module.

    Returns a FlattenResult whose `input_data` has exactly one entry in
    `modules` (named `top_name`, so it's a drop-in replacement for the
    original in any `analytical_place(top_name, ...)` call) and the same
    `leaves`/`global_signals` as the input, unchanged.
    """
    modules = {m["name"]: m for m in input_data["modules"]}
    leaf_names = {l["abstract_template_name"] for l in input_data["leaves"]}

    flat_instances = []
    dropped_constraints = 0

    def recurse(module_name, net_map, prefix):
        nonlocal dropped_constraints
        module = modules[module_name]
        dropped_constraints += sum(
            1 for c in module.get("constraints", [])
            if c.get("constraint") in _DROPPED_CONSTRAINT_KINDS)
        for inst in module["instances"]:
            atn = inst["abstract_template_name"]
            new_name = prefix + inst["instance_name"]
            resolved_fa = [
                {"formal": fa["formal"],
                 "actual": net_map.get(fa["actual"], prefix + fa["actual"])}
                for fa in inst["fa_map"]
            ]
            if atn in leaf_names:
                flat_instances.append({
                    "instance_name": new_name,
                    "abstract_template_name": atn,
                    "fa_map": resolved_fa,
                })
            else:
                sub_net_map = {fa["formal"]: fa["actual"] for fa in resolved_fa}
                recurse(atn, sub_net_map, new_name + "/")

    recurse(top_name, {}, "")

    top_constraints = [
        c for c in modules[top_name].get("constraints", [])
        if c.get("constraint") in ("PowerPorts", "GroundPorts")
    ]

    flat_module = {
        "name": top_name,
        "parameters": modules[top_name].get("parameters", []),
        "instances": flat_instances,
        "constraints": top_constraints,
    }

    if dropped_constraints:
        log.warning(
            "flatten_input_data: dropped %d Order/Align/Spread/SymmetricBlocks "
            "constraint(s) across the hierarchy under %r -- they don't have a "
            "well-defined leaf-level translation; the flattened result is a "
            "best-case, unconstrained-relative-ordering comparison, not a "
            "legality-preserving re-synthesis.", dropped_constraints, top_name)
    log.info("flatten_input_data: %r -> %d leaf instances, %d constraint(s) dropped",
             top_name, len(flat_instances), dropped_constraints)

    flat_data = {
        "leaves": input_data["leaves"],
        "modules": [flat_module],
        "global_signals": input_data.get("global_signals", []),
    }
    return FlattenResult(input_data=flat_data, leaf_count=len(flat_instances),
                         dropped_constraints=dropped_constraints)
