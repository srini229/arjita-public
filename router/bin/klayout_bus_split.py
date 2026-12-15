"""Bus split: a bus's wide routed centerline cut into the pattern's lines --
the geometry of bundle mode. split() is pure Python; draw() and remove()
work on a klayout.db layout.

split takes one wide net's path from one station to the next, as
klayout_autocomplete.def_net_paths gives it, and returns one Line per
pattern character, in pattern order:
- line i runs at (i - (L-1)/2) x pitch from the centerline, on the left of
  the direction of travel from station 0 (positive is left);
- at a turn each line turns at its own offset (a miter offset), so the
  corners nest and the inner line is shorter by twice its offset;
- at a layer change each line gets its own via at its own corner.

A via pad wider than the line (the cut plus its enclosure, the larger of
layers.json's VencA/VencP on each metal) widens that line locally: the pad
is flush with the two outer edges of the line's corner square and grows into
the inside of the turn, where the inner neighbour has already turned. The
pads of neighbouring lines then face each other diagonally; split refuses a
bus whose pitch leaves them closer than the metals' MinSpacing, and a
straight layer change whose pads would not fit the line, rather than draw a
violation. It also refuses a U-turn (two turns of the same sense) whose middle
leg leaves the innermost line within MinSpacing of itself, and a width or
spacing off twice the manufacturing grid (so every line edge is on grid).
draw checks every line against the others and against itself before it
inserts anything.

Length matching (klayout_bus_route's match step) uses the rest:
- net_length measures a net as routed: its centerline from where the wiring
  meets the pin at one station to where it meets the pin at the next, taps
  included. The wiring is the net's shapes that carry its net property; each
  metal's wiring, merged, is cut into rectangles whose centerline runs along
  the longer side, and the length is the shortest path along those
  centerlines and across where rectangles meet. A via counts as 0: a stack
  of cuts adds no length. Travel inside a pin is not counted.
- meander lengthens one line with jogs (teeth) to one side inside its
  straight stretches: as few teeth as the room allows, each between the
  line's width (a lower one would be shorted by its own metal and add no
  length) and the room high; follow repeats a line's teeth on a neighbour farther toward that side,
  nested round them, so the room at the bundle's edge serves any line: the
  lines between it and the edge step aside with it. tooth_room is where a
  tooth may go on a line; redraw swaps a line's drawing for its meandered
  form.
"""
import collections
import heapq
import math
from dataclasses import dataclass, field

import klayout.db as db

import klayout_autocomplete as ka
from klayout_bus import ORIGIN_PREFIX, off_grid, pitch

_EPS = 1e-3                      # um: joins and lengths (1 nm)
_NM = 1000.0                     # layers.json lengths are nm; the split works in um


@dataclass
class Line:
    net: str                     # the bus net, or the shield net for a G line
    kind: str                    # "S" | "G"
    segments: list = field(default_factory=list)   # [(metal, [(x, y), ...])], in travel order
    vias: list = field(default_factory=list)       # [(cut layer, x, y)]: the cut's centre
    jogs: list = field(default_factory=list)       # meander teeth: [(u, across, t0, t1, h, side)], see follow


# -- layers.json -------------------------------------------------------------------

def _entry(js, name):
    e = next((x for x in js["Abstraction"] if x.get("Layer") == name), None)
    if e is None:
        raise ValueError(f"layer {name} is not in layers.json")
    return e


def _cut_stack(js, a, b):
    """The cut layers joining metal `a` to metal `b`, in order from `a`."""
    metals = [e["Layer"] for e in js["Abstraction"] if e.get("Direction") in ("H", "V") and not e.get("Stack")]
    if a not in metals or b not in metals:
        raise ValueError(f"no via stack from {a} to {b}: not routing metals in layers.json")
    i, j = metals.index(a), metals.index(b)
    step = 1 if j > i else -1
    out = []
    for k in range(i, j, step):
        lo, hi = sorted((metals[k], metals[k + step]), key=metals.index)
        v = next((e for e in js["Abstraction"] if (e.get("Stack") or []) == [lo, hi]), None)
        if v is None:
            raise ValueError(f"layers.json has no via between {lo} and {hi}")
        out.append(v)
    return out


def _enclosure(v, metal):
    """um: the enclosure of cut layer `v` by `metal` on every side -- the larger
    of its VencA and VencP on that side of the stack."""
    s = "L" if v["Stack"][0] == metal else "H"
    return max(v.get(f"VencA_{s}") or 0, v.get(f"VencP_{s}") or 0) / _NM


def _min_spacing(js, metal):
    e = _entry(js, metal)
    return (e.get("MinSpacing") or e["Pitch"] - e["Width"]) / _NM


def _pad_half(stack):
    """(x, y) um: half the largest pad of a via stack on any of its metals."""
    return tuple(max(v[f"Width{ax}"] / 2 / _NM + _enclosure(v, m) for v in stack for m in v["Stack"] if m)
                 for ax in "XY")


# -- the centerline ----------------------------------------------------------------

def _wires(paths):
    """[{layer, a, b, horiz, w}] from def_net_paths' wire entries: zero-length
    pieces dropped, and a free-end stub read across (shorter than the
    bundle is wide, so its rect's longer side was the width) turned back."""
    raw = []
    for layer, pts, w in paths:
        if layer.startswith("via:"):
            continue
        for p, q in zip(pts, pts[1:]):
            raw.append((layer, tuple(map(float, p)), tuple(map(float, q)), float(w)))
    if not raw:
        raise ValueError("the bus centerline has no wires")
    wide = max(w for *_, w in raw)
    out = []
    for layer, a, b, w in raw:
        dx, dy = b[0] - a[0], b[1] - a[1]
        if abs(dx) < _EPS and abs(dy) < _EPS:
            continue
        if abs(dx) >= _EPS and abs(dy) >= _EPS:
            raise ValueError(f"the bus centerline has a diagonal wire on {layer} from {a} to {b}")
        horiz = abs(dx) >= _EPS
        if w < wide - _EPS and max(abs(dx), abs(dy)) <= wide + _EPS:
            m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            a, b = ((m[0], m[1] - w / 2), (m[0], m[1] + w / 2)) if horiz else ((m[0] - w / 2, m[1]), (m[0] + w / 2, m[1]))
            horiz = not horiz
        out.append({"layer": layer, "a": a, "b": b, "horiz": horiz})
    return out, wide


def _ends(s):
    return (s["a"], s["b"])


def _dist(p, q):
    return math.hypot(p[0] - q[0], p[1] - q[1])


def _join(s, t, reach, cuts):
    """The junction of wires s and t, or None: an end of each within `reach`
    of the other's line (the corner of two perpendicular wires, or the
    meeting point of two collinear ones)."""
    if s["horiz"] != t["horiz"]:
        h, v = (s, t) if s["horiz"] else (t, s)
        j = (v["a"][0], h["a"][1])
        if min(_dist(e, j) for e in _ends(s)) <= reach and min(_dist(e, j) for e in _ends(t)) <= reach:
            return j
        return None
    ax = 0 if s["horiz"] else 1
    if abs(s["a"][1 - ax] - t["a"][1 - ax]) > _EPS:
        return None                               # parallel, not collinear
    e, f = min(((e, f) for e in _ends(s) for f in _ends(t)), key=lambda ef: _dist(*ef))
    if _dist(e, f) > reach:
        return None
    mid = ((e[0] + f[0]) / 2, (e[1] + f[1]) / 2)
    near = [c for c in cuts if _dist(c, mid) <= reach]
    if near and s["layer"] != t["layer"]:         # a straight layer change: at its cuts
        along = sum(c[ax] for c in near) / len(near)
        return (along, mid[1]) if ax == 0 else (mid[0], along)
    return mid


def _centerline(paths, start):
    """(points, layers): the wires ordered into one polyline from end to end,
    layers[k] the metal from points[k] to points[k + 1], starting at the end
    nearest `start`."""
    wires, wide = _wires(paths)
    cuts = [tuple(map(float, pts[0])) for layer, pts, _w in paths if layer.startswith("via:")]
    reach = wide / 2 + _EPS
    nbr = {i: {} for i in range(len(wires))}
    for i in range(len(wires)):
        for k in range(i + 1, len(wires)):
            j = _join(wires[i], wires[k], reach, cuts)
            if j is not None:
                nbr[i][k] = nbr[k][i] = j
    for i, n in nbr.items():
        if len(n) > 2:
            j = next(iter(n.values()))
            raise ValueError(f"the bus centerline branches near ({j[0]:.3f}, {j[1]:.3f}); it must be one chain")
    ends = [i for i, n in nbr.items() if len(n) < 2]
    if not ends:
        raise ValueError("the bus centerline is a loop; it must be one chain from station to station")
    order, prev = [ends[0]], None
    while True:
        nxt = [k for k in nbr[order[-1]] if k != prev]
        if not nxt:
            break
        prev = order[-1]
        order.append(nxt[0])
    if len(order) != len(wires):
        raise ValueError("the bus centerline is not one chain: its wires fall into separate pieces")
    joints = [nbr[s][t] for s, t in zip(order, order[1:])]
    first, last = wires[order[0]], wires[order[-1]]
    if joints:
        p0 = max(_ends(first), key=lambda e: _dist(e, joints[0]))
        p1 = max(_ends(last), key=lambda e: _dist(e, joints[-1]))
    else:
        p0, p1 = first["a"], first["b"]
    pts, layers = [p0] + joints + [p1], [wires[i]["layer"] for i in order]
    # drop zero-length pieces, then merge straight runs on one metal
    k = 0
    while k < len(layers):
        if _dist(pts[k], pts[k + 1]) < _EPS and len(layers) > 1:
            del pts[k + 1 if k + 1 < len(layers) else k]
            del layers[k]
        else:
            k += 1
    k = 1
    while k < len(layers):
        u, v = _unit(pts[k - 1], pts[k]), _unit(pts[k], pts[k + 1])
        if layers[k - 1] == layers[k] and u == v:
            del pts[k]
            del layers[k]
        else:
            k += 1
    if _dist(pts[-1], start) < _dist(pts[0], start):
        pts.reverse()
        layers.reverse()
    return pts, layers


def _unit(p, q):
    dx, dy = q[0] - p[0], q[1] - p[1]
    if abs(dx) >= abs(dy):
        return (1 if dx > 0 else -1, 0)
    return (0, 1 if dy > 0 else -1)


def offset_polyline(pts, d, units=None):
    """`pts` moved `d` um to the left of travel (right when negative), a miter
    offset: each corner turns at its own offset, so corners nest. `units`:
    the direction of each segment when not the true one (split passes the
    snapped axis directions). ValueError if the polyline doubles back."""
    n = len(pts) - 1
    if units is None:
        lens = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:])]
        units = [((b[0] - a[0]) / ln, (b[1] - a[1]) / ln) for (a, b), ln in zip(zip(pts, pts[1:]), lens)]
    ns = [(-u[1], u[0]) for u in units]
    q = [(pts[0][0] + d * ns[0][0], pts[0][1] + d * ns[0][1])]
    for k in range(1, n):
        c = ns[k - 1][0] * ns[k][0] + ns[k - 1][1] * ns[k][1]           # cos of the turn
        if c < -1 + 1e-9:
            raise ValueError(f"the polyline doubles back at {_fmt_pt(pts[k])}")
        off = ns[k] if units[k - 1] == units[k] else ((ns[k - 1][0] + ns[k][0]) / (1 + c),
                                                      (ns[k - 1][1] + ns[k][1]) / (1 + c))
        q.append((pts[k][0] + d * off[0], pts[k][1] + d * off[1]))
    q.append((pts[-1][0] + d * ns[-1][0], pts[-1][1] + d * ns[-1][1]))
    return q


# -- the split ---------------------------------------------------------------------

def _fmt_pt(p):
    return f"({p[0]:.3f}, {p[1]:.3f})"


def _check_corner_pads(js, bus, stack, corner, la, lb, straight):
    """ValueError when the pads of a layer change at `corner` cannot sit at
    the bus's pitch: on a straight change a pad wider than the line, at a turn
    neighbouring pads (diagonal to each other) closer than MinSpacing."""
    if len(bus.pattern) < 2:
        return
    hx, hy = _pad_half(stack)
    w, p = bus.width, pitch(bus)
    space = max(_min_spacing(js, m) for v in stack for m in v["Stack"] if m)
    if straight:
        if 2 * max(hx, hy) > w + _EPS:
            raise ValueError(f"bus {bus.name}: a straight layer change {la}-{lb} at {_fmt_pt(corner)}: the via pad "
                             f"({2 * max(hx, hy):g} um) is wider than the line ({w:g} um), so the lines cannot "
                             f"keep their pitch there")
        return
    a, b = max(2 * hx, w), max(2 * hy, w)
    gx, gy = p - a, p - b
    tiny = 1e-9                                   # float noise only: the rule is exact
    if gx >= space - tiny or gy >= space - tiny:
        return
    if gx >= 0 and gy >= 0 and math.hypot(gx, gy) >= space - tiny:
        return
    disc = 2 * space * space - (a - b) ** 2
    need = max(a, b) if disc < 0 else max(max(a, b), ((a + b) + math.sqrt(disc)) / 2)
    g = (js.get("ManufacturingGrid") or 1) / _NM
    need = math.ceil(need / g - tiny) * g
    raise ValueError(f"bus {bus.name}: the {la}-{lb} vias at the turn at {_fmt_pt(corner)} need a pitch of at "
                     f"least {need:.3f} um (width + spacing; it is {p:g} um): their {a:g} x {b:g} um pads come "
                     f"within {space:g} um of the next line's")


def _check_u_turns(js, bus, pts, layers, us, vias):
    """ValueError when a leg between two turns of the same sense (a U-turn)
    is too short: the innermost line's two parallel legs, and the via pads
    that grow toward each other into the U, would come within MinSpacing."""
    w, span = bus.width, (len(bus.pattern) - 1) * pitch(bus)
    for k in range(1, len(layers) - 1):
        if us[k + 1] != (-us[k - 1][0], -us[k - 1][1]):
            continue
        grow = []                                  # each end's extent along the leg: a pad, else the line
        for j in (k, k + 1):
            if j in vias:
                hx, hy = _pad_half(vias[j][0])
                grow.append(max(2 * (hx if us[k][0] else hy), w))
            else:
                grow.append(w)
        space = max(_min_spacing(js, m) for m in layers[k - 1:k + 2])
        need = span + space + sum(grow) - w
        mid = _dist(pts[k], pts[k + 1])
        if mid < need - 1e-9:
            g = (js.get("ManufacturingGrid") or 1) / _NM
            need = math.ceil(need / g - 1e-9) * g
            raise ValueError(f"bus {bus.name}: the U-turn leg on {layers[k]} from {_fmt_pt(pts[k])} to "
                             f"{_fmt_pt(pts[k + 1])} is {mid:.3f} um; the bundle needs at least {need:.3f} um there, "
                             f"or its innermost line comes within {space:g} um of itself")


def split(paths, bus, js, start):
    """The bus's lines (list[Line], in pattern order) from the wide net's
    centerline `paths` (def_net_paths' output, um: wires and via cuts; the cut
    entries are only used to place a straight layer change, the cut layers
    come from layers.json `js`). `start` is a point at station 0 (its
    centroid), required: the line order is measured from that end, and each
    station pair of a chain passes its own. ValueError when the bus's width or
    spacing is off its grid step, the path is not one chain, a turn or a
    U-turn is too tight for the bundle, or a via cannot be placed at the
    bus's pitch."""
    bad = off_grid(bus, js)
    if bad:
        raise ValueError("; ".join(bad))
    pts, layers = _centerline(paths, start)
    n = len(layers)
    us = [_unit(pts[k], pts[k + 1]) for k in range(n)]
    ns = [(-u[1], u[0]) for u in us]
    for k in range(1, n):
        if us[k - 1] == (-us[k][0], -us[k][1]):
            raise ValueError(f"bus {bus.name}: the centerline doubles back at {_fmt_pt(pts[k])}")
    vias = {}                                      # joint index -> (stack, inside shift (x, y))
    for k in range(1, n):
        if layers[k - 1] == layers[k]:
            continue
        stack = _cut_stack(js, layers[k - 1], layers[k])
        straight = us[k - 1] == us[k]
        _check_corner_pads(js, bus, stack, pts[k], layers[k - 1], layers[k], straight)
        if straight:
            shift = (0.0, 0.0)
        else:
            hx, hy = _pad_half(stack)
            ins = (us[k][0] - us[k - 1][0], us[k][1] - us[k - 1][1])   # toward the inside of the turn
            shift = (ins[0] * max(0.0, hx - bus.width / 2), ins[1] * max(0.0, hy - bus.width / 2))
        vias[k] = (stack, shift)
    _check_u_turns(js, bus, pts, layers, us, vias)

    count = len(bus.pattern)
    nets = iter(bus.nets)
    out = []
    for i, kind in enumerate(bus.pattern):
        d = (i - (count - 1) / 2) * pitch(bus)
        q = offset_polyline(pts, d, us)
        lo, hi = 0, n                              # the segments kept: an end one cut to nothing goes
        for k in range(n):
            along = (q[k + 1][0] - q[k][0]) * us[k][0] + (q[k + 1][1] - q[k][1]) * us[k][1]
            if along > _EPS:
                continue
            if k == 0 and n > 1:
                lo = 1
            elif k == n - 1 and n > 1:
                hi = n - 1
            else:
                raise ValueError(f"bus {bus.name}: the turn at {_fmt_pt(pts[k])} is too tight for the bundle: "
                                 f"line {i + 1} ({kind}) would double back on itself")
        if hi <= lo:
            raise ValueError(f"bus {bus.name}: the centerline is too short for the bundle: line {i + 1} vanishes")
        line = Line(next(nets) if kind == "S" else bus.shield, kind)
        for k in range(lo, hi):
            if line.segments and line.segments[-1][0] == layers[k]:
                line.segments[-1][1].append(q[k + 1])
            else:
                line.segments.append((layers[k], [q[k], q[k + 1]]))
            if k > lo and k in vias:
                stack, (sx, sy) = vias[k]
                line.vias += [(v["Layer"], q[k][0] + sx, q[k][1] + sy) for v in stack]
        out.append(line)
    return out


def line_length(line):
    """um: the line's centerline length, each via counted as 0."""
    return sum(abs(b[0] - a[0]) + abs(b[1] - a[1]) for _m, pts in line.segments for a, b in zip(pts, pts[1:]))


# -- meanders ----------------------------------------------------------------------
#
# A tooth on a leg of direction u (a unit vector; n = (-u_y, u_x) is its left):
# the line, running at `across` (its position along n), steps `h` toward
# `side` (+1 left, -1 right) at t0 along u, runs on, and steps back at t1.
# It adds 2h. Its core t1 - t0 is the width plus the metal's MinSpacing, so the
# notch under it is legal; a line farther toward `side` by delta follows it
# nested outside: out at t0 - delta, back at t1 + delta.

def _dot(p, u):
    return p[0] * u[0] + p[1] * u[1]


def _grid(js):
    return (js.get("ManufacturingGrid") or 1) / _NM


def _at(u, t, c):
    """The point `t` along u and `c` along its left normal, on 1e-6 um."""
    return round(t * u[0] - c * u[1], 6), round(t * u[1] + c * u[0], 6)


def _pad_full(js, metal):
    """um: the widest via pad on `metal` (a cut to or from it, plus its enclosure)."""
    return max([max(v["WidthX"], v["WidthY"]) / _NM + 2 * _enclosure(v, metal) for v in js["Abstraction"]
                if len(v.get("Stack") or []) == 2 and metal in v["Stack"]] or [0.0])


def _in_jog(line, p, q):
    """Whether the leg p-q is part of one of `line`'s teeth (inside its window)."""
    for u, c, t0, t1, h, side in line.jogs:
        n = (-u[1], u[0])
        lo, hi = sorted((c, c + side * h))
        if all(t0 - _EPS <= _dot(r, u) <= t1 + _EPS and lo - _EPS <= _dot(r, n) <= hi + _EPS for r in (p, q)):
            return True
    return False


def tooth_room(line, js, bus):
    """Where a tooth's core [t0, t1] may lie on `line`: {(u, across): [(lo,
    hi, metal)]} along each straight stretch of its track (not on its teeth),
    clear of the stretch's ends by the widest via pad there (at least the
    width) plus the metal's MinSpacing -- clear of a corner, its via, and the
    line's earlier teeth."""
    out = {}
    for m, pts in line.segments:
        clear = max(_pad_full(js, m), bus.width) + _min_spacing(js, m)
        core = bus.width + _min_spacing(js, m)
        for p, q in zip(pts, pts[1:]):
            if _in_jog(line, p, q):
                continue
            u = _unit(p, q)
            lo, hi = _dot(p, u) + clear, _dot(q, u) - clear
            if hi - lo >= core - _EPS:
                out.setdefault((u, round(_dot(p, (-u[1], u[0])), 6)), []).append((lo, hi, m))
    return out


def _teeth(extra, room, w, g):
    """The teeth heights (um, on the grid g) adding as near `extra` as teeth
    of w..room each can: [] for none; None when `extra` needs a tooth and
    room < w."""
    half = round(extra / 2 / g)
    lo, hi = math.ceil(w / g - 1e-6), math.floor(room / g + 1e-6)
    if hi < lo:
        return None if 2 * half >= lo else []
    best = None
    for nb in range(half // lo + 2):
        miss = 0 if nb * lo <= half <= nb * hi else min(abs(half - nb * lo), abs(half - nb * hi))
        if best is None or miss < best[0]:
            best = (miss, nb)
    nb = best[1]
    if not nb:
        return []
    total = min(max(half, nb * lo), nb * hi)
    base, more = divmod(total, nb)
    return [round((base + (k < more)) * g, 6) for k in range(nb)]


def meander(line, extra_um, room_um, bus, js, side=1, reach=0.0, allowed=None):
    """`line` lengthened by `extra_um` (as near as teeth on the grid can) with
    teeth toward `side` (+1: left of its travel, -1: right), each between
    bus.width and `room_um` high -- as few as the room allows, each as early
    along the line as it fits. A copy, its .jogs extended by the teeth (for
    follow). None when there is no room: `room_um` is under the width, or
    the straight stretches cannot hold the teeth.
    `reach`: how far beyond this line (toward `side`) the lines that will
    follow its teeth run; their nested teeth are wider by that each way, so
    the teeth are kept that much farther apart. `allowed`: where the cores
    may lie, in tooth_room's form (default: tooth_room of `line`)."""
    g = _grid(js)
    heights = _teeth(extra_um, room_um, bus.width, g)
    if heights is None:
        return None
    jogs = []
    room = tooth_room(line, js, bus) if allowed is None else allowed
    for (u, across), spans in room.items():
        for lo, hi, m in sorted(spans):
            core = math.ceil((bus.width + _min_spacing(js, m)) / g - 1e-6) * g
            t = math.ceil(lo / g - 1e-6) * g
            while len(jogs) < len(heights) and t + core <= hi + _EPS:
                jogs.append((u, across, round(t, 6), round(t + core, 6), heights[len(jogs)], side))
                t = math.ceil((t + 2 * core + 2 * reach) / g - 1e-6) * g   # the next core, past the nests
    if len(jogs) < len(heights):
        return None
    return follow(line, jogs, 0.0)


def follow(line, jogs, delta):
    """A copy of `line` with the teeth `jogs` (another line's .jogs entries)
    repeated on it, nested: `line` runs `delta` um farther toward each
    tooth's side than the line they were made for, so its tooth starts delta
    earlier and ends delta later, as high. ValueError when `line` has no
    straight leg there."""
    out = Line(line.net, line.kind, [(m, list(p)) for m, p in line.segments], list(line.vias), list(line.jogs))
    for u, across, t0, t1, h, side in jogs:
        c, a0, a1 = across + side * delta, t0 - delta, t1 + delta
        n = (-u[1], u[0])
        for _m, pts in out.segments:
            k = next((k for k in range(len(pts) - 1) if _unit(pts[k], pts[k + 1]) == u
                      and abs(_dot(pts[k], n) - c) < _EPS and _dot(pts[k], u) < a0 - _EPS
                      and _dot(pts[k + 1], u) > a1 + _EPS), None)
            if k is not None:
                pts[k + 1:k + 1] = [_at(u, a0, c), _at(u, a0, c + side * h), _at(u, a1, c + side * h),
                                    _at(u, a1, c)]
                out.jogs.append((u, round(c, 6), round(a0, 6), round(a1, 6), h, side))
                break
        else:
            raise ValueError(f"line {line.net}: no straight stretch {c:.3f} um across, from {a0:.3f} to "
                             f"{a1:.3f} um along {u}, for a tooth")
    return out


# -- length ------------------------------------------------------------------------

def _proj(r, p):
    """The point of rectangle r's centerline (along its longer side) nearest `p`."""
    if r.width() >= r.height():
        return min(max(p[0], r.left), r.right), (r.bottom + r.top) / 2
    return (r.left + r.right) / 2, min(max(p[1], r.bottom), r.top)


def _l1(p, q):
    return abs(p[0] - q[0]) + abs(p[1] - q[1])


def _net_shapes(layout, cell, e, net):
    """Region (unmerged) of `net`'s shapes in `cell` on layers.json entry `e`'s draw layer."""
    r = db.Region()
    li = layout.find_layer(e["GdsLayerNo"], (e.get("GdsDatatype") or {}).get("Draw", 0))
    if li is not None:
        for s in cell.shapes(li).each():
            if not s.is_text() and s.property(ka.ROUTE_NET_PROP) == net:
                r.insert(s.polygon)
    return r


def _other_shapes(layout, cell, e, net, box):
    """Region of every shape touching `box` (dbu) on entry `e`'s draw layer,
    in `cell` and below, except `net`'s own shapes in `cell` (_net_shapes)."""
    r = db.Region()
    li = layout.find_layer(e["GdsLayerNo"], (e.get("GdsDatatype") or {}).get("Draw", 0))
    if li is None:
        return r
    it = db.RecursiveShapeIterator(layout, cell, li, box, True)
    while not it.at_end():
        s = it.shape()
        if not s.is_text() and not (it.cell_index() == cell.cell_index() and s.property(ka.ROUTE_NET_PROP) == net):
            r.insert(s.polygon.transformed(it.trans()))
        it.next()
    return r


def net_length(layout, cell, js, net, a, b, stations=None, pieces=None):
    """um: `net`'s routed centerline length from its pin at station point `a`
    to its pin at `b` (um), taps included, each via 0 -- see the module
    docstring. The pins are the other metal the wiring runs over or along on
    its own layer (shapes in `cell` and below, but not the net's own shapes
    in `cell`), each one of the station it is nearest to among `stations`
    (the net's points at all the bus's stations; default a and b alone) --
    so with more stations a pin of another one, and the wiring between such
    pins, never stands in for the pair's. `pieces` ({station point: {metal:
    Region dbu}}, the net's pieces before routing) puts a pin with the
    station whose piece it touches instead (a long trunk's centre can be
    nearer another station's point). ValueError when no wiring joins a pin
    of `a`'s to one of `b`'s."""
    dbu = layout.dbu
    metals = {e["Layer"]: e for e in js["Abstraction"] if e.get("Direction") in ("H", "V") and not e.get("Stack")}
    adj = collections.defaultdict(list)
    on_rect = collections.defaultdict(set)              # (metal, rect index) -> its centerline points

    def link(p, q, w):
        adj[p].append((q, w))
        adj[q].append((p, w))

    def node(m, i, p):
        on_rect[(m, i)].add(p)
        return m, i, p

    rects, spans = {}, ([], [])                       # spans: per station, centerline stretches along a pin
    a, b = tuple(a), tuple(b)
    points = [a, b] + [tuple(q) for q in stations or () if tuple(q) not in (a, b)]
    ends_at = {a: 0, b: 1}
    for m, e in metals.items():
        wire = _net_shapes(layout, cell, e, net).merged()
        if wire.is_empty():
            continue
        boxes = [p.bbox() for p in wire.decompose_trapezoids_to_region().each()]
        rects[m] = boxes
        right, top = collections.defaultdict(list), collections.defaultdict(list)
        for i, r in enumerate(boxes):
            right[r.right].append(i)
            top[r.top].append(i)
        for i, r in enumerate(boxes):                     # rectangles meeting edge to edge
            for k in right.get(r.left, ()):
                lo, hi = max(r.bottom, boxes[k].bottom), min(r.top, boxes[k].top)
                if hi > lo:
                    j = (r.left, (lo + hi) / 2)
                    p, q = _proj(r, j), _proj(boxes[k], j)
                    link(node(m, i, p), node(m, k, q), _l1(p, q))
            for k in top.get(r.bottom, ()):
                lo, hi = max(r.left, boxes[k].left), min(r.right, boxes[k].right)
                if hi > lo:
                    j = ((lo + hi) / 2, r.bottom)
                    p, q = _proj(r, j), _proj(boxes[k], j)
                    link(node(m, i, p), node(m, k, q), _l1(p, q))
        # where the wiring runs over or along the rest of the net's metal (its pins)
        pins = _other_shapes(layout, cell, e, net, wire.bbox().enlarged(1, 1)).merged()
        for pin in pins.interacting(wire.sized(1)).each():
            c = (pin.bbox().center().x * dbu, pin.bbox().center().y * dbu)
            near = next((q for q in points if not (pieces or {}).get(q, {}).get(m, db.Region())
                         .interacting(db.Region(pin)).is_empty()), None) or min(points, key=lambda q: math.dist(c, q))
            if near not in ends_at:
                continue                                  # another station's pin
            side = ends_at[near]
            for i, r in enumerate(boxes):                 # the pin over the rectangle, or its rim along it
                if r.enlarged(1, 1).overlaps(pin.bbox()):
                    part = (db.Region(pin) & db.Region(r.enlarged(1, 1))).bbox()
                    if not part.empty():
                        spans[side].append((m, i, node(m, i, _proj(r, (part.left, part.bottom))),
                                            node(m, i, _proj(r, (part.right, part.top)))))
    for v in js["Abstraction"]:                          # via cuts: 0, from the cut to each metal's centerline
        st = v.get("Stack") or []
        if len(st) != 2 or not all(st):
            continue
        for n, s in enumerate(_net_shapes(layout, cell, v, net).each()):
            box = s.bbox()
            cc = (box.center().x, box.center().y)
            hub = ("cut", v["Layer"], n)
            for m in st:
                for i, r in enumerate(rects.get(m, ())):
                    if r.overlaps(box):
                        p = _proj(r, cc)
                        link(hub, node(m, i, p), _l1(p, cc))
    for (m, i), pts in on_rect.items():                  # along each rectangle's centerline
        r = rects[m][i]
        key = (lambda p: p[0]) if r.width() >= r.height() else (lambda p: p[1])
        pts = sorted(pts, key=key)
        for p, q in zip(pts, pts[1:]):
            link((m, i, p), (m, i, q), _l1(p, q))
    ends = ([], [])                                      # a length starts anywhere the wiring runs along a pin
    for side, found in enumerate(spans):
        for m, i, (_m, _i, p), (_m2, _i2, q) in found:
            lo, hi = (min(p[0], q[0]), min(p[1], q[1])), (max(p[0], q[0]), max(p[1], q[1]))
            ends[side].extend((m, i, r) for r in on_rect[(m, i)]
                              if lo[0] <= r[0] <= hi[0] and lo[1] <= r[1] <= hi[1])
    goal = set(ends[1])
    dist = {k: 0.0 for k in ends[0]}
    heap = [(0.0, n, k) for n, k in enumerate(ends[0])]
    heapq.heapify(heap)
    seq = len(heap)
    while heap:
        d, _n, k = heapq.heappop(heap)
        if d > dist.get(k, math.inf):
            continue
        if k in goal:
            return round(d * dbu, 6)
        for q, w in adj[k]:
            if d + w < dist.get(q, math.inf):
                dist[q] = d + w
                seq += 1
                heapq.heappush(heap, (d + w, seq, q))
    raise ValueError(f"net {net}: no routed wiring joins its pin near ({a[0]:.2f}, {a[1]:.2f}) to its pin "
                     f"near ({b[0]:.2f}, {b[1]:.2f})")


# -- drawing -----------------------------------------------------------------------

def _region(line, js, w, dbu):
    """{metal: Region} of one line (its wires, each leg a box of width `w`
    extended by w/2 at every joint so corners fill, and its via pads), and its
    cut boxes [(cut layer, Box)], in dbu."""
    to = lambda v: int(round(v / dbu))
    regs = {}
    legs = [(m, a, b) for m, pts in line.segments for a, b in zip(pts, pts[1:])]
    for k, (m, a, b) in enumerate(legs):
        ea = 0.0 if k == 0 else w / 2
        eb = 0.0 if k == len(legs) - 1 else w / 2
        if abs(a[1] - b[1]) < _EPS:
            x0, x1 = (a[0] - ea, b[0] + eb) if b[0] > a[0] else (b[0] - eb, a[0] + ea)
            box = db.Box(to(x0), to(a[1] - w / 2), to(x1), to(a[1] + w / 2))
        else:
            y0, y1 = (a[1] - ea, b[1] + eb) if b[1] > a[1] else (b[1] - eb, a[1] + ea)
            box = db.Box(to(a[0] - w / 2), to(y0), to(a[0] + w / 2), to(y1))
        regs.setdefault(m, db.Region()).insert(box)
    cuts = []
    for name, x, y in line.vias:
        v = _entry(js, name)
        hx, hy = v["WidthX"] / 2 / _NM, v["WidthY"] / 2 / _NM
        cuts.append((name, db.Box(to(x - hx), to(y - hy), to(x + hx), to(y + hy))))
        for m in v["Stack"]:
            if m:
                e = _enclosure(v, m)
                regs.setdefault(m, db.Region()).insert(
                    db.Box(to(x - hx - e), to(y - hy - e), to(x + hx + e), to(y + hy + e)))
    return {m: r.merged() for m, r in regs.items()}, cuts


def _layer(layout, js, name):
    e = _entry(js, name)
    return layout.layer(e["GdsLayerNo"], (e.get("GdsDatatype") or {}).get("Draw", 0))


def check(js, bus, lines, dbu):
    """[({metal: Region}, cuts)] of `lines` as _region draws them, in dbu.
    ValueError when a line would touch another, or come closer than its
    metal's MinSpacing to another line or to itself."""
    drawn = [_region(ln, js, bus.width, dbu) for ln in lines]
    metals = sorted({m for regs, _c in drawn for m in regs})
    for m in metals:
        sp = int(round(_min_spacing(js, m) / dbu))
        for i, (regs, _c) in enumerate(drawn):
            if m not in regs:
                continue
            notch = regs[m].space_check(sp).polygons()
            if not notch.is_empty():
                c = notch.bbox().center()
                raise ValueError(f"bus {bus.name}: line {i + 1} ({lines[i].net}) on {m} comes within "
                                 f"{_min_spacing(js, m):g} um of itself near ({c.x * dbu:.3f}, {c.y * dbu:.3f})")
            others = db.Region()
            for j, (o, _c2) in enumerate(drawn):
                if j != i and m in o:
                    others += o[m]
            bad = (regs[m] & others)
            if bad.is_empty():
                bad = regs[m].separation_check(others, sp).polygons()
            if not bad.is_empty():
                c = bad.bbox().center()
                raise ValueError(f"bus {bus.name}: line {i + 1} ({lines[i].net}) on {m} comes within "
                                 f"{_min_spacing(js, m):g} um of another line near ({c.x * dbu:.3f}, "
                                 f"{c.y * dbu:.3f})")
    return drawn


def _tag(sh, net, bus):
    sh.set_property(ka.ROUTE_NET_PROP, net)
    sh.set_property(ka.PROP_ORIGIN, ORIGIN_PREFIX + bus.name)


def draw(layout, cell, js, bus, lines):
    """Draw `lines` into `cell`: each line's metal merged into one island per
    metal (legs of bus.width, via pads with their full enclosure) and its
    cuts, every shape tagged with its net (the shield net for a G line) and
    origin "bus:<name>". The number of shapes added. ValueError, and nothing
    drawn, when check refuses the lines."""
    drawn = check(js, bus, lines, layout.dbu)
    count = 0
    for ln, (regs, cuts) in zip(lines, drawn):
        for m, r in regs.items():
            shapes = cell.shapes(_layer(layout, js, m))
            for poly in r.each():
                _tag(shapes.insert(poly), ln.net, bus)
                count += 1
        for name, box in cuts:
            _tag(cell.shapes(_layer(layout, js, name)).insert(box), ln.net, bus)
            count += 1
    return count


def _poly_key(p):
    """A polygon's points (hull, then each hole), to match a shape to a Region's polygon."""
    return (tuple((q.x, q.y) for q in p.each_point_hull()),
            tuple(tuple((q.x, q.y) for q in p.each_point_hole(h)) for h in range(p.holes())))


def redraw(layout, cell, js, bus, old, new):
    """Swap the drawing of line `old` in `cell` for `new` (the same line, its
    cuts unchanged -- a meander adds none): on each metal where they differ,
    old's merged polygons (as draw put them) out, new's in, tagged as draw
    tags them. ValueError, with nothing changed, when old's drawing is not
    there as draw left it."""
    dbu = layout.dbu
    was, _c = _region(old, js, bus.width, dbu)
    now, _c2 = _region(new, js, bus.width, dbu)
    origin = ORIGIN_PREFIX + bus.name
    swaps = []
    for m in sorted(set(was) | set(now)):
        a, b = was.get(m, db.Region()), now.get(m, db.Region())
        if (a ^ b).is_empty():
            continue
        shapes = cell.shapes(_layer(layout, js, m))
        want = collections.Counter(_poly_key(p) for p in a.each())
        doomed = []
        for s in shapes.each():
            key = None if s.is_text() else _poly_key(s.polygon)
            if (s.property(ka.PROP_ORIGIN) == origin and s.property(ka.ROUTE_NET_PROP) == old.net
                    and want[key] > 0):
                want[key] -= 1
                doomed.append(s)
        if +want:
            raise ValueError(f"bus {bus.name}: the drawing of line {old.net} on {m} is not as drawn; "
                             f"it cannot be meandered")
        swaps.append((shapes, doomed, b))
    for shapes, doomed, b in swaps:
        for s in doomed:
            shapes.erase(s)
        for poly in b.each():
            _tag(shapes.insert(poly), new.net, bus)


def remove(layout, cell, name):
    """Delete every shape of `cell` tagged origin "bus:<name>" -- except the
    bus's guide path on the waypoint layer, which the designer drew. The
    number deleted."""
    origin = ORIGIN_PREFIX + name
    guide = layout.find_layer(*ka.WAYPOINT_LAYER)
    count = 0
    for li in layout.layer_indexes():
        if li == guide:
            continue
        shapes = cell.shapes(li)
        doomed = [s for s in shapes.each() if s.property(ka.PROP_ORIGIN) == origin]
        for s in doomed:
            shapes.erase(s)
        count += len(doomed)
    return count
