"""Where each unit of an interleaved FET group goes (shared by the fet_array
PCell and the placer, bench/primitives/interleave.py).

A group (a differential pair, a current mirror with its ratios) is drawn as
one array of units -- a unit is two fingers of one device, S D S, its
sources shared with the neighbours -- in R rows. plan() fills the R x C
grid so that every device's units are centred on the array centre (common
centroid): grid cells pair up with their point mirror (row-major index i
with M-1-i), each device takes whole pairs, spread evenly over the array;
the units a device has an odd number of go into the innermost cells, and
dummy padding (None) to fill the rectangle into the outermost. Two equal
devices come out ABBA in one row, AB/BA in two.
"""
import math


def plan(counts, rows):
    """R x C grid (list of rows, bottom first) of device names, None for a
    dummy, for `counts` ({device: units}) in `rows` rows."""
    n = sum(counts.values())
    cols = math.ceil(n / rows)
    m = rows * cols
    dummies = m - n
    pairs = {d: c // 2 for d, c in counts.items()}
    singles = [d for d, c in counts.items() if c % 2] + [None] * (dummies % 2)
    slots = m // 2                                    # pair slots, outermost first
    cells = [None] * m
    k = dummies // 2                                  # dummy pairs: the outermost slots
    # device pairs spread evenly over the next slots: the j-th of p pairs
    # ideally at (j + 0.5) / p of the way through
    total = sum(pairs.values())
    want = sorted(((j + 0.5) / p, i, d) for i, (d, p) in enumerate(pairs.items()) for j in range(p))
    for slot, (_pos, _i, d) in enumerate(want, start=k):
        cells[slot] = cells[m - 1 - slot] = d
    # the rest, innermost: singles two by two across a pair, the last in the centre
    slot = k + total
    it = iter(singles)
    while slot < slots:
        cells[slot], cells[m - 1 - slot] = next(it), next(it)
        slot += 1
    if m % 2:
        cells[m // 2] = next(it)
    return [cells[r * cols:(r + 1) * cols] for r in range(rows)]


def centroid(grid, device):
    """(row, column) centroid of `device`'s units in `grid`."""
    pts = [(r, c) for r, row in enumerate(grid) for c, d in enumerate(row) if d == device]
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def plans(counts):
    """{rows: grid} for the row counts worth offering: every R that divides
    the units into rows at least as long as the array is tall; a prime count
    of six or more also gets two rows with a dummy."""
    n = sum(counts.values())
    out = {r: plan(counts, r) for r in range(1, n + 1) if n % r == 0 and n // r >= max(r, 2)}
    if len(out) == 1 and n >= 6:
        out[2] = plan(counts, 2)
    return out


def mirror_map(grid):
    """The device permutation that reflects `grid` top to bottom --
    {device: its mirror}, None (dummy) to None -- or None if there is none
    or the row count is odd. A diff pair's checkerboard: {A: B, B: A}. The
    symmetric (matched-devices) cell draws its top half as the mirror image
    of the bottom half under it (_klayout_interleave.py, sym)."""
    rows = len(grid)
    if rows % 2:
        return None
    perm = {}
    for r in range(rows):
        for a, b in zip(grid[r], grid[rows - 1 - r]):
            if (a is None) != (b is None) or perm.setdefault(a, b) != b:
                return None
    return perm


def plans_sym(counts):
    """plans() restricted to the grids a matched-devices cell can mirror
    (mirror_map). Empty when none of them reflects."""
    return {r: g for r, g in plans(counts).items() if mirror_map(g) is not None}
