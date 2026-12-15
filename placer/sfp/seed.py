"""Seed a placement from a PRIOR placement_data JSON -- this pipeline's own
output, or a different placer's entirely (e.g. pythonic_placer_wrapper.py's
sequence-pair/ILP annealer) -- by resolving every leaf instance's ABSOLUTE
position (composing transformations down through however many hierarchy
levels the prior placement has) and matching them by instance-path name to
a (typically flattened, see sfp/flatten.py) ModuleProblem's own instances.

Confirmed on the real BIAS_V3P5REGULATOR design: seeding the flat NLP with a
sequence-pair/ILP placement found via a discrete topology search, then
letting global_place refine it for signal-flow/wirelength quality, beat
every other approach tried this session on BOTH area and signal-flow score
at once -- the discrete search finds a fundamentally different, more
area-efficient relative arrangement that gradient descent alone (even from
several random starts, even warm-started by an unconstrained CP-SAT area
optimum) never discovered on its own.
"""
import logging

import numpy as np

from pythonic_placer_wrapper import Rect, Transformation

log = logging.getLogger(__name__)


def resolve_absolute_positions(placement_data, top_concrete_name):
    """Every leaf instance's absolute (llx, lly, w, h) in `placement_data`,
    keyed by the SAME "/"-joined instance-path convention
    sfp.flatten.flatten_input_data uses (so names match directly, with no
    translation step, when the target problem came from that function).

    Recurses through `placement_data["modules"]` composing each instance's
    own `transformation` with the accumulated one from its ancestors --
    unlike a single-level check (e.g. pythonic_placer_wrapper.check_placement),
    a leaf several hierarchy levels deep needs EVERY ancestor's transform
    applied, not just its immediate parent's.
    """
    leaves = {l["concrete_name"]: l for l in placement_data["leaves"]}
    modules = {}
    for m in placement_data["modules"]:
        modules.setdefault(m["concrete_name"], m)  # first entry per name

    result = {}

    def recurse(concrete_name, prefix, accum):
        module = modules[concrete_name]
        for inst in module["instances"]:
            path = prefix + inst["instance_name"]
            tr = Transformation(**inst["transformation"])
            composed = accum.postMult(tr)
            template = inst["concrete_template_name"]
            if template in leaves:
                bbox = leaves[template]["bbox"]
                rect = composed.hitRect(Rect(*bbox)).canonical()
                result[path] = (rect.llx, rect.lly, rect.urx - rect.llx, rect.ury - rect.lly)
            else:
                recurse(template, path + "/", composed)

    recurse(top_concrete_name, "", Transformation())
    return result


def seed_from_placement(problem, placement_data, top_concrete_name):
    """(x, y) float arrays, in `problem.names` order and normalized so the
    minimum coordinate on each axis is 0, resolved from `placement_data`.

    Returns None (logging a warning naming the missing instances) if any of
    `problem.names` isn't found in the resolved positions -- a caller should
    fall back to random_init exactly as it would for any other unusable
    warm-start source, never raise.

    Does NOT guarantee the returned positions are overlap-free: a prior
    placer's own transformation bookkeeping can be subtly wrong (confirmed
    on the real design this was developed against -- see the module
    docstring), and even a correct one is under no obligation to match this
    problem's own template library exactly. That's fine: this is a warm
    START for global_place's gradient descent, not a final answer --
    legalize() still runs its usual exact compaction afterward regardless.
    """
    positions = resolve_absolute_positions(placement_data, top_concrete_name)
    missing = [n for n in problem.names if n not in positions]
    if missing:
        log.warning(
            "seed_from_placement: %d of %d instance(s) not found in the "
            "seed placement (e.g. %s); falling back to random_init.",
            len(missing), problem.n, missing[:5])
        return None

    x = np.array([positions[n][0] for n in problem.names], dtype=float)
    y = np.array([positions[n][1] for n in problem.names], dtype=float)
    x -= x.min()
    y -= y.min()
    return x, y
