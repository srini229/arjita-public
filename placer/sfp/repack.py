"""A CP-SAT repack of a legal placement: every block may move up to a
radius from where it is, overlap-free with each pair's gap, exact symmetry
and the Order/Align/Spread rows kept, to the smallest bounding box (plus a
small pull to stay put). arjita_sk's placer ends with such a model
(NoOverlap2D, min strictness * max(W, H) * sum|shift| + area); unlike
sfp.legalize.compact_joint it may change which block is beside which, not
only how tight the legalizer's own topology packs.

Bounded moves keep it exact and small: two blocks whose start positions are
farther apart than twice the radius plus their gap can never touch, so a gap
disjunction is only built for the pairs nearer than that. The caller runs
its own legalizer on the result and keeps it only when that comes out
smaller, so a timeout or a worse answer costs nothing but the time."""
import logging
import threading
import time

import numpy as np

from sfp.warmstart import _add_order_align_spread, _add_symmetry, _get_cp_model

log = logging.getLogger(__name__)


def _stall_callback(cp_model):
    class Stall(cp_model.CpSolverSolutionCallback):
        """Records when the objective last improved (CP-SAT calls back only
        on improving solutions); `watch` stops the search from a thread once
        that is `limit` seconds ago."""
        def __init__(self, limit):
            super().__init__()
            self.limit, self.last, self.trace = float(limit), time.monotonic(), []
            self.t0 = self.last

        def on_solution_callback(self):
            self.last = time.monotonic()
            self.trace.append((round(self.last - self.t0, 3), self.objective_value))

        def watch(self, solver, done):
            while not done.wait(0.05):
                if time.monotonic() - self.last > self.limit:
                    solver.stop_search()
                    return
    return Stall


def repack(problem, x, y, timeout=10.0, radius=0.2, grid=5, window=None, disp=0.1, seed=0, workers=8,
           stall=None, stats=None):
    """(x, y) float arrays, or None (no CP-SAT, nothing found in `timeout`
    seconds, or infeasible). `problem` is in library units (nm), `x`/`y` a
    legal placement's lower-left corners; everything is solved on `grid`.
    `radius`: the most a block may move per axis, as a fraction of the
    larger bounding-box side. `window` (lo, hi): W/H bounds. `disp`: the
    displacement pull -- moving every block by one grid step costs `disp`
    times what shrinking one side by a step saves. `stall` (seconds): stop
    once the objective has not improved for that long -- the small blocks
    converge in a few seconds, the larger ones keep improving to `timeout`.
    `stats`: a dict, filled with the status, wall and deterministic time,
    objective, and (with `stall`) the improvements' (seconds, objective)."""
    cp_model = _get_cp_model()
    if cp_model is None or problem.n < 2:
        return None
    g = int(grid)
    w = np.maximum(np.round(np.asarray(problem.W, float) / g).astype(int), 1)
    h = np.maximum(np.round(np.asarray(problem.H, float) / g).astype(int), 1)
    x0 = np.round((np.asarray(x, float) - np.min(x)) / g).astype(int)
    y0 = np.round((np.asarray(y, float) - np.min(y)) / g).astype(int)
    n = problem.n
    W0, H0 = int(np.max(x0 + w)), int(np.max(y0 + h))
    D = max(W0, H0)
    R = max(int(radius * D), 1)
    gaps = getattr(problem, "pair_gaps", None) or {}

    model = cp_model.CpModel()
    lo_x, hi_x = int(np.min(x0)) - R, int(np.max(x0 + w)) + R
    lo_y, hi_y = int(np.min(y0)) - R, int(np.max(y0 + h)) + R
    X = [model.new_int_var(int(x0[i]) - R, int(x0[i]) + R, f"x{i}") for i in range(n)]
    Y = [model.new_int_var(int(y0[i]) - R, int(y0[i]) + R, f"y{i}") for i in range(n)]
    model.add_no_overlap_2d(
        [model.new_interval_var(X[i], int(w[i]), X[i] + int(w[i]), f"xi{i}") for i in range(n)],
        [model.new_interval_var(Y[i], int(h[i]), Y[i] + int(h[i]), f"yi{i}") for i in range(n)])
    pairs = 0
    for key, gap in gaps.items():
        i, j = sorted(key)
        d = int(np.ceil(float(gap) / g))
        if d <= 0:
            continue
        sep_x = max(x0[j] - (x0[i] + w[i]), x0[i] - (x0[j] + w[j]))
        sep_y = max(y0[j] - (y0[i] + h[i]), y0[i] - (y0[j] + h[j]))
        if max(sep_x, sep_y) > 2 * R + d:
            continue                     # too far apart to meet
        lits = [model.new_bool_var(f"s{i}_{j}_{k}") for k in range(4)]
        model.add(X[i] + int(w[i]) + d <= X[j]).only_enforce_if(lits[0])
        model.add(X[j] + int(w[j]) + d <= X[i]).only_enforce_if(lits[1])
        model.add(Y[i] + int(h[i]) + d <= Y[j]).only_enforce_if(lits[2])
        model.add(Y[j] + int(h[j]) + d <= Y[i]).only_enforce_if(lits[3])
        model.add_bool_or(lits)
        pairs += 1
    _add_order_align_spread(model, problem, X, w, axis="x", span=hi_x - lo_x, scale=1.0 / g)
    _add_order_align_spread(model, problem, Y, h, axis="y", span=hi_y - lo_y, scale=1.0 / g)
    # _add_symmetry's axis variable starts at 0: shift the frame so every
    # coordinate is non-negative for it
    sx = [model.new_int_var(0, hi_x - lo_x, f"sx{i}") for i in range(n)]
    sy = [model.new_int_var(0, hi_y - lo_y, f"sy{i}") for i in range(n)]
    for i in range(n):
        model.add(sx[i] == X[i] - lo_x)
        model.add(sy[i] == Y[i] - lo_y)
    _add_symmetry(model, problem, sx, w, sy, h, span=max(hi_x - lo_x, hi_y - lo_y))

    left = model.new_int_var(lo_x, hi_x, "left")
    right = model.new_int_var(lo_x, hi_x, "right")
    bottom = model.new_int_var(lo_y, hi_y, "bottom")
    top = model.new_int_var(lo_y, hi_y, "top")
    model.add_min_equality(left, X)
    model.add_max_equality(right, [X[i] + int(w[i]) for i in range(n)])
    model.add_min_equality(bottom, Y)
    model.add_max_equality(top, [Y[i] + int(h[i]) for i in range(n)])
    width = model.new_int_var(0, hi_x - lo_x, "width")
    height = model.new_int_var(0, hi_y - lo_y, "height")
    model.add(width == right - left)
    model.add(height == top - bottom)
    area = model.new_int_var(0, (hi_x - lo_x) * (hi_y - lo_y), "area")
    model.add_multiplication_equality(area, [width, height])
    if window is not None:
        lo, hi = (int(round(100 * v)) for v in window)
        model.add(100 * width >= lo * height)
        model.add(100 * width <= hi * height)
    moves = []
    for i in range(n):
        for v, v0, name in ((X[i], x0[i], "dx"), (Y[i], y0[i], "dy")):
            m = model.new_int_var(0, R, f"{name}{i}")
            model.add_abs_equality(m, v - int(v0))
            moves.append(m)
    wd = max(int(round(disp * D / n)), 1)
    model.minimize(area + wd * sum(moves))
    for i in range(n):
        model.add_hint(X[i], int(x0[i]))
        model.add_hint(Y[i], int(y0[i]))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(timeout)
    solver.parameters.random_seed = int(seed)
    solver.parameters.num_workers = int(workers)
    cb = _stall_callback(cp_model)(stall) if stall else None
    done = threading.Event()
    if cb:
        threading.Thread(target=cb.watch, args=(solver, done), daemon=True).start()
    try:
        status = solver.solve(model, cb) if cb else solver.solve(model)
    except Exception as exc:              # noqa: BLE001 -- the caller keeps its placement
        log.warning("repack: CP-SAT failed (%s)", exc)
        return None
    finally:
        done.set()
    if stats is not None:
        stats.update(status=solver.status_name(status), wall=solver.wall_time, det=solver.deterministic_time,
                     objective=solver.objective_value if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
                     improvements=cb.trace if cb else None)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        log.info("repack: no solution in %.0f s (%d blocks, %d gap pairs)", timeout, n, pairs)
        return None
    log.info("repack: %s, %d x %d -> %d x %d grid (%d blocks, %d gap pairs, radius %d)",
             solver.status_name(status), W0, H0, solver.value(width), solver.value(height), n, pairs, R)
    return (np.array([solver.value(v) for v in X], float) * g,
            np.array([solver.value(v) for v in Y], float) * g)
