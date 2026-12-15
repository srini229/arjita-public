"""Legalization: plane-sweep constraint graphs and MILP compaction (Alg. 3)."""
import dataclasses
import logging

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp

from sfp.costs import Asymmetry, EqualityPenalty, OneSidedSeparation
from sfp.netlist import scale_problem

log = logging.getLogger(__name__)


def _overlap(pa, sa, pb, sb):
    """Signed 1-D overlap of two intervals; <= 0 means disjoint."""
    return min(pa + sa, pb + sb) - max(pa, pb)


def _pg(problem, i, j):
    """Required gap between instances i and j (problem.pair_gaps; 0 if none)."""
    gaps = getattr(problem, "pair_gaps", None)
    return float(gaps.get(frozenset((i, j)), 0.0)) if gaps else 0.0


def build_constraint_graph(pos_a, size_a, pos_b, size_b, waive=True, gaps=None):
    """Edges (i, j) meaning i precedes j along axis a.

    An edge is added for every pair whose axis-b projections overlap. When the
    pair also overlaps along axis a, the edge is waived if separating along
    axis b would move less (Fig. 7's B/D case).
    """
    n = len(pos_a)
    edges = set()
    for i in range(n):
        for j in range(i + 1, n):
            # with a required gap, a pair counts as overlapping on an axis
            # when it is closer than the gap there (each box grown by g/2)
            g = float(gaps.get(frozenset((i, j)), 0.0)) if gaps else 0.0
            if _overlap(pos_b[i] - g / 2, size_b[i] + g, pos_b[j] - g / 2, size_b[j] + g) <= 0:
                continue
            ov_a = _overlap(pos_a[i] - g / 2, size_a[i] + g, pos_a[j] - g / 2, size_a[j] + g)
            if waive and ov_a > 0:
                ov_b = _overlap(pos_b[i] - g / 2, size_b[i] + g, pos_b[j] - g / 2, size_b[j] + g)
                if ov_b < ov_a:
                    continue  # cheaper to resolve along the other axis
            # Order by CENTRE, not lower-left corner. For modules of very
            # different extents the two disagree, and a corner ordering can
            # place a wide block entirely "before" a narrow one whose centre
            # is actually to its left -- which, when the wide block is
            # self-symmetric, demands that a mirrored pair sit on the same
            # side of the axis it is centred on. See
            # test_wide_selfsym_between_a_mirrored_pair_is_orderable_by_centre.
            if pos_a[i] + size_a[i] / 2.0 <= pos_a[j] + size_a[j] / 2.0:
                edges.add((i, j))
            else:
                edges.add((j, i))
    return sorted(edges)


def _signal_flow_edges(x, y, W, H, ssf_paths, tol=1e-6):
    """Directed precedence edges (i, j) meaning "i precedes j" for every
    consecutive, distinct-instance pair along an SSF path whose axis is
    ALREADY cleanly monotonic (non-decreasing or non-increasing, same test
    signal_flow_monotonic_ok uses) in the given x, y.

    Exists because build_constraint_graph only adds an edge between a pair
    whose OTHER-axis projections overlap -- two instances offset on BOTH
    axes (exactly what a bending signal-flow hop produces) get no edge on
    either axis at all, so compact_axis and detail_place are both free to
    reorder them however minimizes area/wirelength, silently reversing (or
    collapsing) an order global_place/cpsat_warm_start already got right.
    These edges close that gap by giving the compaction/detail-placement
    stages the SAME "these two need separating, in this direction" fact a
    natural geometric edge already carries for an overlapping pair.

    Direction is decided per (path, axis) from the whole path's trend, not
    per pair -- a path with no clear trend on an axis (tied, or the NLP's
    soft cost hasn't converged that far) gets no edge on that axis at all,
    exactly the freedom the caller already had; there is nothing here to
    preserve. compact_axis re-derives direction from its own input
    positions regardless of an edge's (i, j) order, but detail_place uses
    it as given, so the direction below is computed to be correct for
    both.

    Only the DOMINANT axis (the larger of the path's own x-span and y-span)
    is eligible for an edge at all, even when both show a clean monotonic
    trend -- a path that travels almost entirely along one axis (confirmed
    on a real HIGH_SPEED_COMPARATOR capture: a signal path running
    bottom-to-top through a symmetric pair had a ~7700 y-span against a
    ~300 x-span) has nothing meaningful to preserve on the other axis, and
    forcing a hard edge there anyway just encodes whatever incidental
    left/right lean an unconverged seed happened to have -- at a real area
    cost (that exact case cost the pair ~1680 units of unnecessary
    separation once legalized). A path with comparable spans on both axes
    (a genuine diagonal bend) keeps both, since neither axis is incidental
    there.
    """
    cx = np.asarray(x, dtype=float) + np.asarray(W, dtype=float) / 2.0
    cy = np.asarray(y, dtype=float) + np.asarray(H, dtype=float) / 2.0
    edges_x, edges_y = set(), set()
    for _, pins in ssf_paths or ():
        insts = [k for k, _ in pins]
        if len(insts) < 2:
            continue
        pairs = [(a, b) for a, b in zip(insts[:-1], insts[1:]) if a != b]
        if not pairs:
            continue
        span_x = float(np.ptp(cx[insts]))
        span_y = float(np.ptp(cy[insts]))
        allowed = {"x": span_x >= span_y, "y": span_y >= span_x}
        for axis, centers, edges in (("x", cx, edges_x), ("y", cy, edges_y)):
            if not allowed[axis]:
                continue
            d = np.diff(centers[insts])
            # np.any(...> tol) requires a REAL trend, not just the absence of
            # one: an axis where every centre is tied (d == 0 throughout)
            # satisfies signal_flow_monotonic_ok's check in EITHER direction
            # (nothing to violate), but has no order worth manufacturing an
            # edge to preserve -- forcing one would fabricate a separation
            # the input never actually expressed.
            if np.all(d >= -tol) and np.any(d > tol):
                edges.update(pairs)
            elif np.all(d <= tol) and np.any(d < -tol):
                edges.update((b, a) for a, b in pairs)
    return edges_x, edges_y


from dataclasses import dataclass

BIG_M = 1e7


@dataclass
class LegalizeResult:
    x: np.ndarray
    y: np.ndarray
    width: int
    height: int
    flip_x: np.ndarray
    flip_y: np.ndarray


class _HighsModel:
    """Thin builder over scipy.optimize.milp: named columns, <= / == rows."""

    def __init__(self):
        self.cols, self.lo, self.hi, self.integral = [], [], [], []
        self.rows, self.rlo, self.rhi = [], [], []
        self.obj = {}

    def var(self, name, lo=0.0, hi=BIG_M, integral=True):
        self.cols.append(name)
        self.lo.append(lo)
        self.hi.append(hi)
        self.integral.append(1 if integral else 0)
        return name

    def row(self, terms, lo=-np.inf, hi=np.inf):
        self.rows.append(terms)
        self.rlo.append(lo)
        self.rhi.append(hi)

    def solve(self):
        idx = {n: i for i, n in enumerate(self.cols)}
        c = np.zeros(len(self.cols))
        for name, w in self.obj.items():
            c[idx[name]] += w
        if self.rows:
            A = np.zeros((len(self.rows), len(self.cols)))
            for r, terms in enumerate(self.rows):
                for name, w in terms.items():
                    A[r, idx[name]] += w
            cons = [LinearConstraint(A, np.array(self.rlo), np.array(self.rhi))]
        else:
            cons = []
        res = milp(c=c, constraints=cons,
                   integrality=np.array(self.integral),
                   bounds=Bounds(np.array(self.lo), np.array(self.hi)))
        if res.x is None:
            return None
        return {n: res.x[i] for n, i in idx.items()}


_gurobi_env = None
_gurobi_unusable = False


def _get_gurobi_env():
    """Create (once per process) a quiet gurobipy Environment; cache failure.

    Two independent failure modes seen on this development machine: (1)
    gurobipy isn't installed at all (ImportError); (2) it IS installed but
    the floating license needs a token server unreachable from this sandbox
    (gp.Env()/gp.Model() raises GurobiError). Either way Gurobi is simply
    unusable here -- not worth retrying on every legalize() call -- so this
    is cached exactly like sfp.warmstart._get_cp_model's CP-SAT probe:
    logged once, then every caller transparently falls back to HiGHS via
    _new_model().
    """
    global _gurobi_env, _gurobi_unusable
    if _gurobi_env is not None or _gurobi_unusable:
        return _gurobi_env
    try:
        import gurobipy as gp
    except ImportError as exc:
        _gurobi_unusable = True
        log.warning("gurobipy not installed (%s); legalize() will use HiGHS.", exc)
        return None
    try:
        env = gp.Env(params={"OutputFlag": 0})
    except gp.GurobiError as exc:
        _gurobi_unusable = True
        log.warning(
            "Gurobi installed but unusable (%s) -- likely a license/token-"
            "server issue; legalize() will use HiGHS.", exc)
        return None
    _gurobi_env = env
    return _gurobi_env


class _GurobiModel:
    """Thin builder over gurobipy -- same interface as _HighsModel (var/row/
    obj/solve) so compact_axis/detail_place don't need to know which backend
    they're using.

    Preferred over _HighsModel by default (see _new_model): confirmed on a
    real design (LM5156's BIAS_V3P5REGULATOR, SSF disabled in both the NLP
    and legalize()) to resolve a HiGHS-specific 'detailed placement
    infeasible' failure whose fallback path silently shipped an actually-
    illegal placement (_assert_no_overlap caught it) -- Gurobi solved the
    exact same model successfully. NOT confirmed to produce smaller area in
    general: on a like-for-like comparison (same NLP output, SSF on for
    both), Gurobi's result was ~13% LARGER than HiGHS's (87.6B vs 77.6B) on
    this same circuit -- area quality is not the reason to prefer it here,
    legality is (KRYPTON's CONTROLLER_PWMCOMPARATOR_PCH_X4 still hits the
    same class of illegal-placement failure under Gurobi too, so this is
    not a universal fix either).
    """

    def __init__(self, env):
        self.cols = []
        self.gvars = {}
        self.obj = {}
        import gurobipy as gp
        self._gp = gp
        self.model = gp.Model(env=env)
        self.model.Params.OutputFlag = 0
        # Gurobi's default IntFeasTol (1e-5) can return an "integer"
        # variable a fraction of a unit off true (e.g. 58679.99997). The
        # final legalize() result rounds each position independently
        # (np.round), so two adjacent boxes at a tight, touching separation
        # could round toward EACH OTHER and violate a constraint that was
        # satisfied (within tolerance) during the solve. Tightening to
        # Gurobi's minimum defends against that; scipy.optimize.milp (HiGHS)
        # has no equivalent knob exposed, so this only applies here.
        self.model.Params.IntFeasTol = 1e-9

    def var(self, name, lo=0.0, hi=BIG_M, integral=True):
        vtype = self._gp.GRB.INTEGER if integral else self._gp.GRB.CONTINUOUS
        self.gvars[name] = self.model.addVar(lb=lo, ub=hi, vtype=vtype, name=str(name))
        self.cols.append(name)
        return name

    def row(self, terms, lo=-np.inf, hi=np.inf):
        expr = self._gp.quicksum(w * self.gvars[n] for n, w in terms.items())
        if lo == hi:
            self.model.addConstr(expr == lo)
            return
        if lo > -np.inf:
            self.model.addConstr(expr >= lo)
        if hi < np.inf:
            self.model.addConstr(expr <= hi)

    def solve(self):
        obj = self._gp.quicksum(w * self.gvars[n] for n, w in self.obj.items())
        self.model.setObjective(obj, self._gp.GRB.MINIMIZE)
        self.model.optimize()
        if self.model.Status != self._gp.GRB.OPTIMAL:
            return None
        return {n: self.gvars[n].X for n in self.cols}


def _new_model():
    """Build a fresh MILP model for compact_axis/detail_place: Gurobi by
    default, HiGHS only when Gurobi is unusable in this environment (see
    _get_gurobi_env)."""
    env = _get_gurobi_env()
    if env is not None:
        return _GurobiModel(env)
    return _HighsModel()


def _axis_fields(problem, axis):
    if axis == "x":
        return problem.W, problem.H, "V"
    return problem.H, problem.W, "H"


def _add_shared_constraints(m, problem, axis, size_a):
    """Symmetry, Order, Align and Spread rows for one compaction direction."""
    index = {n: i for i, n in enumerate(problem.names)}
    along_dir = "V" if axis == "x" else "H"

    for gi, g in enumerate(problem.sym_groups):
        if g.direction == along_dir:
            s = m.var(f"S{gi}", lo=0.0, hi=2 * BIG_M)
            for i, j in g.pairs:
                # (2a_i + W_i) + (2a_j + W_j) == 2S
                m.row({f"a{i}": 2.0, f"a{j}": 2.0, s: -2.0},
                      lo=-(size_a[i] + size_a[j]), hi=-(size_a[i] + size_a[j]))
            for i in g.selfsym:
                m.row({f"a{i}": 2.0, s: -1.0}, lo=-size_a[i], hi=-size_a[i])
        else:
            # across-axis half of a symmetric pair: shared centre
            for i, j in g.pairs:
                m.row({f"a{i}": 2.0, f"a{j}": -2.0},
                      lo=size_a[j] - size_a[i], hi=size_a[j] - size_a[i])

    _add_order_align_spread(m, problem, axis, size_a)


def _order_governed_pairs(problem, axis):
    """Unordered instance-index pairs whose relative position on `axis` is
    fixed by an explicit Order or Align constraint.

    A plane-sweep graph edge for one of these pairs reflects only the
    (possibly stale/inconsistent) input coordinates, not the constraint the
    netlist actually demands. Order fixes a strict ordering and Align fixes
    exact equality, so a graph edge derived from input positions can directly
    contradict either one; the explicit constraint's own row is authoritative,
    so such graph edges must be dropped rather than added alongside it.
    """
    index = {n: i for i, n in enumerate(problem.names)}
    pairs = set()
    for c in problem.constraints:
        kind = c.get("constraint")
        if kind == "Order":
            horizontal = c["direction"] in ("left_to_right", "right_to_left")
            if horizontal != (axis == "x"):
                continue
        elif kind == "Align":
            line = c["line"]
            if (line in ("v_left", "v_right")) != (axis == "x"):
                continue
        else:
            continue
        insts = [index[n] for n in c["instances"]]
        for a in range(len(insts)):
            for b in range(a + 1, len(insts)):
                pairs.add(frozenset((insts[a], insts[b])))
    return pairs


def _symmetry_governed_pairs(problem, axis):
    """Unordered instance-index pairs whose relative position on `axis` is
    forced to overlap by a symmetry group's shared-centre equality
    (`_add_shared_constraints`), independent of any input coordinates.

    A sym_group's "along" axis is the one matching its `direction` ('V'
    ties x, 'H' ties y). On that axis every SELFSYM member is pinned to
    EXACTLY the same point -- the shared mirror line S/2 -- so any two
    selfsym members' intervals on that axis both contain S/2 and therefore
    must overlap; a plane-sweep edge between them (which demands strict
    separation) directly contradicts that equality. Paired members are only
    mirrored about S on that axis (centre_i + centre_j == S, a relation S
    itself is free to satisfy), not pinned equal to each other or to S/2, so
    they are NOT excluded there -- they are typically well separated across
    the mirror line, exactly as build_constraint_graph's edge expects.

    On the group's "across" axis, only a pair's own two members are pinned
    to an exact shared centre (the same equality check_placement asserts
    for a 'V' pair's Y-centres / an 'H' pair's X-centres) -- selfsym members
    carry no across-axis constraint at all, since separating freely along
    that axis is exactly how they legally stack. So only the pair itself is
    excluded there, and never against a selfsym member or a different pair.

    Mirrors `_order_governed_pairs`'s role: the caller drops these edges
    from the plane-sweep graph rather than letting them contradict the
    equality rows `_add_shared_constraints`/`detail_place` impose.
    """
    along_dir = "V" if axis == "x" else "H"
    pairs = set()
    for g in problem.sym_groups:
        if g.direction == along_dir:
            selfsym = sorted(g.selfsym)
            for a in range(len(selfsym)):
                for b in range(a + 1, len(selfsym)):
                    pairs.add(frozenset((selfsym[a], selfsym[b])))
        else:
            for i, j in g.pairs:
                pairs.add(frozenset((i, j)))
    return pairs


def _order_closure(problem, axis):
    """Transitive closure of the 'must precede' relation implied by all
    Order constraints on `axis`: dict index -> set of indices provably
    after it (directly or via a chain of separate Order constraints).

    `_order_governed_pairs` only sees pairs that co-occur in a single Order
    constraint's own `instances` list, so a pair related only transitively
    — e.g. (m0, m2) via Order(m0, m1) + Order(m1, m2) — is invisible to it.
    A caller that needs to pick a direction for such a pair (compact_axis's
    forced-edge logic, below) must consult this closure first and only fall
    back to current positions when the closure says nothing, or it can pick
    a direction that contradicts the chain and make the MILP infeasible.

    An Align equality on the SAME axis composes with Order too, across the
    two constraint types: if A is Align-pinned level with C and Order puts B
    before C, then B precedes A as well, yet that pair appears in no single
    constraint of either kind. Align-equal instances are therefore merged
    into one node before the closure is taken, and the result expanded back
    over each merged group.

    Raises ValueError naming the cycle if the Order constraints on this axis
    are inconsistent (ordering some instance before itself).
    """
    index = {n: i for i, n in enumerate(problem.names)}

    # union-find over instances an Align equality pins level on THIS axis
    parent = list(range(problem.n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for c in problem.constraints:
        if c.get("constraint") != "Align":
            continue
        # h_bottom/h_top pin the Y coordinate; v_left/v_right pin X
        if (c["line"] in ("v_left", "v_right")) != (axis == "x"):
            continue
        insts = [index[n] for n in c["instances"] if n in index]
        for other in insts[1:]:
            union(insts[0], other)

    members = {}
    for i in range(problem.n):
        members.setdefault(find(i), []).append(i)

    adj = {}
    for c in problem.constraints:
        if c.get("constraint") != "Order":
            continue
        horizontal = c["direction"] in ("left_to_right", "right_to_left")
        if horizontal != (axis == "x"):
            continue
        insts = [index[n] for n in c["instances"]]
        forward = c["direction"] in ("left_to_right", "bottom_to_top")
        seq = insts if forward else list(reversed(insts))
        for a, b in zip(seq[:-1], seq[1:]):
            adj.setdefault(find(a), set()).add(find(b))

    # DFS cycle check with an explicit path, so a cyclic input names the
    # cycle instead of surfacing as a confusing MILP infeasibility.
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {}
    path = []

    def visit(u):
        color[u] = GRAY
        path.append(u)
        for v in adj.get(u, ()):
            if color.get(v, WHITE) == WHITE:
                visit(v)
            elif color.get(v) == GRAY:
                cyc = path[path.index(v):] + [v]
                names = " -> ".join(problem.names[members[k][0]] for k in cyc)
                raise ValueError(
                    f"Order constraints on axis {axis!r} are cyclic: {names}")
        color[u] = BLACK
        path.pop()

    for u in list(adj):
        if color.get(u, WHITE) == WHITE:
            visit(u)

    rep_closure = {}
    for start in adj:
        seen = set()
        stack = list(adj[start])
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            stack.extend(adj.get(n, ()))
        rep_closure[start] = seen

    # expand representatives back over their Align-equal members, so callers
    # can look up any instance index directly
    closure = {}
    for rep, after in rep_closure.items():
        expanded = {m for r in after for m in members[r]}
        for i in members[rep]:
            closure[i] = set(expanded)
    return closure


def _align_constraints_by_pair(problem, axis):
    """Align constraints on `axis`, keyed by the pair they govern.

    Unlike Order, an Align constraint supplies no separation of its own — it
    only pins one coordinate equal. Dropping its graph edge is still required
    on the aligned axis (keeping it would contradict the equality row), but
    that leaves the *other* axis solely responsible for keeping the pair from
    overlapping. This is used both to filter graph edges (per axis, as
    before) and to detect the case where no axis is left to carry that
    responsibility.
    """
    index = {n: i for i, n in enumerate(problem.names)}
    by_pair = {}
    for c in problem.constraints:
        if c.get("constraint") != "Align":
            continue
        line = c["line"]
        if (line in ("v_left", "v_right")) != (axis == "x"):
            continue
        insts = [index[n] for n in c["instances"]]
        for a in range(len(insts)):
            for b in range(a + 1, len(insts)):
                by_pair[frozenset((insts[a], insts[b]))] = c
    return by_pair


def _check_no_double_axis_alignment(problem):
    """Raise a clear error for any pair that is Align-governed on both axes.

    Align-on-x pins the pair's x-coordinates equal; Align-on-y pins their
    y-coordinates equal. Together they pin every coordinate, which is
    incompatible with non-overlap whenever the two instances have any
    extent at all. Silently proceeding (as a naive edge-drop would) emits a
    fully coincident, overlapping layout instead of surfacing the
    self-contradictory input, so this is checked explicitly and raised
    before compaction runs.
    """
    x_pairs = _align_constraints_by_pair(problem, "x")
    y_pairs = _align_constraints_by_pair(problem, "y")
    for pair in x_pairs.keys() & y_pairs.keys():
        i, j = tuple(pair)
        raise ValueError(
            f"instances {problem.names[i]!r} and {problem.names[j]!r} are "
            f"Align-governed on both axes by {x_pairs[pair]!r} and "
            f"{y_pairs[pair]!r} — non-overlap and full alignment on both "
            "axes cannot both hold"
        )


def _add_order_align_spread(m, problem, axis, size_a, prefix="a"):
    """Order, Align and Spread rows for one axis, usable with any variable
    prefix (compact_axis uses 'a' for whichever axis it is compacting;
    detail_place solves both axes in one model, so it calls this twice with
    prefix 'a' for x and 'b' for y)."""
    index = {n: i for i, n in enumerate(problem.names)}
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
                m.row({f"{prefix}{j}": 1.0, f"{prefix}{i}": -1.0}, lo=size_a[i])
        elif kind == "Align":
            line = c["line"]
            if (line in ("v_left", "v_right")) != (axis == "x"):
                continue
            insts = [index[n] for n in c["instances"]]
            upper = line in ("h_top", "v_right")
            i0 = insts[0]
            for i1 in insts[1:]:
                d = (size_a[i0] - size_a[i1]) if upper else 0.0
                m.row({f"{prefix}{i0}": 1.0, f"{prefix}{i1}": -1.0}, lo=-d, hi=-d)
        elif kind == "Spread":
            if (c["direction"] == "horizontal") != (axis == "x"):
                continue
            dist = float(c["distance"])
            insts = [index[n] for n in c["instances"]]
            for a in range(len(insts)):
                for b in range(a + 1, len(insts)):
                    i, j = insts[a], insts[b]
                    z = m.var(f"z{i}_{j}_{axis}_{prefix}", lo=0.0, hi=1.0)
                    # either j is right of i, or i is right of j
                    m.row({f"{prefix}{j}": -1.0, f"{prefix}{i}": 1.0, z: -BIG_M},
                          hi=-dist - size_a[i])
                    m.row({f"{prefix}{i}": -1.0, f"{prefix}{j}": 1.0, z: BIG_M},
                          hi=-dist - size_a[j] + BIG_M)


def _smooth_topology_terms(problem, edges_h, edges_v, x0, y0):
    """Smooth-penalty equivalents of _add_order_align_spread's exact MILP
    rows, for legalize_lagrangian. Mirrors that function's constraint
    extraction (same three constraint kinds, same axis/direction/upper-edge
    logic) but emits OneSidedSeparation/EqualityPenalty term objects instead
    of `_HighsModel`/`_GurobiModel` rows. `edges_h`/`edges_v` (from build_constraint_graph, the
    SAME topology-derivation legalize() itself uses) supply the non-overlap
    precedence this function does not derive on its own -- direction for
    those edges is already decided by the caller, exactly like Order's own
    instance sequence, so none of this ever needs Overlap's ambiguous
    softmin (and its tied-direction degenerate point).

    `x0`, `y0` are only used to pick a direction for Spread pairs (which,
    unlike Order or a topology edge, carry no direction of their own) --
    same centre-based tie-break build_constraint_graph/compact_axis use
    elsewhere, so a pair already on one side keeps that side.
    """
    index = {n: i for i, n in enumerate(problem.names)}
    pairs_x = [(i, j, _pg(problem, i, j)) for i, j in edges_h]
    pairs_y = [(i, j, _pg(problem, i, j)) for i, j in edges_v]
    equal_x, equal_y = [], []
    cx0 = np.asarray(x0, dtype=float) + problem.W / 2.0
    cy0 = np.asarray(y0, dtype=float) + problem.H / 2.0

    for c in problem.constraints:
        kind = c.get("constraint")
        if kind == "Order":
            horizontal = c["direction"] in ("left_to_right", "right_to_left")
            insts = [index[n] for n in c["instances"]]
            forward = c["direction"] in ("left_to_right", "bottom_to_top")
            seq = insts if forward else list(reversed(insts))
            target = pairs_x if horizontal else pairs_y
            for a, b in zip(seq[:-1], seq[1:]):
                target.append((a, b, 0.0))
        elif kind == "Align":
            line = c["line"]
            horizontal = line in ("v_left", "v_right")
            size = problem.W if horizontal else problem.H
            upper = line in ("h_top", "v_right")
            insts = [index[n] for n in c["instances"]]
            i0 = insts[0]
            target = equal_x if horizontal else equal_y
            for i1 in insts[1:]:
                d = (size[i0] - size[i1]) if upper else 0.0
                target.append((i0, i1, -d))
        elif kind == "Spread":
            horizontal = c["direction"] == "horizontal"
            # Spread's distance travels in the ORIGINAL unscaled library's
            # units regardless of which ModuleProblem copy holds it
            # (scale_problem passes constraints through unchanged -- see
            # place_module's has_spread comment for the same issue on the
            # CP-SAT side). problem.scale is 1.0 on an unscaled problem, so
            # this is a no-op there and only matters when this function is
            # called with a scaled problem (legalize_lagrangian).
            dist = float(c["distance"]) * problem.scale
            insts = [index[n] for n in c["instances"]]
            centres = cx0 if horizontal else cy0
            target = pairs_x if horizontal else pairs_y
            for a in range(len(insts)):
                for b in range(a + 1, len(insts)):
                    i, j = insts[a], insts[b]
                    lo, hi = (i, j) if centres[i] <= centres[j] else (j, i)
                    target.append((lo, hi, dist))

    terms = []
    if pairs_x:
        terms.append(OneSidedSeparation(problem, pairs_x, axis="x"))
    if pairs_y:
        terms.append(OneSidedSeparation(problem, pairs_y, axis="y"))
    if equal_x:
        terms.append(EqualityPenalty(problem, equal_x, axis="x"))
    if equal_y:
        terms.append(EqualityPenalty(problem, equal_y, axis="y"))
    return terms


def compact_axis(problem, pos_a, pos_b, axis, edges, objective="area", target=None,
                 weights=None):
    """Compaction along one axis (Alg. 3 steps 2 and 4).

    `pos_a` (this axis' current coordinates) is also used to pick a
    consistent direction for edges forced below.

    `objective` selects what the MILP minimizes. "area" (default, unchanged
    from before this parameter existed) minimizes the bounding-box extent --
    free to re-derive a whole new layout as long as it is small.
    "displacement" instead minimizes total |a_i - target[i]|: legalize by
    perturbing positions just enough to satisfy the SAME topology and
    Order/Align/Spread/Symmetry constraints (skip/forced/
    _add_shared_constraints below are unconditional on objective), rather
    than re-deriving an independently area-optimal arrangement.

    `target` defaults to `pos_a` when not given -- the common case, where
    the caller's seed for this axis IS what should be stayed close to.
    legalize() passes an EXPLICIT target on its symmetry-canonical-order
    retry: `pos_a` there is `_symmetric_seed`'s re-seeded array (needed to
    find a FEASIBLE topology at all), but the thing worth staying close to
    is still the original analytical solution, not that re-seed.
    """
    size_a, size_b, _ = _axis_fields(problem, axis)
    skip = _order_governed_pairs(problem, axis) | _symmetry_governed_pairs(problem, axis)

    # A pair Align-governed on the OTHER axis will, once that axis is pinned
    # equal, unconditionally overlap there (any positive extent overlaps
    # once the coordinate matches) — so THIS axis is the only one left that
    # can keep the pair apart. The plane-sweep graph, however, was built
    # from pre-alignment positions and may show no overlap yet on this axis'
    # own b-axis (which, for the x-pass, is the pair's *current* y — not
    # what y will become once the y-pass enforces equality), so it can
    # legitimately have no edge for that pair at all. Such an edge must be
    # forced here rather than left to the graph.
    #
    # A pair in `_symmetry_governed_pairs` for the OTHER axis is the same
    # situation for a different reason: that axis' equality forces them to
    # overlap there (see `_symmetry_governed_pairs`'s docstring), so THIS
    # axis is their only possible separation. Unlike the Align case, the
    # graph MAY already carry a candidate edge for such a pair — but
    # build_constraint_graph's `waive` heuristic can drop it, believing
    # separation is "cheaper" on the other axis without knowing that axis is
    # symmetry-locked into overlap. Forcing it here (regardless of what the
    # graph produced) is what closes that gap.
    other_axis = "y" if axis == "x" else "x"
    forced = (set(_align_constraints_by_pair(problem, other_axis))
             | _symmetry_governed_pairs(problem, other_axis)) - skip
    present = {frozenset((i, j)) for i, j in edges}

    # Any edge — a regular graph edge or one forced above — may connect a
    # pair that is *also* related transitively by Order constraints on THIS
    # axis (e.g. (m0, m2) via Order(m0,m1) + Order(m1,m2)), which
    # _order_governed_pairs cannot see since the pair never co-occurs in a
    # single Order constraint's own instances list. build_constraint_graph
    # (for a regular edge) or the fallback below (for a forced one) both
    # pick a direction from stale input positions, and either can then
    # contradict the chain and make the MILP infeasible — so every edge's
    # direction is corrected against the closure first, falling back to
    # current positions (which is exactly what build_constraint_graph's own
    # tie-break already used, so this is a no-op for regular edges the
    # closure has no opinion about) only when the closure says nothing.
    closure = _order_closure(problem, axis)

    def _direction(i, j):
        if j in closure.get(i, ()):
            return i, j
        if i in closure.get(j, ()):
            return j, i
        # Centres, not corners -- see build_constraint_graph's note.
        ci = pos_a[i] + size_a[i] / 2.0
        cj = pos_a[j] + size_a[j] / 2.0
        return (i, j) if ci <= cj else (j, i)

    m = _new_model()
    for i in range(problem.n):
        m.var(f"a{i}")
    if objective == "area":
        total = m.var("total", hi=2 * BIG_M)
    for i, j in edges:
        if frozenset((i, j)) in skip:
            continue
        i, j = _direction(i, j)
        m.row({f"a{j}": 1.0, f"a{i}": -1.0}, lo=size_a[i] + _pg(problem, i, j))
    for pair in forced - present:
        i, j = _direction(*pair)
        m.row({f"a{j}": 1.0, f"a{i}": -1.0}, lo=size_a[i] + _pg(problem, i, j))
    _add_shared_constraints(m, problem, axis, size_a)
    if objective == "area":
        for i in range(problem.n):
            m.row({total: 1.0, f"a{i}": -1.0}, lo=size_a[i])
        m.obj[total] = 1.0
    else:
        tgt = pos_a if target is None else target
        for i in range(problem.n):
            d = m.var(f"d{i}", hi=2 * BIG_M)
            ti = float(tgt[i])
            m.row({d: 1.0, f"a{i}": -1.0}, lo=-ti)
            m.row({d: 1.0, f"a{i}": 1.0}, lo=ti)
            m.obj[d] = 1.0 if weights is None else float(weights[i])
    sol = m.solve()
    if sol is None:
        return None
    return np.array([sol[f"a{i}"] for i in range(problem.n)])


def compact_joint(problem, edges_h, edges_v, timeout=10.0):
    """Area-driven compaction of BOTH axes at once, for the exact topology
    `edges_h`/`edges_v` already encode -- unlike compact_axis (called twice,
    x then y, each its own separate MILP), this solves one CP-SAT model that
    minimizes bounding-box area jointly.

    It never picks a different relative ordering than the edges it's given:
    it only asks whether the topology legalize() already chose can be packed
    tighter by considering both axes together instead of sequentially.
    Because compact_axis's own sequential result is always a feasible point
    for this joint problem too, the returned area can never exceed it --
    confirmed empirically to sometimes be smaller (see
    tests/test_legalize.py's "staircase" case, and a ~5-20% gap measured on
    a real design's flattened placement during development).

    Returns (x, y, width, height) -- float arrays and ints, same units as
    problem.W/problem.H -- on a solved model, or None on CP-SAT being
    unavailable, hitting `timeout` without a solution, or (in principle;
    shouldn't happen given legalize() already solves this same topology
    successfully via compact_axis) a genuinely infeasible model. Callers
    treat None exactly like "no joint compaction": fall back to the
    sequential compact_axis result already in hand.
    """
    from sfp.warmstart import _add_order_align_spread, _add_symmetry, _get_cp_model

    cp_model = _get_cp_model()
    if cp_model is None:
        return None

    n = problem.n
    if n == 0:
        return np.zeros(0), np.zeros(0), 0, 0

    try:
        # Unlike sfp.warmstart.cpsat_warm_start, legalize() already works in
        # plain (already-integer-ish) library units -- no fixed-point
        # scaling needed here, so _add_order_align_spread is called with
        # scale=1 (a Spread constraint's `distance` is in the same units).
        w = np.round(problem.W).astype(int)
        h = np.round(problem.H).astype(int)
        x_spread_total = sum(
            int(round(float(c["distance"])))
            for c in problem.constraints
            if c.get("constraint") == "Spread" and c["direction"] == "horizontal")
        y_spread_total = sum(
            int(round(float(c["distance"])))
            for c in problem.constraints
            if c.get("constraint") == "Spread" and c["direction"] != "horizontal")
        x_span = int(np.sum(w)) + x_spread_total + 1
        y_span = int(np.sum(h)) + y_spread_total + 1
        sym_span = max(x_span, y_span)

        model = cp_model.CpModel()
        x = [model.new_int_var(0, x_span, f"x{i}") for i in range(n)]
        y = [model.new_int_var(0, y_span, f"y{i}") for i in range(n)]
        for i, j in edges_h:
            model.add(x[j] - x[i] >= int(w[i]) + int(round(_pg(problem, i, j))))
        for i, j in edges_v:
            model.add(y[j] - y[i] >= int(h[i]) + int(round(_pg(problem, i, j))))

        _add_order_align_spread(model, problem, x, w, axis="x", span=x_span, scale=1)
        _add_order_align_spread(model, problem, y, h, axis="y", span=y_span, scale=1)
        _add_symmetry(model, problem, x, w, y, h, span=sym_span)

        width = model.new_int_var(0, x_span, "width")
        height = model.new_int_var(0, y_span, "height")
        model.add_max_equality(width, [x[i] + int(w[i]) for i in range(n)])
        model.add_max_equality(height, [y[i] + int(h[i]) for i in range(n)])
        area = model.new_int_var(0, x_span * y_span, "area")
        model.add_multiplication_equality(area, [width, height])
        model.minimize(area)

        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = timeout
        solver.parameters.random_seed = 0
        solver.parameters.num_workers = 1
        status = solver.solve(model)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return None

        out_x = np.array([solver.value(x[i]) for i in range(n)], dtype=float)
        out_y = np.array([solver.value(y[i]) for i in range(n)], dtype=float)
        return out_x, out_y, solver.value(width), solver.value(height)
    except Exception as exc:
        # Must NEVER raise out of legalize() -- an int64 domain overflow or
        # any other CP-SAT modeling/solve failure is handled exactly like a
        # timeout or missing import: logged once, then treated as "no joint
        # compaction available", falling back to the sequential result.
        log.warning(
            "joint compaction failed for a %d-instance module (%s); "
            "keeping the sequential compaction result.", n, exc)
        return None


def _force_missing_separations(problem, x, y, edges_h, edges_v, skip_h, skip_v):
    """Guarantee a separating row on >= 1 axis for every ordinary pair.

    build_constraint_graph only adds an edge on one axis when the OTHER
    axis's projections overlap by strictly more than zero. Two modules whose
    final compacted bounding boxes exactly corner-touch -- overlap of
    precisely 0 on BOTH axes -- are exactly what area-minimizing compaction
    naturally produces, so this is common, not a rare edge case. Such a pair
    gets no edge on either axis and therefore no constraint at all in
    detail_place, whose free wirelength-driven optimization can then slide
    them into a real overlap.

    Pairs governed by an explicit Order/Align/Symmetry constraint on either
    axis (skip_h/skip_v) are exempt: forcing an edge here could directly
    contradict that constraint's own equality/ordering row, and they don't
    need one anyway -- the governing constraint (plus, for symmetry, its own
    separating edge on the other axis) already keeps them apart.

    Every remaining pair absent from both edges_h and edges_v gets a forced
    edge on whichever axis currently separates it more (a real gap beats an
    exact touch; a tie falls back to x), directed via the same Order-closure
    logic `compact_axis` uses so it cannot contradict a transitive Order
    chain that never named the pair directly in one constraint.
    """
    present = {frozenset(e) for e in edges_h} | {frozenset(e) for e in edges_v}
    skip = skip_h | skip_v
    closure_x = _order_closure(problem, "x")
    closure_y = _order_closure(problem, "y")

    def direction(pos, size, i, j, closure):
        if j in closure.get(i, ()):
            return i, j
        if i in closure.get(j, ()):
            return j, i
        # Centres, not corners -- see build_constraint_graph's note.
        return (i, j) if pos[i] + size[i] / 2.0 <= pos[j] + size[j] / 2.0 else (j, i)

    forced_h, forced_v = [], []
    for i in range(problem.n):
        for j in range(i + 1, problem.n):
            pair = frozenset((i, j))
            if pair in present or pair in skip:
                continue
            ov_x = _overlap(x[i], problem.W[i], x[j], problem.W[j])
            ov_y = _overlap(y[i], problem.H[i], y[j], problem.H[j])
            if ov_y < ov_x:
                forced_v.append(direction(y, problem.H, i, j, closure_y))
            else:
                forced_h.append(direction(x, problem.W, i, j, closure_x))
    if forced_h or forced_v:
        log.info("legalize: forcing %d missing separating edge(s) "
                 "(%d horizontal, %d vertical) for pairs with no "
                 "plane-sweep edge on either axis",
                 len(forced_h) + len(forced_v), len(forced_h), len(forced_v))
    return edges_h + forced_h, edges_v + forced_v


def detail_place(problem, x, y, edges_h, edges_v, width, height,
                 freeze_positions=False):
    """Wirelength-driven detailed placement (Alg. 3 step 5).

    `edges_h`/`edges_v` are trusted as already filtered against
    Order/Align-governed pairs, unlike `compact_axis`, which filters
    internally. `legalize` does this filtering before calling in; a direct
    caller that skips it won't get a wrong answer (Order/Align/Spread are
    re-imposed below regardless), but an unfiltered conflicting edge can
    still make the MILP infeasible, silently falling back to the un-optimized
    input coordinates via the `sol is None` branch below.

    `freeze_positions`, when set, pins every a_i/b_i to the given x[i]/y[i]
    instead of leaving them free to move within [0, width]/[0, height] --
    used by legalize()'s "displacement" mode, where compact_axis already
    produced the minimum-displacement legal positions and this stage's only
    remaining job is choosing flip_x/flip_y (fx_i/fy_i stay free either way:
    nothing else in this model constrains them, so wirelength is what
    decides flips in BOTH modes, unchanged). x, y are themselves already a
    feasible point for edges_h/edges_v and the symmetry/Order/Align/Spread
    rows below (compact_axis enforces the same rows), so freezing to them
    cannot make this model infeasible.
    """
    m = _new_model()
    for i in range(problem.n):
        if freeze_positions:
            m.var(f"a{i}", lo=float(x[i]), hi=float(x[i]))
            m.var(f"b{i}", lo=float(y[i]), hi=float(y[i]))
        else:
            m.var(f"a{i}", hi=float(width))
            m.var(f"b{i}", hi=float(height))
            m.row({f"a{i}": 1.0}, hi=float(width) - problem.W[i])
            m.row({f"b{i}": 1.0}, hi=float(height) - problem.H[i])
        m.var(f"fx{i}", lo=0.0, hi=1.0)
        m.var(f"fy{i}", lo=0.0, hi=1.0)
    for i, j in edges_h:
        m.row({f"a{j}": 1.0, f"a{i}": -1.0}, lo=problem.W[i] + _pg(problem, i, j))
    for i, j in edges_v:
        m.row({f"b{j}": 1.0, f"b{i}": -1.0}, lo=problem.H[i] + _pg(problem, i, j))

    # symmetry, re-imposed on both axes at once
    for gi, g in enumerate(problem.sym_groups):
        along, across = ("a", "b") if g.direction == "V" else ("b", "a")
        size_a = problem.W if g.direction == "V" else problem.H
        size_c = problem.H if g.direction == "V" else problem.W
        s = m.var(f"S{gi}", lo=0.0, hi=2 * BIG_M)
        for i, j in g.pairs:
            m.row({f"{along}{i}": 2.0, f"{along}{j}": 2.0, s: -2.0},
                  lo=-(size_a[i] + size_a[j]), hi=-(size_a[i] + size_a[j]))
            m.row({f"{across}{i}": 2.0, f"{across}{j}": -2.0},
                  lo=size_c[j] - size_c[i], hi=size_c[j] - size_c[i])
        for i in g.selfsym:
            m.row({f"{along}{i}": 2.0, s: -1.0}, lo=-size_a[i], hi=-size_a[i])

    # Order, Align and Spread, re-imposed on both axes: the graph edges above
    # only bound minimum separation and say nothing about exact alignment or
    # a requested spread distance, so wirelength optimization is otherwise
    # free to violate them.
    _add_order_align_spread(m, problem, "x", problem.W, prefix="a")
    _add_order_align_spread(m, problem, "y", problem.H, prefix="b")

    nets = [n for n in problem.nets if n not in problem.pg_nets]
    for t, net in enumerate(nets):
        lo_x = m.var(f"lx{t}", lo=0.0, hi=float(width), integral=False)
        hi_x = m.var(f"hx{t}", lo=0.0, hi=float(width), integral=False)
        lo_y = m.var(f"ly{t}", lo=0.0, hi=float(height), integral=False)
        hi_y = m.var(f"hy{t}", lo=0.0, hi=float(height), integral=False)
        for k, f in problem.nets[net]:
            ox, oy = problem.pin_offsets[(k, f)]
            # pin_x = a_k + ox + (W_k - 2*ox) * fx_k
            px = {f"a{k}": 1.0, f"fx{k}": problem.W[k] - 2 * ox}
            py = {f"b{k}": 1.0, f"fy{k}": problem.H[k] - 2 * oy}
            m.row({**px, hi_x: -1.0}, hi=-ox)
            m.row({**{n_: -w for n_, w in px.items()}, lo_x: 1.0}, hi=ox)
            m.row({**py, hi_y: -1.0}, hi=-oy)
            m.row({**{n_: -w for n_, w in py.items()}, lo_y: 1.0}, hi=oy)
        for v, w in ((hi_x, 1.0), (lo_x, -1.0), (hi_y, 1.0), (lo_y, -1.0)):
            m.obj[v] = m.obj.get(v, 0.0) + w

    sol = m.solve()
    if sol is None:
        log.warning("detailed placement infeasible; keeping compacted result")
        return x, y, np.zeros(problem.n, dtype=bool), np.zeros(problem.n, dtype=bool)
    nx = np.array([sol[f"a{i}"] for i in range(problem.n)])
    ny = np.array([sol[f"b{i}"] for i in range(problem.n)])
    fx = np.array([sol[f"fx{i}"] > 0.5 for i in range(problem.n)])
    fy = np.array([sol[f"fy{i}"] > 0.5 for i in range(problem.n)])
    return nx, ny, fx, fy


def _symmetric_seed(problem, pos, size, axis_dir):
    """Snap coordinates so every symmetry group on `axis_dir` is exactly mirrored.

    Compaction derives its module ordering from the coordinates it is handed.
    Nothing obliges global placement to produce a MIRRORED layout, though --
    when it stops short of convergence it can leave both members of a
    symmetric pair on the same side of a self-symmetric block, or order two
    pairs inconsistently across the axis. Either way the ordering the graph
    reads off demands something the symmetry equalities forbid, and the MILP
    is infeasible for a reason no amount of edge-waiving can fix.

    Snapping to the canonical arrangement -- self-symmetric members ON the
    axis, each pair straddling it at its current half-separation -- yields an
    ordering that is mirror-consistent by construction. Only the ORDER
    matters: compaction recomputes the actual coordinates from it.

    All groups sharing this direction share ONE axis. They must: a module
    that is self-symmetric in two groups pins both their axes to its own
    centre, so distinct axes would already be unsatisfiable.
    """
    centre = pos + size / 2.0
    marks, members = [], []
    for g in problem.sym_groups:
        if g.direction != axis_dir:
            continue
        for i, j in g.pairs:
            marks.append((centre[i] + centre[j]) / 2.0)
            members += [i, j]
        for k in g.selfsym:
            marks.append(centre[k])
            members.append(k)
    if not marks:
        return pos

    axis = float(np.mean(marks))
    out = np.array(pos, dtype=float).copy()
    for g in problem.sym_groups:
        if g.direction != axis_dir:
            continue
        for k in g.selfsym:
            out[k] = axis - size[k] / 2.0
        for i, j in g.pairs:
            radius = abs(centre[i] - centre[j]) / 2.0
            lo, hi = (i, j) if centre[i] <= centre[j] else (j, i)
            out[lo] = axis - radius - size[lo] / 2.0
            out[hi] = axis + radius - size[hi] / 2.0
    return out


def _initial_xsym(problem, x, y):
    """A reasonable (not necessarily exact) starting value per symmetry
    group's free axis variable, from whichever members it has -- Adam
    refines it from here exactly like sfp.nlp.random_init/_xsym_from do; it
    only needs to be in the right neighbourhood, not exact."""
    out = np.zeros(len(problem.sym_groups))
    for gi, g in enumerate(problem.sym_groups):
        a, size = (x, problem.W) if g.direction == "V" else (y, problem.H)
        vals = [(a[i] + size[i] + a[j]) / 2.0 for i, j in g.pairs]
        vals += [a[k] + size[k] / 2.0 for k in g.selfsym]
        out[gi] = float(np.mean(vals)) if vals else 0.0
    return out


def legalize_lagrangian(problem, x, y, ssf_paths=None, max_outer=300, max_inner=50,
                        alpha=0.05, tol=1e-4, mode="displacement", area_total=100.0):
    """Lagrangian-relaxation legalizer (an alternative to legalize()'s exact
    MILP compaction/detail_place): derive a topology exactly like legalize()
    does (build_constraint_graph, same missing-separation forcing, same
    ssf_paths support), then instead of solving compact_axis's exact MILP,
    run a smooth augmented-Lagrangian NLP -- Adam + growing penalty
    multipliers, the SAME pattern sfp.nlp.global_place already uses --
    minimizing displacement from the given (x, y) subject to that
    topology's precedence, Order/Align/Spread, and Symmetry, each expressed
    as a smooth penalty term (OneSidedSeparation/EqualityPenalty/Asymmetry,
    sfp.costs) instead of a hard MILP row. The point is to let the
    analytical placer's own solution flow continuously toward legality
    instead of jumping to an independently-computed exact compaction.

    Runs entirely in SCALED coordinates (scale_problem, the exact
    area_total=100 convention sfp.nlp.global_place already uses), not the
    caller's native units: legalize() itself always operates on UNSCALED
    (real library, e.g. nm-scale) positions, and alpha/hinge/tol here are
    calibrated for the O(1-10) scaled world global_place's own schedule
    lives in. Confirmed on a real capture that skipping this rescaling
    makes the relaxation's steps utterly negligible at real scale -- 100
    outer x 50 inner Adam steps moved a total displacement of ~2000 out of
    an eventual ~65000, essentially a no-op, with the exact final snap
    quietly doing all the real work instead.

    The relaxation is not exact -- asymptotic convergence, and it has no
    concept of flip_x/flip_y at all -- so the final step unscales back and
    hands the converged (already near-legal) result to legalize(problem,
    ..., mode=mode) as the DISPLACEMENT TARGET. That guarantees exact
    legality and real flip decisions with minimal additional movement,
    since the input legalize() receives is already close to legal.
    """
    _check_no_double_axis_alignment(problem)
    x = np.asarray(x, dtype=float).copy()
    y = np.asarray(y, dtype=float).copy()

    scaled = scale_problem(problem, area_total)
    x = x * scaled.scale
    y = y * scaled.scale
    x0, y0 = x.copy(), y.copy()
    n = scaled.n

    edges_h = build_constraint_graph(x, scaled.W, y, scaled.H, waive=False, gaps=scaled.pair_gaps)
    edges_v = build_constraint_graph(y, scaled.H, x, scaled.W, waive=False, gaps=scaled.pair_gaps)
    skip_h = _order_governed_pairs(scaled, "x") | _symmetry_governed_pairs(scaled, "x")
    skip_v = _order_governed_pairs(scaled, "y") | _symmetry_governed_pairs(scaled, "y")
    edges_h = [(i, j) for i, j in edges_h if frozenset((i, j)) not in skip_h]
    edges_v = [(i, j) for i, j in edges_v if frozenset((i, j)) not in skip_v]
    edges_h, edges_v = _force_missing_separations(
        scaled, x, y, edges_h, edges_v, skip_h, skip_v)
    if ssf_paths:
        extra_h, extra_v = _signal_flow_edges(x, y, scaled.W, scaled.H, ssf_paths)
        edges_h = edges_h + list(extra_h)
        edges_v = edges_v + list(extra_v)

    terms = _smooth_topology_terms(scaled, edges_h, edges_v, x0, y0)
    terms.append(Asymmetry(scaled))

    xsym = _initial_xsym(scaled, x, y)
    lam = [1.0] * len(terms)
    m = np.zeros(2 * n + len(xsym))
    v = np.zeros_like(m)
    beta1, beta2, eps = 0.9, 0.999, 1e-8
    t = 0

    def grad_and_penalty():
        gx = 2.0 * (x - x0)
        gy = 2.0 * (y - y0)
        gs = np.zeros_like(xsym)
        phis = []
        for term, l in zip(terms, lam):
            a, b, c = term.grad(x, y, xsym)
            gx += l * a; gy += l * b; gs += l * c
            phis.append(term.value(x, y, xsym))
        return gx, gy, gs, phis

    for outer in range(1, max_outer + 1):
        for _ in range(max_inner):
            t += 1
            gx, gy, gs, phis = grad_and_penalty()
            g = np.concatenate([gx, gy, gs])
            m[:] = beta1 * m + (1 - beta1) * g
            v[:] = beta2 * v + (1 - beta2) * g * g
            mh = m / (1 - beta1 ** t)
            vh = v / (1 - beta2 ** t)
            step = alpha * mh / (np.sqrt(vh) + eps)
            x -= step[:n]; y -= step[n:2 * n]; xsym -= step[2 * n:]
        phis = [term.value(x, y, xsym) for term in terms]
        if max(phis) < tol:
            break
        lam = [l + 0.1 * phi for l, phi in zip(lam, phis)]

    return legalize(problem, x / scaled.scale, y / scaled.scale,
                    ssf_paths=ssf_paths, mode=mode)


def _parity_padded(problem):
    """`problem`, or a copy with some instances one unit larger: a symmetry
    group's shared centre on the integer grid needs 2*a_i + size_i == S for
    every self-symmetric member (and size_i + size_j even for a pair), so
    members of mixed parity along the group's axis can't meet it at all --
    infeasible from any positions (strong_arm_latch with interleave groups:
    a 2487-unit tail beside even-width cells). Each odd member is legalized
    one unit wider (V) / taller (H); placed at the box's low end, its centre
    sits half a unit off the axis -- the nearest the grid allows."""
    pad = {"V": np.zeros(problem.n), "H": np.zeros(problem.n)}
    for g in problem.sym_groups:
        size = problem.W if g.direction == "V" else problem.H
        odd = lambda i: int(round(size[i])) % 2 == 1
        if len({odd(i) for i in g.selfsym}) > 1:
            for i in g.selfsym:
                if odd(i):
                    pad[g.direction][i] = 1.0
        for i, j in g.pairs:
            if (int(round(size[i])) + int(round(size[j]))) % 2 == 1:
                pad[g.direction][i if odd(i) else j] = 1.0
    if not pad["V"].any() and not pad["H"].any():
        return problem
    log.info("legalize: %d instance(s) one unit larger so their symmetry group can share an "
             "exact centre on the grid", int((pad["V"] + pad["H"] > 0).sum()))
    return dataclasses.replace(problem, W=problem.W + pad["V"], H=problem.H + pad["H"])


def legalize(problem, x, y, joint_compaction=False, joint_compaction_timeout=10.0,
            ssf_paths=None, mode="area", weights=None, keep_frame=False):
    """Alg. 3: constraint graphs, compaction in both axes, detailed placement.

    `mode="area"` (default, unchanged) lets compaction re-derive an
    independently area-optimal layout, free to move instances far from
    where `x`/`y` placed them (confirmed on a real capture: legalize() can
    move a pair by thousands of units relative to the NLP's own converged
    positions, purely because nothing in the area objective cares where
    they started). `mode="displacement"` instead treats the given `x`/`y`
    (the analytical placer's own solution) as something to perturb as
    little as possible: compact_axis minimizes total |a_i - x0_i| instead
    of bounding-box extent (still subject to the exact same topology and
    Order/Align/Spread/Symmetry constraints -- this changes how much things
    move to become legal, never whether the result IS legal), and
    detail_place freezes positions at that result instead of re-optimizing
    them for wirelength (flip_x/flip_y are still chosen by wirelength in
    both modes -- nothing else determines them). `joint_compaction` is an
    alternative AREA-packing strategy, so it's skipped under
    mode="displacement" regardless of the flag.

    `weights` (displacement mode only; default all 1) scales each
    instance's |a_i - target_i| term, so a heavy instance stays put and a
    light one absorbs the movement. `keep_frame=True` skips the final
    shift to min = 0 (coordinates are still rounded to ints), keeping the
    result in the caller's coordinate frame.

    `joint_compaction`, when set, tries compact_joint (a single CP-SAT model
    minimizing bounding-box area over both axes at once, for the exact
    topology this function already derived) after the usual sequential
    compact_axis pass and before detail_place. It never changes WHICH
    topology gets used -- only how tightly the already-chosen one is packed
    -- so on any non-solved outcome (CP-SAT unavailable, timeout, a
    genuinely infeasible model) it falls back to the sequential compaction
    result already in hand: a call that succeeds today keeps succeeding
    with this flag on. Default False keeps this function's behavior
    byte-for-byte unchanged from before compact_joint existed.

    `ssf_paths`, when given, makes compaction and detailed placement treat
    every already-monotonic (per _signal_flow_edges) consecutive pair along
    a signal-flow path as needing real separation, in the direction the
    input already has, instead of leaving pairs with no natural geometric
    edge (diagonally offset -- exactly what a bending path produces) free
    to be reordered by the area/wirelength objective. This is opportunistic,
    not authoritative: an Order/Align/Symmetry constraint on the same pair
    still wins (compact_axis already skips graph edges for those pairs
    regardless of source), and if honoring these edges makes compaction
    infeasible outright, legalize() falls back to the plain (no-ssf) result
    rather than raising -- a call that succeeded before ssf_paths existed
    keeps succeeding with it passed.
    """
    problem = _parity_padded(problem)
    _check_no_double_axis_alignment(problem)
    if weights is not None:
        weights = np.asarray(weights, dtype=float)
        if weights.shape != (problem.n,):
            raise ValueError(f"weights must have length {problem.n}, "
                             f"got shape {weights.shape}")
        if not (np.all(np.isfinite(weights)) and np.all(weights > 0)):
            raise ValueError("weights must be finite and > 0")
    x = np.asarray(x, dtype=float).copy()
    y = np.asarray(y, dtype=float).copy()
    off_x = off_y = 0.0
    if keep_frame:
        # compact_axis positions are >= 0, so solve in a frame shifted far
        # enough right/up that every device can move outward past the
        # caller's origin; undone before the final rounding. Even offsets
        # keep exact symmetry centres integral.
        def _offset(pos, size):
            o = -float(np.min(pos)) + float(np.sum(size))
            return float(2 * np.ceil(o / 2.0))
        off_x = _offset(x, problem.W)
        off_y = _offset(y, problem.H)
        if (off_x + np.max(x) + np.max(problem.W) >= BIG_M
                or off_y + np.max(y) + np.max(problem.H) >= BIG_M):
            raise ValueError("keep_frame: coordinates too large for the "
                             "legalizer's position bound (BIG_M)")
        x = x + off_x
        y = y + off_y

    # The x-stage's retry is provably dead (waive=True uses a subset of
    # waive=False's edges on the same original x,y, so an infeasible
    # waive=True forces waive=False infeasible too); the y-stage's isn't,
    # since its input `cx` differs between the two waive passes — so the
    # loop is kept as real defence for the y-stage, not the x-stage.
    # Third attempt snaps to a mirror-consistent ordering: an unconverged
    # global placement can hand us positions whose implied order contradicts
    # the symmetry equalities, which no waiving setting can repair.
    seed_x = _symmetric_seed(problem, x, problem.W, "V")
    seed_y = _symmetric_seed(problem, y, problem.H, "H")
    attempts = ((x, y, True, "positions"),
                (x, y, False, "positions"),
                (seed_x, seed_y, False, "symmetry-canonical order"))

    def _run_attempts(ssf):
        for ox, oy, waive, source in attempts:
            extra_h, extra_v = (_signal_flow_edges(ox, oy, problem.W, problem.H, ssf)
                                if ssf else (set(), set()))
            edges_h = list(build_constraint_graph(ox, problem.W, oy, problem.H,
                                                  waive=waive, gaps=problem.pair_gaps)) + list(extra_h)
            # target=x/y (the TRUE original, not `ox`/`oy`): on the
            # symmetry-canonical-order attempt, `ox`/`oy` are
            # _symmetric_seed's re-seeded arrays -- needed to find a
            # feasible topology at all, but what "displacement" mode should
            # stay close to is still the analytical placer's own solution.
            cx = compact_axis(problem, ox, oy, "x", edges_h, objective=mode,
                              target=x, weights=weights)
            if cx is None:
                log.warning("horizontal compaction infeasible (waive=%s, %s)",
                            waive, source)
                continue
            # x is final now, so no pair can still be "resolved along x":
            # never waive here. Gap-free this changes nothing (a pair still
            # overlapping on both axes would fail _assert_no_overlap anyway);
            # with pair_gaps, a pair the x pass waived and left closer than
            # its gap in x was waived again here and ended up separated on
            # neither axis (strong_arm_latch: XMPL1/XMTAIL1 570 of 1450 nm).
            edges_v = list(build_constraint_graph(oy, problem.H, cx, problem.W,
                                                  waive=False, gaps=problem.pair_gaps)) + list(extra_v)
            cy = compact_axis(problem, oy, cx, "y", edges_v, objective=mode,
                              target=y, weights=weights)
            if cy is None:
                log.warning("vertical compaction infeasible (waive=%s, %s)",
                            waive, source)
                continue
            if source != "positions":
                log.info("legalize: recovered using a %s (global placement left "
                         "the symmetry groups mirror-inconsistent)", source)
            return cx, cy
        return None

    result = _run_attempts(ssf_paths) if ssf_paths else None
    used_ssf = result is not None
    if result is None:
        if ssf_paths:
            log.warning("legalize: could not compact while preserving "
                       "signal-flow order (%d path(s)); falling back to a "
                       "plain legalize", len(ssf_paths))
        result = _run_attempts(None)
    if result is None:
        raise RuntimeError(
            "legalization infeasible from the placed positions and from a "
            "symmetry-canonical ordering")
    x, y = result

    width = int(np.ceil(np.max(x + problem.W)))
    height = int(np.ceil(np.max(y + problem.H)))
    skip_h = _order_governed_pairs(problem, "x") | _symmetry_governed_pairs(problem, "x")
    skip_v = _order_governed_pairs(problem, "y") | _symmetry_governed_pairs(problem, "y")
    ssf_for_detail = ssf_paths if used_ssf else None
    extra_h, extra_v = (_signal_flow_edges(x, y, problem.W, problem.H, ssf_for_detail)
                       if ssf_for_detail else (set(), set()))
    edges_h = [(i, j) for i, j in
               list(build_constraint_graph(x, problem.W, y, problem.H, waive=False, gaps=problem.pair_gaps)) + list(extra_h)
               if frozenset((i, j)) not in skip_h]
    edges_v = [(i, j) for i, j in
               list(build_constraint_graph(y, problem.H, x, problem.W, waive=False, gaps=problem.pair_gaps)) + list(extra_v)
               if frozenset((i, j)) not in skip_v]
    edges_h, edges_v = _force_missing_separations(
        problem, x, y, edges_h, edges_v, skip_h, skip_v)

    if joint_compaction and mode == "area":
        # NOT the edges_h/edges_v above: those are built with waive=False,
        # which deliberately allows a pair BOTH axes' worth of separating
        # edges when both project-overlap in the original x,y -- safe for
        # detail_place (it only refines wirelength inside an ALREADY-fixed,
        # already-tight box, so a redundant edge just goes slack) but wrong
        # here, where compact_joint determines the box FROM these edges: a
        # pair forced apart on both axes when only one was ever necessary
        # inflates the area instead of shrinking it (confirmed by direct
        # reproduction: forcing both axes on a 3-box mutually-overlapping
        # case gave 144 instead of the true 48). compact_joint needs the
        # same waive=True edges (each pair separated on its cheaper axis
        # only) the compaction loop above already used for x,y themselves.
        j_edges_h = list(build_constraint_graph(x, problem.W, y, problem.H, gaps=problem.pair_gaps)) + list(extra_h)
        j_edges_v = list(build_constraint_graph(y, problem.H, x, problem.W, gaps=problem.pair_gaps)) + list(extra_v)
        j_edges_h, j_edges_v = _force_missing_separations(
            problem, x, y, j_edges_h, j_edges_v, skip_h, skip_v)
        joint = compact_joint(problem, j_edges_h, j_edges_v, timeout=joint_compaction_timeout)
        if joint is not None:
            x, y, width, height = joint
        else:
            log.warning("legalize: joint compaction unavailable/failed; "
                        "keeping the sequential compaction result")

    x, y, fx, fy = detail_place(problem, x, y, edges_h, edges_v, width, height,
                                freeze_positions=(mode == "displacement"))

    if keep_frame:
        x = np.round(x - off_x).astype(int)
        y = np.round(y - off_y).astype(int)
    else:
        x = np.round(x - np.min(x)).astype(int)
        y = np.round(y - np.min(y)).astype(int)
    _assert_no_overlap(problem, x, y)
    _check_pair_gaps(problem, x, y)
    return LegalizeResult(x, y,
                          int(np.max(x + problem.W)), int(np.max(y + problem.H)),
                          fx, fy)


def _check_pair_gaps(problem, x, y):
    """Warn about every pair placed closer than its pair_gaps entry (Chebyshev
    separation): a gap the rows should have enforced but some route lost."""
    gaps = getattr(problem, "pair_gaps", None)
    if not gaps:
        return []
    short = []
    for pair, g in gaps.items():
        i, j = sorted(pair)
        dx = max(x[j] - (x[i] + problem.W[i]), x[i] - (x[j] + problem.W[j]))
        dy = max(y[j] - (y[i] + problem.H[i]), y[i] - (y[j] + problem.H[j]))
        if max(dx, dy) < g - 1e-6:
            short.append((problem.names[i], problem.names[j], max(dx, dy), g))
    if short:
        log.warning("legalize: %d pair(s) closer than their required gap, e.g. %s",
                    len(short), short[:4])
    return short


def _assert_no_overlap(problem, x, y):
    """Final pairwise legality check over the returned integer coordinates.

    This is the invariant, not another pointwise patch: the four mechanisms
    above (Align-both-axes rejection, Order-closure-aware edge direction,
    symmetry-governed-pair exclusion, and _force_missing_separations' corner
    -touch fix) are each a *route* by which a pair could otherwise end up
    unconstrained on both axes; this check verifies the *outcome* regardless
    of route, so a fifth route this build never anticipated fails loudly here
    instead of silently shipping an illegal placement. Strict overlap only
    (`ox > 0 and oy > 0`), matching check_placement's own `Rect.overlaps`
    semantics -- modules that merely touch (share an edge or a corner) are
    legal and must NOT trip this.
    """
    for i in range(problem.n):
        for j in range(i + 1, problem.n):
            ox = _overlap(x[i], problem.W[i], x[j], problem.W[j])
            oy = _overlap(y[i], problem.H[i], y[j], problem.H[j])
            if ox > 0 and oy > 0:
                raise RuntimeError(
                    "legalize produced an illegal placement: "
                    f"{problem.names[i]!r} "
                    f"[{x[i]},{y[i]},{x[i]+problem.W[i]},{y[i]+problem.H[i]}] "
                    f"overlaps {problem.names[j]!r} "
                    f"[{x[j]},{y[j]},{x[j]+problem.W[j]},{y[j]+problem.H[j]}]"
                )
