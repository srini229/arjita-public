"""Hierarchical orchestration: place every module bottom-up."""
import copy
import logging

import numpy as np

from pythonic_placer_wrapper import (Rect, Transformation, compute_topoorder,
                                     propagate_down_global_signals,
                                     trim_placement_data)
from dataclasses import replace

from sfp.legalize import legalize
from sfp.netlist import build_module_problem, scale_problem
from sfp.nlp import NLPConfig, global_place
from sfp.paths import classify_ports, derive_current_paths, derive_signal_paths

log = logging.getLogger(__name__)
ATN = "abstract_template_name"
CTN = "concrete_template_name"


def topological_order(modules, top):
    return compute_topoorder(modules, top)


def select_variants(module, variant_map, forced_variants=None):
    """Pick the most square variant per instance, honoring SameTemplate.

    `forced_variants` maps a group's sorted-name tuple to a variant index and
    overrides the heuristic for that group; the annealer drives it.
    """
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
    chosen = {}
    for group in groups:
        names = sorted(group)
        name = names[0]
        variants = variant_map[by_name[name][ATN]]
        if forced_variants and tuple(names) in forced_variants:
            forced = forced_variants[tuple(names)] % len(variants)
            for member in group:
                chosen[member] = forced
            continue
        best, best_score = 0, None
        for k, v in enumerate(variants):
            bbox = v["bbox"]
            w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
            score = max(w, h) / max(min(w, h), 1e-9)   # 1.0 is a perfect square
            if best_score is None or score < best_score:
                best, best_score = k, score
        for member in group:
            chosen[member] = best
    return chosen


def transformation_for(bbox, x, y, flip_x, flip_y):
    """Transformation landing template `bbox`'s lower-left exactly at (x, y).

    A template's bbox origin need NOT be (0,0): every leaf in LM5156's
    library starts negative. `Transformation.hitRect` maps the bbox through
    `s*v + o`, so for an unflipped axis the placed low edge is `b0 + o` and
    for a flipped one it is `-b1 + o` (b0/b1 being that axis' bbox extremes).
    Solving each for the wanted low edge gives the offsets below.

    Assuming a zero origin instead shifts the block by (bbox[0], bbox[1]) --
    and by a DIFFERENT amount per flip orientation, so neighbouring blocks
    move relative to one another and overlap.
    """
    llx, lly, urx, ury = bbox
    ox = (x + urx) if flip_x else (x - llx)
    oy = (y + ury) if flip_y else (y - lly)
    return {"oX": int(ox), "oY": int(oy),
            "sX": -1 if flip_x else 1, "sY": -1 if flip_y else 1}


_VERTICAL_ORDER = ("top_to_bottom", "bottom_to_top")


def check_rail_orientation(problem, y, flip_y, power_nets, ground_nets):
    """Report a layout whose ground rail ended up ABOVE its power rail.

    Analog layout convention puts VSS along the bottom and VCC along the
    top, and the PWL term (Eq. 9) pulls PG pins toward rails placed on
    exactly that convention. A HARD `Order` constraint can still override
    it: if the only VSS-connected module is pinned to the top of an Order
    chain, no placement satisfies both, and the constraint wins.

    That is worth saying out loud rather than shipping a quietly upside-down
    layout, so this returns a message naming the offending module, the
    constraint responsible, and the netlist edit that resolves it. Returns
    None when the layout is correctly oriented, or when there is nothing to
    compare because only one rail appears.
    """
    def pin_ys(nets):
        out = []
        for net in nets:
            for k, formal in problem.nets.get(net, ()):
                off = problem.pin_offsets.get((k, formal))
                if off is None:
                    continue
                dy = problem.H[k] - off[1] if flip_y[k] else off[1]
                out.append(float(y[k] + dy))
        return out

    ground_y = pin_ys(ground_nets)
    power_y = pin_ys(power_nets)
    if not ground_y or not power_y:
        return None

    g_mid = sum(ground_y) / len(ground_y)
    p_mid = sum(power_y) / len(power_y)
    if g_mid <= p_mid:
        return None

    grounded = {k for net in ground_nets for k, _ in problem.nets.get(net, ())}
    culprit = None
    for c in problem.constraints:
        if c.get("constraint") != "Order":
            continue
        if c.get("direction") not in _VERTICAL_ORDER:
            continue
        names = c.get("instances", [])
        if any(problem.names.index(n) in grounded
               for n in names if n in problem.names):
            culprit = c
            break

    msg = (f"rail-orientation conflict: VSS pin centroid {g_mid:.0f} is ABOVE "
           f"VCC pin centroid {p_mid:.0f}")
    if culprit is None:
        return msg + ("; no vertical Order constraint explains it, so the "
                      "placement itself is inverted")
    names = culprit["instances"]
    direction = culprit["direction"]
    grounded_named = [n for n in names
                      if n in problem.names and problem.names.index(n) in grounded]
    flip = "bottom_to_top" if direction == "top_to_bottom" else "top_to_bottom"
    return (msg + f". Order {names} {direction} pins "
            f"{', '.join(grounded_named)} (on ground) at the "
            f"{'top' if direction == 'top_to_bottom' else 'bottom'} of that "
            f"chain. Honouring Order; the layout is rail-inverted. To put VSS "
            f"at the bottom, reverse that constraint's instance list or set "
            f"its direction to {flip}.")


def true_hpwl(problem, x, y):
    """Exact half-perimeter wirelength over signal nets, with pin offsets.

    SignalWirelength.value is the LSE *upper bound* on this; only the exact
    figure is comparable to the paper's HPWL column, so both are reported.
    """
    total = 0.0
    for net, pins in problem.nets.items():
        if net in problem.pg_nets or not pins:
            continue
        px = [x[k] + problem.pin_offsets[(k, f)][0] for k, f in pins]
        py = [y[k] + problem.pin_offsets[(k, f)][1] for k, f in pins]
        total += (max(px) - min(px)) + (max(py) - min(py))
    return float(total)


def _variant_map(placement_data, abstract_names):
    out = {}
    for entry in placement_data["leaves"] + placement_data["modules"]:
        if entry["abstract_name"] in abstract_names:
            out.setdefault(entry["abstract_name"], []).append(entry)
    return out


def place_module(placement_data, module, config, overrides=None,
                 forced_variants=None, design_global_signals=frozenset(),
                 submodules=None, external_init=None):
    """Global-place then legalize one module; append it to placement_data.

    `external_init`, when given, is an (x, y) pair of arrays -- already in
    this module's own instance order, already in unscaled library units --
    used to seed global_place instead of random_init, exactly like a CP-SAT
    warm start but sourced externally (see sfp.seed.seed_from_placement).
    Ignored when `config.warm_start_cpsat` is also set; that source wins.
    """
    abstract_names = {i[ATN] for i in module["instances"]}
    variant_map = _variant_map(placement_data, abstract_names)
    chosen = select_variants(module, variant_map, forced_variants)

    # Both sources are required. propagate_down_global_signals only reaches a
    # submodule through its parent's fa_map, and implicit supplies are not in
    # fa_map at all -- HIGH_SPEED_COMPARATOR instantiates INV_81199326_PG0 with
    # only I and ZN, so the INV never learns VCC/VSS that way. Without the
    # design-level set, the INV's supply rails would be optimized as ordinary
    # signal nets and its PWL term would be zero. (Controller ruling E.)
    globals_here = set(module.get("global_signals", set())) | set(design_global_signals)
    problem = build_module_problem(module, chosen, variant_map, globals_here)
    ports = classify_ports(module)
    ssf = derive_signal_paths(problem, module, ports)
    crf = derive_current_paths(problem, module, ports)
    # A library may expose hierarchical blocks whose ports carry no role in
    # their names (P1, P2, ...). pin_role then reads every pin "unknown" and
    # derivation yields nothing at all. Resolving those ports down to the
    # device pins inside recovers the paths. Only used as a fallback, so a
    # netlist the direct heuristic already handles keeps its exact result.
    if submodules:
        if not ssf:
            ssf = derive_signal_paths(problem, module, ports,
                                      submodules=submodules)
            if ssf:
                log.info("%s: %d SSF path(s) recovered by resolving "
                         "hierarchical ports", module["name"], len(ssf))
        if not crf:
            crf = derive_current_paths(problem, module, ports,
                                       submodules=submodules)
    if overrides:
        o_ssf, o_crf = overrides
        ssf = o_ssf if o_ssf is not None else ssf
        crf = o_crf if o_crf is not None else crf
    log.info("%s: %d modules, %d SSF paths, %d CRF paths",
             module["name"], problem.n, len(ssf), len(crf))

    scaled = scale_problem(problem, config.area_total)
    direct_x = direct_y = None
    has_spread = any(c.get("constraint") == "Spread" for c in problem.constraints)
    if problem.n <= config.cpsat_direct_threshold and not has_spread:
        from sfp.warmstart import cpsat_warm_start
        direct_cfg = replace(config, warm_start_timeout=config.cpsat_direct_timeout)
        # SCALED `problem`, not unscaled: cpsat_warm_start's model hits a
        # real OR-Tools numerical issue on raw library-unit (e.g. nm-scale)
        # coordinates -- add_multiplication_equality's area constraint
        # combined with .minimize() reports INFEASIBLE on models that ARE
        # satisfiable (verified: removing only .minimize() from the exact
        # same model makes it solve instantly) once width*height's domain
        # gets into the trillions, which raw library units reach even for a
        # 2-instance module. The scaled problem (area_total-normalized)
        # keeps the domain small. This is why has_spread is excluded above:
        # cpsat_warm_start reads Spread's `distance` straight from
        # problem.constraints, which scale_problem leaves UNSCALED (Eq. 9's
        # Spread constraint travels in the original library's units
        # regardless of which ModuleProblem copy holds it) -- comparing an
        # unscaled distance against scaled W/H would be a unit mismatch, so
        # a module with Spread constraints falls back to the NLP instead
        # (which already gets this right -- see the unscaled-problem
        # comment on the warm-start-as-seed call below).
        direct = cpsat_warm_start(scaled, direct_cfg, ssf_paths=ssf)
        if direct is not None:
            direct_x, direct_y = direct[0] / scaled.scale, direct[1] / scaled.scale
            log.info("%s: placed directly by CP-SAT (n=%d <= threshold %d)",
                     module["name"], problem.n, config.cpsat_direct_threshold)
        else:
            log.info("%s: direct CP-SAT placement unavailable/infeasible/"
                     "timed out (n=%d); falling back to the NLP",
                     module["name"], problem.n)
    elif has_spread and problem.n <= config.cpsat_direct_threshold:
        log.info("%s: skipping direct CP-SAT placement (n=%d <= threshold "
                 "%d, but has a Spread constraint -- unit mismatch risk, "
                 "see place_module); falling back to the NLP",
                 module["name"], problem.n, config.cpsat_direct_threshold)

    converged = outer_iterations = legal = None
    if direct_x is not None:
        legal = legalize(problem, direct_x, direct_y,
                         joint_compaction=config.joint_compaction,
                         joint_compaction_timeout=config.joint_compaction_timeout,
                         ssf_paths=ssf)
        # legalize()'s own compaction is otherwise derived from
        # Order/Align/Spread/Symmetry alone -- ssf_paths (sfp.legalize.
        # _signal_flow_edges) makes it ALSO preserve the SSF monotonicity
        # cpsat_warm_start just enforced, by injecting a hard separating
        # edge for any consecutive pair the plane-sweep graph would
        # otherwise leave unconstrained (diagonally offset -- exactly what
        # a bending path produces) and free to reorder. It's opportunistic,
        # not authoritative, so still verify it actually survived; if not,
        # discard this result rather than silently ship a layout that
        # violates a constraint advertised as hard.
        from sfp.warmstart import signal_flow_monotonic_ok
        if ssf and not signal_flow_monotonic_ok(legal.x, legal.y, problem.W, problem.H, ssf):
            log.info("%s: direct CP-SAT placement's signal-flow monotonicity "
                     "did not survive legalize(); discarding it and falling "
                     "back to the NLP", module["name"])
            direct_x = legal = None
        else:
            converged, outer_iterations = True, 0

    if direct_x is None:
        init = None
        if config.warm_start_cpsat:
            from sfp.warmstart import cpsat_warm_start
            # Unscaled `problem`, not `scaled`: Spread's distance is in the
            # original library's units regardless of which copy is in hand
            # (scale_problem passes constraints through unchanged), so building
            # the CP-SAT model against the scaled problem would compare that
            # unscaled distance against scaled W/H. Rescale only the RESULT.
            raw_init = cpsat_warm_start(problem, config)
            if raw_init is not None:
                init = (raw_init[0] * scaled.scale, raw_init[1] * scaled.scale)
        elif external_init is not None:
            init = (external_init[0] * scaled.scale, external_init[1] * scaled.scale)
        res = global_place(scaled, ssf, crf, config, init=init)
        converged, outer_iterations = res.converged, res.outer_iterations
        # unscale back to library units before legalizing
        legal_in_x, legal_in_y = res.x / scaled.scale, res.y / scaled.scale
        legal = legalize(problem, legal_in_x, legal_in_y,
                         joint_compaction=config.joint_compaction,
                         joint_compaction_timeout=config.joint_compaction_timeout,
                         ssf_paths=ssf)
        # Same mechanism as the direct-CP-SAT path above, best-effort here:
        # global_place's SignalFlow is only a SOFT cost, so the input isn't
        # exactly monotonic the way a CP-SAT hard constraint's output is --
        # ssf_paths locks whichever (path, axis) pairs already came out
        # cleanly monotonic and leaves the rest exactly as free as before
        # (confirmed on a real capture: HIGH_SPEED_COMPARATOR's
        # NLP-converged placement was monotonic along both signal paths,
        # and legalize()'s output used to reverse both). Unlike the
        # direct-CP-SAT path, the NLP path IS the fallback -- there is
        # nowhere further to fall back to -- so a violation here can only
        # be reported, not discarded.
        from sfp.warmstart import signal_flow_monotonic_ok
        if ssf and not signal_flow_monotonic_ok(legal.x, legal.y, problem.W,
                                                problem.H, ssf):
            log.warning("%s: signal-flow monotonicity (%d path(s)) did not "
                       "survive legalize(); global_place's SignalFlow cost "
                       "only pulls softly toward this ordering and "
                       "legalize() re-derives its own compaction with no "
                       "knowledge of it, so the shipped layout may reverse "
                       "a path direction", module["name"], len(ssf))

    new_module = copy.deepcopy(module)
    pin_bbox = {}
    for k, inst in enumerate(new_module["instances"]):
        template = variant_map[inst[ATN]][chosen[inst["instance_name"]]]
        inst[CTN] = template["concrete_name"]
        inst["transformation"] = transformation_for(
            template["bbox"], int(legal.x[k]), int(legal.y[k]),
            bool(legal.flip_x[k]), bool(legal.flip_y[k]))
        tr = Transformation(**inst["transformation"])
        for fa in inst["fa_map"]:
            rect = (template.get("pin_bbox") or {}).get(fa["formal"])
            if not rect:
                continue
            if fa["actual"] in globals_here:
                continue
            r = tr.hitRect(Rect(*rect)).canonical().toList()
            cur = pin_bbox.get(fa["actual"])
            pin_bbox[fa["actual"]] = r if cur is None else [
                min(cur[0], r[0]), min(cur[1], r[1]),
                max(cur[2], r[2]), max(cur[3], r[3])]

    rail_warning = check_rail_orientation(
        problem, legal.y.astype(float), legal.flip_y,
        set(config.power_nets), set(config.ground_nets))
    if rail_warning:
        log.warning("%s: %s", module["name"], rail_warning)

    new_module["bbox"] = [0, 0, legal.width, legal.height]
    new_module["abstract_name"] = new_module["name"]
    new_module["concrete_name"] = new_module["name"] + "_0"
    new_module["pin_bbox"] = pin_bbox
    del new_module["name"]
    placement_data["modules"].append(new_module)

    from sfp.costs import SignalFlow, SignalWirelength
    fx_, fy_ = legal.x.astype(float), legal.y.astype(float)
    # xsym is only meaningful in scaled coordinates; neither term below reads it,
    # so pass zeros rather than mixing unit systems (controller ruling C).
    zero_sym = np.zeros(len(problem.sym_groups))
    # As of the degenerate-path fix this is a MEAN 1-cos per triple in [0, 2]
    # (see SignalFlow), not the old triple-count-dependent sum. `ssf=` numbers
    # from before that change are not comparable -- see
    # docs/superpowers/specs/2026-08-30-placement-area-results.md.
    ssf_cost = SignalFlow(problem, ssf).value(fx_, fy_, zero_sym)
    hpwl_lse = SignalWirelength(problem, gamma_wl=1.0).value(fx_, fy_, zero_sym)
    # Hand the derived paths back as INSTANCE/PIN name chains, not index chains:
    # names survive the index reordering that variant selection can cause, and the
    # plot layer resolves them against the placed layout.
    def _named(paths):
        return [(w, [(problem.names[k], f) for k, f in pins]) for w, pins in paths]

    return {"area": legal.width * legal.height,
            "hpwl": true_hpwl(problem, fx_, fy_), "hpwl_lse": hpwl_lse,
            "ssf": ssf_cost, "converged": converged,
            "outer": outer_iterations,
            "ssf_paths": _named(ssf), "crf_paths": _named(crf)}


def analytical_place(top_level, input_data, config=None, overrides=None,
                     forced_variants=None, external_init=None):
    """Place every module under `top_level`, bottom-up.

    `external_init`, when given, seeds ONLY the top-level module's
    global_place (see place_module's own docstring) -- it's an (x, y) pair
    already in top_level's own instance order and unscaled library units,
    typically produced by sfp.seed.seed_from_placement.
    """
    cfg = config or NLPConfig()
    placement_data = {"modules": [], "leaves": [], "scale_factor": 1}
    for leaf in input_data["leaves"]:
        placement_data["leaves"].append({
            "abstract_name": leaf[ATN], "concrete_name": leaf[CTN],
            "constraints": leaf.get("constraints", []), "bbox": leaf["bbox"],
            "terminals": leaf.get("terminals"), "pin_bbox": leaf["pin_bbox"]})

    modules = {m["name"]: m for m in input_data["modules"]}
    order, found, _ = topological_order(modules, top_level)
    global_signals = {x["actual"] for x in input_data.get("global_signals", [])}
    if global_signals:
        propagate_down_global_signals(modules, top_level, global_signals)

    # PowerPorts/GroundPorts live on the top module only; every submodule needs
    # them too or its supply and ground collapse onto one rail (ruling F).
    from sfp.costs import power_ground_nets
    top_power, top_ground = power_ground_nets(modules[top_level].get("constraints", []))
    cfg = replace(cfg, power_nets=frozenset(top_power),
                  ground_nets=frozenset(top_ground))

    metrics = {}
    for name in order:
        if name not in found:
            continue
        log.info("Placing %s", name)
        is_top = name == top_level
        metrics[name] = place_module(
            placement_data, modules[name], cfg,
            overrides if is_top else None,
            forced_variants if is_top else None,
            design_global_signals=global_signals,
            submodules=modules,
            external_init=external_init if is_top else None)
    return trim_placement_data(placement_data, top_level), metrics
