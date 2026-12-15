"""B*-tree floorplan packing with wirelength-aware simulated annealing.

A cheap alternative seed source for ``analytical_place``'s ``external_init``,
alongside ``_seed_from_box_packer`` (area-only) and ``qp_seed`` (continuous,
no combinatorial search). Unlike the box packer, the SA cost here includes
HPWL, so the seed already leans toward short nets rather than trading them
away for pure density (see docs/superpowers/spikes/2026-09-02-box-packer-
seeding.md for why that trade was a problem for --seed-from-box-packer).

Representation: a classic B*-tree (Chang et al. 2000) -- each of the ``n``
tree *slots* holds one instance index; slot 0 is the root. If slot ``b`` is
the *left* child of slot ``a``, block ``b`` is placed immediately to the
right of block ``a`` (same contour visit, touching ``a``'s right edge). If
``b`` is the *right* child of ``a``, block ``b`` shares ``a``'s x-coordinate
(stacked above it). A node's y-coordinate is always the current skyline
height under its x-span, so a preorder DFS placement is overlap-free by
construction -- no MILP/legalize needed to remove overlaps from a B*-tree
packing itself (though the caller's downstream legalize() still enforces
Order/Align/Symmetry, which this module does not know about).

No device rotation: sky130 instances in this flow have a fixed orientation
(same restriction ``box_packer.simulated_annealing_pack`` applies via
``allow_rotation=False``), so each instance's (w, h) is fixed for the life
of the anneal.
"""
from dataclasses import dataclass

import numpy as np


@dataclass
class BStarTree:
    parent: np.ndarray   # slot -> parent slot, -1 for the root
    left: np.ndarray     # slot -> left-child slot, -1 if none
    right: np.ndarray    # slot -> right-child slot, -1 if none
    inst: np.ndarray     # slot -> instance index (a permutation of 0..n-1)
    root: int = 0

    def copy(self):
        return BStarTree(self.parent.copy(), self.left.copy(),
                         self.right.copy(), self.inst.copy(), self.root)


def complete_tree_shape(n):
    """A fixed complete-binary-tree shape over ``n`` slots (heap layout:
    parent of slot i is (i-1)//2). Just an arbitrary valid starting shape --
    SA's relocate move reshapes it as it searches."""
    parent = np.full(n, -1, dtype=int)
    left = np.full(n, -1, dtype=int)
    right = np.full(n, -1, dtype=int)
    for i in range(n):
        if 2 * i + 1 < n:
            left[i] = 2 * i + 1
            parent[2 * i + 1] = i
        if 2 * i + 2 < n:
            right[i] = 2 * i + 2
            parent[2 * i + 2] = i
    return parent, left, right


def initial_tree(n, rng):
    """A complete-binary-tree shape with a random instance permutation."""
    parent, left, right = complete_tree_shape(n)
    inst = rng.permutation(n)
    return BStarTree(parent, left, right, inst, root=0)


def _query_height(segments, x0, x1):
    h = 0.0
    for sx0, sx1, sh in segments:
        if sx1 <= x0 or sx0 >= x1:
            continue
        h = max(h, sh)
    return h


def _raise_segments(segments, x0, x1, h):
    """Return `segments` with the contour over [x0, x1) set to `h` -- valid
    only when `h` is already >= the existing height there (true for every
    call site: `h` is the top of a block whose base just cleared that max)."""
    out = []
    for sx0, sx1, sh in segments:
        if sx1 <= x0 or sx0 >= x1:
            out.append((sx0, sx1, sh))
            continue
        if sx0 < x0:
            out.append((sx0, x0, sh))
        if sx1 > x1:
            out.append((x1, sx1, sh))
    out.append((x0, x1, h))
    out.sort()
    return out


def pack(tree, W, H):
    """Preorder-DFS contour placement. Returns (x, y) in instance-index
    order (i.e. ``x[k]`` is instance ``k``'s position, not slot ``k``'s)."""
    n = len(tree.inst)
    x = np.zeros(n)
    y = np.zeros(n)
    if n == 0:
        return x, y
    segments = []

    stack = [(tree.root, False, None)]
    # Explicit stack, preorder: process a slot before either child, and
    # visit left before right so a right child always sees its parent's
    # already-placed x (matches the recursive definition above).
    while stack:
        slot, is_left_child, parent_slot = stack.pop()
        inst = tree.inst[slot]
        w, h = W[inst], H[inst]
        if parent_slot is None:
            sx = 0.0
        elif is_left_child:
            p_inst = tree.inst[parent_slot]
            sx = x[p_inst] + W[p_inst]
        else:
            p_inst = tree.inst[parent_slot]
            sx = x[p_inst]
        sy = _query_height(segments, sx, sx + w)
        x[inst], y[inst] = sx, sy
        segments = _raise_segments(segments, sx, sx + w, sy + h)
        # Push right first so left is popped (processed) first -- preserves
        # the "right child sees parent's x" / "left child sees parent's x+w"
        # contract, which only depends on the parent, not sibling order, but
        # keeping left-before-right matches the conventional traversal.
        if tree.right[slot] != -1:
            stack.append((tree.right[slot], False, slot))
        if tree.left[slot] != -1:
            stack.append((tree.left[slot], True, slot))
    return x, y


def bbox_area(x, y, W, H):
    if len(x) == 0:
        return 0.0
    x1 = x + W
    y1 = y + H
    return float((x1.max() - x.min()) * (y1.max() - y.min()))


def hpwl(problem, x, y):
    total = 0.0
    for pins in problem.nets.values():
        if len(pins) < 2:
            continue
        xs, ys = [], []
        for k, formal in pins:
            dx, dy = problem.pin_offsets.get((k, formal), (0.0, 0.0))
            xs.append(x[k] + dx)
            ys.append(y[k] + dy)
        total += (max(xs) - min(xs)) + (max(ys) - min(ys))
    return total


# ---- SA moves (mutate a copy of the tree, always structurally valid) ------

def move_swap(tree, rng):
    """Swap the instance assignment of two random slots; tree shape unchanged."""
    n = len(tree.inst)
    if n < 2:
        return tree
    t = tree.copy()
    i, j = rng.choice(n, size=2, replace=False)
    t.inst[i], t.inst[j] = t.inst[j], t.inst[i]
    return t


def _leaves(tree):
    n = len(tree.inst)
    return [s for s in range(n) if tree.left[s] == -1 and tree.right[s] == -1]


def move_relocate_leaf(tree, rng, max_tries=8):
    """Detach a random leaf slot and reattach it as a free child of another
    random slot. A no-op (returns the tree unchanged) if no leaf has a
    reattachment target with a free child slot within `max_tries` samples --
    rare for n > 2, and SA simply tries a different move next iteration."""
    n = len(tree.inst)
    leaves = _leaves(tree)
    if n < 3 or not leaves:
        return tree
    t = tree.copy()
    leaf = rng.choice(leaves)
    for _ in range(max_tries):
        target = rng.integers(n)
        if target == leaf or target == t.parent[leaf]:
            continue
        side = "left" if rng.random() < 0.5 else "right"
        free = t.left[target] == -1 if side == "left" else t.right[target] == -1
        if not free:
            continue
        # detach
        p = t.parent[leaf]
        if p != -1:
            if t.left[p] == leaf:
                t.left[p] = -1
            else:
                t.right[p] = -1
        # reattach
        if side == "left":
            t.left[target] = leaf
        else:
            t.right[target] = leaf
        t.parent[leaf] = target
        return t
    return tree


def anneal_bstar(problem, n_iters=1500, seed=0, w_hpwl=1.0, w_area=0.3,
                 t0=None, alpha=0.995, spacing=0.0):
    """Wirelength-aware B*-tree simulated annealing. Returns (x, y) float
    arrays in `problem.names` order -- an `external_init` seed for
    `sfp.placer.analytical_place`, same contract as `_seed_from_box_packer`
    and `qp_seed`. `(zeros, zeros)` for `problem.n <= 1`.

    `spacing` (library units, default 0.0 -- plain edge-to-edge contour
    packing) is an optional routing-channel margin: when > 0, packing uses
    each instance's real (W, H) inflated by `spacing` on the right/top
    edge, so the contour never places two instances closer than `spacing`,
    while the returned positions and the cost function's HPWL/area both
    use the real (uninflated) footprint. NOTE: this was tried as a fix for
    a magic-extraction failure on mfb_biquad (two ports' labels landing
    inside a device instance's bbox) and did NOT hold up -- the same two
    ports still failed at spacing=150, and spacing=340 made the router
    time out (900s, never completed) rather than confirming a fix. Root-
    causing that failure is still open; don't raise this default without
    new evidence it actually helps (see conversation ledger)."""
    n = problem.n
    if n <= 1:
        return np.zeros(n), np.zeros(n)

    rng = np.random.default_rng(seed)
    W, H = problem.W, problem.H
    We, He = W + spacing, H + spacing

    def cost(x, y):
        return w_hpwl * hpwl(problem, x, y) + w_area * bbox_area(x, y, W, H)

    tree = initial_tree(n, rng)
    x, y = pack(tree, We, He)
    cur_cost = cost(x, y)
    best_tree, best_x, best_y, best_cost = tree, x, y, cur_cost

    if t0 is None:
        t0 = max(cur_cost * 0.05, 1e-6)
    temperature = t0

    moves = [move_swap, move_relocate_leaf]
    for it in range(n_iters):
        move = moves[rng.integers(len(moves))]
        trial = move(tree, rng)
        tx, ty = pack(trial, We, He)
        trial_cost = cost(tx, ty)
        delta = trial_cost - cur_cost
        if delta <= 0 or (temperature > 0 and rng.random() < np.exp(-delta / temperature)):
            tree, cur_cost = trial, trial_cost
            if trial_cost < best_cost:
                best_tree, best_x, best_y, best_cost = trial, tx, ty, trial_cost
        temperature *= alpha

    return best_x, best_y
