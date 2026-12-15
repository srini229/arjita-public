"""Quadratic-wirelength initial placement with the module's I/O ports pinned
on the die boundary -- a cheap, deterministic warm start for
``sfp.nlp.global_place`` that replaces the ``random_init`` N(0, 0.01*area)
draw with a topology already at (or near) the wirelength minimum.

This is the classic analytical-placement bootstrap (GORDIAN / FastPlace):
solve ``min sum_ij w_ij |p_i - p_j|^2`` with the port pseudo-pins fixed, one
sparse SPD system per axis.  The result is heavily overlapped (everything
collapses toward the relevant boundary) -- that is expected and fine: it is a
starting BASIN for the density-driven spread, not a legal placement.
``global_place`` + ``legalize`` do the rest, exactly as they do after a
``random_init`` or a CP-SAT warm start.

``qp_seed(problem, port_anchors)`` returns ``(x, y)`` float arrays in
``problem.names`` order, in the SAME library units as ``problem.W/H`` (the
caller scales, same as every other ``external_init`` source).
"""
import logging

import numpy as np

log = logging.getLogger(__name__)


def _clique_laplacian(problem, port_anchors):
    """Weighted Laplacian ``Q`` (n x n, movable-movable) and RHS ``bx, by``
    from the fixed port anchors, using the clique net model: a k-pin net
    contributes weight ``1/(k-1)`` between every pin pair (the standard
    clique->star equivalence that keeps a big net from dominating).

    ``port_anchors``: ``{net_name: (x, y)}`` -- nets pinned to a fixed
    coordinate (die-boundary pseudo-pins).  Their pins act as anchored
    terminals, not movable nodes.
    """
    n = problem.n
    rows, cols, vals = [], [], []
    bx = np.zeros(n)
    by = np.zeros(n)

    for net, pins in problem.nets.items():
        movable = [k for k, _ in pins]
        anchor = port_anchors.get(net)
        deg = len(movable) + (1 if anchor is not None else 0)
        if deg < 2:
            continue
        w = 1.0 / (deg - 1)
        for a in range(len(movable)):
            ia = movable[a]
            for b in range(a + 1, len(movable)):
                ib = movable[b]
                rows += [ia, ib, ia, ib]
                cols += [ia, ib, ib, ia]
                vals += [w, w, -w, -w]
            if anchor is not None:
                rows.append(ia)
                cols.append(ia)
                vals.append(w)
                bx[ia] += w * anchor[0]
                by[ia] += w * anchor[1]

    import scipy.sparse as sp
    Q = sp.coo_matrix((vals, (rows, cols)), shape=(n, n)).tocsr()
    Q = Q + sp.eye(n) * 1e-6          # regularize instances on no anchored net
    return Q, bx, by


def _die(problem):
    leaf_area = float(np.sum(problem.W * problem.H))
    side = np.sqrt(leaf_area / 0.65)   # loose target -- spread pulls it in
    return side, side


def default_port_anchors(problem, port_nets, power_nets, ground_nets):
    """Boundary pseudo-pin coordinate per top-level port net (signal-flow
    heuristic): power -> top edge, ground -> bottom edge, the rest split
    left / right and spread along the edge in declaration order."""
    W, H = _die(problem)
    anchors = {}
    rest = []
    for p in port_nets:
        if p in power_nets:
            anchors[p] = (W / 2.0, H)
        elif p in ground_nets:
            anchors[p] = (W / 2.0, 0.0)
        else:
            rest.append(p)
    for j, p in enumerate(rest):
        x = 0.0 if j % 2 == 0 else W
        y = H * (j + 1) / (len(rest) + 1)
        anchors[p] = (x, y)
    return anchors


def _project_symmetry(problem, x, y):
    """Snap each SymmetricBlocks pair to be mirror-symmetric about its own
    midpoint, and each self-symmetric block onto the group axis.  The flat
    QP has no symmetry term; this hands global_place a seed that already
    respects the constraint it will be scored against."""
    W, _ = _die(problem)
    for g in problem.sym_groups:
        vert = g.direction == "V"
        for i, j in g.pairs:
            if vert:
                mid = 0.5 * (x[i] + x[j])
                half = 0.5 * abs(x[i] - x[j])
                x[i], x[j] = mid - half, mid + half
                y[i] = y[j] = 0.5 * (y[i] + y[j])
            else:
                mid = 0.5 * (y[i] + y[j])
                half = 0.5 * abs(y[i] - y[j])
                y[i], y[j] = mid - half, mid + half
                x[i] = x[j] = 0.5 * (x[i] + x[j])
        for i in g.selfsym:
            if vert:
                x[i] = 0.5 * W
    return x, y


def qp_seed(problem, port_anchors=None, project_symmetry=True):
    """``(x, y)`` float arrays (library units, ``problem.names`` order), or
    ``None`` if SciPy is unavailable or the solve fails -- callers fall back
    to ``random_init`` exactly as for any other seed source."""
    try:
        import scipy.sparse.linalg as spla  # noqa: F401
    except Exception:
        log.warning("qp_seed: SciPy not available; falling back to random_init")
        return None

    if problem.n == 0:
        return np.zeros(0), np.zeros(0)

    anchors = port_anchors or {}
    try:
        Q, bx, by = _clique_laplacian(problem, anchors)
        import scipy.sparse.linalg as spla
        x = spla.cg(Q, bx, rtol=1e-8, maxiter=10000)[0]
        y = spla.cg(Q, by, rtol=1e-8, maxiter=10000)[0]
    except Exception as e:                       # pragma: no cover
        log.warning("qp_seed: solve failed (%s); falling back to random_init", e)
        return None

    if not (np.all(np.isfinite(x)) and np.all(np.isfinite(y))):
        log.warning("qp_seed: non-finite solution; falling back to random_init")
        return None

    if project_symmetry:
        x, y = _project_symmetry(problem, x, y)

    # clamp cell CENTERS into the die, hand back LOWER-LEFT (global_place
    # treats init as origin coords, same as random_init's draw)
    Wd, Hd = _die(problem)
    x = np.clip(x, problem.W / 2.0, max(Wd, problem.W.max()) - problem.W / 2.0)
    y = np.clip(y, problem.H / 2.0, max(Hd, problem.H.max()) - problem.H / 2.0)
    x = x - problem.W / 2.0
    y = y - problem.H / 2.0
    x = x - x.min()
    y = y - y.min()
    return x, y
