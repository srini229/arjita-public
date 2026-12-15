"""NLP global placement: Alg. 1 (outer loop) and Alg. 2 (Adam kernel)."""
import logging
from dataclasses import dataclass, field, replace

import numpy as np

from sfp.costs import (Anchors, AspectWindow, Asymmetry, BoundingBoxArea, Compactness, CurrentFlow, DeviceCluster,
                       Overlap, PowerWirelength, SelfsymRepulsion, SignalFlow,
                       SignalWirelength)
from sfp.schedules import (gamma_update, init_lambda, update_objective_lambda,
                           update_penalty_lambda)

log = logging.getLogger(__name__)


@dataclass
class NLPConfig:
    area_total: float = 100.0
    alpha: float = 0.005
    beta1: float = 0.9
    beta2: float = 0.999
    eps: float = 1e-8
    t_gd: int = 1000
    delta: float = 0.001
    lambda_max: float = 30.0
    # Numerical-divergence backstop for the PENALTY multipliers (ovl/asym/crf,
    # Eq. 16) only. Unlike lambda_max (the paper's cap on the objective
    # multipliers, Eq. 14/15), this must never bind in a converged run: a
    # penalty method needs its multiplier to grow without bound to separate
    # modules that genuinely need it. See global_place's gating comment.
    penalty_lambda_max: float = 1e6
    zeta: float = 0.98
    eta: float = 0.01
    kappa: float = 100.0
    gamma_h: float = 2.0
    gamma_l: float = 0.4
    gamma_wl: float = 1.0
    w_crf: float = 0.5
    # Whitespace / bounding-box-area objective term (sfp.costs.BoundingBoxArea).
    # Not in Zhu et al.'s Eq. 4 -- the Overlap penalty forbids overlap but is
    # indifferent to empty space between modules, so a compact warm start
    # relaxes to a sparser layout with nothing pulling it back. w_bbox > 0
    # builds the term and sets its relative weight in Eq. 15's asymptote
    # (w_swl / w_bbox); w_bbox == 0 leaves it out entirely. bbox_gamma is its
    # LSE bracket smoothing (fixed, not scheduled).
    w_bbox: float = 0.0
    # Compactness (sfp.costs.Compactness): area-weighted pull of every module
    # toward the centroid -- fills holes the bbox term can't see. Its
    # multiplier is w_grav * (norm-matched to wirelength, decaying to 1), so
    # w_grav is a plain strength (bigger = stronger, unlike w_bbox); 0 = off.
    w_grav: float = 0.0
    bbox_gamma: float = 1.0
    # Aspect window (sfp.costs.AspectWindow): a penalty on the bounding box's
    # W/H leaving [aspect_lo, aspect_hi]; w_aspect 0 = off. While it is
    # violated at the end of an outer iteration its multiplier becomes at
    # least w_aspect * (wirelength's gradient norm / its own) -- norm-matched
    # whenever it binds, as the area terms are at the start -- and grows by
    # aspect_growth per further violated iteration; convergence then also
    # waits for its overflow (log excess) under aspect_tol.
    w_aspect: float = 0.0
    aspect_lo: float = 0.5
    aspect_hi: float = 2.0
    aspect_growth: float = 1.2
    aspect_tol: float = 0.1
    max_outer: int = 60
    max_inner: int = 300
    inner_tol: float = 1e-7
    ovl_tol: float = 0.01
    asym_tol: float = 0.05
    # Opt-in: while O_ASYM >= asym_tol, lambda_asym grows at least this factor
    # per outer iteration (on top of Eq. 16's additive step). The additive
    # step adds eta * phi_asym, a mean SQUARED deviation that is small in
    # scaled units -- an interleaved LDO's multiplier went 3.83 -> 3.98 over
    # 60 iterations with asymmetry stuck at 0.44. 1.1 brings strong_arm_latch
    # and the LDO under asym_tol, but cost two_stage_opamp 24% area
    # (symmetry locked in early, before the arrangement settled), so it is off.
    asym_growth: float = 1.0
    # Scale on the asymmetry penalty's initial multiplier (Eq. 15's
    # gradient-norm match, which makes symmetry as strong as wirelength at the
    # start); 1 = unscaled. A bigger start pulls pairs into mirror positions
    # before the arrangement settles, a smaller one leaves it to Eq. 16.
    w_asym: float = 1.0
    # Opt-in, the same for overlap: while O_OVL >= ovl_tol, lambda_ovl grows
    # at least this factor per outer iteration. Eq. 16's additive step
    # (eta * phi_ovl) left bias_mirror_bank at O_OVL 0.4-0.7 after 200 outer
    # iterations on every one of 32 seeds.
    ovl_growth: float = 1.0
    # weight on the signal-wirelength term in the objective (0 = overlap-only
    # experiment; the unscaled gradient still serves as the multiplier reference)
    w_swl: float = 1.0
    # overlap penalty starts at each pair's required gap (problem.pair_gaps)
    gap_overlap: bool = False
    # Width of the C1 rounding band on the overlap hinge (sfp.costs.Overlap),
    # in scaled coordinates. Small: it only rounds the kink at zero gap, so
    # any real overlap past it feels the exact max(inner, 0) restoring force.
    ovl_hinge: float = 0.05
    seed: int = 0
    use_ssf: bool = True
    # Same on/off pattern as use_ssf/use_pwl below, for a minimal-objective
    # experiment (overlap + wirelength + symmetry only): use_crf=False drops
    # CurrentFlow, use_srep=False drops SelfsymRepulsion.
    use_crf: bool = True
    use_srep: bool = True
    # sfp.costs.DeviceCluster: soft pull toward a shared row/column for each
    # of problem.cluster_groups (typically same-well/same-Vt device-type
    # clusters). Off by default -- it's new, opt-in, and the existing
    # benchmark suite's placements were established without it; only a
    # caller that actually populates cluster_groups (e.g.
    # bench/circuits/xschem_place.py) has a reason to turn it on.
    use_cluster: bool = False
    # Capture x/y per outer iteration in `history` for progress-GIF
    # rendering (scripts/render_minimal_progress.py and friends). Off by
    # default -- costs a copy of both arrays per outer iteration, needless
    # for a normal placement run -- opt in only when building a visual.
    capture_positions: bool = False
    # Design-level PG net names. Must be supplied by the caller: a submodule has
    # no PowerPorts/GroundPorts constraint of its own, and without these
    # PowerWirelength classifies EVERY pg_net as ground -- collapsing VCC and VSS
    # onto the same rail. (Controller ruling F.)
    power_nets: frozenset = frozenset()
    ground_nets: frozenset = frozenset()
    # PowerWirelength (Eq. 9): pulls PG pins toward two rails placed just
    # outside the current bounding box. Off by default per the user's call:
    # VDD/VSS are routed as a grid reaching every device regardless of its
    # placement, so there is nothing for placement to optimize there -- and
    # empirically its pull dominated SignalWirelength's (~3.5-4x, the whole
    # run) on HIGH_SPEED_COMPARATOR, which is what kept pulling PG-heavy
    # clusters toward opposite ends of the layout even after the rail-pad
    # feedback loop (see set_rails below) was fixed.
    use_pwl: bool = False
    # Small-module dispatch: a module with <= cpsat_direct_threshold
    # instances is placed directly by cpsat_warm_start's exact discrete
    # model (skipping global_place's NLP entirely) rather than seeding the
    # NLP with it. Empirically measured (all 11 sky130-benchmarks circuits
    # + signal_flow_placer's HIGH_SPEED_COMPARATOR examples + a handful of
    # synthetic modules filling the n=3-7 gap): every FEASIBLE case at
    # n<=9 solved to proven OPTIMAL in <=2.95s; n=10 already misses a
    # 10-15s budget without proving optimality. 9, not the smaller number
    # this started from, is the measured ceiling -- see conversation/
    # commit history for the sweep. cpsat_direct_timeout is deliberately
    # its own field, not reused from warm_start_timeout (default 5.0,
    # calibrated for a SEED, not a final answer): this path's result is
    # the placement, so it gets the full measured budget. On the model
    # coming back infeasible, unavailable, or not solved within budget,
    # place_module falls back to the normal NLP path unchanged -- this is
    # required, not optional: HIGH_SPEED_COMPARATOR's own 8-instance
    # submodule is genuinely INFEASIBLE (over-constrained shared symmetry
    # axis), independent of any time budget.
    cpsat_direct_threshold: int = 9
    cpsat_direct_timeout: float = 10.0
    # CP-SAT warm start (sfp.warmstart.cpsat_warm_start): opt-in, off by
    # default. warm_start_timeout bounds the per-module CP-SAT solve.
    warm_start_cpsat: bool = False
    warm_start_timeout: float = 5.0
    # A CP-SAT warm start is exactly feasible (zero overlap, exact symmetry)
    # by construction, so the convergence check below would otherwise break
    # out at outer==1 before the continuous wirelength/signal-flow/
    # current-flow refinement ever runs. When `init` is supplied, the outer
    # loop must run at least this many iterations before it's allowed to
    # declare convergence, even if the feasibility check already passes.
    warm_start_min_outer: int = 5
    # Joint 2D CP-SAT compaction (sfp.legalize.compact_joint): opt-in, off by
    # default. Never picks a different topology than the sequential
    # compact_axis pass already chose -- only how tightly it packs -- so it
    # can never produce a larger area, only equal or smaller.
    joint_compaction: bool = False
    joint_compaction_timeout: float = 10.0


@dataclass
class GlobalPlacementResult:
    x: np.ndarray
    y: np.ndarray
    xsym: np.ndarray
    converged: bool
    outer_iterations: int
    history: list = field(default_factory=list)
    # global_place(shapes=...): the modules' final continuous sizes
    W: np.ndarray = None
    H: np.ndarray = None


class _ShapeSearch:
    """Continuous cell shapes for global_place(shapes=...). Each group of
    modules (a symmetric pair shares one) stays on the curve its candidate
    cells lie near, (W - w0) * (H - h0) = A (sfp.shape_fit; w0 = h0 = 0
    when the spec has no offsets: the plain hyperbola), and moves along it
    by its core log aspect r = ln((W - w0) / (H - h0)), held in [lo, hi]. Pattern search: every few
    inner steps each group tries r +- h against the Lagrangian and keeps the
    best, its modules' centres fixed; h halves when neither side helps. Pin
    offsets scale with the size (SignalWirelength's are precomputed)."""

    def __init__(self, problem, spec):
        self.p = problem
        self.groups = [np.asarray(g, dtype=int) for g in spec["groups"]]
        self.area = np.asarray(spec["area"], dtype=float)
        self.ow = np.asarray(spec.get("w0", np.zeros(problem.n)), dtype=float)
        self.oh = np.asarray(spec.get("h0", np.zeros(problem.n)), dtype=float)
        self.lo = np.asarray(spec["lo"], dtype=float)
        self.hi = np.asarray(spec["hi"], dtype=float)
        self.every = int(spec.get("every", 10))
        self.h0 = float(spec.get("step", 0.2))
        self.h = np.full(len(self.groups), self.h0)
        self.outer, self.moves = 0, 0
        self.h_min = float(spec.get("step_min", 0.02))
        self.r = np.array([np.log(max(problem.W[g[0]] - self.ow[g[0]], 1e-12)
                                  / max(problem.H[g[0]] - self.oh[g[0]], 1e-12)) for g in self.groups])
        self.r = np.clip(self.r, self.lo, self.hi)
        # area_weight: the search's objective adds the smooth bounding-box
        # area, scaled so its relative change weighs like wirelength's (the
        # Lagrangian alone is indifferent to area: shapes went where
        # wirelength wanted them and legalized larger). min_outer: no search
        # before that outer iteration (overlap still unresolved).
        self.area_weight = float(spec.get("area_weight", 0.0))
        self.min_outer = int(spec.get("min_outer", 1))
        self.W0, self.H0 = problem.W.copy(), problem.H.copy()
        self.swl = None
        self.ref = None
        for k in range(len(self.groups)):
            self._apply(k, self.r[k], None, None)

    def bind(self, swl):
        self.swl = swl
        self.ox0 = {n: o.copy() for n, o in swl._ox.items()}
        self.oy0 = {n: o.copy() for n, o in swl._oy.items()}
        self._offsets()

    def _offsets(self):
        for n, idx in self.swl._idx.items():
            self.swl._ox[n] = self.ox0[n] * self.p.W[idx] / self.W0[idx]
            self.swl._oy[n] = self.oy0[n] * self.p.H[idx] / self.H0[idx]
        self.swl.refresh_offsets()

    def _apply(self, k, r, x, y):
        g = self.groups[k]
        W = self.ow[g] + np.sqrt(self.area[g] * np.exp(r))
        H = self.oh[g] + np.sqrt(self.area[g] * np.exp(-r))
        if x is not None:
            x[g] -= (W - self.p.W[g]) / 2.0
            y[g] -= (H - self.p.H[g]) / 2.0
        self.p.W[g], self.p.H[g] = W, H
        self.r[k] = r
        if self.swl is not None:
            self._offsets()

    def step(self, x, y, objective, outer=1):
        if outer < self.min_outer:
            return
        if outer != self.outer:              # a new outer iteration: full step again
            self.outer = outer
            self.h[:] = self.h0
        if self.area_weight > 0:
            bbox = BoundingBoxArea(self.p)
            wl = self.swl.value(x, y, None)
            if self.ref is None:
                self.ref = (max(wl, 1e-12), max(bbox.value(x, y, None), 1e-12))
            lagrangian = objective
            objective = lambda: (lagrangian() + self.area_weight * self.ref[0]
                                 * bbox.value(x, y, None) / self.ref[1])
        for k in range(len(self.groups)):
            r0, best = self.r[k], objective()
            moved = False
            for r in (min(r0 + self.h[k], self.hi[k]), max(r0 - self.h[k], self.lo[k])):
                if r == self.r[k] or r == r0:
                    continue
                cur = self.r[k]
                self._apply(k, r, x, y)
                f = objective()
                if f < best - 1e-12:
                    best, moved = f, True
                    self.moves += 1
                else:
                    self._apply(k, cur, x, y)
            if not moved:
                self.h[k] = max(self.h[k] / 2.0, self.h_min)


class _ZeroTerm:
    """A cost term that is identically zero -- stands in for BoundingBoxArea
    when w_bbox == 0, CurrentFlow when use_crf=False, and SelfsymRepulsion
    when use_srep=False, so each term loop stays a fixed tuple regardless."""

    gamma = 0.0  # CurrentFlow's .gamma is read unconditionally for history

    def value(self, x, y, xsym):
        return 0.0

    def grad(self, x, y, xsym):
        return np.zeros_like(x), np.zeros_like(y), np.zeros_like(xsym)

    def overflow(self, *args):
        return 0.0

    def set_gamma(self, g):
        pass


def _xsym_from(problem, x, y):
    """Symmetry-axis values derived from x, y -- the least-squares-optimal
    xsym for Asymmetry.value at this (x, y): each pair/selfsym member's own
    size-aware implied s (matching sfp.costs.Asymmetry's own per-member
    residual exactly), averaged per group. Shared by random_init and an
    externally supplied `init` (e.g. a CP-SAT warm start), which only ever
    hands global_place (x, y), never xsym itself.

    NOT a raw positional mean of member coordinates: that discards an exact
    seed's symmetry on arrival. Verified on a hand-built pair+selfsym group
    where a CP-SAT warm start's (x, y) is exactly symmetric (Asymmetry's own
    size-aware overflow ~1e-4) but a positional mean of the same (x, y)
    implied a wrong axis giving overflow ~4.7 -- the mean ignores that a
    pair's implied s is offset by size[i], and a selfsym member's by half
    its own size, per sfp.costs.Asymmetry.value/grad/overflow."""
    xsym = np.zeros(len(problem.sym_groups))
    for gi, g in enumerate(problem.sym_groups):
        along, size = (x, problem.W) if g.direction == "V" else (y, problem.H)
        implied = [(along[i] + size[i] + along[j]) / 2.0 for i, j in g.pairs]
        implied += [along[i] + 0.5 * size[i] for i in g.selfsym]
        xsym[gi] = float(np.mean(implied)) if implied else 0.0
    return xsym


def random_init(problem, config):
    """Coordinates ~ N(0, 0.01*Area_total) per paper section 4.1."""
    rng = np.random.default_rng(config.seed)
    sigma = np.sqrt(0.01 * config.area_total)
    n = problem.n
    x = rng.normal(scale=sigma, size=n)
    y = rng.normal(scale=sigma, size=n)
    return x, y, _xsym_from(problem, x, y)


def _norm(gx, gy, gs):
    return float(np.sqrt(np.sum(gx * gx) + np.sum(gy * gy) + np.sum(gs * gs)))


def _break_symmetric_pair_ties(problem, x, y, m, v, detect_eps=0.01, kick=0.3):
    """Detect a symmetric pair stuck at (near) exact along-axis coincidence
    and give it a one-time reactive kick, clearing Adam's stale momentum for
    the moved coordinates. Mutates x, y, m, v in place; returns how many
    pairs were kicked.

    Root cause (sfp.costs.Overlap's tie_break docstring has the full
    derivation): for an equal-sized symmetric pair, Overlap's separating
    force is proportional to how much MORE resolving overlap one way costs
    versus the other, and that vanishes exactly at exact coincidence.
    tie_break fixes the exact-zero case at the source, but on a real capture
    (HIGH_SPEED_COMPARATOR) it wasn't enough BY ITSELF: SignalWirelength and
    Asymmetry both push the pair in the same direction by nearly the same
    amount (a common-mode translation that doesn't care about their mutual
    separation), and that swamps a small, always-on bias -- scaling the bias
    up enough to compete stopped being negligible for a well-separated pair.
    A REACTIVE kick can safely use that same large scale because it only
    ever fires when a pair is actually stuck, not on every gradient step.

    `kick` is a FIXED, box-size-INDEPENDENT distance (default 0.3, six times
    Overlap's default hinge width of 0.05 -- comfortably past the smoothing
    band where the softmin's direction becomes unambiguous again, see
    Overlap._half), not a multiple of the pair's own size: an early version
    scaled the kick by box width and regressed a real, precisely-calibrated
    convergence test (test_global_place_resolves_overlap_and_asymmetry) by
    hurling a small module clear across a small layout -- the kick only
    needs to clear the degenerate zone, not physically separate the pair by
    a full box width.

    The kick keeps the pair's midpoint (on the along axis) where it already
    was and only splits them apart from there -- since Asymmetry's own
    residual for a pair is satisfied by ANY properly mirrored placement, not
    only the degenerate coincident one, this doesn't fight the symmetry
    constraint, it just moves off its degenerate point onto a different
    (separated) point of the same zero-residual solution set.
    """
    n = problem.n
    kicked = 0
    for g in problem.sym_groups:
        if g.direction == "V":
            along, along_size, offset = x, problem.W, 0
        else:
            along, along_size, offset = y, problem.H, n
        for i, j in g.pairs:
            ci = along[i] + along_size[i] / 2.0
            cj = along[j] + along_size[j] / 2.0
            sep = abs(ci - cj)
            if sep >= detect_eps:
                continue
            mid = (ci + cj) / 2.0
            along[i] = mid - kick / 2.0 - along_size[i] / 2.0
            along[j] = mid + kick / 2.0 - along_size[j] / 2.0
            m[offset + i] = m[offset + j] = 0.0
            v[offset + i] = v[offset + j] = 0.0
            log.info("global_place: symmetric pair %s/%s stuck at near-exact "
                     "coincidence (separation %.2e < %.2e); reactively "
                     "separated by %.3g", problem.names[i], problem.names[j],
                     sep, detect_eps, kick)
            kicked += 1
    return kicked


def _break_selfsym_band_conflicts(problem, x, y, m, v, kick=0.3):
    """Detect two self-symmetric members of the SAME group whose ACROSS-axis
    intervals overlap and give them a one-time reactive kick apart on that
    axis, clearing Adam's stale momentum for the moved coordinates. Mutates
    x, y, m, v in place; returns how many conflicts were kicked.

    Root cause: a selfsym member's own residual only pins its ALONG-axis
    centre to the shared axis s (x[k]+W[k]/2==s for a V-direction group);
    nothing pins its ACROSS-axis (y) position at all. Two selfsym members
    that end up sharing a y-band can never BOTH sit exactly at x=s without
    literally overlapping -- and once the optimizer resolves that conflict
    by pushing them to OPPOSITE sides of the axis in x instead (a real,
    large asymmetry residual each, confirmed on a real capture:
    HIGH_SPEED_COMPARATOR's X_MP5_MP6/X_MP10_MP9 share y=[4.9, 8.3] with
    residuals -2.23/+1.41), Overlap's own y-force is gated to zero by their
    resulting x-separation (cy = ox*doy, and ox==0 once they no longer
    x-overlap) -- so nothing pulls them into different y-bands afterward
    either. Same class of stuck-gradient bug as _break_symmetric_pair_ties,
    for two selfsym members instead of a mirrored pair, and on the ACROSS
    axis instead of the along axis.

    `kick` matches _break_symmetric_pair_ties's reasoning: a fixed,
    box-size-independent distance, safe to use only because this fires
    reactively on a detected conflict, not on every gradient step.
    """
    n = problem.n
    kicked = 0
    for g in problem.sym_groups:
        if g.direction == "V":
            across, across_size, offset = y, problem.H, n
        else:
            across, across_size, offset = x, problem.W, 0
        members = g.selfsym
        # Kick at most the WORST (largest-overlap) conflicting pair per group
        # per outer iteration, not every conflicting pair at once: with 3+
        # selfsym members, resolving pair (A, B) by moving one of them can
        # create or shift a DIFFERENT conflict against C -- kicking all
        # pairs simultaneously every iteration compounds into thrashing
        # rather than settling (confirmed: kicking everything regressed
        # HIGH_SPEED_COMPARATOR's O_ASYM instead of improving it). One kick
        # per outer iteration still resolves every conflict eventually
        # (each call only needs to find the next-worst one), just more
        # gradually, the same way this whole family of reactive fixes
        # already tolerates needing several outer iterations to settle.
        worst = None
        for a in range(len(members)):
            for b in range(a + 1, len(members)):
                i, j = members[a], members[b]
                lo_i, hi_i = across[i], across[i] + across_size[i]
                lo_j, hi_j = across[j], across[j] + across_size[j]
                ov = min(hi_i, hi_j) - max(lo_i, lo_j)
                if ov <= 0.0:
                    continue
                if worst is None or ov > worst[0]:
                    worst = (ov, i, j)
        if worst is None:
            continue
        _, i, j = worst
        ci = across[i] + across_size[i] / 2.0
        cj = across[j] + across_size[j] / 2.0
        lo, hi = (i, j) if ci <= cj else (j, i)
        mid = (ci + cj) / 2.0
        across[lo] = mid - kick / 2.0 - across_size[lo] / 2.0
        across[hi] = mid + kick / 2.0 - across_size[hi] / 2.0
        m[offset + lo] = m[offset + hi] = 0.0
        v[offset + lo] = v[offset + hi] = 0.0
        log.info("global_place: selfsym members %s/%s share an "
                 "across-axis band; reactively separated by %.3g",
                 problem.names[i], problem.names[j], kick)
        kicked += 1
    return kicked


def global_place(problem, ssf_paths, crf_paths, config=None, init=None, shapes=None,
                 anchors=None):
    """Alg. 1: spread modules subject to the Eq. 4 objective.

    `init`, when given, is an (x, y) pair of arrays used as the starting
    coordinates instead of random_init's N(0, 0.01*area) draw -- e.g. a
    CP-SAT warm start (sfp.warmstart.cpsat_warm_start). xsym is always
    DERIVED from x, y (never part of `init`), exactly as random_init
    already derives it.
    `shapes`, when given, lets modules change shape along
    (W - w0) * (H - h0) = A (see _ShapeSearch): {"groups": [[module indices
    sharing a shape], ...], "area": per-module A, optional per-module "w0",
    "h0" (default 0), "lo"/"hi": per-group bounds on the core log aspect, optional
    "every" (inner steps between searches), "step", "step_min"}. `problem`
    is not modified; the result carries the final W, H.
    `anchors`, when given, adds a spring holding modules near target centres
    (incremental placement): {"idx": [...], "tx": [...], "ty": [...], "w": [...]}
    in scaled units. Its multiplier is set once at init and never updated.
    """
    cfg = config or NLPConfig()
    shape = None
    if shapes is not None:
        problem = replace(problem, W=np.array(problem.W, dtype=float),
                          H=np.array(problem.H, dtype=float))
        shape = _ShapeSearch(problem, shapes)
    if init is None:
        x, y, xsym = random_init(problem, cfg)
    else:
        x = np.asarray(init[0], dtype=float).copy()
        y = np.asarray(init[1], dtype=float).copy()
        xsym = _xsym_from(problem, x, y)

    swl = SignalWirelength(problem, gamma_wl=cfg.gamma_wl)
    if shape is not None:
        shape.bind(swl)
    pwl = (PowerWirelength(
               problem,
               power_nets=set(cfg.power_nets) or None,
               ground_nets=set(cfg.ground_nets) or None)
           if cfg.use_pwl else _ZeroTerm())
    ssf = SignalFlow(problem, ssf_paths if cfg.use_ssf else [])
    crf = (CurrentFlow(problem, crf_paths, w_crf=cfg.w_crf, gamma=cfg.gamma_h)
          if cfg.use_crf else _ZeroTerm())
    ovl = Overlap(problem, gamma=cfg.gamma_h, area_total=cfg.area_total,
                  hinge=cfg.ovl_hinge, use_gaps=cfg.gap_overlap)
    asym = Asymmetry(problem)
    # Every selfsym member of a group is pulled toward the SAME along-axis
    # centre by asym itself, so any two are guaranteed to overlap there once
    # resolved -- across-axis separation isn't a fact ovl needs to discover
    # pairwise (and, at exact ties, can get stuck not discovering -- see
    # Overlap.tie_break), it's certain in advance. srep makes that pressure
    # proactive instead of reactive (nlp._break_selfsym_band_conflicts still
    # exists as a backstop for whatever this doesn't fully resolve within
    # the outer-iteration budget).
    srep = (SelfsymRepulsion(problem, gamma=cfg.gamma_h, hinge=cfg.ovl_hinge,
                             area_total=cfg.area_total)
           if cfg.use_srep else _ZeroTerm())
    bbox = (BoundingBoxArea(problem, gamma=cfg.bbox_gamma,
                            area_total=cfg.area_total)
            if cfg.w_bbox > 0 else _ZeroTerm())
    grav = Compactness(problem) if cfg.w_grav > 0 else _ZeroTerm()
    aspect = (AspectWindow(problem, lo=cfg.aspect_lo, hi=cfg.aspect_hi, gamma=cfg.bbox_gamma)
              if cfg.w_aspect > 0 else _ZeroTerm())
    cluster = (DeviceCluster(problem, problem.cluster_groups,
                             area_total=cfg.area_total)
              if cfg.use_cluster else _ZeroTerm())
    anchor = (Anchors(problem, anchors["idx"], anchors["tx"], anchors["ty"],
                      anchors["w"]) if anchors else _ZeroTerm())

    w_ssf_total = sum(w for w, _ in ssf_paths) or 1.0
    w_swl_total = float(len(swl.net_names)) or 1.0
    w_bbox_total = float(cfg.w_bbox) or 1.0

    lam = {"pwl": 1.0, "ssf": 1.0, "crf": 1.0, "ovl": 1.0, "asym": 1.0,
           "bbox": 1.0, "srep": 1.0, "cluster": 1.0, "grav": 0.0, "aspect": 0.0}
    n_swl = _norm(*swl.grad(x, y, xsym))
    for key, term in (("pwl", pwl), ("ssf", ssf), ("crf", crf),
                      ("ovl", ovl), ("asym", asym), ("bbox", bbox),
                      ("srep", srep), ("cluster", cluster)):
        lam[key] = init_lambda(n_swl, _norm(*term.grad(x, y, xsym)), cfg.lambda_max)
    if cfg.w_grav > 0:
        lam["grav"] = cfg.w_grav * init_lambda(n_swl, _norm(*grav.grad(x, y, xsym)), cfg.lambda_max)
    # fixed after init: deliberately absent from every per-outer update below
    if anchors:
        # The start is usually ON target (zero anchor gradient), so match
        # against the gradient at a reference displacement L instead.
        ref = anchors.get("ref_len")
        if ref is None:
            ai = np.asarray(anchors["idx"], dtype=int)
            ref = float(np.median(np.minimum(problem.W[ai], problem.H[ai])))
        if n_swl > 0.0:
            lam["anchor"] = n_swl / max(anchor.unit_grad_norm(ref), 1e-12)
        else:  # no signal nets: nothing to match against; init_lambda's cap
            lam["anchor"] = init_lambda(n_swl, anchor.unit_grad_norm(ref),
                                        cfg.lambda_max)

    lam["asym"] *= cfg.w_asym

    def bind_aspect(n_ref):
        # norm-matched while the window binds (a zero gradient inside it)
        n_a = _norm(*aspect.grad(x, y, xsym))
        if n_a > 0.0:
            lam["aspect"] = max(lam["aspect"] * cfg.aspect_growth, cfg.w_aspect * n_ref / n_a)

    if cfg.w_aspect > 0:
        bind_aspect(n_swl)
    phi_star = {"ovl": 0.0, "crf": 0.0}
    m = np.zeros(problem.n * 2 + len(xsym))
    v = np.zeros_like(m)
    t = 0
    history = []
    converged = False
    outer = 0
    min_outer = cfg.warm_start_min_outer if init is not None else 1

    def pack(gx, gy, gs):
        return np.concatenate([gx, gy, gs])

    def objective():
        return (cfg.w_swl * swl.value(x, y, xsym) + lam["pwl"] * pwl.value(x, y, xsym)
                + lam["ssf"] * ssf.value(x, y, xsym)
                + lam["crf"] * crf.value(x, y, xsym)
                + lam["ovl"] * ovl.value(x, y, xsym)
                + lam["asym"] * asym.value(x, y, xsym)
                + lam["bbox"] * bbox.value(x, y, xsym)
                + lam["srep"] * srep.value(x, y, xsym)
                + lam["cluster"] * cluster.value(x, y, xsym)
                + lam["grav"] * grav.value(x, y, xsym)
                + lam["aspect"] * aspect.value(x, y, xsym)
                + (lam["anchor"] * anchor.value(x, y, xsym) if anchors else 0.0))

    def total_grad():
        gx = np.zeros_like(x); gy = np.zeros_like(y); gs = np.zeros_like(xsym)
        parts = {}
        for key, term, mult in (("swl", swl, cfg.w_swl), ("pwl", pwl, lam["pwl"]),
                                ("ssf", ssf, lam["ssf"]), ("crf", crf, lam["crf"]),
                                ("ovl", ovl, lam["ovl"]), ("asym", asym, lam["asym"]),
                                ("bbox", bbox, lam["bbox"]),
                                ("srep", srep, lam["srep"]),
                                ("cluster", cluster, lam["cluster"]),
                                ("grav", grav, lam["grav"]),
                                ("aspect", aspect, lam["aspect"]),
                                *((("anchor", anchor, lam["anchor"]),)
                                  if anchors else ())):
            a, b, c = term.grad(x, y, xsym)
            parts[key] = _norm(a, b, c)
            gx += mult * a; gy += mult * b; gs += mult * c
        return gx, gy, gs, parts

    # rails sit just outside the bounding box (Eq. 9), with a fixed pad --
    # NOT 5% of the LIVE span recomputed every outer iteration. A live
    # recompute makes the pad itself grow whenever a PG pin's own pull moves
    # it toward the current extreme, so the rail perpetually retreats beyond
    # whatever the pin just reached: a positive feedback loop, not a slow
    # equilibrium. Root-caused via a captured run where the y-span,
    # PowerWirelength's gradient norm, and f_swl all grew at exactly the
    # hardcoded 5%/iteration rate while Overlap's and Asymmetry's gradient
    # norms stayed flat (docs/superpowers -- see commit message). Freezing
    # the pad at the INITIAL span still lets rails track genuine growth of
    # the design (the rail position itself is still `current extreme + pad`
    # each iteration) without the pad amount compounding.
    init_span = float(np.max(y + problem.H) - np.min(y)) if problem.n else 1.0
    rail_pad = 0.05 * max(init_span, 1.0)

    for outer in range(1, cfg.max_outer + 1):
        if cfg.use_pwl:
            pwl.set_rails(float(np.max(y + problem.H)) + rail_pad,
                         float(np.min(y)) - rail_pad)

        _break_symmetric_pair_ties(problem, x, y, m, v)
        _break_selfsym_band_conflicts(problem, x, y, m, v)

        prev = None
        last_grad_norms = None
        for _ in range(cfg.max_inner):
            t += 1
            gx, gy, gs, last_grad_norms = total_grad()
            g = pack(gx, gy, gs)
            if t <= cfg.t_gd:
                m = cfg.beta1 * m + (1 - cfg.beta1) * g
                v = cfg.beta2 * v + (1 - cfg.beta2) * g * g
                mh = m / (1 - cfg.beta1 ** t)
                vh = v / (1 - cfg.beta2 ** t)
                step = cfg.alpha * mh / (np.sqrt(vh) + cfg.eps)
            else:
                step = cfg.delta * g
            n = problem.n
            x -= step[:n]
            y -= step[n:2 * n]
            xsym -= step[2 * n:]

            if shape is not None and t % shape.every == 0:
                shape.step(x, y, objective, outer)
            cur = objective()
            if prev is not None and abs(prev - cur) <= cfg.inner_tol * max(abs(prev), 1.0):
                break
            prev = cur

        f_swl = swl.value(x, y, xsym)
        f_ssf = ssf.value(x, y, xsym)
        phi_ovl = ovl.value(x, y, xsym)
        phi_crf = crf.value(x, y, xsym)
        phi_asym = asym.value(x, y, xsym)
        phi_srep = srep.value(x, y, xsym)
        o_ovl = ovl.overflow(x, y)
        o_asym = asym.overflow(x, y, xsym)
        o_srep = srep.overflow(x, y)
        o_aspect = aspect.overflow(x, y)

        entry = {
            "outer": outer, "f_total": prev, "f_swl": f_swl, "f_ssf": f_ssf,
            "f_bbox": bbox.value(x, y, xsym), "f_grav": grav.value(x, y, xsym),
            "o_ovl": o_ovl, "o_asym": o_asym, "o_srep": o_srep, "o_aspect": o_aspect,
            "lambdas": dict(lam),
            "gammas": {"ovl": ovl.gamma, "crf": crf.gamma},
            "grad_norms": last_grad_norms,
        }
        if cfg.capture_positions:
            entry["x"], entry["y"] = x.copy(), y.copy()
            if shape is not None:
                entry["W"], entry["H"] = problem.W.copy(), problem.H.copy()
        if shape is not None:
            entry["shape_moves"] = shape.moves
        history.append(entry)

        # Device-type band interleave gates convergence too when clustering
        # is on: on strong_arm_latch a run that stopped as soon as overlap
        # and asymmetry were satisfied (outer 9) still had its NMOS/PMOS
        # bands slightly interleaved, and legalize then kept the interleave.
        # Separating bands vertically is always geometrically feasible and
        # orthogonal to every symmetry axis here, so this can't deadlock; the
        # max_outer cap still bounds the run. Strictly zero, not ovl_tol:
        # gated at ovl_tol, half the seeds stopped with 20-180nm of interleave
        # left. The term's own gap target sits past zero, so zero is reached
        # on the way rather than approached asymptotically.
        o_cluster = cluster.overflow(x, y) if cfg.use_cluster else 0.0
        if (outer >= min_outer and o_ovl < cfg.ovl_tol and o_asym < cfg.asym_tol
                and o_cluster <= 0.0 and o_aspect < cfg.aspect_tol):
            converged = True
            break

        # Eq. 15 for objectives, Eq. 16 for penalties
        _, _, _, norms = total_grad()
        n_swl = norms["swl"]
        # Objective multipliers (Eq. 15) are a gradient-norm RATIO, not a
        # bounded ascent step like the penalty multipliers below: if a term's
        # gradient vanishes (e.g. PG pins converge exactly onto their rail)
        # the ratio -- and lambda -- diverges. lambda_MAX is the paper's
        # global multiplier cap (used in init_lambda, Eq. 14); clamp here too
        # or an objective term can blow up to inf/nan near convergence.
        lam["pwl"] = min(update_objective_lambda(
            outer, n_swl, norms["pwl"], w_swl_total, w_swl_total, cfg.zeta), cfg.lambda_max)
        lam["ssf"] = min(update_objective_lambda(
            outer, n_swl, norms["ssf"], w_swl_total, w_ssf_total, cfg.zeta), cfg.lambda_max)
        if cfg.w_grav > 0:
            lam["grav"] = cfg.w_grav * min(update_objective_lambda(
                outer, n_swl, norms["grav"], 1.0, 1.0, cfg.zeta), cfg.lambda_max)
        if cfg.w_bbox > 0:
            lam["bbox"] = min(update_objective_lambda(
                outer, n_swl, norms["bbox"], w_swl_total, w_bbox_total, cfg.zeta),
                cfg.lambda_max)

        # Penalty multipliers (Eq. 16) ascend only while their OWN hard
        # constraint is still violated. The LSE-smoothed value used as phi
        # never fully reaches 0 even once the true overflow does -- measured
        # Overlap.value()==0.04 at gamma=gamma_l with zero real overlap --
        # so incrementing unconditionally on that residual raises lambda_ovl
        # forever on an ALREADY-SATISFIED constraint, which keeps shoving
        # modules apart and starves lambda_asym of the budget it needs. Gate
        # the ascent on the exact overflow measure (Eq. 1/2/10) that
        # termination itself checks -- a satisfied constraint's multiplier
        # simply holds. penalty_lambda_max is a divergence backstop, not a
        # capability ceiling: it must not bind in a converged run.
        o_crf = crf.overflow(x, y)
        if o_crf > 0.0:
            lam["crf"] = min(update_penalty_lambda(lam["crf"], phi_crf, cfg.eta),
                              cfg.penalty_lambda_max)
        if o_ovl >= cfg.ovl_tol:
            lam["ovl"] = min(max(update_penalty_lambda(lam["ovl"], phi_ovl, cfg.eta),
                                 lam["ovl"] * cfg.ovl_growth),
                              cfg.penalty_lambda_max)
        if o_asym >= cfg.asym_tol:
            lam["asym"] = min(max(update_penalty_lambda(lam["asym"], phi_asym, cfg.eta),
                                  lam["asym"] * cfg.asym_growth),
                               cfg.penalty_lambda_max)
        if cfg.w_aspect > 0 and o_aspect > 0.0:
            bind_aspect(n_swl)
        if o_srep >= cfg.ovl_tol:
            lam["srep"] = min(update_penalty_lambda(lam["srep"], phi_srep, cfg.eta),
                              cfg.penalty_lambda_max)
        # Same ascent for the device-type band separation. Without it its
        # multiplier stays at init_lambda's starting ratio forever, and on
        # strong_arm_latch the NMOS/PMOS bands never once came out separated
        # before legalize across 20 seeds.
        if cfg.use_cluster and o_cluster > 0.0:
            lam["cluster"] = min(update_penalty_lambda(
                lam["cluster"], cluster.value(x, y, xsym), cfg.eta),
                cfg.penalty_lambda_max)

        # Eq. 17 for the LSE smoothness parameters
        phi_star["ovl"] = max(phi_star["ovl"], phi_ovl)
        phi_star["crf"] = max(phi_star["crf"], phi_crf)
        ovl.set_gamma(gamma_update(phi_ovl, phi_star["ovl"], cfg.kappa,
                                   cfg.gamma_h, cfg.gamma_l))
        crf.set_gamma(gamma_update(phi_crf, phi_star["crf"], cfg.kappa,
                                   cfg.gamma_h, cfg.gamma_l))

    if converged:
        log.info("global placement converged at outer %d (O_OVL=%.4g O_ASYM=%.4g)", outer, o_ovl, o_asym)
    if not converged:
        log.warning("global placement hit the outer cap (%d) with "
                    "O_OVL=%.4g O_ASYM=%.4g", outer, o_ovl, o_asym)
    return GlobalPlacementResult(x, y, xsym, converged, outer, history,
                                 *((problem.W, problem.H) if shape is not None else ()))
