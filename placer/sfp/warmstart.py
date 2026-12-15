"""CP-SAT warm start for sfp.nlp.global_place: an exact discrete
rectangle-packing solve (minimum bounding-box area) used as an initial
(x, y) instead of random_init's N(0, 0.01*area) draw.

See docs/superpowers/specs/2026-08-30-cpsat-warm-start-design.md.
"""
import logging
import sys

import numpy as np

log = logging.getLogger(__name__)

# CP-SAT needs integer coordinates; problem.W/H are floats (possibly the
# module's own library units, possibly scale_problem-scaled -- callers pass
# whichever is appropriate, see sfp/placer.py::place_module). A fixed
# generous multiplier keeps sub-unit geometry distinguishable without the
# resulting integer domain getting large enough to slow CP-SAT down.
_FIXED_POINT_SCALE = 1000

_cp_model = None
_import_failed = False


def _preload_wheel_ortools():
    """Load the ortools wheel's own bundled libortools.so (by absolute path,
    RTLD_GLOBAL) before cp_model is imported: the dynamic loader then reuses
    that already-loaded library for cp_model_helper's libortools.so.9
    dependency instead of searching LD_LIBRARY_PATH, where a different
    OR-Tools C++ build in /usr/local/lib was being found first and the
    import failed on an undefined LinearExpr symbol -- silently turning every
    CP-SAT path (small-module direct placement, warm starts, joint
    compaction) into its fallback on this machine. Best effort: any failure
    here just leaves the plain import to succeed or fail as before."""
    try:
        import ctypes
        import glob
        import importlib.util
        import os
        spec = importlib.util.find_spec("ortools")
        if spec is None or not spec.origin:
            return
        for lib in sorted(glob.glob(os.path.join(os.path.dirname(spec.origin), ".libs", "libortools.so*"))):
            ctypes.CDLL(lib, mode=ctypes.RTLD_GLOBAL)
            return
    except Exception:          # noqa: BLE001 -- strictly best effort
        return


def _get_cp_model():
    """Import ortools.sat.python.cp_model once per process; cache failure.

    On this development machine (and potentially others sharing its setup) a
    system-wide OR-Tools C++ build under /usr/local/lib shadows the pip
    wheel's own bundled libortools.so, producing an ImportError naming an
    undefined LinearExpr symbol. That is an environment problem, not a
    solver failure, so it is handled exactly like a CP-SAT timeout: logged
    once, then every call transparently falls back to random_init instead of
    ever raising out of this module.
    """
    global _cp_model, _import_failed
    if _cp_model is not None or _import_failed:
        return _cp_model
    _preload_wheel_ortools()
    try:
        from ortools.sat.python import cp_model
    except ImportError as exc:
        _import_failed = True
        log.warning(
            "CP-SAT warm start unavailable (%s); falling back to random_init. "
            "If this names an undefined symbol from ortools' cp_model_helper, "
            "another OR-Tools C++ build on this machine is likely shadowing "
            "the pip wheel's own bundled library -- set LD_LIBRARY_PATH to "
            "include <site-packages>/ortools/.libs before the process starts.",
            exc)
        return None
    # Check if sys.modules marks the module as failed (None)
    if sys.modules.get("ortools.sat.python.cp_model") is None:
        _import_failed = True
        log.warning(
            "CP-SAT warm start unavailable (cp_model import marked as failed); "
            "falling back to random_init. "
            "If this names an undefined symbol from ortools' cp_model_helper, "
            "another OR-Tools C++ build on this machine is likely shadowing "
            "the pip wheel's own bundled library -- set LD_LIBRARY_PATH to "
            "include <site-packages>/ortools/.libs before the process starts.")
        return None
    _cp_model = cp_model
    return _cp_model


def _add_order_align_spread(model, problem, pos, size, axis, span, scale=_FIXED_POINT_SCALE):
    """Order, Align and Spread rows for one axis -- mirrors
    sfp/legalize.py::_add_order_align_spread's row-for-row semantics,
    against CP-SAT IntVars instead of scipy `milp` rows.

    `scale` converts a Spread constraint's `distance` (always in the
    problem's own unscaled library units, see the "Unscaled, not scaled"
    section of the warm-start design spec) into whatever integer domain
    `pos`/`size` use. cpsat_warm_start's own fixed-point-scaled callers rely
    on the default; sfp.legalize.compact_joint operates directly in
    already-integer library units and passes scale=1.
    """
    index = {name: i for i, name in enumerate(problem.names)}
    for c in problem.constraints:
        kind = c.get("constraint")
        if kind == "Order":
            horizontal = c["direction"] in ("left_to_right", "right_to_left")
            if horizontal != (axis == "x"):
                continue
            insts = [index[n] for n in c["instances"]]
            forward = c["direction"] in ("left_to_right", "bottom_to_top")
            for a, b in zip(insts[:-1], insts[1:]):
                i, j = (a, b) if forward else (b, a)
                model.add(pos[j] - pos[i] >= int(size[i]))
        elif kind == "Align":
            line = c["line"]
            if (line in ("v_left", "v_right")) != (axis == "x"):
                continue
            insts = [index[n] for n in c["instances"]]
            upper = line in ("h_top", "v_right")
            i0 = insts[0]
            for i1 in insts[1:]:
                d = int(size[i1]) - int(size[i0]) if upper else 0
                model.add(pos[i0] - pos[i1] == d)
        elif kind == "Spread":
            if (c["direction"] == "horizontal") != (axis == "x"):
                continue
            dist = int(round(float(c["distance"]) * scale))
            insts = [index[n] for n in c["instances"]]
            for a in range(len(insts)):
                for b in range(a + 1, len(insts)):
                    i, j = insts[a], insts[b]
                    lit = model.new_bool_var(f"spread{i}_{j}_{axis}")
                    model.add(pos[j] - pos[i] >= dist + int(size[i])).only_enforce_if(lit)
                    model.add(pos[i] - pos[j] >= dist + int(size[j])).only_enforce_if(lit.negated())


def _add_symmetry(model, problem, x, w, y, h, span):
    """SymmetricBlocks rows -- mirrors sfp/legalize.py::detail_place's
    symmetry block (both axes handled together, exactly as this single
    CP-SAT model does), against CP-SAT IntVars."""
    for gi, g in enumerate(problem.sym_groups):
        along, size_a = (x, w) if g.direction == "V" else (y, h)
        across, size_c = (y, h) if g.direction == "V" else (x, w)
        s = model.new_int_var(0, 2 * span, f"sym{gi}")
        for i, j in g.pairs:
            model.add(2 * along[i] + 2 * along[j] + int(size_a[i] + size_a[j]) == 2 * s)
            model.add(2 * across[i] - 2 * across[j] == int(size_c[j] - size_c[i]))
        for i in g.selfsym:
            model.add(2 * along[i] + int(size_a[i]) == s)


def signal_flow_monotonic_ok(x, y, W, H, ssf_paths, tol=1e-6):
    """True iff every path in `ssf_paths` has x AND y each independently
    monotonic (non-decreasing or non-increasing, picked per path per axis)
    over its INSTANCE sequence's CENTERS -- the exact property
    _add_signal_flow_monotonic enforces as a hard CP-SAT constraint.
    Centers, not bottom-left corners: a huge cell's corner can sit
    "before" a tiny cell's even when the huge cell visually/physically
    extends past it (ldo's MPASS/RFB1/RFB2 next to the tiny MTAIL/MN0
    cluster is exactly this shape), which corners would misread as a
    bend or a reversal when the cells' actual positions relative to each
    other are not.

    Needed because sfp.legalize.legalize() has no knowledge this
    constraint exists: it re-derives its own compaction from Order/Align/
    Spread/Symmetry alone (the only constraints it knows about) and can
    produce a different arrangement that is equally legal by ITS rules but
    violates this one (confirmed: a real five_transistor_ota placement
    with y = [4.28, 0, 0, 0, 4.28, 4.28] pre-legalize -- correctly
    monotonic -- came out y = [3.87, 1.0, 0, 0, 3.87, 3.87] post-legalize,
    a real reversal). Callers use this to verify a CP-SAT-direct result
    SURVIVED legalize() and fall back to the NLP path if it didn't, rather
    than silently shipping a layout that violates a constraint advertised
    as hard."""
    cx = np.asarray(x, dtype=float) + np.asarray(W, dtype=float) / 2.0
    cy = np.asarray(y, dtype=float) + np.asarray(H, dtype=float) / 2.0
    for _, pins in ssf_paths:
        insts = [k for k, _ in pins]
        if len(insts) < 2:
            continue
        for vals in (cx[insts], cy[insts]):
            d = np.diff(vals)
            if not (np.all(d >= -tol) or np.all(d <= tol)):
                return False
    return True


def _add_signal_flow_monotonic(model, x, y, w, h, ssf_paths):
    """Hard, CP-SAT-native stand-in for sfp.costs.SignalFlow's 1-cos(theta)
    bend penalty. That cost needs sqrt/dot-product ratios -- not
    linear/integer arithmetic, so CP-SAT cannot minimize it directly -- but
    its actual INTENT (never let a signal path fully reverse direction) is
    a hard MONOTONE-PATH constraint on each instance's CENTER (not its
    bottom-left corner -- a huge cell's corner can sit "before" a tiny
    cell's even when the huge cell visually/physically extends past it;
    the center is what "this cell comes after that one" actually means):
    x and y are EACH independently monotonic along the path (ties allowed
    -- NOT strictly monotonic), each in its own freely-chosen direction (a
    bool per axis per path, not one shared choice). A path can still
    "bend" freely -- x can progress while y holds, then y progress while x
    holds, any staircase -- since the two axes' directions are chosen
    independently; what's forbidden is either axis, ON ITS OWN, ever
    reversing.

    Centers are doubled (2*x[i]+w[i], 2*y[i]+h[i]) rather than divided, to
    stay in CP-SAT's integer domain -- the same convention
    _add_symmetry uses for its mirror axis. Comparing 2*center_b vs.
    2*center_a is equivalent to comparing center_b vs. center_a (both
    sides just scaled by the same positive constant), so this changes
    nothing about which layouts are feasible, only how the center is
    represented internally.

    A single shared "pick one primary axis, leave the other free" version
    was tried first and is wrong: leaving the second axis completely
    unconstrained lets IT reverse (down then back up) while the chosen
    axis stays technically monotonic -- exactly the kind of near-180-
    degree local bend the original angle cost would have caught but a
    single-axis projection misses. Requiring both axes independently
    monotone is the standard "monotone rectilinear path" formulation and
    catches that case: y reversing direction violates y's own monotonicity
    regardless of what x is doing.

    Same-instance consecutive pins (two pins of one device back-to-back in
    a path) trivially satisfy any direction choice (the doubled center is
    the identical expression on both sides), so no special-casing is
    needed. A path this cannot satisfy alongside the module's other hard
    constraints (symmetry, no-overlap) makes the WHOLE model INFEASIBLE --
    cpsat_warm_start's caller already treats that exactly like any other
    infeasibility, falling back to the NLP, where this same path only
    costs a soft SSF penalty instead of blocking placement outright."""
    for pi, (_, pins) in enumerate(ssf_paths):
        insts = [k for k, _ in pins]
        if len(insts) < 2:
            continue
        x_inc = model.new_bool_var(f"ssf_xdir{pi}")
        y_inc = model.new_bool_var(f"ssf_ydir{pi}")
        for a, b in zip(insts[:-1], insts[1:]):
            cxa, cxb = 2 * x[a] + int(w[a]), 2 * x[b] + int(w[b])
            cya, cyb = 2 * y[a] + int(h[a]), 2 * y[b] + int(h[b])
            model.add(cxb >= cxa).only_enforce_if(x_inc)
            model.add(cxb <= cxa).only_enforce_if(x_inc.negated())
            model.add(cyb >= cya).only_enforce_if(y_inc)
            model.add(cyb <= cya).only_enforce_if(y_inc.negated())


def cpsat_warm_start(problem, config, ssf_paths=None):
    """Exact min-area discrete packing warm start for `problem`.

    `ssf_paths`, when given (same format as sfp.costs.SignalFlow's `paths`:
    `[(weight, [(instance_idx, formal), ...]), ...]`), adds a hard
    monotonic-progress constraint per path -- see
    _add_signal_flow_monotonic. Not applied when omitted (the default),
    which is every EXISTING caller (the warm-start-as-NLP-seed path in
    sfp.placer.place_module): a seed the NLP will refine further shouldn't
    be hard-constrained just to get a starting point. Only
    place_module's small-module direct-dispatch path (where this IS the
    final placement, not a seed) passes it.

    Returns (x, y) float arrays (same units as problem.W/problem.H) on a
    solved model, or None -- on CP-SAT being unavailable, on hitting
    config.warm_start_timeout without a solution, or (in principle;
    shouldn't happen given the same constraints sfp.legalize already solves
    successfully today, though ssf_paths's added hard constraint can
    genuinely make a module infeasible that wasn't before) on infeasibility.
    Callers treat None exactly like "no warm start": fall back to
    random_init (or, for the direct-dispatch caller, to the NLP entirely).
    """
    cp_model = _get_cp_model()
    if cp_model is None:
        return None

    n = problem.n
    if n == 0:
        return np.zeros(0), np.zeros(0)

    try:
        s = _FIXED_POINT_SCALE
        w = np.maximum(np.round(problem.W * s).astype(int), 1)
        h = np.maximum(np.round(problem.H * s).astype(int), 1)
        # Separate per-axis spans: each axis is bounded by its OWN extent
        # (Sigma of widths for x, Sigma of heights for y) plus only the
        # Spread constraints that apply along that axis. Using a single
        # combined span (Sigma w + Sigma h) for both axes double-counts the
        # other axis's extent, and squaring that combined bound for area's
        # upper bound compounds it further into int64 overflow territory on
        # realistic module counts/sizes.
        x_spread_total = sum(
            int(round(float(c["distance"]) * s))
            for c in problem.constraints
            if c.get("constraint") == "Spread" and c["direction"] == "horizontal")
        y_spread_total = sum(
            int(round(float(c["distance"]) * s))
            for c in problem.constraints
            if c.get("constraint") == "Spread" and c["direction"] != "horizontal")
        x_span = int(np.ceil(float(np.sum(w)))) + x_spread_total + 1
        y_span = int(np.ceil(float(np.sum(h)))) + y_spread_total + 1
        sym_span = max(x_span, y_span)

        model = cp_model.CpModel()
        x = [model.new_int_var(0, x_span, f"x{i}") for i in range(n)]
        y = [model.new_int_var(0, y_span, f"y{i}") for i in range(n)]
        x_iv = [model.new_interval_var(x[i], int(w[i]), x[i] + int(w[i]), f"xi{i}")
               for i in range(n)]
        y_iv = [model.new_interval_var(y[i], int(h[i]), y[i] + int(h[i]), f"yi{i}")
               for i in range(n)]
        model.add_no_overlap_2d(x_iv, y_iv)

        _add_order_align_spread(model, problem, x, w, axis="x", span=x_span)
        _add_order_align_spread(model, problem, y, h, axis="y", span=y_span)
        _add_symmetry(model, problem, x, w, y, h, span=sym_span)
        if ssf_paths:
            _add_signal_flow_monotonic(model, x, y, w, h, ssf_paths)

        width = model.new_int_var(0, x_span, "width")
        height = model.new_int_var(0, y_span, "height")
        model.add_max_equality(width, [x[i] + int(w[i]) for i in range(n)])
        model.add_max_equality(height, [y[i] + int(h[i]) for i in range(n)])
        area = model.new_int_var(0, x_span * y_span, "area")
        model.add_multiplication_equality(area, [width, height])
        model.minimize(area)

        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = config.warm_start_timeout
        # Pin down the search so identical (problem, config) calls always
        # return the identical packing: CP-SAT's default multi-worker search
        # is otherwise nondeterministic run-to-run.
        solver.parameters.random_seed = config.seed
        solver.parameters.num_workers = 1
        status = solver.solve(model)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return None

        out_x = np.array([solver.value(x[i]) for i in range(n)], dtype=float) / s
        out_y = np.array([solver.value(y[i]) for i in range(n)], dtype=float) / s
        return out_x, out_y
    except Exception as exc:
        # This must NEVER raise out of sfp/placer.py::place_module -- an
        # int64 domain overflow (span*span for a large module -- see
        # tests/test_warmstart.py's overflow regression) or any other
        # CP-SAT modeling/solve failure is handled exactly like a timeout or
        # missing import: logged once, then treated as "no warm start",
        # falling back to random_init.
        log.warning(
            "CP-SAT warm start failed for module with %d instances (%s); "
            "falling back to random_init.", n, exc)
        return None
