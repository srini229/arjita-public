"""Simulated annealing over the discrete concrete-variant choice.

The paper assumes one fixed size per module; the cell library ships several
variants per abstract template (X1_Y16 .. X16_Y1). Each candidate assignment is
scored by running the full NLP + legalization pipeline on it.
"""
import logging
from dataclasses import dataclass

import numpy as np

from pythonic_placer_wrapper import check_placement
from sfp.nlp import NLPConfig
from sfp.placer import analytical_place

log = logging.getLogger(__name__)
ATN = "abstract_template_name"


@dataclass
class SAConfig:
    t_max: float = 0.5
    t_min: float = 0.05
    alpha: float = 0.95
    moves_per_temperature: int = 4
    max_evaluations: int = 40
    seed: int = 0
    w_area: float = 1.0
    w_hpwl: float = 1.0
    w_ssf: float = 1.0


def accept(delta_cost, temperature, rng):
    """Metropolis criterion on the normalized cost delta."""
    if delta_cost <= 0:
        return True
    if temperature <= 0:
        return False
    return bool(rng.random() < np.exp(-delta_cost / temperature))


def variant_groups(module, variant_map):
    """Instance groups that must share a variant, with each group's count."""
    groups, grouped = [], set()
    for c in module.get("constraints", []):
        if c.get("constraint") != "SameTemplate":
            continue
        members = set(c["instances"])
        grouped |= members
        for i, g in enumerate(groups):
            if g & members:
                groups[i] = g | members
                break
        else:
            groups.append(members)
    for inst in module["instances"]:
        if inst["instance_name"] not in grouped:
            groups.append({inst["instance_name"]})

    by_name = {i["instance_name"]: i for i in module["instances"]}
    out = []
    for g in groups:
        names = sorted(g)
        out.append((names, len(variant_map.get(by_name[names[0]][ATN], [1]))))
    return out


def _is_legal(placement_data):
    """True iff `placement_data` has no overlapping instances anywhere."""
    try:
        check_placement(placement_data)
        return True
    except AssertionError:
        return False


def _cost(metrics, top, sa_cfg, reference):
    m = metrics[top]
    return (sa_cfg.w_area * m["area"] / reference["area"]
            + sa_cfg.w_hpwl * m["hpwl"] / max(reference["hpwl"], 1e-9)
            + sa_cfg.w_ssf * m["ssf"] / max(reference["ssf"], 1e-9))


def anneal_place(top_level, input_data, config=None, sa_config=None,
                 overrides=None):
    """Anneal the variant assignment; each evaluation is a full place + legalize."""
    cfg = config or NLPConfig()
    sa = sa_config or SAConfig()
    rng = np.random.default_rng(sa.seed)

    module = next(m for m in input_data["modules"] if m["name"] == top_level)
    variant_map = {}
    for leaf in input_data["leaves"]:
        variant_map.setdefault(leaf[ATN], []).append(leaf)
    groups = [(names, count) for names, count in variant_groups(module, variant_map)
              if count > 1]

    best_data, best_metrics = analytical_place(top_level, input_data, cfg,
                                               overrides=overrides)
    # The legality gate below only protects trial evaluations; without this
    # check the un-gated baseline (the default aspect-ratio heuristic) could
    # still be returned as `best_data` unexamined. legalize.py's plane-sweep
    # graph can leave a corner-touching pair with no separating edge on
    # either axis regardless of forced_variants, so this is not hypothetical.
    if not _is_legal(best_data):
        raise RuntimeError(
            f"anneal_place: the baseline placement of {top_level!r} "
            "(default variant heuristic, no forced_variants) is illegal -- "
            "refusing to anneal on top of it")
    reference = dict(best_metrics[top_level])
    reference["area"] = max(reference["area"], 1)
    best_cost = cur_cost = _cost(best_metrics, top_level, sa, reference)
    log.info("SA: initial cost %.4f over %d multi-variant groups",
             best_cost, len(groups))

    if not groups:
        return best_data, best_metrics

    forced = {}
    evaluations = 1
    temperature = sa.t_max
    while temperature >= sa.t_min and evaluations < sa.max_evaluations:
        for _ in range(sa.moves_per_temperature):
            if evaluations >= sa.max_evaluations:
                break
            names, count = groups[rng.integers(len(groups))]
            trial = dict(forced)
            trial[tuple(names)] = int(rng.integers(count))
            try:
                data, metrics = analytical_place(
                    top_level, input_data, cfg, overrides=overrides,
                    forced_variants=trial)
            except RuntimeError as exc:
                # A forced non-default variant can make legalize's MILP
                # genuinely infeasible (e.g. an extreme aspect ratio that
                # cannot satisfy the module's Order/Symmetry constraints
                # jointly with the other instances at this max_outer budget)
                # -- legalize() itself raises RuntimeError for that. This is
                # real information about a bad trial, not a crash: reject it
                # exactly like an illegal placement and keep annealing.
                evaluations += 1
                log.info("SA: evaluation %d failed to legalize (%s), "
                         "rejecting", evaluations, exc)
                continue
            evaluations += 1
            # A forced non-default variant occasionally leaves legalize unable
            # to fully resolve overlaps within a tight max_outer budget (the
            # "most square" default heuristic that plain analytical_place uses
            # steers clear of this; the annealer deliberately does not). Such a
            # candidate must never be accepted or become the returned best.
            if not _is_legal(data):
                log.info("SA: evaluation %d produced an illegal placement, "
                         "rejecting", evaluations)
                continue
            cost = _cost(metrics, top_level, sa, reference)
            if accept(cost - cur_cost, temperature, rng):
                cur_cost, forced = cost, trial
                if cost < best_cost:
                    best_cost, best_data, best_metrics = cost, data, metrics
                    log.info("SA: new best %.4f at evaluation %d",
                             best_cost, evaluations)
        temperature *= sa.alpha

    log.info("SA: finished after %d evaluations, best cost %.4f",
             evaluations, best_cost)
    return best_data, best_metrics
