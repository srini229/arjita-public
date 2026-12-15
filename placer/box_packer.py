"""
2D Box Packing: from a naive greedy packer to simulated annealing
===================================================================

This file consolidates everything built in this session, in order:

  1. Core packer: Maximal Rectangles algorithm + Best Area Fit (first version,
     had an overlap bug -- kept here with the bug FIXED, see _place_rect)
  2. Best Short Side Fit variant + 90-degree rotation support
  3. Auto-shrinking bin (binary search for minimal height at fixed width)
  4. Sort-order / heuristic comparison across many strategies
  5. Simulated annealing over insertion order (automatic search for a
     tighter packing than any single fixed heuristic finds)

Run this file directly to reproduce the final simulated-annealing result
and save a visualization to sa_result.png.

Real-solver comparison (fontanf/packingsolver via the pyckingsolver
Python wrapper) is in a separate section at the bottom, gated behind
a flag, since it requires `pip install pyckingsolver shapely`.
"""

import random
import math
import matplotlib.pyplot as plt
import matplotlib.patches as patches


# =====================================================================
# 1. CORE DATA STRUCTURE
# =====================================================================

class Rect:
    """An axis-aligned rectangle, used both for placed items and free space."""
    def __init__(self, x, y, w, h):
        self.x, self.y, self.w, self.h = x, y, w, h

    def area(self):
        return self.w * self.h

    def fits(self, w, h):
        return self.w >= w and self.h >= h

    def __repr__(self):
        return f"Rect(x={self.x},y={self.y},w={self.w},h={self.h})"


# =====================================================================
# 2. MAXIMAL RECTANGLES PACKER
#    Supports both "area" (Best Area Fit) and "shortside" (Best Short
#    Side Fit) placement heuristics, and optional 90-degree rotation.
# =====================================================================

class MaxRectsPacker:
    def __init__(self, bin_w, bin_h, allow_rotation=True, heuristic="shortside"):
        self.bin_w = bin_w
        self.bin_h = bin_h
        self.free_rects = [Rect(0, 0, bin_w, bin_h)]
        self.placed = []  # list of (x, y, w, h, item_id)
        self.allow_rotation = allow_rotation
        self.heuristic = heuristic  # "area" or "shortside"

    def _score(self, fr, tw, th):
        if self.heuristic == "area":
            return fr.area() - (tw * th)
        else:  # shortside fit: minimize the smaller leftover dimension
            return min(fr.w - tw, fr.h - th)

    def insert(self, w, h, item_id):
        best_rect = None
        best_score = float('inf')
        best_w, best_h = w, h

        orientations = ((w, h), (h, w)) if self.allow_rotation else ((w, h),)
        for fr in self.free_rects:
            for (tw, th) in orientations:
                if fr.fits(tw, th):
                    score = self._score(fr, tw, th)
                    if score < best_score:
                        best_score = score
                        best_rect = fr
                        best_w, best_h = tw, th

        if best_rect is None:
            return False  # doesn't fit anywhere, in either orientation

        px, py = best_rect.x, best_rect.y
        w, h = best_w, best_h
        self.placed.append((px, py, w, h, item_id))
        self._place_rect(px, py, w, h)
        self._prune_free_rects()
        return True

    def _place_rect(self, px, py, w, h):
        # IMPORTANT BUG FIX (found when boxes were overlapping in testing):
        # Free rectangles are allowed to overlap one another -- that's the
        # point of "maximal" rects. Placing an item can cut into MANY free
        # rects, not just the one it was chosen from. Every free rect that
        # overlaps the placed item must be split, or a later item can land
        # in a stale free rect and overlap something already placed.
        new_free_rects = []
        i = 0
        while i < len(self.free_rects):
            fr = self.free_rects[i]
            if self._overlaps(fr, px, py, w, h):
                self.free_rects.pop(i)
                new_free_rects.extend(self._split_against(fr, px, py, w, h))
            else:
                i += 1
        self.free_rects.extend(new_free_rects)

    @staticmethod
    def _overlaps(fr, px, py, w, h):
        return not (fr.x >= px + w or px >= fr.x + fr.w or
                    fr.y >= py + h or py >= fr.y + fr.h)

    @staticmethod
    def _split_against(fr, px, py, w, h):
        """Split free rect fr into up to 4 leftover pieces around the
        placed rect (px, py, w, h), clipped to fr's own bounds."""
        new_rects = []
        if px + w < fr.x + fr.w:
            new_rects.append(Rect(px + w, fr.y, fr.x + fr.w - (px + w), fr.h))
        if px > fr.x:
            new_rects.append(Rect(fr.x, fr.y, px - fr.x, fr.h))
        if py + h < fr.y + fr.h:
            new_rects.append(Rect(fr.x, py + h, fr.w, fr.y + fr.h - (py + h)))
        if py > fr.y:
            new_rects.append(Rect(fr.x, fr.y, fr.w, py - fr.y))
        return new_rects

    def _prune_free_rects(self):
        """Remove any free rect fully contained within another."""
        i = 0
        while i < len(self.free_rects):
            j = i + 1
            contained = False
            a = self.free_rects[i]
            while j < len(self.free_rects):
                b = self.free_rects[j]
                if self._contains(b, a):
                    contained = True
                    break
                if self._contains(a, b):
                    self.free_rects.pop(j)
                    continue
                j += 1
            if contained:
                self.free_rects.pop(i)
            else:
                i += 1

    @staticmethod
    def _contains(outer, inner):
        return (outer.x <= inner.x and outer.y <= inner.y and
                outer.x + outer.w >= inner.x + inner.w and
                outer.y + outer.h >= inner.y + inner.h)


def check_no_overlaps(placed):
    """Sanity check: verify no two placed rectangles overlap."""
    def overlap(a, b):
        ax, ay, aw, ah, _ = a
        bx, by, bw, bh, _ = b
        return not (ax + aw <= bx or bx + bw <= ax or ay + ah <= by or by + bh <= ay)
    for i in range(len(placed)):
        for j in range(i + 1, len(placed)):
            if overlap(placed[i], placed[j]):
                return False, (placed[i], placed[j])
    return True, None


# =====================================================================
# 3. BIN-FITTING HELPERS
#    Try to pack a given item order into a bin; binary-search the
#    minimal bin height (at fixed width) that still fits everything.
# =====================================================================

def try_pack(order, bin_w, bin_h, allow_rotation=True, heuristic="shortside"):
    """order: list of (item_id, (w, h)) in insertion order."""
    p = MaxRectsPacker(bin_w, bin_h, allow_rotation=allow_rotation, heuristic=heuristic)
    for idx, (w, h) in order:
        if not p.insert(w, h, idx):
            return None
    return p


def min_height(order, bin_w, allow_rotation=True, heuristic="shortside", hi_start=300):
    lo, hi = 1, hi_start
    best_packer = None
    best_h = hi
    while lo <= hi:
        mid = (lo + hi) // 2
        result = try_pack(order, bin_w, mid, allow_rotation, heuristic)
        if result is not None:
            best_packer = result
            best_h = mid
            hi = mid - 1
        else:
            lo = mid + 1
    return best_h, best_packer


# =====================================================================
# 4. PLOTTING HELPER
# =====================================================================

def plot_packing(boxes, packer, bin_w, bin_h, title, save_path):
    fig, ax = plt.subplots(figsize=(7, 7))
    ax.set_xlim(0, bin_w)
    ax.set_ylim(0, bin_h)
    ax.set_aspect('equal')
    ax.set_title(title)
    colors = plt.cm.tab10.colors
    for (x, y, w, h, idx) in packer.placed:
        orig_w, orig_h = boxes[idx]
        rotated = (w, h) != (orig_w, orig_h)
        ax.add_patch(patches.Rectangle((x, y), w, h, linewidth=1.5,
                                        edgecolor='black', facecolor=colors[idx % 10], alpha=0.7))
        label = f"#{idx}\n{w}x{h}" + (" (R)" if rotated else "")
        ax.text(x + w / 2, y + h / 2, label, ha='center', va='center', fontsize=8)
    ax.add_patch(patches.Rectangle((0, 0), bin_w, bin_h, linewidth=2, edgecolor='red', facecolor='none'))
    plt.savefig(save_path, dpi=120, bbox_inches='tight')
    plt.close(fig)


# =====================================================================
# 5. SORT-ORDER / HEURISTIC COMPARISON
#    (What we ran to find that Best Short Side Fit + rotation beats
#    Best Area Fit across most sort orders.)
# =====================================================================

def compare_variants(boxes, bin_w=150):
    total_area = sum(w * h for w, h in boxes)
    sort_orders = {
        "area_desc": sorted(enumerate(boxes), key=lambda b: b[1][0] * b[1][1], reverse=True),
        "maxside_desc": sorted(enumerate(boxes), key=lambda b: max(b[1]), reverse=True),
        "height_desc": sorted(enumerate(boxes), key=lambda b: b[1][1], reverse=True),
        "width_desc": sorted(enumerate(boxes), key=lambda b: b[1][0], reverse=True),
        "perimeter_desc": sorted(enumerate(boxes), key=lambda b: b[1][0] + b[1][1], reverse=True),
    }

    print(f"{'Sort order':<16}{'Heuristic':<12}{'Rotation':<10}{'Height':<8}{'Efficiency%'}")
    print("-" * 60)
    results = []
    for sort_name, order in sort_orders.items():
        for heuristic in ("area", "shortside"):
            for rot in (False, True):
                h, packer = min_height(order, bin_w, rot, heuristic)
                eff = total_area / (bin_w * h) * 100
                results.append((sort_name, heuristic, rot, h, eff, packer, order))
                print(f"{sort_name:<16}{heuristic:<12}{str(rot):<10}{h:<8}{eff:.1f}")

    best = max(results, key=lambda r: r[4])
    print(f"\nBest combo: sort={best[0]}, heuristic={best[1]}, rotation={best[2]}, "
          f"height={best[3]}, efficiency={best[4]:.1f}%")
    return best


# =====================================================================
# 6. SIMULATED ANNEALING OVER INSERTION ORDER
#    Automatically searches for a tighter packing than any single fixed
#    heuristic finds, by perturbing the item insertion order.
# =====================================================================

def simulated_annealing_pack(boxes, bin_w=150, n_iters=4000, T0=6.0, T_end=0.005,
                              sa_seed=123, heuristic="shortside", allow_rotation=True,
                              hi_start=None):
    random.seed(sa_seed)

    # min_height's binary search needs a starting upper bound that's
    # actually reachable: the module-level default of 300 only made sense
    # for this file's own toy example (boxes ~15-60 units wide). Real
    # library-unit geometry can be orders of magnitude larger, in which
    # case a hardcoded 300 makes every try_pack() call fail and min_height
    # silently returns (300, None). Sum of all box heights is always a
    # safe (if loose) upper bound -- stacking everything in one column
    # always fits in a bin that tall, at bin_w >= the widest single box.
    if hi_start is None:
        hi_start = max(300, sum(h for _, h in boxes) + 1)

    # Start from the largest-area-first heuristic order -- a good starting
    # point that SA then refines, rather than searching from scratch.
    current_order = sorted(enumerate(boxes), key=lambda b: b[1][0] * b[1][1], reverse=True)
    current_h, current_packer = min_height(current_order, bin_w, allow_rotation, heuristic, hi_start=hi_start)

    best_order = current_order[:]
    best_h = current_h
    best_packer = current_packer
    history = []  # (iteration, best_h_so_far)

    for it in range(n_iters):
        T = T0 * (T_end / T0) ** (it / n_iters)  # exponential cooling

        # Neighbor move: swap two positions, or relocate one item elsewhere
        new_order = current_order[:]
        if random.random() < 0.6:
            i, j = random.sample(range(len(new_order)), 2)
            new_order[i], new_order[j] = new_order[j], new_order[i]
        else:
            i = random.randrange(len(new_order))
            item = new_order.pop(i)
            j = random.randrange(len(new_order) + 1)
            new_order.insert(j, item)

        new_h, new_packer = min_height(new_order, bin_w, allow_rotation, heuristic, hi_start=hi_start)

        delta = new_h - current_h
        if delta < 0 or random.random() < math.exp(-delta / T):
            current_order = new_order
            current_h = new_h
            current_packer = new_packer
            if new_h < best_h:
                best_h = new_h
                best_order = new_order[:]
                best_packer = new_packer

        history.append((it, best_h))

    return best_h, best_packer, best_order, history


# =====================================================================
# 7. REAL SOLVER COMPARISON (optional -- requires pyckingsolver)
#    pip install pyckingsolver shapely
#    Wraps fontanf/packingsolver (C++), a production tree-search /
#    column-generation solver, via the pyckingsolver Python bindings.
# =====================================================================

def run_real_solver(boxes, bin_w=150, time_limit=30):
    from pyckingsolver import InstanceBuilder, Objective, Solver

    total_area = sum(w * h for w, h in boxes)
    b = InstanceBuilder(Objective.OPEN_DIMENSION_Y)  # fixed width, minimize height
    b.add_bin_type_rectangle(bin_w, 100000)  # height "open" -- large placeholder
    for w, h in boxes:
        b.add_item_type_rectangle(w, h, copies=1, allowed_rotations=[0, 90])

    solution = Solver().solve(b.build(), time_limit=time_limit, verbosity_level=1)
    if solution is None:
        print("Real solver: no solution found.")
        return None

    ymax = max(item.shapes[0].bounds[3] for item in solution.all_items())
    eff = total_area / (bin_w * ymax) * 100
    print(f"Real PackingSolver: height={ymax:.0f}, efficiency={eff:.2f}%")
    return ymax, eff, solution


# =====================================================================
# MAIN -- reproduce the session's final result
# =====================================================================

if __name__ == "__main__":
    # Same 10 random boxes used throughout this session
    random.seed(42)
    boxes = [(random.randint(15, 60), random.randint(15, 60)) for _ in range(10)]
    total_area = sum(w * h for w, h in boxes)
    BIN_W = 150

    print(f"Boxes: {boxes}")
    print(f"Total item area: {total_area}\n")

    # --- Step 1: baseline oversized bin, Best Area Fit, no rotation ---
    order = sorted(enumerate(boxes), key=lambda b: b[1][0] * b[1][1], reverse=True)
    p0 = MaxRectsPacker(BIN_W, 150, allow_rotation=False, heuristic="area")
    for idx, (w, h) in order:
        p0.insert(w, h, idx)
    ok, bad = check_no_overlaps(p0.placed)
    eff0 = total_area / (BIN_W * 150) * 100
    print(f"1. Oversized bin (150x150), Best Area Fit, no rotation: {eff0:.1f}% "
          f"(overlap check: {'OK' if ok else 'FAILED ' + str(bad)})")

    # --- Step 2: auto-shrink bin height ---
    h2, p2 = min_height(order, BIN_W, allow_rotation=False, heuristic="area")
    eff2 = total_area / (BIN_W * h2) * 100
    print(f"2. Auto-shrunk bin height ({h2}), Best Area Fit, no rotation: {eff2:.1f}%")

    # --- Step 3: best fixed-heuristic combo (Short Side Fit + rotation) ---
    h3, p3 = min_height(order, BIN_W, allow_rotation=True, heuristic="shortside")
    eff3 = total_area / (BIN_W * h3) * 100
    print(f"3. Short Side Fit + rotation, height {h3}: {eff3:.1f}%")

    # --- Step 4: simulated annealing over insertion order ---
    best_h, best_packer, best_order, history = simulated_annealing_pack(boxes, BIN_W)
    ok, bad = check_no_overlaps(best_packer.placed)
    eff_sa = total_area / (BIN_W * best_h) * 100
    print(f"4. Simulated annealing, height {best_h}: {eff_sa:.1f}% "
          f"(overlap check: {'OK' if ok else 'FAILED ' + str(bad)})")

    plot_packing(boxes, best_packer, BIN_W, best_h,
                 f"Simulated Annealing Result\nHeight={best_h}, Efficiency={eff_sa:.1f}%",
                 "/home/claude/sa_result_final.png")
    print("\nSaved visualization to sa_result_final.png")

    # --- Optional: real solver comparison ---
    # Uncomment to run (requires: pip install pyckingsolver shapely)
    # run_real_solver(boxes, BIN_W, time_limit=30)
