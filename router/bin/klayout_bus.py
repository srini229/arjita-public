"""Bus model: a named, ordered group of nets routed as one bundle -- pure
Python, no klayout. This module only decides; the geometry is in
klayout_bus_split and the routing in klayout_bus_route.

A Bus carries (values in um):
- the nets, in their physical order across the bus, and the pattern: a string
  over S (a signal line, one per net, in order) and G (a shield line);
- one width and one spacing for every line (default: the larger minimum
  width of the bus's two layers, and the least spacing at which a line can
  still be tapped, tap_spacing), the layer pair (default: the two signal
  metals below the top routing metal, one horizontal and one vertical), the
  length-matching tolerance, the shield net and the meander room (default
  None: klayout_bus_route reserves 2 x pitch; 0 turns matching jogs off).

The pins of the nets are grouped into stations (one pin per net each), the
stations are chained by proximity, and the mode follows from how spread out
the pins are across the bus at each station: a bundle (one wide net, split
afterwards) when every end is compact, else parallel hops.
"""
import math
from dataclasses import dataclass

ORIGIN_PREFIX = "bus:"           # property 102 on every bus shape: "bus:<name>"
COMPACT_FACTOR = 2.0             # an end is compact within this many bundle widths
DEFAULT_TOL = 1.0                # um, length mismatch within a bus
DEFAULT_SHIELD = "VSS"
PRESETS = ("none", "edges", "every")
_EPS = 1e-9
_NM = 1000.0                     # layers.json lengths are nm; the bus works in um


@dataclass
class Bus:
    name: str
    nets: list
    pattern: str
    width: float
    space: float
    layers: tuple = None         # (bottom, top) override; None: bus_layers() decides
    tol: float = DEFAULT_TOL
    shield: str = DEFAULT_SHIELD
    room: float = None           # um across the bundle for meanders; None: the router's default (2 x pitch)


def _fmt(v):
    return f"{v:g}"


def _describe(b):
    return f"bus {b.name} ({','.join(b.nets)}@{b.pattern})"


# -- pattern ---------------------------------------------------------------

def normalise_pattern(text, n_nets):
    """`text` as an upper-case string over G and S with n_nets S: spaces are
    dropped, case is ignored, and `none`/`edges`/`every` give the presets.
    ValueError(message) otherwise."""
    word = "".join(str(text).split())
    low = word.lower()
    if low == "none":
        return "S" * n_nets
    if low == "edges":
        return "G" + "S" * n_nets + "G"
    if low == "every":
        return "GS" * n_nets + "G"
    pat = word.upper()
    if not pat:
        raise ValueError("the pattern is empty")
    for i, c in enumerate(pat):
        if c not in "GS":
            raise ValueError(f"pattern {text!r} has {c!r} at position {i + 1}; only G and S are allowed")
    if pat.count("S") != n_nets:
        raise ValueError(f"pattern {pat} has {pat.count('S')} S but the bus has {n_nets} nets")
    return pat


# -- layers and limits ---------------------------------------------------------

def _metals(js):
    return [e for e in js["Abstraction"] if e.get("Direction") in ("H", "V") and not e.get("Stack")]


def _min_width_space(js, metal):
    """(width, spacing) minimum of `metal` in um."""
    e = next((x for x in js["Abstraction"] if x.get("Layer") == metal), None)
    if e is None:
        raise ValueError(f"layer {metal} is not in layers.json")
    return e["Width"] / _NM, (e.get("MinSpacing") or e["Pitch"] - e["Width"]) / _NM


def bus_layers(bus, js):
    """The bus's layer pair, (bottom, top): its override, else the metal just
    below design_info.top_signal_routing_layer and the nearest one below that
    running the other way. ValueError when layers.json has no such pair."""
    if bus.layers:
        return tuple(bus.layers)
    metals = _metals(js)
    names = [e["Layer"] for e in metals]
    di = js.get("design_info", {})
    hi = names.index(di["top_signal_routing_layer"]) if di.get("top_signal_routing_layer") in names \
        else len(names) - 1
    lo = names.index(di["bottom_signal_routing_layer"]) if di.get("bottom_signal_routing_layer") in names else 0
    if hi - 1 >= lo:
        upper = metals[hi - 1]
        for e in reversed(metals[lo:hi - 1]):
            if e["Direction"] != upper["Direction"]:
                return e["Layer"], upper["Layer"]
    raise ValueError(f"bus {bus.name}: layers.json has no horizontal and vertical signal metal below "
                     f"{names[hi] if names else 'the top routing layer'}")


def parse_layers(value):
    """`(bottom, top)` from "M2-M3" or a pair; None stays None."""
    if value is None:
        return None
    if isinstance(value, str):
        value = value.split("-")
    value = tuple(str(v).strip() for v in value)
    if len(value) != 2 or not all(value):
        raise ValueError(f"layers must be <bottom>-<top>, not {value!r}")
    return value


def layer_minimums(bus, js):
    """(width, spacing) minimum of the bus, in um: the larger over its two layers."""
    mins = [_min_width_space(js, m) for m in bus_layers(bus, js)]
    return max(w for w, _ in mins), max(s for _, s in mins)


def tap_spacing(bus, js, layers=None):
    """um: the least spacing at which a line of `bus` can be tapped. A tap's
    via pad is wider than a thin line, and a pad overhanging the line comes
    within less than MinSpacing of the next line; so, per bus layer, its
    MinSpacing plus the widest pad's overhang beyond bus.width (the pad
    across the line is the cut plus twice the smaller of VencA/VencP on that
    side, as the router turns it; the cuts are those between the bus layers
    and down from them -- not up from the top one), the larger of the two,
    rounded up to grid_step(js). `layers`: the (bottom, top) pair, default
    bus_layers(bus, js)."""
    bottom, top = layers or bus_layers(bus, js)
    need = 0.0
    for m in (bottom, top):
        over = 0.0
        for v in js["Abstraction"]:
            st = v.get("Stack") or []
            if len(st) != 2 or m not in st or st[0] == top:
                continue
            side = "L" if st[0] == m else "H"
            enc = [v[k] for k in (f"VencA_{side}", f"VencP_{side}") if v.get(k) is not None]
            pad = (min(v.get("WidthX") or 0, v.get("WidthY") or 0) + 2 * min(enc, default=0)) / _NM
            over = max(over, (pad - bus.width) / 2)
        need = max(need, _min_width_space(js, m)[1] + over)
    step = grid_step(js)
    if step:
        need = math.ceil(need / step - 1e-6) * step
    return round(need, 6)


def from_json(d, js):
    """A Bus from its stored JSON form ({"name", "nets", "pattern", "width",
    "space", "layers", "tol", "shield", "room"}; an absent option is None or
    missing; room, the meander room in um, stays None for the default),
    with the defaults filled in from layers.json `js`: the width the larger
    minimum of the two layers, the spacing tap_spacing. ValueError naming the bus."""
    name = str(d.get("name") or "").strip()
    if not name:
        raise ValueError("bus: a bus needs a name")
    try:
        nets = [str(n).strip() for n in d.get("nets") or []]
        if not nets or not all(nets):
            raise ValueError("it needs at least one net")
        pattern = normalise_pattern(d["pattern"] if d.get("pattern") is not None else "none", len(nets))
        layers = parse_layers(d.get("layers"))
        bus = Bus(name, nets, pattern, 0.0, 0.0, layers,
                  DEFAULT_TOL if d.get("tol") is None else float(d["tol"]),
                  d.get("shield") or DEFAULT_SHIELD)
        w, s = d.get("width"), d.get("space")
        bus.width = layer_minimums(bus, js)[0] if w is None else float(w)
        bus.space = tap_spacing(bus, js) if s is None else float(s)
        if d.get("room") is not None:
            bus.room = float(d["room"])
            if not math.isfinite(bus.room):
                raise ValueError(f"the meander room {_fmt(bus.room)} um is not a finite number")
            if bus.room < 0:
                raise ValueError(f"the meander room {_fmt(bus.room)} um is negative")
    except (ValueError, TypeError, KeyError) as e:
        msg = str(e)
        if isinstance(e, KeyError):
            msg = f"missing {e}"
        raise ValueError(msg if msg.startswith(f"bus {name}:") else f"bus {name}: {msg}") from None
    return bus


def problems(bus, js, all_buses=(), trunk_nets=()):
    """Why `bus` cannot be drawn, one message per reason, each naming the bus;
    empty when it can. `all_buses` are the cell's buses, `trunk_nets` its
    route_trunk nets."""
    out = []
    pre = f"bus {bus.name}:"
    if not bus.nets:
        out.append(f"{pre} it has no nets")
    for n in sorted({n for n in bus.nets if bus.nets.count(n) > 1}):
        out.append(f"{pre} net {n} is listed twice")
    try:
        normalise_pattern(bus.pattern, len(bus.nets))
        if bus.pattern != bus.pattern.upper() or set(bus.pattern) - set("GS"):
            raise ValueError(f"pattern {bus.pattern!r} is not normalised")
    except ValueError as e:
        out.append(f"{pre} {e}")
    metals = {e["Layer"]: e for e in _metals(js)}
    layers = None
    if bus.layers:
        layers = tuple(bus.layers)
        missing = [m for m in layers if m not in metals]
        if len(layers) != 2 or missing:
            out.append(f"{pre} layers {'-'.join(map(str, layers))} are not routing metals in layers.json"
                       + (f" ({', '.join(missing)})" if missing else ""))
            layers = None
        elif layers[0] == layers[1] or metals[layers[0]]["Direction"] == metals[layers[1]]["Direction"]:
            out.append(f"{pre} layers {layers[0]}-{layers[1]} must be one horizontal and one vertical metal")
            layers = None
    else:
        try:
            layers = bus_layers(bus, js)
        except ValueError as e:
            out.append(str(e))
    infinite = [(what, v) for what, v in (("width", bus.width), ("spacing", bus.space), ("tolerance", bus.tol),
                                          ("meander room", bus.room)) if v is not None and not math.isfinite(v)]
    for what, v in infinite:
        out.append(f"{pre} the {what} {_fmt(v)} um is not a finite number")
    floor = (0.0, 0.0)
    if layers and not any(what in ("width", "spacing") for what, _v in infinite):
        mins = {m: _min_width_space(js, m) for m in layers}
        floor = tuple(max(mins[m][idx] for m in layers) for idx in (0, 1))
        for what, val, idx in (("width", bus.width, 0), ("spacing", bus.space, 1)):
            need, on = max((mins[m][idx], m) for m in layers)
            if val < need - _EPS:
                out.append(f"{pre} {what} {_fmt(val)} um is below the minimum {_fmt(need)} um ({on})")
            elif idx == 1 and bus.width >= floor[0] - _EPS:   # a refused width: the spacing it needs is moot
                tap = tap_spacing(bus, js, layers)
                if val < tap - _EPS:
                    out.append(f"{pre} spacing {_fmt(val)} um is below {_fmt(tap)} um, "
                               f"the least at which a line can be tapped")
    out += off_grid(bus, js, floor)
    if bus.room is not None and bus.room < 0:
        out.append(f"{pre} the meander room {_fmt(bus.room)} um is negative")
    if bus.tol < 0:
        out.append(f"{pre} the tolerance {_fmt(bus.tol)} um is negative")
    if bus.shield in bus.nets:
        out.append(f"{pre} the shield net {bus.shield} is also one of its nets")
    for other in all_buses:
        if other is bus:
            continue
        if other.name == bus.name:
            out.append(f"{pre} the name is used by two buses: {_describe(bus)} and {_describe(other)}")
            continue
        for n in bus.nets:
            if n in other.nets:
                out.append(f"{pre} net {n} is in {_describe(bus)} and in {_describe(other)}")
        if bus.shield in other.nets:
            out.append(f"{pre} the shield net {bus.shield} is a net of {_describe(other)}")
    for n in bus.nets:
        if n in trunk_nets:
            out.append(f"{pre} net {n} is in {_describe(bus)} and in route_trunk")
    return out


def grid_step(js):
    """um: the step a bus's width and spacing keep -- twice layers.json's
    ManufacturingGrid, so that every line edge lands on the grid whatever the
    line count (the bundle's edges sit half its width from an on-grid
    centerline); None when layers.json gives no grid."""
    g = js.get("ManufacturingGrid")
    return 2 * g / _NM if g else None


def off_grid(bus, js, floor=(0.0, 0.0)):
    """Messages, each naming the bus, for a width or spacing that is not a
    multiple of grid_step(js), with the nearest legal values (none below
    `floor`, the (width, spacing) minimums)."""
    step = grid_step(js)
    out = []
    if not step:
        return out
    for what, val, least in (("width", bus.width, floor[0]), ("spacing", bus.space, floor[1])):
        k = val / step
        if not math.isfinite(k) or abs(k - round(k)) < 1e-6:
            continue
        lo, hi = math.floor(k) * step, math.ceil(k) * step
        near = " or ".join(_fmt(round(v, 6)) for v in (lo, hi) if v >= least - _EPS)
        out.append(f"bus {bus.name}: {what} {_fmt(val)} um is not a multiple of {_fmt(round(step, 6))} um "
                   f"(twice the manufacturing grid); use {near} um")
    return out


def pitch(bus):
    return bus.width + bus.space


def bundle_width(bus, room=0.0):
    """Width of the whole bundle: its lines, the gaps between them, and `room` (meanders)."""
    n = len(bus.pattern)
    return n * bus.width + (n - 1) * bus.space + room


# -- stations --------------------------------------------------------------------

def _dist(p, q):
    return math.hypot(p[0] - q[0], p[1] - q[1])


def _assign(cost):
    """Minimum-cost assignment of a square matrix (the Hungarian algorithm,
    O(n^3)): the column of each row."""
    n = len(cost)
    INF = float("inf")
    u, v, match, way = [0.0] * (n + 1), [0.0] * (n + 1), [0] * (n + 1), [0] * (n + 1)
    for i in range(1, n + 1):
        match[0], j0 = i, 0
        minv, used = [INF] * (n + 1), [False] * (n + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = match[j0], INF, 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(n + 1):
                if used[j]:
                    u[match[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if match[j0] == 0:
                break
        while j0:
            j1 = way[j0]
            match[j0] = match[j1]
            j0 = j1
    cols = [0] * n
    for j in range(1, n + 1):
        cols[match[j] - 1] = j - 1
    return cols


def stations(pins):
    """Group the pins ({net: [(x, y), ...]}, every net with the same count k)
    into k stations, each {net: (x, y)} with one pin of every net. The pins of
    the net whose pins lie farthest apart seed the stations; every other net's
    pins go to the seeds by the assignment of least total distance."""
    counts = {n: len(p) for n, p in pins.items()}
    if len(set(counts.values())) > 1:
        raise ValueError("the nets have different pin counts: " + ", ".join(f"{n}: {c}" for n, c in counts.items()))
    if not counts or not next(iter(counts.values())):
        raise ValueError("the nets have no pins")

    def reach(n):
        return max(_dist(p, q) for p in pins[n] for q in pins[n])
    seed = max(pins, key=reach)               # the first of equals
    out = [{seed: tuple(p)} for p in pins[seed]]
    for n, pts in pins.items():
        if n == seed:
            continue
        cols = _assign([[_dist(out[i][seed], p) for p in pts] for i in range(len(out))])
        for i, j in enumerate(cols):
            out[i][n] = tuple(pts[j])
    return [{n: s[n] for n in pins} for s in out]


def _centre(st):
    pts = list(st.values())
    return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)


def chain(sts):
    """The order of the stations along the bus: start at the one farthest from
    the others (the first of equals), then always go to the nearest one not yet
    visited. A list of indices."""
    if not sts:
        return []
    c = [_centre(s) for s in sts]
    first = max(range(len(sts)), key=lambda i: (sum(_dist(c[i], c[j]) for j in range(len(sts))), -i))
    order, left = [first], set(range(len(sts))) - {first}
    while left:
        last = order[-1]
        nxt = min(sorted(left), key=lambda j: _dist(c[last], c[j]))
        order.append(nxt)
        left.discard(nxt)
    return order


# -- mode ------------------------------------------------------------------------

def _spread(st, toward):
    """Extent of the station's pins across the direction from its centre to `toward`."""
    c = _centre(st)
    dx, dy = toward[0] - c[0], toward[1] - c[1]
    pts = list(st.values())
    n = math.hypot(dx, dy)
    if n < _EPS:                              # same place: the larger extent either way
        return max(max(p[a] for p in pts) - min(p[a] for p in pts) for a in (0, 1))
    proj = [(-dy * p[0] + dx * p[1]) / n for p in pts]
    return max(proj) - min(proj)


def choose_mode(bus, sts):
    """("bundle" | "hops", reason). A station is compact when its pins' spread
    across the bus (across the line to its neighbour in the chain) is within
    COMPACT_FACTOR x bundle_width; a bus is a bundle when all its stations are."""
    limit = COMPACT_FACTOR * bundle_width(bus)
    order = chain(sts)
    if len(order) < 2:
        return "bundle", f"bus {bus.name}: a single station"
    worst = 0.0
    for a, b in zip(order, order[1:]):
        for here, there in ((a, b), (b, a)):
            sp = _spread(sts[here], _centre(sts[there]))
            if sp > limit + _EPS:
                x, y = _centre(sts[here])
                return "hops", (f"bus {bus.name}: the station at ({x:.2f}, {y:.2f}) spreads {sp:.2f} um across the bus, "
                                f"over the limit {limit:.2f} um ({COMPACT_FACTOR:g} x bundle width "
                                f"{bundle_width(bus):.2f} um)")
            worst = max(worst, sp)
    return "bundle", (f"bus {bus.name}: all {len(sts)} stations are compact (widest spread {worst:.2f} um across the "
                      f"bus, limit {limit:.2f} um = {COMPACT_FACTOR:g} x bundle width {bundle_width(bus):.2f} um)")
