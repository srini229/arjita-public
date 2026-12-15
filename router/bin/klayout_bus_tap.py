"""Drawn taps: a bus's lines joined to their pins with generated wiring
(bundle mode, klayout_bus_route step 4), not routed.

For every signal line end -- each line has one at each of its segment's two
stations -- draw_taps tries to join the line to its net's pin there (the
net's piece nearest that station's point for the net, the lines left out).
A tap leaves the line from an anchor: its last leg (to the end, on metal m,
running along d), or the leg before the last turn, carried on through the
corner. From the anchor it is one of, the shortest first:
- straight: the anchor's leg carried on along d until it lands on the pin;
- one jog: from a point B on the anchor's line -- on the leg itself, or on
  its extension -- a leg square to d, on the bus's other layer or on m
  itself, that either lands on the pin (an L) or turns back to run along d
  on m at the pin's track until it lands (a Z).
A leg lands on the pin on its own metal when the pin has metal there across
its track, at least the width of the leg into it where the pin is that deep;
otherwise through a via stack (klayout_bus_split._cut_stack) where the
bottom pad covers the pin's metal. Each leg is the bus's width, joined to the
next on the same metal by a square corner; each cut is layers.json's, with
its pads as the router draws them: the cut plus VencA each side across the
wire on that metal and VencP each side along it (where the metal has no wire
there, along its preferred direction). A notch the pads leave narrower than
MinSpacing, against the tap or the net's own metal, is filled. Every number
comes from layers.json.

A tap is drawn only when it is clean, checked with KLayout regions in a
window round it, on every metal it adds:
- it touches no metal of another net (all metal in the cell and below that
  is not on a conductor of the tap's net, plus the device keep-out);
- it keeps MinSpacing from that metal;
- with the net's own metal it makes no new space, notch or width error and
  leaves no piece under MinArea;
- each new cut overlaps no cut and keeps the cut's spacing from every cut on
  its layer (a cut identical to one of the net's own -- a line's corner via --
  is not drawn again).
The checks see the taps drawn before: the ends are taken one at a time,
station by station, and at a station the line farthest across toward the
side its pin is on first -- with the jogs nearest the line's end preferred,
the jogs then nest (a line steps aside before the next one, stepping the
same way, runs into its place), whether the lines fan out to their pins or
close in. A station after the first is drawn two ways, and the better kept
(the most ends drawn, then the smallest spread of the segments' net lengths
-- each line and its two taps; a tie keeps the second): in that order with
each tap aiming at the length that brings its net to the longest of its
segment so far (trying the AIMED candidates nearest that length first), and
in that order with each tap its shortest. Without this a
net given the deepest column at one station gets it at a mirrored station too,
and its shortfall doubles. An end with no clean tap is left to the router.

Drawn shapes carry the net (ROUTE_NET_PROP) and origin "bus:<name>", like
the rest of the bus, so remove(), an ECO rip and route_bus's rollback take
them. They are separate shapes, never merged into a line's polygons
(klayout_bus_split.redraw finds those as draw left them).
"""
import collections
import math

import klayout.db as db

import klayout_autocomplete as ka
import klayout_bus as kb
import klayout_bus_split as ks

_NM = 1000.0                     # layers.json lengths are nm
ACCESS_TRIES = 40                 # places along a pin's metal an access stack weighs, the nearest
AIMED = 20                        # a tap aiming at a length tries this many candidates nearest it, then the rest


def draw_taps(layout, cell, js, tech, bus, segments):
    """Draw the taps of `segments` (klayout_bus_route._bundle's: (the bus as
    drawn, its lines, their labels (metal, x, y dbu), station a, station b))
    that can be drawn clean; (the number drawn, [(net, station point)] of the
    line ends not drawn, in the order tried)."""
    t = _Taps(layout, cell, js, tech, bus)
    line_roots = {net: set() for net in bus.nets}
    for _b, lines, marks, _sa, _sb in segments:
        for ln, (metal, x, y) in zip(lines, marks):
            if ln.kind == "S":
                line_roots[ln.net].update(t.cond.at(x, y, metal) or t.cond.at(x, y)[:1])
    jobs, stations = [], {}
    for seg, (_b, lines, _marks, st_a, st_b) in enumerate(segments):
        for ln in lines:
            if ln.kind != "S":
                continue
            legs = [(m, p, q) for m, pts in ln.segments for p, q in zip(pts, pts[1:]) if p != q]
            ends = ((st_a, [(m, q, p) for m, p, q in legs[:2]]), (st_b, legs[::-1][:2]))
            pair = []
            for st, near in ends:          # the last leg, then the one before, each as (metal, from, to the end)
                job = t.job(ln.net, st[ln.net], near, line_roots[ln.net])
                if job is not None:
                    job.station, job.seg = stations.setdefault(id(st), len(stations)), seg
                    jobs.append(job)
                pair.append(job)
            if all(pair):
                pair[0].other, pair[1].other = pair[1], pair[0]
                pair[0].line = pair[1].line = t._dbu(ks.line_length(ln))
    drawn, left = 0, []
    for k in range(len(stations)):
        here = [j for j in jobs if j.station == k]
        lead = sorted(here, key=lambda j: -j.lead)
        # a line's tap here should be short where its other end's was long: mirrored stations would
        # otherwise give the same net the deepest column at both ends, and its shortfall would double
        # each drawn in turn and the best kept; the plain order last (it is kept as drawn when it wins)
        trials = ([(lead, True)] if any(j.other is not None and j.other.length is not None
                                                      for j in here) else []) + [(lead, False)]
        best = None
        for i, trial in enumerate(trials):
            mark = t.mark()
            _draw_in(t, *trial)
            score = (sum(j.length is not None for j in here), -_spread(here))
            if best is None or score >= best[0]:  # a tie: the later (the plain order, drawn last)
                best = (score, trial)
            if i + 1 < len(trials) or best[1] is not trial:
                t.undo(mark)
        if best[1] is not trials[-1]:
            t.mark()
            _draw_in(t, *best[1])
        t.mark(record=False)
        for job in best[1][0]:
            if job.length is None:
                left.append((job.net, job.point))
            else:
                drawn += 1
    return drawn, left


def _draw_in(t, order, balance):
    """Draw `order`'s taps one by one. `balance`: each tap whose line's other end
    is drawn aims at the length that brings its net (line and both taps) to the
    longest in its segment so far (the first one takes its shortest)."""
    top = {}
    for job in order:
        known = balance and job.other is not None and job.other.length is not None
        aim = top[job.seg] - job.other.length - job.line if known and job.seg in top else None
        job.length = t.draw(job, aim)
        if known and job.length is not None:
            total = job.line + job.length + job.other.length
            top[job.seg] = max(top.get(job.seg, total), total)


def _spread(jobs):
    """dbu: the widest spread, over the segments of `jobs`, of their nets' lengths -- the line and its
    two taps (nets with both ends drawn)."""
    sums = {}
    for j in jobs:
        if j.other is not None and j.length is not None and j.other.length is not None:
            sums.setdefault(j.seg, []).append(j.line + j.length + j.other.length)
    return max((max(v) - min(v) for v in sums.values()), default=0)


def draw_access(layout, cell, js, tech, bus, ends, gain):
    """Via stacks that give a hop a landing on the bus's layers at its pin
    (parallel hops, klayout_bus_route). `ends`: [(net, station point, the
    other station's point)], um. The router seeds a net's pin only from its
    metal on the bus's layers whenever the pin has any, so a pin whose near
    metal is on another metal -- an array's trunk on M4 for an M2-M3 bus,
    its net's own M2/M3 deep in the array -- would be reached only far round.
    The hop comes from the point of the net's piece at the other station
    nearest this one (_Taps.facing). Where the net's piece at the station
    has metal on the bus's layers, and metal on another metal more than
    `gain` um nearer that point, one stack is drawn on that metal: from it
    to the nearer bus layer (cuts and pads from layers.json, as the taps'),
    with a stub on each metal it lands on, as wide as the bus (or that
    metal's Width), long enough for its MinArea (a lone pad is under it),
    toward that point. Its place is one of the ACCESS_TRIES points along
    the metal nearest the point, a step of the bus's pitch apart, the one
    with the least distance left past the free straight run toward the
    point first (_Taps.access); the first that is clean (the taps' check) is
    drawn, tagged as the bus's. ([(net, metal, (x, y) um)] of the stacks
    drawn, the number of ends that wanted one, {net: the metals off the
    bus's layers its ends wanted a stack on}.)"""
    t = _Taps(layout, cell, js, tech, bus)
    drawn, wanted, metals = [], 0, {}
    for net, at, toward in ends:
        got = t.piece(net, at)
        if got is None:
            continue
        island = t._island(got[0])
        p = t.facing(net, got[0], toward)
        near = {m: min(_gap(b, p) for b in _boxes(r)) for m, r in island.items() if m in t.rank and not r.is_empty()}
        on_bus = [near[m] for m in t.layers if m in near]
        if not on_bus:
            continue                     # no bus-layer metal: the router lands on the pin's own metal
        off = [m for m in near if m not in t.layers and near[m] + t._dbu(gain) < min(on_bus)]
        if not off:
            continue
        wanted += 1
        metals.setdefault(net, set()).update(off)
        site = t.access(net, island, off, p)
        if site is not None:
            drawn.append((net, site[0], (site[1][0] * t.dbu, site[1][1] * t.dbu)))
    return drawn, wanted, metals


def _boxes(region):
    return [p.bbox() for p in region.merged().decompose_trapezoids_to_region().each()]


def _box_gap(a, b):
    return math.hypot(max(a.left - b.right, 0, b.left - a.right), max(a.bottom - b.top, 0, b.bottom - a.top))


def _gap(box, p):
    dx = max(box.left - p[0], 0, p[0] - box.right)
    dy = max(box.bottom - p[1], 0, p[1] - box.top)
    return math.hypot(dx, dy)


class _Anchor:
    """A leg a tap may leave from: it ends at `end` (dbu), running along `d`
    on `metal`, `back` dbu long."""

    def __init__(self, metal, end, d, back):
        self.metal, self.end, self.d, self.back = metal, end, d, back


class _Job:
    def __init__(self, net, point, anchors, pin, lead):
        self.net, self.point, self.anchors, self.pin = net, point, anchors, pin      # pin: {metal: [Box tuple]}
        self.lead = lead               # how far the line is across its station, toward the side its pin is on
        self.station = self.seg = self.other = None      # other: the job at the line's other end
        self.length = None             # dbu the drawn tap adds to the net (its legs less the line it cuts off)
        self.line = 0                  # dbu: the line's own length, end to end


class _Taps:
    def __init__(self, layout, cell, js, tech, bus):
        self.layout, self.cell, self.js, self.bus = layout, cell, js, bus
        metals, labels, vias, _d, _w = tech
        self.dbu = layout.dbu
        self.grid = max(1, self._dbu((js.get("ManufacturingGrid") or 1) / _NM))
        self.w = self._dbu(bus.width)
        self.layers = kb.bus_layers(bus, js)
        self.entry = {e["Layer"]: e for e in js["Abstraction"]}
        self.rank = [e["Layer"] for e in js["Abstraction"] if e.get("Direction") in ("H", "V") and not e.get("Stack")]
        self.cut_layers = {e["Layer"]: e for e in js["Abstraction"] if len(e.get("Stack") or []) == 2
                           and all(e["Stack"])}
        self.cond = ka.conductor_index(layout, cell, metals, vias)
        self.keepout = ka.device_keepout(layout, cell)
        self._islands, self._stacks, self._halves = {}, {}, {}
        self._log = None                              # the shapes a trial drew (mark)
        self.roots = {net: list(self.cond.labelled(layout, cell, labels, net)) for net in bus.nets}
        self.own = {}                                 # net: {metal: Region} -- its conductors, and its taps so far
        for net in bus.nets:
            per = {}
            for root in self.roots[net]:
                for m, r in self._island(root).items():
                    per.setdefault(m, db.Region()).insert(r)
            self.own[net] = {m: r.merged() for m, r in per.items()}

    def _island(self, root):
        if root not in self._islands:
            self._islands[root] = self.cond.island(root)
        return self._islands[root]

    def _dbu(self, um):
        return int(round(um / self.dbu))

    def _snap(self, v, up=False):
        g = self.grid
        return -(-v // g) * g if up else int(round(v / g)) * g

    def _sp(self, metal):
        return self._dbu(ks._min_spacing(self.js, metal))

    # -- the jobs -------------------------------------------------------------------------

    def job(self, net, point, near, line_roots):
        """The tap of a line end to `net`'s pin at the station point `point`
        (um): `near` the line's last leg and the one before it, each (metal,
        from, to the end) in um; None when there is no pin piece apart from
        the lines."""
        anchors = []
        for m, p, q in near:
            a, b = (self._dbu(p[0]), self._dbu(p[1])), (self._dbu(q[0]), self._dbu(q[1]))
            dx, dy = b[0] - a[0], b[1] - a[1]
            if (dx == 0) == (dy == 0):
                break
            anchors.append(_Anchor(m, b, (_sign(dx), _sign(dy)), abs(dx) + abs(dy)))
        if not anchors:
            return None
        got = self.piece(net, point, line_roots)
        if got is None:
            return None
        root, box = got
        last = anchors[0]
        across = (-last.d[1], last.d[0])
        side = _sign((box.center().x - last.end[0]) * across[0] + (box.center().y - last.end[1]) * across[1])
        lead = side * (last.end[0] * across[0] + last.end[1] * across[1])
        boxes = {m: [(p.bbox().left, p.bbox().bottom, p.bbox().right, p.bbox().top)
                     for p in r.merged().decompose_trapezoids_to_region().each()]
                 for m, r in self._island(root).items()}
        return _Job(net, point, anchors, boxes, lead)

    def piece(self, net, point, skip=()):
        """(root, box) of `net`'s conductor whose box centre is nearest `point`
        (um), those of `skip` left out; None when there is none."""
        pt = (self._dbu(point[0]), self._dbu(point[1]))
        best = None
        for r in self.roots[net]:
            if r in skip:
                continue
            box = db.Box()
            for reg in self._island(r).values():
                box += reg.bbox()
            dist = math.hypot(box.center().x - pt[0], box.center().y - pt[1])
            if best is None or dist < best[0]:
                best = (dist, r, box)
        return None if best is None else best[1:]

    # -- geometry -------------------------------------------------------------------------

    def _stack(self, a, b):
        """The cut entries from metal `a` to `b` ([] on one metal; None when there is no stack)."""
        if (a, b) not in self._stacks:
            try:
                self._stacks[(a, b)] = [] if a == b else ks._cut_stack(self.js, a, b)
            except ValueError:
                self._stacks[(a, b)] = None
        return self._stacks[(a, b)]

    def _pad(self, v, metal, x, y, along):
        """The pad of cut layer entry `v` on `metal` at (x, y) dbu: VencA each
        side across the wire, VencP each side along it; `along` "x" or "y"."""
        s = "L" if v["Stack"][0] == metal else "H"
        across = self._dbu((v.get(f"VencA_{s}") or 0) / _NM)
        length = self._dbu((v.get(f"VencP_{s}") or 0) / _NM)
        hx, hy = self._dbu(v["WidthX"] / 2 / _NM), self._dbu(v["WidthY"] / 2 / _NM)
        ex, ey = (length, across) if along == "x" else (across, length)
        return db.Box(x - hx - ex, y - hy - ey, x + hx + ex, y + hy + ey)

    def _cut(self, v, x, y):
        hx, hy = self._dbu(v["WidthX"] / 2 / _NM), self._dbu(v["WidthY"] / 2 / _NM)
        return db.Box(x - hx, y - hy, x + hx, y + hy)

    def _leg(self, p, q):
        h = self.w // 2
        if p[1] == q[1]:
            return db.Box(min(p[0], q[0]), p[1] - h, max(p[0], q[0]), p[1] + h)
        return db.Box(p[0] - h, min(p[1], q[1]), p[0] + h, max(p[1], q[1]))

    def _preferred(self, metal):
        return "x" if self.entry[metal].get("Direction") == "H" else "y"

    def _shape(self, legs, vias):
        """({metal: Region}, [(cut name, Box)]) of a tap: `legs` [(metal, p, q)]
        dbu, consecutive legs on one metal joined by a square corner; `vias`
        [(cut entry, (x, y), {metal: along axis})]."""
        regs, cuts = {}, []
        h = self.w // 2
        legs = [leg for leg in legs if leg[1] != leg[2]]
        for k, (m, p, q) in enumerate(legs):
            regs.setdefault(m, db.Region()).insert(self._leg(p, q))
            if k + 1 < len(legs) and legs[k + 1][0] == m:
                regs[m].insert(db.Box(q[0] - h, q[1] - h, q[0] + h, q[1] + h))
        for v, (x, y), along in vias:
            cuts.append((v["Layer"], self._cut(v, x, y)))
            for m in v["Stack"]:
                regs.setdefault(m, db.Region()).insert(self._pad(v, m, x, y, along.get(m) or self._preferred(m)))
        return {m: r.merged() for m, r in regs.items()}, cuts

    def _land(self, pin, s, u, metal, reach):
        """Where a leg on `metal` from `s` (dbu) along `u` lands on `pin` ({metal:
        [Box]}): (its end point, the cut entries down (or up) to the pin's
        metal), on the pin's metal nearest `metal` that it lands on within
        `reach` dbu, its own metal first; None when it lands nowhere."""
        for pm in sorted(pin, key=lambda m: (m != metal, abs(self._r(m) - self._r(metal)))):
            stack = self._stack(metal, pm)
            if stack is None:
                continue
            half = self._half(stack[-1], pm) if stack else self.w // 2
            if u[0]:
                lo, hi = sorted((s[0], s[0] + u[0] * reach))
                band = (lo, s[1] - half, hi, s[1] + half)
            else:
                lo, hi = sorted((s[1], s[1] + u[1] * reach))
                band = (s[0] - half, lo, s[0] + half, hi)
            best = None
            for b in pin[pm]:
                x0, y0, x1, y1 = max(b[0], band[0]), max(b[1], band[1]), min(b[2], band[2]), min(b[3], band[3])
                if x1 <= x0 or y1 <= y0:
                    continue
                ends = sorted(((x0 - s[0]) * u[0] + (y0 - s[1]) * u[1], (x1 - s[0]) * u[0] + (y1 - s[1]) * u[1]))
                if ends[1] - ends[0] >= self.grid and (best is None or ends[0] < best[0]):
                    best = ends
            if best is None:
                continue
            t0, t1 = best
            if not stack:
                t = self._snap(min(t1, max(t0, 0) + self.w), up=True)
                if t <= 0:
                    continue
            elif t0 <= 0:
                t = 0                                     # the pin is under the start: the stack goes there
            else:
                t = self._snap(t0 + min(2 * half, t1 - t0) - half, up=True)
            return (s[0] + u[0] * t, s[1] + u[1] * t), stack
        return None

    def _half(self, v, metal):
        """Half the narrower side of cut `v`'s pad on `metal`."""
        key = (v["Layer"], metal)
        if key not in self._halves:
            pad = self._pad(v, metal, 0, 0, self._preferred(metal))
            self._halves[key] = min(pad.width(), pad.height()) // 2
        return self._halves[key]

    def _r(self, metal):
        return self.rank.index(metal) if metal in self.rank else 0

    def candidates(self, job):
        """Every tap shape the families give for `job`, shortest first: [(cost
        dbu, legs, vias (_shape's), dbu of the line it leaves unused)]."""
        out, base = [], 0
        for anchor in job.anchors:
            out += self._from(job, anchor, base)
            base += anchor.back
        return sorted(out, key=lambda c: c[0])

    def _from(self, job, an, base):
        m, d, e = an.metal, an.d, an.end
        other = self.layers[1] if m == self.layers[0] else self.layers[0]
        a = (-d[1], d[0])
        xs = [v for bs in job.pin.values() for b in bs for v in (b[0], b[2])]
        ys = [v for bs in job.pin.values() for b in bs for v in (b[1], b[3])]
        rel = [((x - e[0]) * d[0] + (y - e[1]) * d[1], (x - e[0]) * a[0] + (y - e[1]) * a[1])
               for x in (min(xs), max(xs)) for y in (min(ys), max(ys))]
        al_lo, al_hi = min(r[0] for r in rel), max(r[0] for r in rel)
        ac_lo, ac_hi = min(r[1] for r in rel), max(r[1] for r in rel)
        w, axis = self.w, (lambda u: "x" if u[0] else "y")
        out = []

        def at(t, c=0):
            return (e[0] + d[0] * t + a[0] * c, e[1] + d[1] * t + a[1] * c)

        def cost(legs, n_cuts, t=0):
            """Length, a width for each cut and each turn, and half of `t`, how far
            beyond the end the jog is: the jogs nest, the widest nearest the end."""
            legs = [leg for leg in legs if leg[1] != leg[2]]
            return (sum(abs(q[0] - p[0]) + abs(q[1] - p[1]) for _m, p, q in legs) + (n_cuts + len(legs) - 1) * w
                    + max(t, 0) // 2)

        got = self._land(job.pin, e, d, m, max(al_hi, 0) + w)              # straight on
        if got:
            end, stack = got
            legs = [(m, e, end)]
            out.append((cost(legs, len(stack)), legs, [(v, end, {m: axis(d)}) for v in stack], base))
        step = max(self.grid, self._snap((w + min(self._sp(x) for x in self.layers)) // 2))
        lo, hi = max(-an.back, min(al_lo, 0) - w - step), max(al_hi, 0) + w     # B: back along the leg as far as the pin
        ts = set(range(0, hi + 1, step)) | set(range(0, lo - 1, -step)) | {lo}
        for target in (al_lo + w // 2, (al_lo + al_hi) // 2, al_hi - w // 2):
            ts.add(min(max(self._snap(target), lo), hi))
        tracks = {self._snap((ac_lo + ac_hi) // 2)}
        if ac_hi - ac_lo >= w:
            tracks.add(self._snap(min(max(0, ac_lo + w // 2), ac_hi - w // 2)))
        sides = [s for s in (1, -1) if (ac_hi > 0 if s > 0 else ac_lo < 0)]
        crosses = [cm for cm in (other, m) if self._stack(m, cm) is not None]
        for t in sorted(ts, key=lambda t: (abs(t), t)):          # equal costs: the jog nearest the end
            b = at(t)
            ext = [(m, e, b)] if t > 0 else []
            for side in sides:
                u = (a[0] * side, a[1] * side)
                for cm in crosses:
                    jog = self._stack(m, cm)
                    at_b = [(v, b, {m: axis(d), cm: axis(u)}) for v in jog]
                    got = self._land(job.pin, b, u, cm, max(abs(ac_lo), abs(ac_hi)) + w)      # an L
                    if got:
                        end, stack = got
                        legs = ext + [(cm, b, end)]
                        out.append((cost(legs, len(jog) + len(stack), t), legs,
                                    at_b + [(v, end, {cm: axis(u)}) for v in stack], base + max(-t, 0)))
                    for c in tracks:                                                     # a Z
                        toward = (al_lo + al_hi) // 2 - t
                        if c * side <= 0 or abs(toward) < self.grid:
                            continue
                        j = at(t, c)
                        f = d if toward > 0 else (-d[0], -d[1])
                        got = self._land(job.pin, j, f, m, abs(toward) + (al_hi - al_lo) + w)
                        if not got:
                            continue
                        end, stack = got
                        legs = ext + [(cm, b, j), (m, j, end)]
                        back = [(v, j, {cm: axis(u), m: axis(f)}) for v in self._stack(cm, m)]
                        out.append((cost(legs, 2 * len(jog) + len(stack), t), legs,
                                    at_b + back + [(v, end, {m: axis(f)}) for v in stack], base + max(-t, 0)))
        return out

    # -- the check ------------------------------------------------------------------------

    def _near(self, layer_name, box):
        e = self.entry[layer_name]
        li = self.layout.find_layer(e["GdsLayerNo"], (e.get("GdsDatatype") or {}).get("Draw", 0))
        if li is None:
            return db.Region()
        return db.Region(db.RecursiveShapeIterator(self.layout, self.cell, li, box, False))

    def _clean(self, net, regs, cuts):
        """(the tap's metal with its notches filled, the cuts to draw -- those
        not on the net's own cut already), or None when the tap is not clean
        (the module docstring)."""
        own = self.own[net]
        out = {}
        for m, r in regs.items():
            e = self.entry[m]
            sp = self._sp(m)
            box = r.bbox().enlarged(2 * sp, 2 * sp)
            mine = own.get(m, db.Region())
            near_own = mine.interacting(db.Region(box))
            joined = (near_own + r).merged()
            half = -(-sp // 2)
            fill = (joined.sized(half).sized(-half) - joined) & r.sized(sp)
            if not fill.is_empty():
                r = (r + fill).merged()
                box = r.bbox().enlarged(2 * sp, 2 * sp)
            foreign = (self._near(m, box) - mine) + (self.keepout & db.Region(box))
            if not foreign.interacting(r).is_empty() or r.separation_check(foreign, sp).count():
                return None
            before, after = near_own.merged(), (near_own + r).merged()
            for check in (lambda x: x.space_check(sp), lambda x: x.width_check(self._dbu(e["Width"] / _NM))):
                if not (check(after).polygons() - check(before).polygons()).is_empty():
                    return None
            least = (e.get("MinArea") or 0) / (_NM * _NM) / (self.dbu * self.dbu)
            if any(p.area() < least for p in (mine + r).merged().interacting(r).each()):
                return None
            out[m] = r
        keep, placed = [], {}
        for name, box in cuts:
            v = self.cut_layers[name]
            space = self._dbu(max(v.get("SpaceX") or 0, v.get("SpaceY") or 0) / _NM)
            near = self._near(name, box.enlarged(space, space)) + placed.get(name, db.Region())
            if any(p.bbox() == box for p in near.each()) and all(
                    (db.Region(box) - own.get(m, db.Region())).is_empty() for m in v["Stack"]):
                continue                                          # the net's own cut (a line's corner via)
            if not near.interacting(db.Region(box)).is_empty() or db.Region(box).separation_check(near, space).count():
                return None
            placed.setdefault(name, db.Region()).insert(box)
            keep.append((name, box))
        return out, keep

    def draw(self, job, aim=None):
        """Draw the first clean candidate of `job` -- the shortest, or with `aim`
        (dbu) the one whose length is nearest it, in steps of a jog step; the dbu it
        adds to the net (its legs less the line it leaves unused), or None when none
        is clean (AIMED of them tried first)."""
        cands = [(sum(abs(q[0] - p[0]) + abs(q[1] - p[1]) for _m, p, q in legs) - unused, cost, legs, vias)
                 for cost, legs, vias, unused in self.candidates(job)]
        if aim is not None:                       # the AIMED nearest the aim, then the rest, shortest first
            step = max(self.grid, (self.w + min(self._sp(x) for x in self.layers)) // 2)
            near = sorted(cands, key=lambda c: (round(abs(c[0] - aim) / step), c[1]))[:AIMED]
            cands = near + [c for c in cands if not any(c is n for n in near)]
        for length, _cost, legs, vias in cands:
            got = self._clean(job.net, *self._shape(legs, vias))
            if got is not None:
                self._insert(job.net, *got)
                return length
        return None

    def facing(self, net, root, toward):
        """dbu: the point of `net`'s piece at the station point `toward` (um)
        nearest its piece `root` -- where a hop between the two leaves that
        end (that station point itself when the piece is `root` or none)."""
        got = self.piece(net, toward)
        if got is None or got[0] == root:
            return self._dbu(toward[0]), self._dbu(toward[1])
        mine = [b for m, r in self._island(root).items() if m in self.rank for b in _boxes(r)]
        theirs = [b for m, r in self._island(got[0]).items() if m in self.rank for b in _boxes(r)]
        _g, a, b = min(((_box_gap(a, b), i, k) for i, a in enumerate(theirs) for k, b in enumerate(mine)))
        a, b = theirs[a], mine[b]
        span = lambda lo, hi, lo2, hi2: ((max(lo, lo2) + min(hi, hi2)) // 2 if max(lo, lo2) <= min(hi, hi2)
                                         else (hi if hi < lo2 else lo))
        return span(a.left, a.right, b.left, b.right), span(a.bottom, a.top, b.bottom, b.top)

    def access(self, net, island, metals, p):
        """Draw draw_access's stack for `net` on one of `metals` of its piece
        `island` ({metal: Region}): the places along them nearest `p` (dbu),
        best first -- the least distance left to `p` past the free straight
        run from the place toward it on the bus layer it lands on (_reach),
        then the nearest; (metal, (x, y) dbu) of the stack drawn, or None
        when no place is clean."""
        step = self._snap(self._dbu(kb.pitch(self.bus)), up=True)
        low, high = sorted(self.layers, key=self._r)
        sites = []
        for m in metals:
            to = high if self._r(m) > self._r(high) else low
            stack = self._stack(m, to)
            if not stack:
                continue
            for b in _boxes(island[m]):
                ax = 0 if b.width() >= b.height() else 1          # along the metal
                lo, hi = (b.left, b.right) if ax == 0 else (b.bottom, b.top)
                pad = self._pad(stack[0], m, 0, 0, "xy"[ax])
                inset = (pad.width() if ax == 0 else pad.height()) // 2
                lo, hi = (lo + inset, hi - inset) if hi - lo >= 2 * inset else ((lo + hi) // 2,) * 2
                c = self._snap(b.center().y if ax == 0 else b.center().x)
                t0 = min(max(self._snap(p[ax]), lo), hi)
                for k in range(ACCESS_TRIES):                      # t0, then a step each way, and so on
                    t = t0 + (k + 1) // 2 * step * (1 if k % 2 else -1)
                    if lo <= t <= hi:
                        xy = (t, c) if ax == 0 else (c, t)
                        sites.append((math.hypot(xy[0] - p[0], xy[1] - p[1]), m, xy, stack, "xy"[ax], to))
        sites = sorted(sites, key=lambda s: s[:3])[:ACCESS_TRIES]
        sites.sort(key=lambda s: (s[0] - self._reach(net, s[5], s[2], p), s[0]))
        for _d, m, (x, y), stack, along, _to in sites:
            regs, cuts = self._shape([], [(v, (x, y), {m: along}) for v in stack])
            for o in {o for v in stack for o in v["Stack"]} - {m}:
                regs[o] = (regs[o] + self._stub(o, (x, y), p)).merged()
            got = self._clean(net, regs, cuts)
            if got is not None:
                self._insert(net, *got)
                return m, (x, y)
        return None

    def _reach(self, net, metal, at, p):
        """dbu: how far a wire of the bus's width runs straight from `at`
        toward `p` (along the axis it is farther on, at most to `p`'s
        coordinate there) on `metal`, keeping its MinSpacing from every other
        net's metal there."""
        ax = 0 if abs(p[0] - at[0]) >= abs(p[1] - at[1]) else 1
        far = abs(p[ax] - at[ax])
        s = 1 if p[ax] >= at[ax] else -1
        half = self.w // 2 + self._sp(metal)
        a, b = sorted((at[ax], at[ax] + s * far))
        box = db.Box(a, at[1] - half, b, at[1] + half) if ax == 0 else db.Box(at[0] - half, a, at[0] + half, b)
        foreign = (self._near(metal, box) - self.own[net].get(metal, db.Region())) + (self.keepout & db.Region(box))
        hits = []
        for q in (foreign & db.Region(box)).each():
            lo, hi = (q.bbox().left, q.bbox().right) if ax == 0 else (q.bbox().bottom, q.bbox().top)
            hits.append(max(0, lo - at[ax]) if s > 0 else max(0, at[ax] - hi))
        return min(hits + [far])

    def _stub(self, metal, at, p):
        """A stub on `metal` from `at` (dbu) toward `p`, along the axis it is
        farther on: as wide as the bus or the metal's Width, as long as its
        MinArea needs."""
        e = self.entry[metal]
        w = max(self.w, self._dbu(e["Width"] / _NM))
        w = -(-w // (2 * self.grid)) * 2 * self.grid       # its half on the grid too
        least = (e.get("MinArea") or 0) / (_NM * _NM) / (self.dbu * self.dbu)
        n = max(w, self._snap(int(math.ceil(least / w)), up=True))
        h = w // 2
        dx, dy = p[0] - at[0], p[1] - at[1]
        if abs(dx) >= abs(dy):
            a, b = sorted((at[0] - _sign(dx or 1) * h, at[0] + _sign(dx or 1) * (n - h)))
            return db.Box(a, at[1] - h, b, at[1] + h)
        a, b = sorted((at[1] - _sign(dy) * h, at[1] + _sign(dy) * (n - h)))
        return db.Box(at[0] - h, a, at[0] + h, b)

    # -- trying an order and taking it back ------------------------------------------------

    def mark(self, record=True):
        """Start a trial: what undo needs to take back the taps drawn from here on
        (`record` False: stop recording)."""
        if not record:
            self._log = None
            return None
        self._log = []
        return (self._log, {n: {m: r.dup() for m, r in per.items()} for n, per in self.own.items()})

    def undo(self, mark):
        """Erase the taps drawn since `mark` and restore the nets' own metal as it was."""
        log, own = mark
        doomed = {}
        for li, key in log:
            doomed.setdefault(li, []).append(key)
        for li, keys in doomed.items():
            want = collections.Counter(keys)
            shapes = self.cell.shapes(li)
            gone = []
            for sh in shapes.each():
                key = (str(sh.polygon), sh.property(ka.ROUTE_NET_PROP))
                if sh.property(ka.PROP_ORIGIN) == kb.ORIGIN_PREFIX + self.bus.name and want[key] > 0:
                    want[key] -= 1
                    gone.append(sh)
            for sh in gone:
                shapes.erase(sh)
        self.own = own

    def _insert(self, net, regs, cuts):
        origin = kb.ORIGIN_PREFIX + self.bus.name
        own = self.own[net]
        for m, r in regs.items():
            li = ks._layer(self.layout, self.js, m)
            shapes = self.cell.shapes(li)
            for poly in r.each():
                sh = shapes.insert(poly)
                sh.set_property(ka.ROUTE_NET_PROP, net)
                sh.set_property(ka.PROP_ORIGIN, origin)
                self._record(li, sh, net)
            own[m] = (own.get(m, db.Region()) + r).merged()
        for name, box in cuts:
            li = ks._layer(self.layout, self.js, name)
            sh = self.cell.shapes(li).insert(box)
            sh.set_property(ka.ROUTE_NET_PROP, net)
            sh.set_property(ka.PROP_ORIGIN, origin)
            self._record(li, sh, net)

    def _record(self, li, sh, net):
        if self._log is not None:
            self._log.append((li, (str(sh.polygon), net)))


def _sign(v):
    return (v > 0) - (v < 0)
