#!/usr/bin/env python3
"""Signal-flow-aware analytical placer (Zhu et al., ICCAD '20)."""
import argparse
import json
import logging

from sfp.netlist import load_input_data
from sfp.nlp import NLPConfig
from sfp.paths import load_path_overrides
from sfp.placer import ATN, analytical_place, select_variants


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", "--netlist", "-v", "--verilog", dest="verilog", metavar="NETLIST_JSON", type=str, default="",
                    help='<filename.netlist.json> (-v/--verilog: the old name)')
    ap.add_argument("-t", "--top", type=str, default="", help='<top module name>')
    ap.add_argument("-m", "--map", type=str, default="", help='<map file>')
    ap.add_argument("-i", "--inputs", type=str, default="3_pnr/inputs", help='<inputs dir>')
    ap.add_argument("-o", "--output", type=str, default="placement_output.json")
    ap.add_argument("-s", "--sa", action="store_true",
                    help="anneal over concrete variants (default: single-shot NLP)")
    ap.add_argument("-d", "--draw", action="store_true", help="open in the browser")
    ap.add_argument("--plot", type=str, default="",
                    help="write a matplotlib rendering (.png/.pdf/.svg)")
    ap.add_argument("--show-pins", action="store_true", help="overlay pin locations")
    ap.add_argument("--show-paths", action="store_true",
                    help="overlay derived signal- and current-flow paths")
    ap.add_argument("--signal-flow", type=str, default="",
                    help="JSON file overriding the derived paths")
    ap.add_argument("--no-ssf", action="store_true",
                    help="drop the SSF term (paper's 'Without SSF' ablation)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--warm-start-cpsat", action="store_true",
                    help="seed global placement with a CP-SAT exact "
                         "minimum-area packing instead of a random draw")
    ap.add_argument("--warm-start-timeout", type=float, default=5.0,
                    help="per-module time budget (seconds) for the CP-SAT "
                         "warm start (default: 5.0)")
    ap.add_argument("--flatten", action="store_true",
                    help="flatten the top module's whole hierarchy down to "
                         "one module of leaf instances before placing -- "
                         "drops Order/Align/Spread/SymmetricBlocks "
                         "constraints (see sfp/flatten.py)")
    ap.add_argument("--joint-compaction", action="store_true",
                    help="compact both axes jointly via CP-SAT instead of "
                         "legalize()'s sequential x-then-y MILP passes -- "
                         "same topology, never a larger area (see "
                         "sfp/legalize.py::compact_joint)")
    ap.add_argument("--joint-compaction-timeout", type=float, default=10.0,
                    help="per-module time budget (seconds) for joint "
                         "compaction (default: 10.0)")
    ap.add_argument("--seed-from", type=str, default="",
                    help="seed the top module's placement from a PRIOR "
                         "placement_data JSON (this pipeline's own output, "
                         "or a different placer's -- e.g. "
                         "pythonic_placer_wrapper.py's sequence-pair/ILP "
                         "annealer) instead of a random draw. Requires "
                         "--flatten (see sfp/seed.py): validated on the "
                         "real design as seeding the flat top module, not "
                         "a hierarchical one with too few top-level "
                         "instances to have any freedom to improve. "
                         "Also consider raising --warm-start-min-outer "
                         "(try a sweep -- the right value is landscape-"
                         "dependent, not monotonic with area or "
                         "signal-flow score; 7 cut area ~21%% AND improved "
                         "the signal-flow score ~30%% versus --flatten "
                         "alone on the design this was validated against, "
                         "beating every other approach tried on both axes "
                         "at once) -- see sfp/seed.py and "
                         "docs/superpowers/specs/2026-08-30-placement-area-"
                         "results.md.")
    ap.add_argument("--seed-from-placer", action="store_true",
                    help="like --seed-from, but generates the seed internally "
                         "instead of requiring a pre-generated placement_data "
                         "file: runs pythonic_placer_wrapper.py's own "
                         "hierarchical sequence-pair/ILP placer (bottom-up, "
                         "tractable even where the flat NLP itself has no "
                         "combinatorial seed source of its own) on the "
                         "UNFLATTENED design, then resolves its output through "
                         "the same sfp.seed.seed_from_placement machinery "
                         "--seed-from uses. Requires --flatten; not supported "
                         "with -s/--sa; mutually exclusive with --seed-from "
                         "and --seed-from-box-packer. This is the mechanism "
                         "that produced the best result on record (see "
                         "docs/superpowers/specs/2026-08-30-placement-area-"
                         "results.md) -- expect it to take a while, since it "
                         "runs a real placer solve first.")
    ap.add_argument("--seed-from-box-packer", action="store_true",
                    help="like --seed-from-placer, but seeds from "
                         "box_packer.py's simulated-annealing rectangle "
                         "packing on the flat module's own instances instead "
                         "of a full placer solve -- much cheaper (no combinatorial "
                         "search), but weaker: box_packer optimizes pure area "
                         "with no wirelength/signal-flow awareness, so "
                         "empirically it trades HPWL for area rather than "
                         "improving both the way --seed-from-placer does (see "
                         "docs/superpowers/spikes/2026-09-02-box-packer-"
                         "seeding.md). Requires --flatten; not supported with "
                         "-s/--sa; mutually exclusive with --seed-from and "
                         "--seed-from-placer.")
    ap.add_argument("--warm-start-min-outer", type=int, default=5,
                    help="minimum outer NLP iterations before declaring "
                         "convergence when an init (CP-SAT warm start or "
                         "--seed-from) was supplied, even if the placement "
                         "is already feasible -- otherwise the NLP can "
                         "exit at iteration 1 without ever refining "
                         "wirelength/signal-flow from that starting point "
                         "(default: 5)")
    ap.add_argument("--qp-init", action="store_true",
                    help="seed global_place from a quadratic-wirelength solve "
                         "with the top module's I/O ports pinned on the die "
                         "boundary (sfp.qp_init) instead of a random draw. "
                         "Unlike --seed-from*, does NOT require --flatten -- "
                         "the Spread/SymmetricBlocks constraints stay -- and "
                         "the seed is symmetry-projected. Cheap (one sparse "
                         "SPD solve per axis) and deterministic. Mutually "
                         "exclusive with the other seed sources.")
    ap.add_argument("--bstar-init", action="store_true",
                    help="seed global_place from a wirelength-aware B*-tree "
                         "simulated anneal (sfp.bstar) instead of a random "
                         "draw. Like --qp-init, does NOT require --flatten "
                         "and is NOT symmetry-projected -- unlike "
                         "--seed-from-box-packer, the anneal's cost includes "
                         "HPWL (not just area), so it should not trade "
                         "wirelength away for density the way the box "
                         "packer does. Cheap (a few hundred to a few "
                         "thousand O(n) contour repacks). Mutually "
                         "exclusive with the other seed sources.")
    ap.add_argument("--bstar-iters", type=int, default=1500,
                    help="SA iteration budget for --bstar-init (default: 1500)")
    ap.add_argument("--bstar-spacing", type=float, default=0.0,
                    help="routing-channel margin (library units) between "
                         "packed instances for --bstar-init -- default 0.0 "
                         "(plain edge-to-edge packing; NOT confirmed to fix "
                         "the extraction failure it was added for -- see "
                         "sfp.bstar.anneal_bstar's docstring). Experimental.")
    ap.add_argument("--bbox-weight", type=float, default=0.0, metavar="W",
                    help="add a bounding-box-area (whitespace) term to the "
                         "NLP objective with relative weight W (0 = off, the "
                         "default). The Overlap penalty forbids overlap but "
                         "not empty space between modules, so a compact "
                         "--seed-from start otherwise relaxes to a sparser "
                         "layout. W sets the term's Eq. 15 asymptote "
                         "(w_swl / W); try 1-4. See sfp.costs.BoundingBoxArea.")
    ap.add_argument("--bbox-gamma", type=float, default=1.0,
                    help="LSE smoothing for the --bbox-weight term's span "
                         "brackets (default: 1.0)")
    ap.add_argument("-l", "--loglevel", type=str, default="INFO",
                    choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"])
    args = ap.parse_args()

    logging.basicConfig(format="{asctime}-{levelname} {message}", style="{",
                        datefmt="%Y-%m-%d,%H:%M:%S",
                        level=logging.getLevelName(args.loglevel))
    if not (args.verilog and args.top and args.map and args.inputs):
        ap.print_help()
        return 1

    seed_flags_set = sum([bool(args.seed_from), args.seed_from_placer,
                          args.seed_from_box_packer, args.qp_init,
                          args.bstar_init])
    if seed_flags_set > 1:
        logging.error("--seed-from, --seed-from-placer, --seed-from-box-packer, "
                      "--qp-init and --bstar-init are mutually exclusive -- "
                      "pick one seed source")
        return 1
    if args.seed_from and not args.flatten:
        logging.error("--seed-from requires --flatten (see --help for why)")
        return 1
    if args.seed_from and args.sa:
        logging.error("--seed-from is not supported with -s/--sa")
        return 1
    if args.seed_from_placer and not args.flatten:
        logging.error("--seed-from-placer requires --flatten (see --help for why)")
        return 1
    if args.seed_from_placer and args.sa:
        logging.error("--seed-from-placer is not supported with -s/--sa")
        return 1
    if args.seed_from_box_packer and not args.flatten:
        logging.error("--seed-from-box-packer requires --flatten (see --help for why)")
        return 1
    if args.seed_from_box_packer and args.sa:
        logging.error("--seed-from-box-packer is not supported with -s/--sa")
        return 1

    input_data = load_input_data(args.verilog, args.map, args.inputs)
    # Kept unflattened for --seed-from-placer, which needs to run
    # pythonic_placer_wrapper's own placer on the real hierarchy (tractable
    # bottom-up; the flat problem below has no combinatorial seed source of
    # its own -- that's the whole reason --flatten drops Order/Align/Spread/
    # SymmetricBlocks in the first place). flatten_input_data returns a new
    # dict rather than mutating input_data, so this reference stays valid
    # regardless of the --flatten branch below.
    unflattened_input_data = input_data
    if args.flatten:
        from sfp.flatten import flatten_input_data
        flattened = flatten_input_data(input_data, args.top)
        input_data = flattened.input_data
        logging.info("Flattened %s to %d leaf instances (%d constraint(s) dropped)",
                    args.top, flattened.leaf_count, flattened.dropped_constraints)
    config = NLPConfig(seed=args.seed, use_ssf=not args.no_ssf,
                       warm_start_cpsat=args.warm_start_cpsat,
                       warm_start_timeout=args.warm_start_timeout,
                       warm_start_min_outer=args.warm_start_min_outer,
                       joint_compaction=args.joint_compaction,
                       joint_compaction_timeout=args.joint_compaction_timeout,
                       w_bbox=args.bbox_weight, bbox_gamma=args.bbox_gamma)

    overrides = None
    if args.signal_flow:
        logging.info("Reading path overrides from %s", args.signal_flow)
        overrides = _resolve_overrides(args.signal_flow, args.top, input_data)

    external_init = None
    if args.seed_from:
        external_init = _resolve_seed(args.seed_from, args.top, input_data)
        if external_init is None:
            logging.warning("--seed-from %s: no usable seed found; "
                            "falling back to a random init", args.seed_from)
    elif args.seed_from_placer:
        external_init = _seed_from_pythonic_placer(unflattened_input_data, args.top, input_data)
        if external_init is None:
            logging.warning("--seed-from-placer: no usable seed found; "
                            "falling back to a random init")
    elif args.seed_from_box_packer:
        external_init = _seed_from_box_packer(input_data, args.top)
        if external_init is None:
            logging.warning("--seed-from-box-packer: no usable seed found; "
                            "falling back to a random init")
    elif args.qp_init:
        external_init = _seed_from_qp(input_data, args.top)
        if external_init is None:
            logging.warning("--qp-init: no usable seed produced; "
                            "falling back to a random init")
    elif args.bstar_init:
        external_init = _seed_from_bstar_sa(input_data, args.top,
                                            n_iters=args.bstar_iters, seed=args.seed,
                                            spacing=args.bstar_spacing)

    if args.sa:
        from sfp.anneal import anneal_place
        placement_data, metrics = anneal_place(args.top, input_data, config,
                                               overrides=overrides)
    else:
        placement_data, metrics = analytical_place(
            args.top, input_data, config, overrides=overrides,
            external_init=external_init)

    logging.info("Writing output file : %s", args.output)
    with open(args.output, "wt") as fp:
        json.dump(placement_data, fp, indent=2)

    for name, m in metrics.items():
        logging.info(
            "%s: area=%d hpwl=%.1f hpwl_lse=%.1f ssf=%.4f converged=%s (%d iters)",
            name, m["area"], m["hpwl"], m["hpwl_lse"], m["ssf"],
            m["converged"], m["outer"])

    if args.plot or args.draw:
        from sfp.plot import render, resolve_named_paths
        top_name = next(m["concrete_name"] for m in placement_data["modules"]
                        if m["abstract_name"] == args.top)
        # Without this the --show-paths flag is a silent no-op: render toggles the
        # layer on but has no geometry to draw.
        paths = None
        if args.show_paths:
            top_metrics = metrics.get(args.top, {})
            paths = {
                "ssf": resolve_named_paths(placement_data, top_name,
                                           top_metrics.get("ssf_paths", [])),
                "crf": resolve_named_paths(placement_data, top_name,
                                           top_metrics.get("crf_paths", [])),
            }
            logging.info("Overlaying %d SSF and %d CRF paths",
                         len(paths["ssf"]), len(paths["crf"]))
        if args.plot:
            render(placement_data, top_name, backend="matplotlib",
                   show_pins=args.show_pins, show_paths=args.show_paths,
                   paths=paths, out=args.plot)
            logging.info("Wrote plot to %s", args.plot)
        if args.draw:
            render(placement_data, top_name, backend="plotly",
                   show_pins=args.show_pins, show_paths=args.show_paths,
                   paths=paths).show()
    return 0


def _resolve_overrides(signal_flow, top, input_data):
    """Load path overrides against the top module's index space, or None."""
    if not signal_flow:
        return None
    from sfp.netlist import build_module_problem
    from sfp.placer import select_variants
    module = next(m for m in input_data["modules"] if m["name"] == top)
    variant_map = {}
    for leaf in input_data["leaves"]:
        variant_map.setdefault(leaf["abstract_template_name"], []).append(leaf)
    for m in input_data["modules"]:
        variant_map.setdefault(m["name"], [{"bbox": [0, 0, 1, 1], "pin_bbox": {}}])
    chosen = select_variants(module, variant_map)
    problem = build_module_problem(module, chosen, variant_map, set())
    return load_path_overrides(signal_flow, problem)


def _build_top_problem(input_data, top):
    """ModuleProblem for `top` as it stands in `input_data` -- shared by
    every --seed-from* variant, since they all need the same (names, W, H)
    to either resolve a prior placement's absolute positions against or to
    pack directly."""
    from sfp.netlist import build_module_problem

    module = next(m for m in input_data["modules"] if m["name"] == top)
    variant_map = {}
    for leaf in input_data["leaves"]:
        variant_map.setdefault(leaf["abstract_template_name"], []).append(leaf)
    for m in input_data["modules"]:
        variant_map.setdefault(m["name"], [{"bbox": [0, 0, 1, 1], "pin_bbox": {}}])
    chosen = select_variants(module, variant_map)
    return build_module_problem(module, chosen, variant_map, set())


def _resolve_seed(seed_file, top, input_data):
    """(x, y) init for the top module, resolved from a prior placement_data
    JSON at `seed_file` -- or None (with a warning already logged by
    sfp.seed.seed_from_placement) if its instance names don't fully cover
    `top`'s own instances, e.g. a seed file built from a different netlist.
    """
    from sfp.seed import seed_from_placement

    problem = _build_top_problem(input_data, top)

    with open(seed_file) as fp:
        placement_data = json.load(fp)
    top_entries = [m for m in placement_data["modules"] if m.get("abstract_name") == top]
    if not top_entries:
        logging.warning("--seed-from %s: no module named %r found in the "
                        "seed file's abstract_name field", seed_file, top)
        return None
    top_concrete = top_entries[0]["concrete_name"]
    return seed_from_placement(problem, placement_data, top_concrete)


def _seed_from_pythonic_placer(unflattened_input_data, top, flat_input_data):
    """(x, y) init for the flat top module, generated internally instead of
    requiring a pre-generated --seed-from file: runs pythonic_placer_
    wrapper's own hierarchical sequence-pair/ILP placer (bottom-up -- the
    same placer, the same call shape as its own `-s` CLI flag with the
    default 'cpsat' solver, that produced the best result on record, see
    docs/superpowers/specs/2026-08-30-placement-area-results.md) on the
    UNFLATTENED design, then resolves its output the same way --seed-from
    does. Returns None (logging a warning) if that placer produces no
    module named `top`, or if seed_from_placement can't match every one of
    the flat problem's instances (see its own docstring).
    """
    from pythonic_placer_wrapper import pythonic_placer as run_pythonic_placer
    from sfp.seed import seed_from_placement

    problem = _build_top_problem(flat_input_data, top)

    logging.info("--seed-from-placer: running pythonic_placer_wrapper's own "
                "hierarchical placer on %r first (a real placer solve -- this "
                "can take a while)", top)
    placement_data = run_pythonic_placer(top, unflattened_input_data,
                                         enum_placer=False, solver='cpsat')

    top_entries = [m for m in placement_data["modules"] if m.get("abstract_name") == top]
    if not top_entries:
        logging.warning("--seed-from-placer: pythonic_placer_wrapper produced "
                        "no module named %r", top)
        return None
    top_concrete = top_entries[0]["concrete_name"]
    return seed_from_placement(problem, placement_data, top_concrete)


def _seed_from_bstar_sa(input_data, top, n_iters=1500, seed=0, spacing=0.0):
    """(x, y) init for `top` from a wirelength-aware B*-tree simulated
    anneal (sfp.bstar). Uses the UNFLATTENED problem, like --qp-init --
    B*-tree packing needs only each instance's own (w, h), so hierarchy is
    irrelevant and no constraints are dropped. Unlike --qp-init, the seed
    is NOT symmetry-projected (same contract as --seed-from-box-packer):
    global_place's own O_ASYM term still pulls a converged NLP toward
    symmetry regardless of the seed's starting point."""
    from sfp.bstar import anneal_bstar

    problem = _build_top_problem(input_data, top)
    logging.info("--bstar-init: B*-tree SA, %d instance(s), %d iteration(s), "
                "spacing=%.0f", problem.n, n_iters, spacing)
    x, y = anneal_bstar(problem, n_iters=n_iters, seed=seed, spacing=spacing)
    return x, y


def _seed_from_qp(input_data, top):
    """(x, y) init for `top` from a boundary-pinned quadratic-wirelength
    solve (sfp.qp_init). Uses the UNFLATTENED problem so Spread /
    SymmetricBlocks survive -- the seed is symmetry-projected internally.
    Returns None on any failure (SciPy missing, singular solve), same
    fall-back-to-random contract as every other seed source here.
    """
    from sfp.qp_init import qp_seed, default_port_anchors

    problem = _build_top_problem(input_data, top)
    module = next(m for m in input_data["modules"] if m["name"] == top)
    port_nets = list(module.get("parameters", []))
    power, ground = set(), set()
    for c in module.get("constraints", []):
        if c.get("constraint") == "PowerPorts":
            power.update(c.get("ports", []))
        elif c.get("constraint") == "GroundPorts":
            ground.update(c.get("ports", []))
    anchors = default_port_anchors(problem, port_nets, power, ground)
    logging.info("--qp-init: quadratic solve, %d instance(s), %d boundary "
                 "port(s)", problem.n, len(anchors))
    return qp_seed(problem, anchors)


def _seed_from_box_packer(flat_input_data, top, sa_seed=1, n_iters=600):
    """(x, y) init for the flat top module, packed directly with
    box_packer.py's simulated annealing instead of running a full placer
    solve. Much cheaper than --seed-from-placer, but weaker: box_packer
    optimizes pure area with no wirelength/signal-flow awareness, so
    empirically it trades HPWL for area rather than improving both the way
    --seed-from-placer does (see
    docs/superpowers/spikes/2026-09-02-box-packer-seeding.md). Returns None
    (logging a warning) if box_packer produces an overlapping packing --
    should not happen given box_packer's own overlap-free-by-construction
    guarantee, but checked rather than trusted, same as every other seed
    source here falling back to random_init on any failure.
    """
    import numpy as np
    import box_packer as bp

    flat_module = next(m for m in flat_input_data["modules"] if m["name"] == top)
    variant_map = {}
    for leaf in flat_input_data["leaves"]:
        variant_map.setdefault(leaf["abstract_name"], []).append(leaf)
    chosen = select_variants(flat_module, variant_map)

    names = [i["instance_name"] for i in flat_module["instances"]]
    boxes = []
    for inst in flat_module["instances"]:
        template = variant_map[inst[ATN]][chosen[inst["instance_name"]]]
        bbox = template["bbox"]
        boxes.append((int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])))

    total_area = sum(w * h for w, h in boxes)
    max_w = max(w for w, h in boxes)
    bin_w = max(int(total_area ** 0.5 * 1.2), max_w + 1)

    logging.info("--seed-from-box-packer: packing %d instance(s) with "
                "box_packer's simulated annealing (bin width %d)", len(names), bin_w)
    best_h, best_packer, _, _ = bp.simulated_annealing_pack(
        boxes, bin_w=bin_w, n_iters=n_iters, allow_rotation=False, sa_seed=sa_seed)
    ok, bad = bp.check_no_overlaps(best_packer.placed)
    if not ok:
        logging.warning("--seed-from-box-packer: box_packer produced an "
                        "overlapping packing (%s)", bad)
        return None

    x = np.zeros(len(names))
    y = np.zeros(len(names))
    for (px, py, w, h, idx) in best_packer.placed:
        x[idx] = px
        y[idx] = py
    return x, y


if __name__ == "__main__":
    raise SystemExit(main())
