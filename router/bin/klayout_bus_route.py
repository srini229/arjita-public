"""Bus routing: a bus (klayout_bus) routed into a layout with the hanan router.

route_bus decides the mode from the bus's stations (klayout_bus.choose_mode).
Bundle mode, for a bus whose stations are all compact:
1. this bus's earlier drawing (every shape tagged origin "bus:<name>") is
   removed -- kept aside, and put back if this run draws nothing;
2. for each consecutive pair of stations in chain order, one router pass
   routes the synthetic net BUS:<name> alone. Its two pins are squares of
   its width on the bottom bus layer, each at the point nearest its
   station's centroid where it keeps MinSpacing from the metal of both bus
   layers (the router's wide wire covers its pin on the top layer too, and
   an earlier segment's lines are there); its width is bundle_width plus
   the meander room (step 5) and its spacing MinSpacing on both bus layers;
   and every other routing metal is blocked for the pass, because a per-net width binds only on the layers it names
   and the wide net would otherwise escape, narrow, to another metal. With k
   stations that is k - 1 passes, each drawn (step 3) before the next;
3. the routed centerline (def_net_paths, less the router's own pin fill
   inside the squares, snapped to the manufacturing grid) is split into the
   pattern's lines, in whichever of the two mirror orientations brings each
   signal line's ends nearer its net's pins, and drawn. An end segment of a
   line too small for its metal's MinArea (a pad-sized stub before the first
   turn) is dropped with its via, so no tiny island is left. Each line gets
   a label of its net on its longest leg (the Net datatype, x/23 on sky130,
   which only these tools read) so the router sees it as an island of its net;
4. each signal line is tapped to its pin at each end with drawn wiring where
   it can be (klayout_bus_tap.draw_taps: the line's own metal carried on to
   the pin, or one jog, with via stacks from layers.json, each kept only when
   it is clean against every other net's metal and cuts), tagged as the
   bus's. One complete_nets_on_layout pass then routes the nets with a tap not
   drawn, and ties the shield lines (the shield net only when the pattern has
   a G: an unshielded bus leaves it alone); when every tap is drawn and there
   are no ties, no router runs at all. The shapes the pass adds (taps,
   fills) are tagged origin "bus:<name>" too, so that the next run's step 1
   takes them out with the lines -- all of them, the shield net's included:
   the pass completes the whole shield net, and its wiring between other
   pieces of that net goes with the bus, so a re-run starts from the cell as
   it was before the bus (not detoured round that wiring) and a remove leaves
   the shield net as it was. Wiring there before is untouched.
5. length matching, per station pair: each signal net is measured pin to pin
   as routed, taps included (klayout_bus_split.net_length, vias 0). When the
   spread is over the bus's tolerance, the shorter lines are lengthened to
   the longest with teeth (klayout_bus_split.meander) on their straight
   stretches, away from corners, taps and any other metal (a line's label
   moves with its track), and the nets are measured again. The room for the
   teeth is reserved in the wide net (`room`, default 2 x pitch): half of it
   on each side of the bundle, the lines centred between. A line's teeth go
   toward one edge, and the lines between it and that edge step aside with
   it, nested (klayout_bus_split.follow) -- so any line can use the room at
   the edge, and every tooth stays inside the bundle's reserved width. A
   step aside lengthens those lines as much, so the lines on each side of
   the longest one go toward their own edge, nearest it first, each group's
   teeth adding what its first line still lacks. A tooth is between the line
   width and half the room high. A station pair whose spread the teeth made
   worse (the nested groups overshoot when the shortfall is not lowest at an
   edge) gets its un-meandered lines and labels back: matching never raises
   the mismatch. When the tolerance cannot be met, the bus stays drawn as it
   is, "within_tol" is False and "match_note" says why (no room for the
   teeth, a net not measured, or "matching made it worse; kept as routed").

Parallel hops, for a bus with a spread station (the DAC top: each bit line a
short hop at its own height), after the same step 1:
0. a pin whose near metal is off the bus's layers gets a landing on them:
   the router seeds a pin only from its metal on the bus's layers whenever
   it has any, so an array's bit-line trunk on M4 whose net also has M2/M3
   deep in the array would be reached only there, far round. Where the
   net's piece at a station has metal on another metal ACCESS_PITCHES
   pitches nearer the hop's other end than its bus-layer metal, a via stack
   from that metal to the nearer bus layer, with a stub there for its
   MinArea, is drawn at a clean point of it facing that end
   (klayout_bus_tap.draw_access; the taps' check), tagged as the bus's. The
   run itself stays on the bus's layers ("access" in the result);
1. one complete_nets_on_layout pass routes the bus's nets, each on its own,
   in the bus's order (the NDR routing_order): held to the bus's layers
   (NDR preferred_layers, which the router keeps to -- a hop with no way
   through on them is not routed, it does not escape to another metal), the
   bus's width there, and its spacing there widened to 2 x spacing + width
   where the pattern puts a G beside the net (room for that shield line and
   its spacing), else the bus's spacing. Escape first, then shield: a
   shielded net that pass leaves unjoined (its widened spacing finds no way
   out of a dense pin row) is routed again in a second pass, as the bus --
   its layers, width, order and corridor -- at the bus's own spacing, and
   gets a note that its shield lines are trimmed where there is no room
   (step 3). So is a shielded net with no guide that the widened spacing
   sent round more than HOP_DETOUR times the gap between its pins: that
   route is taken up first, and put back if the second pass finds none.
   Then the pin's metal only where needed: a net (no guide, @none as well)
   still more than HOP_DETOUR times its gap round, whose pins have metal off
   the bus's layers nearer its other end (step 0's), is routed again alone
   with that metal (and any between) added to its own layers, and the
   shorter route kept -- the other nets keep to the pair.
   (The router's NDR spacing is per net and layer, never per region, so it
   cannot be widened only away from the pins.) The new wiring is tagged
   origin "bus:<name>";
2. order is checked, not forced: "order_problems" names two adjacent nets
   whose pins are in one order across the bus at one station and in the
   other at the next (they swap sides), in the other order than the bus's
   at both, or whose runs cross in plan view;
3. beside each run's pieces on the bus's layers, the shield lines the
   pattern puts there are planned one pitch (width + spacing) to the side,
   turning and changing layer with the run (klayout_bus_split.split of the
   piece as G S G). The side is the bus's order: travelling from a station
   pair's first station, the G after a net is on the side its later nets'
   pins are. Lines nearer each other than the spacing become one piece;
   every piece is carved around the other metal there (MinSpacing), what is
   left narrower than a line or under MinArea goes, so does a conductor
   shorter than SHIELD_MIN_PITCHES pitches (it shields little and would need
   a tie of its own through the metal that carved it; shields["fragments"]),
   and each conductor left gets one label of the shield net -- islands of
   it, tagged as the bus's.
   shields["cover"] is the share of the planned lines drawn, and
   shields["cover_by_net"] the share of each shielded net's own (0 for a
   shielded net with no line planned beside it: it is not shielded);
4. one complete_nets_on_layout pass on the shield net ties them, tagged as
   in bundle step 4 (HOP_TIE_ROUTER_ARGS). A conductor no tie can reach
   (_unreachable: a small router problem in a window round it) is taken out
   before that pass, counted in shields["dropped"]. A shield conductor
   that pass leaves apart from the net shields nothing (and a floating
   island of the net fails LVS): it is taken out with the wiring on it, counted in shields["dropped"], and the
   cover counts it as not drawn. When the net is then one conductor its gaps
   are closed (_close_shield_gaps: the ties' notches against the lines);
5. each net is measured per station pair as in bundle step 5. No room is
   reserved for teeth beside a run -- its widened spacing is for its shield
   lines, and a neighbour routed after it keeps only its own spacing from
   it -- so a spread over the tolerance is reported ("within_tol" False,
   "match_note" says no room is reserved), never fixed.

Anything that stops a run after step 1 (a refusal, no path, no router, an
interrupt, a failure while meandering) removes what it drew and puts the
earlier drawing back.

Every MinArea shortfall left on metal of the bus's drawing is named in the
result's problems.

A drawing that is kept (routed or partial) carries, on every shape but its
guide, the fingerprint of the definition it was routed from (BUS_DEF_PROP,
fingerprint): a caller that keeps a bus already drawn (Route Hierarchy and
Route All Nets, klayout_hier_route.held_buses) keeps it only while the
definition is the same.

route_bus(tie_shields=False) leaves the shield net out of bundle step 4 and
skips hops step 4: the shield lines stay islands of the net, for a caller
that routes the net afterwards (Route Hierarchy's supply pass) and then
counts the ties with shield_ties.
"""
import collections
import contextlib
import dataclasses
import hashlib
import io
import json
import math
import os
import re
import time

import klayout.db as db

import klayout_autocomplete as ka
import klayout_bus as kb
import klayout_bus_split as ks
import klayout_bus_tap as kt

BUS_NET_PREFIX = "BUS:"          # the synthetic wide net: "BUS:<name>"
ROOM_PITCHES = 2                 # meander room reserved in the wide net, in pitches (half each side)
MARGIN_UM = 5.0                  # the wide net's work area: the stations' box grown by this plus the bundle width
_UU = 1000                       # router units per um (as complete_nets_on_layout)
HOP_CORRIDOR_PITCHES = 1         # the corridor around a hop's guide copy, in the router's pitches (its coarsest
                                 # layer's width + spacing) each side: the smallest it takes
ACCESS_PITCHES = 4               # a hop's pin metal off the bus's layers gets a via stack (klayout_bus_tap.draw_access)
                                 # where it is this many pitches nearer the hop's other end than the net's bus-layer metal
SHIELD_MIN_PITCHES = 4           # a hop's shield conductor shorter than this many pitches is not drawn
HOP_DETOUR = 3.0                 # a hop routed at the shield spacing longer than this many times the gap between
                                 # its pieces is taken up and routed again at the bus's spacing
HOP_TIE_ROUTER_ARGS = ("-nohalofallback",)   # the hops' shield-tie pass: a conductor no tie reaches leaves VSS
                                 # open, and the router then reroutes the whole net rung by rung, dumping a debug LEF
                                 # for every search from the corner-escape rung on (on the DAC top, pins of ~29k
                                 # grid nodes: ~10 min a rung); the via-pad halo rung is such a rung, so it is
                                 # skipped -- what it would tie is dropped (_drop_untied), as an untied line is
TIE_PROBE_PITCHES = 16           # a hop's shield conductor is first asked whether it can be tied at all: a router
                                 # problem in a window this many pitches round it (_unreachable)
HOP_GUIDE_WEIGHT = 0.08          # the router's pull of a hop onto its guide copy: the corridor alone is wider
                                 # than the copies' spacing and lets nets cross; clean from 0.05 to 0.12, from
                                 # 0.15 the turns grow off-track jogs, from 0.3 nets fail to route (6 hops)
_NM = 1000.0                     # layers.json lengths are nm
BUS_DEF_PROP = 103               # on every shape of a bus's drawing (but its guide): fingerprint() of the
                                 # definition it was routed from, so a changed definition is not kept as drawn


class _Stop(Exception):
    """route_bus ends here: `status` with `problems`, nothing drawn."""

    def __init__(self, status, *problems, log_path=None):
        super().__init__(status)
        self.status, self.problems, self.log_path = status, list(problems), log_path


def route_bus(layout, cell, layers_json, bus_json, router_bin, work_dir, guide=None, layout_path=None,
              trunk_nets=(), room=None, tie_shields=True, all_buses=()):
    """Route the bus `bus_json` (its stored JSON form, klayout_bus.from_json)
    in `cell`; a dict:
    - "status": "routed"; "partial" (drawn, but a tap, a net (hops), a
      shield line, a shield tie or a MinArea is short -- see "problems");
      "refused" (the bus or its geometry cannot be a bus; nothing drawn);
      "no_path" (the router found no way for the bundle, or joined none of
      the hops' nets; nothing drawn, "log_path" names the router's log);
    - "mode", "reason": klayout_bus.choose_mode's;
    - "problems": messages, each naming the bus;
    - "nets": {net: {"status": "routed" | "tap_failed" | "not_routed",
      "length_um" (pin to pin, summed over the station pairs; None when not
      measured), "meander_um" (what its teeth added), and in hops "note"
      for a net routed at the bus's spacing, its shield lines trimmed}};
    - "taps": bundle mode, {"drawn": line ends tapped with drawn wiring,
      "routed": line ends left to the router pass} (whether that pass
      reached them is each net's status); None in hops;
    - "shields": {"lines", "tied", "untied"} (counts of shield lines -- in
      hops, of the shield conductors drawn), "cover" (the share of the
      planned shield lines drawn: 1.0 in a bundle, whose lines are whole),
      in hops "cover_by_net" ({shielded net: the share of its own lines
      drawn}, 0 for a net with none planned), "dropped" (shield
      conductors taken out untied, hops step 4) and "fragments" (too short
      to draw, hops step 3);
    - "access": hops only, {"drawn", "wanted", "at": [{"net", "metal",
      "xy"}]}: the via stacks drawn at pins off the bus's layers (module
      docstring, hops step 0);
    - "order_problems": hops only, adjacent nets whose runs swap sides, run
      in the other order or cross (see the module docstring);
    - "mismatch_um": the worst spread of the signal nets' lengths over the
      station pairs, after matching; "raw_mismatch_um": the same before;
      "within_tol": whether mismatch_um is within the bus's tolerance;
      "match_note": what matching did, or why the tolerance is not met;
    - "seconds": wall time of the whole call; "log_path": the last router
      log kept;
    - "segments": per station pair drawn, {"from", "to" (station centroids,
      um), "first_net_side": "left" | "right" | "centre"} -- which side of the
      direction of travel from "from" the bus's first net runs on: each
      segment takes the mirror orientation that brings its lines' ends
      nearer their pins, so the side can differ between segments (in hops,
      the side the pins put it on, the later nets' pins on the other).
    `trunk_nets`: the cell's route_trunk nets (a bus net may not be one).
    `all_buses`: the stored JSON forms of every bus of the cell, this one
    included (klayout_bus.problems: a name used twice, or a net in two buses,
    is refused). `tie_shields`: False draws and tags the shield lines but
    runs no tie pass -- for a caller that routes the shield net afterwards
    (Route Hierarchy's supply pass), which joins the lines as islands of the
    net; "shields" then counts what is tied already, an untied line is no
    problem, and the caller recounts with shield_ties.
    `room`: um reserved across the bundle for meanders, half each side
    (default the bus's own room=, else ROOM_PITCHES x pitch; 0 turns
    matching jogs off; hops reserve none). `guide`: the points
    (dbu) of a path steering the bus; None looks for the path tagged
    "bus:<name>" on the waypoint layer (klayout_autocomplete.bus_guide), []
    means none. A bundle's wide net is routed in a corridor along the guide,
    each station pair along the part of the guide between the points nearest
    its two stations; in hops each net is routed in a corridor along its own
    copy of the guide, offset across by its place in the pattern, so the nets
    keep their order. An untagged path on the waypoint layer is not a bus's
    guide. The guide is the designer's: a re-run, remove or rollback leaves
    it. Work files go under
    `work_dir`."""
    t0 = time.monotonic()
    res = {"status": None, "mode": None, "reason": "", "problems": [], "nets": {},
           "shields": {"lines": 0, "tied": 0, "untied": 0, "cover": None}, "mismatch_um": None,
           "raw_mismatch_um": None, "within_tol": None, "match_note": "", "seconds": 0.0, "log_path": None,
           "segments": [], "order_problems": [], "taps": None, "access": None}
    try:
        _route(res, layout, cell, layers_json, bus_json, router_bin, work_dir, layout_path, trunk_nets, room, guide,
               tie_shields, all_buses)
    except _Stop as s:
        res["status"] = s.status
        res["problems"] += s.problems
        res["log_path"] = s.log_path or res["log_path"]
    finally:
        res["seconds"] = round(time.monotonic() - t0, 3)
    return res


def _route(res, layout, cell, layers_json, bus_json, router_bin, work_dir, layout_path, trunk_nets, room, guide,
           tie_shields=True, all_buses=()):
    with open(layers_json) as f:
        js = json.load(f)
    try:
        bus = kb.from_json(bus_json, js)
    except ValueError as e:
        raise _Stop("refused", str(e))
    res["nets"] = {n: {"status": "not_routed", "length_um": None, "meander_um": 0.0} for n in bus.nets}
    bad = kb.problems(bus, js, all_buses=[bus] + other_buses(all_buses, bus_json, js), trunk_nets=trunk_nets)
    if bad:
        raise _Stop("refused", *bad)
    if room is None:
        room = bus.room
    room = ROOM_PITCHES * kb.pitch(bus) if room is None else max(0.0, float(room))
    tech = ka.load_layers(layers_json)
    if guide is None:
        guide = ka.bus_guide(layout, cell, bus.name)
    saved = _take(layout, cell, bus.name)
    try:
        sts, order = _stations(res, layout, cell, tech, bus)
        if res["mode"] == "hops":
            _hops(res, layout, cell, js, tech, layers_json, bus, sts, order, router_bin, work_dir, layout_path,
                  guide, tie_shields)
        else:
            segments = _bundle(res, layout, cell, js, tech, layers_json, bus, sts, order, router_bin, work_dir,
                               layout_path, room, guide)
            _tap(res, layout, cell, js, tech, layers_json, bus, segments, router_bin, work_dir, layout_path,
                 tie_shields)
            _match(res, layout, cell, js, tech, bus, segments, room)
        _stamp(layout, cell, bus.name, _fingerprint(bus, js, room))
    except BaseException:
        # a refusal, no path -- or anything else (no router, an interrupt): this run's drawing goes, the
        # earlier one comes back
        ks.remove(layout, cell, bus.name)
        _put_back(layout, cell, bus.name, saved)
        res["segments"], res["order_problems"], res["taps"], res["access"] = [], [], None, None
        res["nets"] = {n: {"status": "not_routed", "length_um": None, "meander_um": 0.0} for n in bus.nets}
        raise


def fingerprint(bus_json, js, room=None):
    """A short digest of the bus `bus_json` (its stored JSON form) as it is
    routed against layers.json `js`: klayout_bus.from_json's Bus with its
    defaults filled -- the nets in order, the pattern, width, spacing, layer
    pair (bus_layers), tolerance, shield net and meander room (`room` if
    given, as route_bus takes it, else the bus's own, else ROOM_PITCHES x
    pitch) -- the numbers rounded to the nm. route_bus stores it on the
    drawing (BUS_DEF_PROP); a drawing whose digest differs was routed from
    another definition. ValueError when the bus is no bus."""
    bus = kb.from_json(bus_json, js)
    return _fingerprint(bus, js, room)


def _fingerprint(bus, js, room=None):
    if room is None:
        room = bus.room
    room = ROOM_PITCHES * kb.pitch(bus) if room is None else max(0.0, float(room))
    nm = lambda v: round(float(v) * _NM)
    d = {"nets": list(bus.nets), "pattern": bus.pattern, "width": nm(bus.width), "space": nm(bus.space),
         "layers": list(kb.bus_layers(bus, js)), "tol": nm(bus.tol), "shield": bus.shield, "room": nm(room)}
    return "v1:" + hashlib.sha1(json.dumps(d, sort_keys=True).encode()).hexdigest()[:16]


def drawn_fingerprints(cell, name):
    """The set of BUS_DEF_PROP values (None for a shape without one) on the
    bus `name`'s drawing in `cell`'s own shapes, its guide left out."""
    layout = cell.layout()
    guide = layout.find_layer(*ka.WAYPOINT_LAYER)
    origin = kb.ORIGIN_PREFIX + name
    return {s.property(BUS_DEF_PROP) for li in layout.layer_indexes() if li != guide
            for s in cell.shapes(li).each() if s.property(ka.PROP_ORIGIN) == origin}


def _stamp(layout, cell, name, fp):
    """BUS_DEF_PROP = `fp` on every shape of the bus `name`'s drawing, its guide left out."""
    guide = layout.find_layer(*ka.WAYPOINT_LAYER)
    origin = kb.ORIGIN_PREFIX + name
    for li in layout.layer_indexes():
        if li == guide:
            continue
        for s in cell.shapes(li).each():
            if s.property(ka.PROP_ORIGIN) == origin:
                s.set_property(BUS_DEF_PROP, fp)


def other_buses(all_buses, bus_json, js):
    """The Buses of `all_buses` (stored JSON forms) but `bus_json` itself (by
    identity, else the first equal one); one that is no bus is left out --
    it is refused on its own."""
    rest = list(all_buses)
    for i, d in enumerate(rest):
        if d is bus_json:
            del rest[i]
            break
    else:
        if bus_json in rest:
            rest.remove(bus_json)
    out = []
    for d in rest:
        try:
            out.append(kb.from_json(d, js))
        except ValueError:
            pass
    return out


def shield_ties(layout, cell, layers_json, bus_json):
    """({"lines", "tied", "untied"}, problems) for the shield lines of the bus
    `bus_json` drawn in `cell` (its shield labels, tagged as the bus's) as
    they are now -- for a caller that ran route_bus with tie_shields=False
    and has routed the shield net since."""
    with open(layers_json) as f:
        js = json.load(f)
    bus = kb.from_json(bus_json, js)
    tech = ka.load_layers(layers_json)
    metals, _labels, vias, _d, _w = tech
    metal_of = {}
    for e in js["Abstraction"]:
        if e.get("Stack"):
            continue
        dt = e.get("GdsDatatype") or {}
        for kind in ("Net", "Label"):
            if kind in dt:
                metal_of.setdefault((e["GdsLayerNo"], dt[kind]), e["Layer"])
    origin = kb.ORIGIN_PREFIX + bus.name
    marks = []
    for li in layout.layer_indexes():
        info = layout.get_info(li)
        metal = metal_of.get((info.layer, info.datatype))
        if metal is None:
            continue
        for s in cell.shapes(li).each():
            if s.is_text() and s.text_string == bus.shield and s.property(ka.PROP_ORIGIN) == origin:
                marks.append((metal, s.text.x, s.text.y))
    return _shield_report(layout, cell, tech, bus, marks, ka.conductor_index(layout, cell, metals, vias))


# -- step 1: the earlier drawing -----------------------------------------------------

def _geometry(s):
    if s.is_box():
        return s.box
    if s.is_text():
        return s.text
    if s.is_path():
        return s.path
    return s.polygon


def _take(layout, cell, name):
    """Remove this bus's drawing (klayout_bus_split.remove) and return it,
    [(layer index, geometry, net, fingerprint)], for _put_back."""
    origin = kb.ORIGIN_PREFIX + name
    guide = layout.find_layer(*ka.WAYPOINT_LAYER)
    saved = [(li, _geometry(s), s.property(ka.ROUTE_NET_PROP), s.property(BUS_DEF_PROP))
             for li in layout.layer_indexes() if li != guide
             for s in cell.shapes(li).each() if s.property(ka.PROP_ORIGIN) == origin]
    ks.remove(layout, cell, name)
    return saved


def _put_back(layout, cell, name, saved):
    for li, geo, net, fp in saved:
        sh = cell.shapes(li).insert(geo)
        if net is not None:
            sh.set_property(ka.ROUTE_NET_PROP, net)
        sh.set_property(ka.PROP_ORIGIN, kb.ORIGIN_PREFIX + name)
        if fp is not None:
            sh.set_property(BUS_DEF_PROP, fp)


# -- step 2: the wide net, station pair by station pair --------------------------------

def _centroid(st):
    pts = list(st.values())
    return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)


def _fmt_pt(p):
    return f"({p[0]:.2f}, {p[1]:.2f})"


def _station_pins(layout, cell, tech, bus):
    """{net: [(x, y) um]}: one point per piece of the net (its pins, with any
    wiring already joined to them) -- the centre of the piece's box."""
    metals, labels, vias, _d, _w = tech
    cond = ka.conductor_index(layout, cell, metals, vias)
    dbu = layout.dbu
    pins = {}
    for net in bus.nets:
        pts = []
        for root in sorted(cond.labelled(layout, cell, labels, net)):
            box = db.Box()
            for region in cond.island(root).values():
                box += region.bbox()
            if not box.empty():
                pts.append((box.center().x * dbu, box.center().y * dbu))
        if not pts:
            raise _Stop("refused", f"bus {bus.name}: net {net} has no labelled metal in {cell.name}")
        pins[net] = pts
    return pins


def _station_pieces(layout, cell, tech, bus):
    """{net: {its point (as _station_pins gives it): {metal: Region dbu} of
    that piece}}, as the cell is now."""
    metals, labels, vias, _d, _w = tech
    cond = ka.conductor_index(layout, cell, metals, vias)
    dbu = layout.dbu
    out = {}
    for net in bus.nets:
        out[net] = {}
        for root in sorted(cond.labelled(layout, cell, labels, net)):
            island = cond.island(root)
            box = db.Box()
            for region in island.values():
                box += region.bbox()
            if not box.empty():
                out[net][(box.center().x * dbu, box.center().y * dbu)] = island
    return out


def _gaps(pieces, sts, order, dbu):
    """{net: um, the sum over the chain's station pairs of the least
    Manhattan gap between the net's two pieces} (`pieces`: _station_pieces')."""
    out = {}
    for net, by_point in pieces.items():
        total = 0.0
        for a, b in zip(order, order[1:]):
            boxes = [[p.bbox() for r in (by_point.get(tuple(sts[i][net])) or {}).values()
                      for p in r.each()] for i in (a, b)]
            if not all(boxes):
                total = None
                break
            total += min(max(p.left - q.right, 0, q.left - p.right) + max(p.bottom - q.top, 0, q.bottom - p.top)
                         for p in boxes[0] for q in boxes[1]) * dbu
        if total is not None:
            out[net] = total
    return out


def _stations(res, layout, cell, tech, bus):
    """(the bus's stations, their chain order); the mode and its reason into `res`."""
    try:
        sts = kb.stations(_station_pins(layout, cell, tech, bus))
    except ValueError as e:
        raise _Stop("refused", f"bus {bus.name}: {e}")
    if len(sts) < 2:
        raise _Stop("refused", f"bus {bus.name}: each of its nets is a single piece already; "
                               f"there is nothing to route")
    res["mode"], res["reason"] = kb.choose_mode(bus, sts)
    return sts, kb.chain(sts)


def _bundle(res, layout, cell, js, tech, layers_json, bus, sts, order, router_bin, work_dir, layout_path, room,
            guide=()):
    """Steps 2 and 3 for every station pair, the wide net `room` um wider than
    the lines, along `guide` (dbu points; each pair takes _guide_part of it);
    [(the bus as drawn, its lines, each line's label (metal, x, y dbu), the
    pair's two stations)]."""
    dbu = layout.dbu
    bw = kb.bundle_width(bus, room)
    pts = [p for st in sts for p in st.values()] + [(x * dbu, y * dbu) for x, y in guide]    # the guide too
    grow = MARGIN_UM + bw
    work = db.Box(_to(min(p[0] for p in pts) - grow, dbu), _to(min(p[1] for p in pts) - grow, dbu),
                  _to(max(p[0] for p in pts) + grow, dbu), _to(max(p[1] for p in pts) + grow, dbu))
    segments = []
    for i, (a, b) in enumerate(zip(order, order[1:])):
        wd = os.path.join(work_dir, f"bus_{safe_name(bus.name)}_{i}")
        os.makedirs(wd, exist_ok=True)
        paths, log_path = _wide_route(layout, cell, js, tech, layers_json, bus, sts[a], sts[b], work,
                                      router_bin, wd, layout_path, room,
                                      _guide_part(guide, dbu, _centroid(sts[a]), _centroid(sts[b])))
        res["log_path"] = log_path
        drawn, lines = _split(paths, bus, js, sts[a], sts[b])
        try:
            ks.draw(layout, cell, js, drawn, lines)
        except ValueError as e:
            raise _Stop("refused", str(e), log_path=log_path)
        marks = [_label(layout, cell, js, bus.name, ln) for ln in lines]
        segments.append((drawn, lines, marks, sts[a], sts[b]))
        res["segments"].append({"from": _rounded(_centroid(sts[a])), "to": _rounded(_centroid(sts[b])),
                                "first_net_side": _first_net_side(bus, lines)})
    return segments


def _rounded(p):
    return round(p[0], 3), round(p[1], 3)


def _first_net_side(bus, lines):
    """Which side of the direction of travel (from the segment's first
    station) the bus's first net runs on: "left", "right", or "centre" (the
    middle line). split puts line i at (i - (L - 1) / 2) pitches, left positive."""
    d = [ln.net for ln in lines].index(bus.nets[0]) - (len(lines) - 1) / 2
    return "left" if d > 0 else "right" if d < 0 else "centre"


def _to(v, dbu):
    return int(round(v / dbu))


def safe_name(name):
    """`name` fit for a file name: anything but letters, digits and _.+- as _."""
    return re.sub(r"[^A-Za-z0-9_.+-]+", "_", name)


def _entry(js, name):
    return next(e for e in js["Abstraction"] if e.get("Layer") == name)


def _min_spacing_nm(js, metal):
    e = _entry(js, metal)
    return e.get("MinSpacing") or e["Pitch"] - e["Width"]


def _grid(js):
    """um: layers.json's manufacturing grid (1 nm when it gives none)."""
    return (js.get("ManufacturingGrid") or 1) / _NM


def _free_square(layout, cell, keep, centre, half, work, grid):
    """The square (dbu Box) of half-side `half` whose centre is the point
    nearest `centre` (dbu) on the grid that keeps each metal's spacing from
    its shapes and the device keep-out (`keep`: [((gds, dt), spacing dbu)])
    and lies inside `work`; None when there is none."""
    keepout = ka.device_keepout(layout, cell)
    free = db.Region(work.enlarged(-half, -half))
    for spec, space in keep:
        r = half + space
        free -= (ka.metal_region(layout, cell, spec) + keepout).merged().minkowski_sum(db.Box(-r, -r, r, r))
    best = None
    for p in free.decompose_trapezoids_to_region().each():
        b = p.bbox()
        lo_x, hi_x = -(-b.left // grid) * grid, b.right // grid * grid
        lo_y, hi_y = -(-b.bottom // grid) * grid, b.top // grid * grid
        if lo_x > hi_x or lo_y > hi_y:
            continue
        x = min(max(round(centre[0] / grid) * grid, lo_x), hi_x)
        y = min(max(round(centre[1] / grid) * grid, lo_y), hi_y)
        d = math.hypot(x - centre[0], y - centre[1])
        if best is None or d < best[0]:
            best = (d, x, y)
    if best is None:
        return None
    return db.Box(best[1] - half, best[2] - half, best[1] + half, best[2] + half)


def _joined(rects, squares, js):
    """Whether the routed rects ([(layer, Box)]) join the two squares
    ([(layer, Box)]) into one conductor: metal touching on its layer, a cut
    joining the two metals of its stack."""
    nodes = list(squares) + list(rects)
    parent = list(range(len(nodes)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    stacks = {e["Layer"]: e["Stack"] for e in js["Abstraction"] if e.get("Stack")}
    for i, (la, a) in enumerate(nodes):
        for j in range(i + 1, len(nodes)):
            lb, b = nodes[j]
            joins = (la == lb and la not in stacks) or lb in stacks.get(la, ()) or la in stacks.get(lb, ())
            if joins and a.touches(b):
                parent[find(i)] = find(j)
    return find(0) == find(1)


def _wide_route(layout, cell, js, tech, layers_json, bus, st_a, st_b, work, router_bin, wd, layout_path, room,
                guide=None):
    """Route BUS:<name>, the bundle's width plus `room`, from station a to
    station b, in a corridor along `guide` (um points) if given; (def_net_paths
    of it, less the router's pin fill in the squares, snapped to the grid; its log path). _Stop "no_path" when no
    bundle-wide path joins them."""
    metals, _labels, vias, draw_by_name, widths = tech
    dbu = layout.dbu
    bottom, top = kb.bus_layers(bus, js)
    bw = kb.bundle_width(bus, room)
    half = _to(bw / 2, dbu)
    grid = max(1, _to(_grid(js), dbu))
    # the pins are on the bottom layer, but the router's wide wire covers its pin on the top layer
    # too: a square clear of both (an earlier segment's lines included)
    keep = [(draw_by_name[m], _to(_min_spacing_nm(js, m) / _NM, dbu)) for m in (bottom, top)]
    squares = []
    for st in (st_a, st_b):
        c = _centroid(st)
        sq = _free_square(layout, cell, keep, (_to(c[0], dbu), _to(c[1], dbu)), half, work, grid)
        if sq is None:
            raise _Stop("no_path", f"bus {bus.name}: no room on {bottom}-{top} near the station at {_fmt_pt(c)} "
                                   f"for the bundle ({bw:g} um wide)")
        squares.append(sq)
    net = BUS_NET_PREFIX + bus.name
    area = db.Region(work)
    obstacles = ka.obstacles_for({n: ka.metal_region(layout, cell, spec) for n, spec in metals.items()},
                                 ka.device_keepout(layout, cell), area, [])
    for n in metals:
        if n not in (bottom, top):
            obstacles[n] = area                  # the wide net keeps to its two layers
    obstacles.update(ka.via_obstacles(layout, cell, vias, area))
    rules = {net: {"widths": {m: round(bw * _NM) for m in (bottom, top)},
                   "spaces": {m: _min_spacing_nm(js, m) for m in (bottom, top)}}}
    bbox_um = (work.left * dbu, work.bottom * dbu, work.right * dbu, work.top * dbu)
    placement, ndr, lef = ka.build_router_inputs_multi(
        wd, [(net, [{bottom: db.Region(sq)} for sq in squares], guide)], obstacles, dbu, _UU, bbox_um, widths,
        net_rules=rules)
    run = ka.run_router(router_bin, layers_json, placement, lef, ndr, wd, _UU, net,
                        log_dir=ka.route_log_dir(layout_path), log_tag=f"bus_{bus.name}")
    rc, _log, routed_def, _debug = run
    ends = f"from the station at {_fmt_pt(_centroid(st_a))} to the one at {_fmt_pt(_centroid(st_b))}"
    if rc != 0 or not os.path.exists(routed_def):
        raise _Stop("no_path", f"bus {bus.name}: the router failed (exit {rc}) {ends}", log_path=run.log_path)
    scale = 1.0 / (_UU * dbu)                    # DEF units -> layout dbu
    rects = [(n, db.Box(round(x0 * scale), round(y0 * scale), round(x1 * scale), round(y1 * scale)))
             for n, x0, y0, x1, y1 in ka.def_net_rects(routed_def, net)]
    if not _joined(rects, [(bottom, sq) for sq in squares], js):
        raise _Stop("no_path", f"bus {bus.name}: no path {bw:g} um wide on {bottom}-{top}"
                               f"{' along its guide path' if guide else ''} {ends}",
                    log_path=run.log_path)
    stray = sorted({n for n, _b in rects if n in metals and n not in (bottom, top)})
    if stray:
        raise _Stop("no_path", f"bus {bus.name}: the bundle left its layers {bottom}-{top} for "
                               f"{', '.join(stray)} {ends}", log_path=run.log_path)
    g = _grid(js)
    snap = lambda v: round(round(v / g) * g, 6)
    boxes = [db.DBox(sq.left * dbu, sq.bottom * dbu, sq.right * dbu, sq.top * dbu) for sq in squares]
    inside = lambda p, b: b.left - 1e-6 <= p[0] <= b.right + 1e-6 and b.bottom - 1e-6 <= p[1] <= b.top + 1e-6
    paths = []
    for layer, pts, w in ka.def_net_paths(routed_def, net):
        if layer == bottom and any(all(inside(p, b) for p in pts) for b in boxes):
            continue                             # the router's fill of a pin square
        paths.append((layer, [(snap(x), snap(y)) for x, y in pts], w))
    return paths, run.log_path


def _guide_part(guide, dbu, c_a, c_b):
    """The part of the bus's `guide` (dbu points) between the points nearest
    the two stations' centroids `c_a`, `c_b` (um), from a's to b's, as um
    points; None when there is no guide or both stations are nearest the same
    point. With two stations on a guide that ends at them, all of it; with
    more, each pair takes its own stretch. (A guide that doubles back close to
    itself can have a station nearest its other leg.)"""
    pts = [(x * dbu, y * dbu) for x, y in guide]
    if len(pts) < 2:
        return None
    marks, run = [0.0], 0.0                              # arc length at each vertex
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        run += math.hypot(x1 - x0, y1 - y0)
        marks.append(run)

    def nearest(c):                                      # (arc length, point) of the closest guide point
        best = None
        for i, ((x0, y0), (x1, y1)) in enumerate(zip(pts, pts[1:])):
            dx, dy = x1 - x0, y1 - y0
            n = dx * dx + dy * dy
            t = 0.0 if n == 0 else max(0.0, min(1.0, ((c[0] - x0) * dx + (c[1] - y0) * dy) / n))
            q = (x0 + t * dx, y0 + t * dy)
            d = math.hypot(c[0] - q[0], c[1] - q[1])
            if best is None or d < best[0] - 1e-9:
                best = (d, marks[i] + t * math.sqrt(n), q)
        return best[1], best[2]

    (sa, pa), (sb, pb) = nearest(c_a), nearest(c_b)
    if abs(sa - sb) < 1e-6:
        return None
    inner = [p for p, m in zip(pts, marks) if min(sa, sb) + 1e-9 < m < max(sa, sb) - 1e-9]
    if sa > sb:
        inner.reverse()
    out = []
    for p in [pa] + inner + [pb]:
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > 1e-9:
            out.append(p)
    return out if len(out) >= 2 else None


# -- step 3: split, orient, draw -------------------------------------------------------

def _mirrored(bus):
    return dataclasses.replace(bus, nets=list(reversed(bus.nets)), pattern=bus.pattern[::-1])


def _ends(line):
    return line.segments[0][1][0], line.segments[-1][1][-1]


def _split(paths, bus, js, st_a, st_b):
    """(the bus as split, its lines): the split of `paths` from station a, as
    given or mirrored -- whichever puts the signal lines' ends nearer their
    nets' pins at the two stations. _Stop "refused" with split's reason."""
    best = None
    for b in (bus, _mirrored(bus)):
        try:
            lines = ks.split(paths, b, js, _centroid(st_a))
        except ValueError as e:
            raise _Stop("refused", str(e))
        cost = sum(math.dist(_ends(ln)[0], st_a[ln.net]) + math.dist(_ends(ln)[1], st_b[ln.net])
                   for ln in lines if ln.kind == "S")
        if best is None or cost < best[0] - 1e-9:
            best = (cost, b, lines)
    _cost, b, lines = best
    for ln in lines:
        _trim_ends(ln, js, b.width)
    return b, lines


def _trim_ends(line, js, w):
    """Drop an end segment of `line` (with the vias at its joint) while its
    metal -- its legs, w wide, and half a width into the joint -- is under its
    layer's MinArea: a stub before the first turn would be a tiny island of
    that metal. A one-segment line is kept whole."""
    areas = {e["Layer"]: e["MinArea"] / (_NM * _NM) for e in js["Abstraction"] if e.get("MinArea")}
    for end in (0, -1):
        while len(line.segments) > 1:
            metal, pts = line.segments[end]
            run = sum(abs(q[0] - p[0]) + abs(q[1] - p[1]) for p, q in zip(pts, pts[1:]))
            if (run + w / 2) * w >= areas.get(metal, 0) - 1e-12:
                break
            joint = pts[-1] if end == 0 else pts[0]
            del line.segments[end]
            if line.vias:
                near = min(math.dist(v[1:], joint) for v in line.vias)
                line.vias = [v for v in line.vias if math.dist(v[1:], joint) > near + 1e-6]


def _label(layout, cell, js, name, line):
    """A text of the line's net at the middle of its longest leg, on that
    metal's Net datatype (else its Label datatype), tagged as the bus's; its
    (metal, x, y) in dbu."""
    legs = [(m, a, b) for m, pts in line.segments for a, b in zip(pts, pts[1:])]
    metal, a, b = max(legs, key=lambda leg: abs(leg[2][0] - leg[1][0]) + abs(leg[2][1] - leg[1][1]))
    e = _entry(js, metal)
    dt = e.get("GdsDatatype") or {}
    kind = dt.get("Net", dt.get("Label"))
    if kind is None:
        raise _Stop("refused", f"bus {name}: layers.json gives {metal} no Net or Label datatype to name a line")
    dbu = layout.dbu
    sh = cell.shapes(layout.layer(e["GdsLayerNo"], kind)).insert(
        db.Text(line.net, db.Trans(_to((a[0] + b[0]) / 2, dbu), _to((a[1] + b[1]) / 2, dbu))))
    sh.set_property(ka.ROUTE_NET_PROP, line.net)
    sh.set_property(ka.PROP_ORIGIN, kb.ORIGIN_PREFIX + name)
    return metal, sh.text.x, sh.text.y


# -- step 4: taps and shield ties, then the result --------------------------------------

def _untagged(layout, cell, names):
    """Counter of the cell's shapes of the nets `names` that carry no origin."""
    out = collections.Counter()
    for li in layout.layer_indexes():
        for s in cell.shapes(li).each():
            if s.property(ka.PROP_ORIGIN) is None and s.property(ka.ROUTE_NET_PROP) in names:
                out[(li, s.to_s())] += 1
    return out


def _new_shapes(layout, cell, names, before):
    """The shapes of the nets `names` with no origin that are not in
    `before` (_untagged's Counter, taken earlier): [(layer index, Shape)]."""
    left = collections.Counter(before)
    new = []
    for li in layout.layer_indexes():
        for s in cell.shapes(li).each():
            if s.property(ka.PROP_ORIGIN) is None and s.property(ka.ROUTE_NET_PROP) in names:
                key = (li, s.to_s())
                if left[key]:
                    left[key] -= 1
                else:
                    new.append((li, s))
    return new


def _tag(shapes, name):
    for _li, s in shapes:
        s.set_property(ka.PROP_ORIGIN, kb.ORIGIN_PREFIX + name)


def _shield_roots(layout, cell, labels, cond, shield, ours):
    """The conductor roots of every label of `shield` in the cell's hierarchy
    except the bus's own (`ours`: {(metal, x, y)})."""
    out = set()
    for metal, specs in labels.items():
        for spec in specs:
            for text, x, y in ka.all_label_hits(layout, cell, spec):
                if text == shield and (metal, x, y) not in ours:
                    out.update(cond.at(x, y, metal) or cond.at(x, y)[:1])
    return out


def _pass(layout, cell, tech, layers_json, bus, names, router_bin, wd, layout_path, net_rules=None,
          routing_order=None, net_corridors=None, corridor_pitch=None, guide_weight=None, router_args=()):
    """One complete_nets_on_layout pass on the nets `names` (its result, with
    "added": a Counter of (layer index, Shape.to_s()) of the shapes it drew,
    as tagged -- _rip takes them out again). Every
    shape it adds is tagged as the bus's -- the shield net's too: the pass
    completes the whole shield net, and wiring of it left untagged would stay
    behind after a remove and steer the next run of the bus round it. The
    shapes there before (_untagged) are not touched. `router_args`: extra
    router arguments (HOP_TIE_ROUTER_ARGS for the hops' tie pass)."""
    before = _untagged(layout, cell, names)
    os.makedirs(wd, exist_ok=True)
    try:
        out = ka.complete_nets_on_layout(layout, cell, layers_json, names, router_bin, wd, show_corridor=False,
                                         waypoints_layer_spec=None, layout_path=layout_path, net_rules=net_rules,
                                         routing_order=routing_order, net_corridors=net_corridors,
                                         corridor_pitch=corridor_pitch, corridor_guide_weight=guide_weight,
                                         router_args=router_args)
    except BaseException:
        _tag(_new_shapes(layout, cell, names, before), bus.name)    # all of this run's: the rollback takes them
        raise
    new = _new_shapes(layout, cell, names, before)
    _tag(new, bus.name)
    out["added"] = collections.Counter((li, sh.to_s()) for li, sh in new)
    return out


def _rip(layout, cell, added, nets):
    """Erase the shapes of `nets` among `added` (_pass's, or several passes'
    summed) from the cell; [(layer index, geometry as drawn (_geometry: a box
    stays a box), {property: value})] of them, for _put_back_net -- which
    draws them back as they were, so a later _rip of the same `added` finds
    them again (their Shape.to_s() is the key)."""
    left = collections.Counter(added)
    taken = []
    for li in layout.layer_indexes():
        doomed = []
        for sh in cell.shapes(li).each():
            key = (li, sh.to_s())
            if left[key] and sh.property(ka.ROUTE_NET_PROP) in nets:
                left[key] -= 1
                doomed.append(sh)
        for sh in doomed:
            taken.append((li, _geometry(sh), {k: sh.property(k) for k in (ka.ROUTE_NET_PROP, ka.PROP_ORIGIN)}))
            cell.shapes(li).erase(sh)
    return taken


def _put_back_net(layout, cell, js, tech, net, taken, check=True):
    """Draw `net`'s shapes of `taken` (_rip's) again. `check`: only when none
    of them touches or comes within its layer's spacing (MinSpacing; a cut's
    SpaceX/SpaceY) of another net's metal or cut -- a pass routed since may
    have used the room. Whether they were drawn."""
    mine = [(li, p, props) for li, p, props in taken if props.get(ka.ROUTE_NET_PROP) == net]
    if not mine:
        return False
    if check:
        metals, labels, vias, _d, _w = tech
        islands, _all = ka.net_islands(layout, cell, metals, labels, vias, net)
        own = {}
        for isl in islands:
            for m, r in isl.items():
                own.setdefault(m, db.Region()).insert(r)
        entry = {(e["GdsLayerNo"], (e.get("GdsDatatype") or {}).get("Draw", 0)): e for e in js["Abstraction"]}
        dbu = layout.dbu
        for li in {li for li, _p, _pr in mine}:
            info = layout.get_info(li)
            e = entry.get((info.layer, info.datatype))
            if e is None:
                continue
            r = db.Region()
            for l2, g, _pr in mine:
                if l2 == li and not isinstance(g, db.Text):
                    r.insert(g)
            if e.get("Stack"):
                sp = max(e.get("SpaceX") or 0, e.get("SpaceY") or 0)
                other = db.Region([sh.polygon for sh in cell.shapes(li).each()
                                   if not sh.is_text() and sh.property(ka.ROUTE_NET_PROP) != net])
            else:
                sp = e.get("MinSpacing") or 0
                other = ka.metal_region(layout, cell, (info.layer, info.datatype)) - own.get(e["Layer"], db.Region())
            sp = _to(sp / _NM, dbu)
            if not (r & other).is_empty() or (sp and r.separation_check(other, sp).count()):
                return False
    for li, p, props in mine:
        sh = cell.shapes(li).insert(p)
        for k, v in props.items():
            if v is not None:
                sh.set_property(k, v)
    return True


def _shield_report(layout, cell, tech, bus, marks, cond):
    """({"lines", "tied", "untied"}, problems) of the shield lines labelled at
    `marks`: a line is tied when its conductor holds a shield label the bus did not draw."""
    _metals, labels, _vias, _d, _w = tech
    real = _shield_roots(layout, cell, labels, cond, bus.shield, set(marks))
    ours = [(set(cond.at(x, y, metal) or cond.at(x, y)[:1]), x, y) for metal, x, y in marks]
    tied = sum(1 for roots, _x, _y in ours if roots & real)
    loose = [_fmt_pt((x * layout.dbu, y * layout.dbu)) for roots, x, y in ours if not roots & real]
    problems = []
    if not real and ours:
        problems.append(f"bus {bus.name}: the shield net {bus.shield} has no metal of its own in {cell.name}; "
                        f"its {len(ours)} shield lines are not tied")
    elif loose:
        problems.append(f"bus {bus.name}: {len(loose)} of {len(ours)} shield lines are not tied to "
                        f"{bus.shield}: the ones through {', '.join(loose)}")
    return {"lines": len(ours), "tied": tied, "untied": len(ours) - tied}, problems


def _tap(res, layout, cell, js, tech, layers_json, bus, segments, router_bin, work_dir, layout_path,
         tie_shields=True):
    """Step 4 in a bundle: the taps drawn where they can be (klayout_bus_tap.draw_taps),
    the rest and the shield ties routed in one pass. A drawn tap checks only its own
    clearance, so it can take the room another net's tap needs (bus8 none, room 0: one
    net's drawn tap over another's pin, which the pass then leaves open): when a bus net
    is left in pieces, the drawn taps and that pass's wiring are taken back and every
    tap is routed instead, as before taps were drawn; the result leaving fewer nets in
    pieces is kept (the drawn one on a tie)."""
    metals, labels, vias, _d, _w = tech
    origin = kb.ORIGIN_PREFIX + bus.name
    ties = [bus.shield] if tie_shields and "G" in bus.pattern else []
    marks = [m for _b, lines, mk, _sa, _sb in segments for ln, m in zip(lines, mk) if ln.kind == "G"]

    def ours():
        return collections.Counter((li, sh.to_s()) for li in layout.layer_indexes()
                                   for sh in cell.shapes(li).each() if sh.property(ka.PROP_ORIGIN) == origin)

    def since(before):
        """Take out the bus's shapes drawn since `before` (ours()): [(layer index, geometry, {property: value})]."""
        left = collections.Counter(before)
        taken = []
        for li in layout.layer_indexes():
            doomed = []
            for sh in cell.shapes(li).each():
                if sh.property(ka.PROP_ORIGIN) != origin:
                    continue
                key = (li, sh.to_s())
                if left[key]:
                    left[key] -= 1
                else:
                    doomed.append(sh)
            for sh in doomed:
                taken.append((li, _geometry(sh), {k: sh.property(k) for k in (ka.ROUTE_NET_PROP, ka.PROP_ORIGIN)}))
                cell.shapes(li).erase(sh)
        return taken

    def run(names, sub):
        if not names:                                     # every tap drawn and no ties: no router pass at all
            return []
        out = _pass(layout, cell, tech, layers_json, bus, names, router_bin,
                    os.path.join(work_dir, f"bus_{safe_name(bus.name)}_{sub}"), layout_path)
        res["log_path"] = out.get("log_path") or res["log_path"]
        if any((out.get(n) or {}).get("status") == "route_failed" for n in names):
            return [f"bus {bus.name}: the tap and shield-tie pass failed; see {out.get('log_path')}"]
        return []

    def pieces():
        cond = ka.conductor_index(layout, cell, metals, vias)
        return {net: len(cond.labelled(layout, cell, labels, net)) for net in bus.nets}

    before = ours()
    drawn, left = kt.draw_taps(layout, cell, js, tech, bus, segments)
    res["taps"] = {"drawn": drawn, "routed": len(left)}
    undrawn = {net for net, _p in left}
    problems = run([n for n in bus.nets if n in undrawn] + ties, "taps")
    count = pieces()
    broken = [n for n, k in count.items() if k != 1]
    if broken and drawn:
        kept = since(before)                              # the drawn taps and the pass's wiring
        problems2 = run(list(bus.nets) + ties, "taps_routed")
        count2 = pieces()
        if sum(k != 1 for k in count2.values()) < len(broken):
            res["taps"] = {"drawn": 0, "routed": drawn + len(left),
                           "note": f"the drawn taps left {', '.join(broken)} in pieces: every tap routed instead"}
            problems, count = problems2, count2
        else:
            since(before)
            for li, geo, props in kept:
                sh = cell.shapes(li).insert(geo)
                for k, v in props.items():
                    if v is not None:
                        sh.set_property(k, v)

    cond = ka.conductor_index(layout, cell, metals, vias)
    for net in bus.nets:
        res["nets"][net]["status"] = "routed" if count[net] == 1 else "tap_failed"
        if count[net] != 1:
            problems.append(f"bus {bus.name}: net {net}: a tap failed, {count[net]} pieces are left "
                            f"(its line or a pin is not reached)")

    counts, short = _shield_report(layout, cell, tech, bus, marks, cond)
    res["shields"] = dict(counts, cover=1.0)              # the split draws every planned line whole
    problems += short if tie_shields else []
    problems += _small_pieces(layout, cell, js, bus.name)
    res["problems"] += problems
    res["status"] = "partial" if problems else "routed"


def _small_pieces(layout, cell, js, name):
    """A message for every piece of metal (all nets merged, per layer) that
    holds a shape of the bus's drawing and is under its layer's MinArea."""
    origin = kb.ORIGIN_PREFIX + name
    dbu = layout.dbu
    out = []
    for e in js["Abstraction"]:
        if not e.get("MinArea") or e.get("Stack"):
            continue
        spec = (e["GdsLayerNo"], (e.get("GdsDatatype") or {}).get("Draw", 0))
        li = layout.find_layer(*spec)
        if li is None:
            continue
        ours = db.Region()
        for s in cell.shapes(li).each():
            if s.property(ka.PROP_ORIGIN) == origin and not s.is_text():
                ours.insert(s.polygon)
        if ours.is_empty():
            continue
        least = e["MinArea"] / (_NM * _NM) / (dbu * dbu)
        for p in ka.metal_region(layout, cell, spec).merged().interacting(ours).each():
            if p.area() < least:
                c = p.bbox().center()
                out.append(f"bus {name}: a {e['Layer']} piece at {_fmt_pt((c.x * dbu, c.y * dbu))} is "
                           f"{p.area() * dbu * dbu:.3f} um2, under the minimum area "
                           f"{e['MinArea'] / (_NM * _NM):g} um2")
    return out


# -- step 5: length matching -------------------------------------------------------------

def _measure(layout, cell, js, nets, chain, pieces=None):
    """Per pair of consecutive stations of `chain` (every station, in chain
    order), {net: um pin to pin, None when no wiring joins its pins} for each
    of `nets`; `pieces`: _station_pieces' (klayout_bus_split.net_length)."""
    out = []
    for st_a, st_b in zip(chain, chain[1:]):
        lens = {}
        for net in nets:
            try:
                lens[net] = ks.net_length(layout, cell, js, net, st_a[net], st_b[net],
                                          stations=[st[net] for st in chain], pieces=(pieces or {}).get(net))
            except ValueError:
                lens[net] = None
        out.append(lens)
    return out


def _spread(lens):
    v = [x for x in lens.values() if x is not None]
    return max(v) - min(v) if v else 0.0


def _plan(sig, need):
    """[(line index, side, um)]: groups of teeth, each from one signal line to
    the edge on `side` (+1: the left of travel, the higher line indices) and
    adding what that line still lacks after the groups before it. `need`:
    {line index: um short of the longest}. The lines on each side of the
    longest one go toward their own edge, nearest first: a group lengthens
    every line between its first and the edge, so a line farther out that
    needs less than one nearer in is overshot."""
    pivot = min(sig, key=lambda i: (need[i], i))
    out = []
    for side in (1, -1):
        level = 0.0
        for i in sorted((i for i in sig if side * (i - pivot) > 0), key=lambda i: side * i):
            if need[i] > level + 1e-6:
                out.append((i, side, need[i] - level))
                level = need[i]
    return out


def _intersect(a, b):
    out = []
    for lo, hi in a:
        for lo2, hi2 in b:
            if min(hi, hi2) > max(lo, lo2):
                out.append((max(lo, lo2), min(hi, hi2)))
    return sorted(out)


def _subtract(a, cuts):
    for c0, c1 in cuts:
        a = [piece for lo, hi in a for piece in ((lo, min(hi, c0)), (max(lo, c1), hi)) if piece[1] > piece[0]]
    return sorted(a)


def _metal_near(layout, cell, js, metal, box):
    """Region of `metal` in `cell` and below, the shapes touching `box` (dbu)."""
    e = _entry(js, metal)
    li = layout.find_layer(e["GdsLayerNo"], (e.get("GdsDatatype") or {}).get("Draw", 0))
    if li is None:
        return db.Region()
    return db.Region(db.RecursiveShapeIterator(layout, cell, li, box, True))


def _lines_region(js, bus, lines, dbu):
    """{metal: Region} of all `lines` as drawn."""
    out = collections.defaultdict(db.Region)
    for ln in lines:
        for m, r in ks._region(ln, js, bus.width, dbu)[0].items():
            out[m] += r
    return out


def _group_room(layout, cell, js, bus, lines, members, delta, side, half, reach):
    """Where the cores of members[0]'s teeth may go (tooth_room's form): its
    own tooth_room, within each follower's (shifted by its delta), less where
    the group's teeth -- the followers' nested round them, up to `half` high
    -- would come within MinSpacing of metal not of the segment's lines."""
    dbu = layout.dbu
    rooms = {i: ks.tooth_room(lines[i], js, bus) for i in members}
    own = _lines_region(js, bus, lines, dbu)
    foreign = {}
    out = {}
    w = bus.width
    for (u, c), spans in rooms[members[0]].items():
        for lo, hi, m in spans:
            ivs = [(lo, hi)]
            for i in members[1:]:
                fol = rooms[i].get((u, round(c + side * delta[i], 6)), ())
                ivs = _intersect(ivs, [(a + delta[i], z - delta[i]) for a, z, mm in fol if mm == m])
            sp = ks._min_spacing(js, m)
            grow = sp + reach + w / 2                     # from a core to the outermost nest's metal, + spacing
            if m not in foreign:
                reach_dbu = _to(reach + half + w + sp, dbu)
                foreign[m] = (_metal_near(layout, cell, js, m, own[m].bbox().enlarged(reach_dbu, reach_dbu))
                              - own[m]).merged()
            across = sorted((c - side * (w / 2 + sp), c + side * (reach + half + w / 2 + sp)))
            corners = [ks._at(u, t, a) for t in (lo - grow, hi + grow) for a in across]
            band = db.Box(_to(min(x for x, _y in corners), dbu), _to(min(y for _x, y in corners), dbu),
                          _to(max(x for x, _y in corners), dbu), _to(max(y for _x, y in corners), dbu))
            busy = []
            for poly in (foreign[m] & db.Region(band)).each():
                bb = poly.bbox()
                along = [ks._dot((x * dbu, y * dbu), u) for x in (bb.left, bb.right) for y in (bb.bottom, bb.top)]
                busy.append((min(along) - grow, max(along) + grow))
            out.setdefault((u, c), []).extend((a, z, m) for a, z in _subtract(ivs, busy))
    return out


def _breaks(layout, cell, js, bus, lines, new):
    """Why the meandered lines `new` ({line index: Line}) cannot replace
    theirs, or None: a line too near another or itself (klayout_bus_split.check),
    a tooth within MinSpacing of other metal, or a tooth taking a line's track
    from under other metal or a cut joined to it (a tap)."""
    dbu = layout.dbu
    try:
        ks.check(js, bus, [new.get(i, ln) for i, ln in enumerate(lines)], dbu)
    except ValueError as e:
        return str(e)
    own = _lines_region(js, bus, lines, dbu)
    own_cuts = collections.defaultdict(db.Region)        # the lines' own vias
    for ln in lines:
        for name, box in ks._region(ln, js, bus.width, dbu)[1]:
            own_cuts[name].insert(box)
    after = {i: ks._region(ln, js, bus.width, dbu)[0] for i, ln in new.items()}
    foreign = {}
    for m in {m for regs in after.values() for m in regs}:
        sp = _to(ks._min_spacing(js, m), dbu)
        box = own[m].bbox()
        for regs in after.values():
            box += regs.get(m, db.Region()).bbox()
        foreign[m] = (_metal_near(layout, cell, js, m, box.enlarged(2 * sp, 2 * sp)) - own[m]).merged()
    for i, ln in new.items():
        was, now = ks._region(lines[i], js, bus.width, dbu)[0], after[i]
        for m in now:
            sp = _to(ks._min_spacing(js, m), dbu)
            added, removed = now[m] - was.get(m, db.Region()), was.get(m, db.Region()) - now[m]
            bad = (added & foreign[m]) + added.separation_check(foreign[m], sp).polygons() \
                + (removed.sized(1) & foreign[m])
            for v in js["Abstraction"]:                   # a cut landing on the track it takes
                if m in (v.get("Stack") or []) and len(v["Stack"]) == 2 and not removed.is_empty():
                    cuts = _metal_near(layout, cell, js, v["Layer"], removed.bbox().enlarged(1, 1))
                    bad += removed.sized(1) & (cuts - own_cuts[v["Layer"]])
            if not bad.is_empty():
                c = bad.bbox().center()
                return (f"bus {bus.name}: a tooth on {ln.net} would come within {sp * dbu:g} um of other {m} "
                        f"metal near {_fmt_pt((c.x * dbu, c.y * dbu))}")
    return None


def _move_label(layout, cell, js, name, line, mark):
    """Keep the line's label (_label's text, at `mark` (metal, x, y dbu)) on
    its metal: when a tooth took the track from under it, move it to the
    nearest point of the line's centerline on that metal. Its mark, as now."""
    metal, x, y = mark
    dbu = layout.dbu
    p = (x * dbu, y * dbu)
    best = None
    for m, pts in line.segments:
        if m != metal:
            continue
        for a, b in zip(pts, pts[1:]):
            q = (min(max(p[0], min(a[0], b[0])), max(a[0], b[0])), min(max(p[1], min(a[1], b[1])), max(a[1], b[1])))
            if best is None or math.dist(p, q) < math.dist(p, best):
                best = q
    if best is None or math.dist(p, best) < dbu / 2:
        return mark
    e = _entry(js, metal)
    dt = e.get("GdsDatatype") or {}
    shapes = cell.shapes(layout.layer(e["GdsLayerNo"], dt.get("Net", dt.get("Label"))))
    for s in shapes.each():
        if (s.is_text() and s.text_string == line.net and (s.text.x, s.text.y) == (x, y)
                and s.property(ka.PROP_ORIGIN) == kb.ORIGIN_PREFIX + name):
            s.text = db.Text(line.net, db.Trans(_to(best[0], dbu), _to(best[1], dbu)))
            return metal, s.text.x, s.text.y
    return mark


def _put_label(layout, cell, js, name, net, mark, to):
    """Move the line's label (the bus's text of `net` at `mark` (metal, x, y
    dbu)) to the point of `to` (the same metal): the inverse of _move_label,
    for a line given back its earlier track. Its mark, as now."""
    metal, x, y = mark
    e = _entry(js, metal)
    dt = e.get("GdsDatatype") or {}
    li = layout.find_layer(e["GdsLayerNo"], dt.get("Net", dt.get("Label")))
    origin = kb.ORIGIN_PREFIX + name
    for s in (cell.shapes(li).each() if li is not None else ()):
        if (s.is_text() and s.text_string == net and (s.text.x, s.text.y) == (x, y)
                and s.property(ka.PROP_ORIGIN) == origin):
            s.text = db.Text(net, db.Trans(to[1], to[2]))
            return to
    return mark


def _meander(layout, cell, js, seg, lens, half):
    """Teeth on the segment `seg`'s shorter lines (step 5); the number added
    and notes on what could not be done. `lens`: its signal nets' lengths;
    `half`: the room on each side of the bundle."""
    bus, lines, marks, st_a, st_b = seg
    n, p = len(lines), kb.pitch(bus)
    d = [(i - (n - 1) / 2) * p for i in range(n)]
    sig = [i for i, ln in enumerate(lines) if ln.kind == "S" and lens.get(ln.net) is not None]
    if len(sig) < 2:
        return 0, []
    longest = max(lens[lines[i].net] for i in sig)
    where = f"between the stations at {_fmt_pt(_centroid(st_a))} and {_fmt_pt(_centroid(st_b))}"
    plan = _plan(sig, {i: longest - lens[lines[i].net] for i in sig})
    if plan and half < bus.width:
        short = ", ".join(f"{lines[i].net} {longest - lens[lines[i].net]:.3f}" for i in sig
                          if longest - lens[lines[i].net] > 1e-6)
        return 0, [f"no room for teeth {where} (short, um: {short}): the meander room is {2 * half:g} um, "
                   f"{half:g} um a side, under the line width {bus.width:g} um"]
    added, notes = 0, []
    for j, side, amount in plan:
        members = list(range(j, n)) if side > 0 else list(range(j, -1, -1))
        delta = {i: round(side * (d[i] - d[j]), 6) for i in members}
        reach = max(delta.values())
        allowed = _group_room(layout, cell, js, bus, lines, members, delta, side, half, reach)
        lead = ks.meander(lines[j], amount, half, bus, js, side=side, reach=reach, allowed=allowed)
        if lead is None:
            notes.append(f"no room to lengthen {lines[j].net} by {amount:.3f} um {where}: its straight stretches "
                         f"have no room left for the teeth (corners, taps or other metal)")
            continue
        teeth = lead.jogs[len(lines[j].jogs):]
        if not teeth:
            continue
        try:
            new = {i: lead if i == j else ks.follow(lines[i], teeth, delta[i]) for i in members}
        except ValueError as e:
            new, why = None, str(e)
        else:
            why = _breaks(layout, cell, js, bus, lines, new)
        if why:
            notes.append(f"no room to lengthen {lines[j].net} by {amount:.3f} um {where}: {why}")
            continue
        for i in members:
            ks.redraw(layout, cell, js, bus, lines[i], new[i])
            lines[i] = new[i]
            marks[i] = _move_label(layout, cell, js, bus.name, lines[i], marks[i])
        added += len(teeth)
    return added, notes


def _match(res, layout, cell, js, tech, bus, segments, room):
    """Step 5: measure, meander the station pairs over the tolerance, measure
    again; the lengths, mismatches, within_tol and match_note into `res`. A
    station pair whose spread the teeth made worse (a plan that overshoots)
    gets its un-meandered lines and labels back, and match_note says so:
    matching never raises the mismatch. A net the teeth left in more pieces
    than before becomes tap_failed."""
    chain = [segments[0][3]] + [seg[4] for seg in segments]
    raw = _measure(layout, cell, js, bus.nets, chain)
    res["raw_mismatch_um"] = round(max(_spread(lens) for lens in raw), 3)
    saved = [(list(seg[1]), list(seg[2])) for seg in segments]       # meander and follow return copies
    added, notes, teeth = 0, [], [0] * len(segments)
    for k, (seg, lens) in enumerate(zip(segments, raw)):
        if _spread(lens) > bus.tol + 1e-9:
            teeth[k], why = _meander(layout, cell, js, seg, lens, room / 2)
            added += teeth[k]
            notes += why
    after = _measure(layout, cell, js, bus.nets, chain) if added else raw
    worse = [k for k in range(len(segments)) if teeth[k] and _spread(after[k]) > _spread(raw[k]) + 1e-9]
    for k in worse:
        seg_bus, lines, marks, st_a, st_b = segments[k]
        was_lines, was_marks = saved[k]
        for i, (now, was) in enumerate(zip(lines, was_lines)):
            if now is not was:
                ks.redraw(layout, cell, js, seg_bus, now, was)
                lines[i] = was
            if marks[i] != was_marks[i]:
                marks[i] = _put_label(layout, cell, js, bus.name, now.net, marks[i], was_marks[i])
        added -= teeth[k]
        notes.append(f"matching made it worse; kept as routed between the stations at "
                     f"{_fmt_pt(_centroid(st_a))} and {_fmt_pt(_centroid(st_b))} (the teeth took "
                     f"{_spread(raw[k]):.3f} um to {_spread(after[k]):.3f} um)")
    if worse:
        after = _measure(layout, cell, js, bus.nets, chain)
    if added or worse:                                             # _breaks should make this impossible: say so if not
        metals, labels, vias, _d, _w = tech
        cond = ka.conductor_index(layout, cell, metals, vias)
        for net in bus.nets:
            pieces = len(cond.labelled(layout, cell, labels, net))
            if res["nets"][net]["status"] == "routed" and pieces != 1:
                res["nets"][net]["status"] = "tap_failed"
                res["problems"].append(f"bus {bus.name}: net {net}: the meander left {pieces} pieces")
                res["status"] = "partial"
    for net in bus.nets:
        res["nets"][net]["meander_um"] = round(float(sum(2 * jog[4] for _b, lines, *_r in segments for ln in lines
                                                         if ln.net == net and ln.kind == "S" for jog in ln.jogs)), 3)
    _settle(res, bus, after, notes, added)


def _settle(res, bus, after, notes, added=0):
    """The nets' lengths, mismatch_um, within_tol and match_note into `res`
    from `after` (_measure's, as the bus is now): `added` teeth were drawn,
    `notes` say why the tolerance could not be met."""
    missing = sorted({n for lens in after for n, v in lens.items() if v is None})
    for net in bus.nets:
        got = [lens[net] for lens in after if lens.get(net) is not None]
        res["nets"][net]["length_um"] = round(sum(got), 3) if got and net not in missing else None
    worst = max(_spread(lens) for lens in after)
    res["mismatch_um"] = round(worst, 3)
    res["within_tol"] = worst <= bus.tol + 1e-9 and not missing
    if missing:
        notes.append(f"not measured: {', '.join(missing)} (no wiring joins the pins)")
    if res["within_tol"]:
        res["match_note"] = (f"within {bus.tol:g} um after {added} teeth" if added
                             else f"within {bus.tol:g} um as routed")
    else:
        res["match_note"] = (f"mismatch {worst:.3f} um, over the tolerance {bus.tol:g} um: "
                             + ("; ".join(notes) or "the teeth fell short"))


# -- parallel hops -------------------------------------------------------------------------

def _shielded(bus):
    """{net: (whether the pattern puts a G just before it, just after it)}."""
    out, nets, pat = {}, iter(bus.nets), bus.pattern
    for i, c in enumerate(pat):
        if c == "S":
            out[next(nets)] = (i > 0 and pat[i - 1] == "G", i + 1 < len(pat) and pat[i + 1] == "G")
    return out


def _across(st_a, st_b):
    """The unit vector to the left of travel from station a's centroid to station b's."""
    (ax, ay), (bx, by) = _centroid(st_a), _centroid(st_b)
    d = math.hypot(bx - ax, by - ay)
    return (0.0, 1.0) if d < 1e-9 else (-(by - ay) / d, (bx - ax) / d)


def _side(st, x, y, n):
    """+1 when net y's pin of station `st` lies on the `n` side of net x's, -1 the other, 0 neither."""
    v = (st[y][0] - st[x][0]) * n[0] + (st[y][1] - st[x][1]) * n[1]
    return 0 if abs(v) < 1e-6 else (1 if v > 0 else -1)


def _sense(bus, st_a, st_b, n):
    """+1 when the bus's later nets lie on the left of travel from a to b
    (`n`, _across) -- its last net's pins left of its first net's, summed
    over the two stations -- else -1."""
    first, last = bus.nets[0], bus.nets[-1]
    v = sum((st[last][0] - st[first][0]) * n[0] + (st[last][1] - st[first][1]) * n[1] for st in (st_a, st_b))
    return -1 if v < 0 else 1


def _hops(res, layout, cell, js, tech, layers_json, bus, sts, order, router_bin, work_dir, layout_path,
          guide=(), tie_shields=True):
    """Parallel hops: the runs (each net in a corridor along its copy of
    `guide`, if any: _hop_corridors), the
    order check, the shield lines, the tie pass, then the lengths (see the
    module docstring)."""
    pairs = list(zip(order, order[1:]))
    sense = {}
    for a, b in pairs:
        n = _across(sts[a], sts[b])
        sense[(a, b)] = (n, _sense(bus, sts[a], sts[b], n))
        res["segments"].append({"from": _rounded(_centroid(sts[a])), "to": _rounded(_centroid(sts[b])),
                                "first_net_side": "centre" if len(bus.nets) == 1
                                else "right" if sense[(a, b)][1] > 0 else "left"})
    corridors = _hop_corridors(bus, guide, layout.dbu, sts, order, sense[pairs[0]][1])
    pieces = _station_pieces(layout, cell, tech, bus)        # before the stacks and runs join them
    ends = [(net, sts[i][net], sts[j][net]) for a, b in pairs for i, j in ((a, b), (b, a)) for net in bus.nets]
    drawn, wanted, pin_metals = kt.draw_access(layout, cell, js, tech, bus, ends, ACCESS_PITCHES * kb.pitch(bus))
    res["access"] = {"drawn": len(drawn), "wanted": wanted,
                     "at": [{"net": n, "metal": m, "xy": _rounded(p)} for n, m, p in drawn]}
    defs = _hop_runs(res, layout, cell, js, tech, layers_json, bus, router_bin, work_dir, layout_path, corridors,
                     _gaps(pieces, sts, order, layout.dbu), pin_metals)
    res["order_problems"] = _order_problems(bus, sts, pairs, sense, defs)
    marks, plan, problems = _hop_shields(layout, cell, js, bus, sts, order, sense, defs)
    dropped = 0
    if marks and tie_shields:
        doomed = _unreachable(layout, cell, js, tech, layers_json, bus, marks, router_bin, work_dir)
        if doomed:
            marks, dropped = _drop_untied(layout, cell, js, tech, bus, marks, plan, doomed=doomed)
    if marks and tie_shields:
        ties = _pass(layout, cell, tech, layers_json, bus, [bus.shield], router_bin,
                     os.path.join(work_dir, f"bus_{safe_name(bus.name)}_ties"), layout_path,
                     router_args=HOP_TIE_ROUTER_ARGS)
        res["log_path"] = ties.get("log_path") or res["log_path"]
        if (ties.get(bus.shield) or {}).get("status") == "route_failed":
            problems.append(f"bus {bus.name}: the shield-tie pass failed; see {ties.get('log_path')}")
        marks, untied = _drop_untied(layout, cell, js, tech, bus, marks, plan)
        dropped += untied
        _close_shield_gaps(layout, cell, tech, layers_json, bus)
    metals, _labels, vias, _d, _w = tech
    counts, short = _shield_report(layout, cell, tech, bus, marks, ka.conductor_index(layout, cell, metals, vias))
    cover, by_net = plan.cover()
    res["shields"] = dict(counts, cover=cover, cover_by_net=by_net, dropped=dropped, fragments=plan.fragments)
    res["problems"] += problems + (short if tie_shields else []) + _small_pieces(layout, cell, js, bus.name)
    res["status"] = "partial" if res["problems"] else "routed"

    after = _measure(layout, cell, js, bus.nets, [sts[i] for i in order], pieces)
    res["raw_mismatch_um"] = round(max(_spread(lens) for lens in after), 3)
    notes = []
    if any(_spread(lens) > bus.tol + 1e-9 for lens in after):
        notes.append(f"no room is reserved for teeth beside the runs: their spacing is widened only for the "
                     f"shield lines ({2 * bus.space + bus.width:g} um where the pattern puts one beside a net, "
                     f"{bus.space:g} um elsewhere)")
    _settle(res, bus, after, notes)


def _unreachable(layout, cell, js, tech, layers_json, bus, marks, router_bin, work_dir):
    """The marks (of `marks`) of the shield conductors no tie can reach,
    asked before the tie pass: each conductor not yet part of the shield
    net's own metal is one router problem in a window TIE_PROBE_PITCHES
    pitches round it -- the conductor, and all other metal of the shield net
    in the window as one pin, every other metal an obstacle, the tie pass's
    router arguments -- and one the router cannot join there is named. (One
    such conductor left in the tie pass leaves the net open, and the router
    then reroutes all of it, rung by rung, writing a debug LEF for every
    search -- 27 min on the DAC top for one 2.84 um conductor, dropped
    afterwards; here it costs one small failed problem.) A conductor with no
    other metal of the net in its window is not named. None when the shield
    net has no metal of its own."""
    metals, labels, vias, _d, widths = tech
    cond = ka.conductor_index(layout, cell, metals, vias)
    real = _shield_roots(layout, cell, labels, cond, bus.shield, set(marks))
    if not real:
        return []
    net = {}
    for root in cond.labelled(layout, cell, labels, bus.shield):
        for m, r in cond.island(root).items():
            net.setdefault(m, db.Region()).insert(r)
    net = {m: r.merged() for m, r in net.items()}
    keepout = ka.device_keepout(layout, cell)
    dbu, half = layout.dbu, _to(TIE_PROBE_PITCHES * kb.pitch(bus), layout.dbu)
    wd = os.path.join(work_dir, f"bus_{safe_name(bus.name)}_tie_probe")
    os.makedirs(wd, exist_ok=True)
    out = []
    for mk in marks:
        metal, x, y = mk
        roots = set(cond.at(x, y, metal) or cond.at(x, y)[:1])
        if not roots or roots & real:
            continue
        mine = {}
        for root in roots:
            for m, r in cond.island(root).items():
                mine.setdefault(m, db.Region()).insert(r)
        box = None
        for r in mine.values():
            box = r.bbox() if box is None else box + r.bbox()
        win = box.enlarged(half, half)
        area = db.Region(win)
        rest = {m: (r & area) - mine.get(m, db.Region()) for m, r in net.items()}
        rest = {m: r for m, r in rest.items() if not r.is_empty()}
        if not rest:
            continue
        obstacles = ka.obstacles_for(cond.all_by_layer, keepout, area, [mine, rest])
        obstacles.update(ka.via_obstacles(layout, cell, vias, area))
        with contextlib.redirect_stdout(io.StringIO()):
            placement, ndr, lef = ka.build_router_inputs_multi(
                wd, [(bus.shield, [mine, rest], None)], obstacles, dbu, _UU,
                (win.left * dbu, win.bottom * dbu, win.right * dbu, win.top * dbu), widths)
            rc, log, _def, _lef = ka.run_router(router_bin, layers_json, placement, lef, ndr, wd, _UU, bus.shield,
                                                echo=lambda _line: None, log_dir=os.path.join(wd, "logs"),
                                                router_args=HOP_TIE_ROUTER_ARGS)
        summary = re.findall(r"ROUTE_SUMMARY .*\bunrouted=(\d+)", log)
        if rc == 0 and summary and summary[-1] != "0":
            out.append(mk)
    return out


def _drop_untied(layout, cell, js, tech, bus, marks, plan, doomed=None):
    """Take out the shield conductors (labelled at `marks`) the tie pass left
    apart from the shield net -- each with the bus's wiring on it: a
    floating island of the net shields nothing and fails LVS -- and their
    metal out of `plan`'s drawn lines. (The marks left, how many went.) When
    the shield net has no metal of its own nothing is taken (_shield_report
    names it). `doomed`: the marks to take out instead (_unreachable's,
    before the tie pass)."""
    metals, labels, vias, _d, _w = tech
    cond = ka.conductor_index(layout, cell, metals, vias)
    real = _shield_roots(layout, cell, labels, cond, bus.shield, set(marks))
    if not real:
        return marks, 0
    keep, gone = [], {}
    for mk in marks:
        metal, x, y = mk
        roots = set(cond.at(x, y, metal) or cond.at(x, y)[:1])
        if (mk not in doomed) if doomed is not None else (roots & real):
            keep.append(mk)
        else:
            for root in roots:
                for m, r in cond.island(root).items():
                    gone.setdefault(m, db.Region()).insert(r)
    if not gone:
        return marks, 0
    gone = {m: r.merged() for m, r in gone.items()}
    origin = kb.ORIGIN_PREFIX + bus.name
    where = {}                                 # layer index: the metal regions its shapes are taken by
    for e in js["Abstraction"]:
        dt = e.get("GdsDatatype") or {}
        if e.get("Stack"):
            regs = [gone[m] for m in e["Stack"] if m in gone]
            specs = [dt.get("Draw", 0)]
        else:
            regs = [gone[e["Layer"]]] if e["Layer"] in gone else []
            specs = set(dt.values())
        for d in specs:
            li = layout.find_layer(e["GdsLayerNo"], d)
            if li is not None and regs:
                where.setdefault(li, []).extend(regs)
    for li, regs in where.items():
        shapes = cell.shapes(li)
        doomed = []
        for sh in shapes.each():
            if sh.property(ka.PROP_ORIGIN) != origin or sh.property(ka.ROUTE_NET_PROP) != bus.shield:
                continue
            probe = (db.Region(db.Box(sh.text.x - 1, sh.text.y - 1, sh.text.x + 1, sh.text.y + 1)) if sh.is_text()
                     else db.Region(sh.polygon))
            if any(not r.interacting(probe).is_empty() for r in regs):
                doomed.append(sh)
        for sh in doomed:
            shapes.erase(sh)
    for m, r in gone.items():
        if m in plan.drawn:
            plan.drawn[m] = plan.drawn[m] - r
    return keep, len(marks) - len(keep)


def _close_shield_gaps(layout, cell, tech, layers_json, bus):
    """When the shield net is one conductor: its gap closing (holes, notches,
    necks, MinArea; klayout_autocomplete.close_net_gaps), which the tie pass
    runs only when it joins the net itself -- one left untied, then dropped,
    leaves it skipped and the ties' notches against the shield lines open.
    A fill touching the bus's metal is tagged as the bus's; one elsewhere on
    the net stays the net's own. How many shapes it added."""
    metals, labels, vias, draw_by_name, widths = tech
    islands, by_layer = ka.net_islands(layout, cell, metals, labels, vias, bus.shield)
    if len(islands) != 1:
        return 0
    before = _untagged(layout, cell, [bus.shield])
    ka.close_net_gaps(layout, cell, metals, labels, vias, bus.shield, islands[0], draw_by_name, by_layer, widths,
                      min_areas=ka.load_min_areas(layers_json))
    new = _new_shapes(layout, cell, [bus.shield], before)
    origin = kb.ORIGIN_PREFIX + bus.name
    ours = {}
    for li in {li for li, _sh in new}:
        ours[li] = db.Region([sh.polygon for sh in cell.shapes(li).each()
                              if sh.property(ka.PROP_ORIGIN) == origin and not sh.is_text()])
    # a fill touching the bus's metal is the bus's (a remove takes it with that metal); one elsewhere on the
    # net mends ordinary wiring and stays the net's
    _tag([(li, sh) for li, sh in new if not ours[li].interacting(db.Region(sh.polygon)).is_empty()], bus.name)
    return len(new)


def _hop_corridors(bus, guide, dbu, sts, order, sign):
    """{net: its corridor (dbu points)} for the hops along `guide` (dbu
    points), or None when there is none: the guide, run from the first
    station to the last, offset to the left of travel by the net's place in
    the pattern (`sign` x (its index - the middle) x pitch; `sign` is
    _sense's, +1 when the later nets lie on the left), so the nets follow parallel
    copies of it and keep the bus's order; each runs from its pin at the first
    station to its pin at the last (a station between them has only the pin's
    own bubble). _Stop "refused" when a copy
    doubles back at a tight turn."""
    pts = []
    for x, y in guide:
        if not pts or (x, y) != pts[-1]:
            pts.append((x, y))
    if len(pts) < 2:
        return None
    pts = [(x * dbu, y * dbu) for x, y in pts]
    a, z = _centroid(sts[order[0]]), _centroid(sts[order[-1]])
    if math.dist(pts[0], a) + math.dist(pts[-1], z) > math.dist(pts[-1], a) + math.dist(pts[0], z):
        pts.reverse()
    nets = iter(bus.nets)
    place = {next(nets): i for i, c in enumerate(bus.pattern) if c == "S"}
    out = {}
    for net, i in place.items():
        d = sign * (i - (len(bus.pattern) - 1) / 2) * kb.pitch(bus)
        try:
            q = ks.offset_polyline(pts, d)
        except ValueError as e:
            raise _Stop("refused", f"bus {bus.name}: the guide cannot be followed by {net}: {e}")
        for (p0, p1), (q0, q1) in zip(zip(pts, pts[1:]), zip(q, q[1:])):
            if (p1[0] - p0[0]) * (q1[0] - q0[0]) + (p1[1] - p0[1]) * (q1[1] - q0[1]) <= 0:
                raise _Stop("refused", f"bus {bus.name}: the guide turns too tightly for the bus: the copy for "
                                       f"{net} doubles back near {_fmt_pt(p0)}")
        q = [sts[order[0]][net]] + q + [sts[order[-1]][net]]
        out[net] = [(round(x / dbu), round(y / dbu)) for x, y in q]
    return out


def _hop_runs(res, layout, cell, js, tech, layers_json, bus, router_bin, work_dir, layout_path, corridors=None,
              gaps=None, pin_metals=None):
    """Route every net of the bus with the normal router (_pass), in the
    bus's order, the bus's width, held to the bus's layers (beside its pins):
    1. all at once, the spacing widened to 2 x spacing + width where the
       pattern puts a G beside the net (room for that shield line and its
       spacing);
    2. escape first, then shield: once more, at the bus's own spacing, every
       shielded net that pass left unjoined, or (unless it has a corridor,
       whose guide sets its way) sent round more than HOP_DETOUR times its gap
       (`gaps`: {net: um between its pieces, _gaps}; that route is taken up
       first, and put back when this pass finds none). Still bus nets (its
       layers, order and corridors, tagged as its own); their shield lines are
       then trimmed where there is no room (_hop_shields);
    3. the pin's metal only where needed: a net (no corridor) still more than
       HOP_DETOUR times its gap round, whose pins have metal off the bus's
       layers nearer its other end (`pin_metals`: {net: metals}, draw_access's),
       is taken up and routed alone with those metals (and any between) added
       to its own layers -- the rest of the bus keeps to the pair; the
       shorter of its two routes is kept (the new one only when it holds
       wiring of the net and joins it).
    A net routed again gets a "note". Each net's status into `res`. {net:
    [the routed DEF of each pass that routed some of it]}. _Stop "no_path"
    when no net is joined. (The router's NDR is per net and layer, never per
    region, so neither the widened spacing nor the layers can be changed just
    at the pins.)"""
    bottom, top = kb.bus_layers(bus, js)
    shielded = _shielded(bus)
    metals, labels, vias, _d, _w = tech
    rank = [e["Layer"] for e in js["Abstraction"] if e.get("Direction") in ("H", "V") and not e.get("Stack")]
    added = collections.Counter()                   # every shape the passes drew: what a net's route is

    def run(nets, sub, space_of, layers=(bottom, top)):
        wd = os.path.join(work_dir, f"bus_{safe_name(bus.name)}_{sub}")
        rules = {n: {"widths": {m: max(round(bus.width * _NM), _entry(js, m).get("Width") or 0) for m in layers},
                     "spaces": {m: max(round(space_of(n) * _NM), _min_spacing_nm(js, m)) for m in layers},
                     "preferred_layers": list(layers)} for n in nets}
        out = _pass(layout, cell, tech, layers_json, bus, nets, router_bin, wd, layout_path,
                    net_rules=rules, routing_order=nets,
                    net_corridors={n: c for n, c in corridors.items() if n in nets} if corridors else None,
                    guide_weight=HOP_GUIDE_WEIGHT if corridors else None,
                    corridor_pitch=HOP_CORRIDOR_PITCHES if corridors else None)
        res["log_path"] = out.get("log_path") or res["log_path"]
        added.update(out.get("added") or ())
        return out, os.path.join(wd, "route_out", "TOP_CONC_0.def")

    def unjoined(nets):
        cond = ka.conductor_index(layout, cell, metals, vias)
        pieces = {n: len(cond.labelled(layout, cell, labels, n)) for n in nets}
        return {n: k for n, k in pieces.items() if k != 1}

    def round_about(n):
        """(um, times its gap) when `n`'s route is more than HOP_DETOUR times its gap round, else None."""
        if not (gaps or {}).get(n) or (corridors or {}).get(n):
            return None                  # (a guided hop's length is the guide's)
        um = _def_len(defs[n], n)
        return (um, um / gaps[n]) if um > HOP_DETOUR * max(gaps[n], kb.pitch(bus)) else None

    def note(n, text):
        res["nets"][n]["note"] = (res["nets"][n]["note"] + "; " if res["nets"][n].get("note") else "") + text

    # 1. the shield spacing
    out, first = run(list(bus.nets), "hops",
                     lambda n: 2 * bus.space + bus.width if any(shielded[n]) else bus.space)
    defs = {net: [first] for net in bus.nets}
    left = unjoined(bus.nets)
    why = {n: "no room for its shield spacing" for n in bus.nets if n in left and any(shielded[n])}
    for n in bus.nets:
        far = None if n in left or not any(shielded[n]) else round_about(n)
        if far:
            why[n] = f"at its shield spacing it went {far[0]:.1f} um round, {far[1]:.1f} x the {gaps[n]:.1f} um between its pins"

    # 2. the bus's spacing
    retry = [n for n in bus.nets if n in why]
    if retry:
        left_before = set(left)
        taken = _rip(layout, cell, added, set(retry) - left_before)
        out, second = run(retry, "hops_retry", lambda n: bus.space)
        left = unjoined(bus.nets)
        for net in retry:
            if net in left and net not in left_before and _put_back_net(layout, cell, js, tech, net, taken):
                left.pop(net)
                note(net, f"{why[net]}; at the bus's spacing it found no way, so that route is kept")
                continue
            defs[net] = defs[net] + [second] if net in left_before else [second]
            if net not in left:
                note(net, f"routed at the bus's spacing ({bus.space:g} um): {why[net]}; its shield lines are "
                          f"trimmed where there is no room")

    # 3. the pins' metal, net by net
    for n in bus.nets:
        far = None if n in left else round_about(n)
        extra = {m for m in (pin_metals or {}).get(n) or () if m in rank}
        if not far or not extra:
            continue
        idx = [rank.index(m) for m in (bottom, top, *extra)]
        layers = rank[min(idx):max(idx) + 1]
        taken = _rip(layout, cell, added, {n})
        out3, third = run([n], f"hops_layers_{safe_name(n)}", lambda _n: bus.space, layers)
        um = _def_len([third], n)
        found = um > 0 and n not in unjoined([n])     # a route of its own that joins the net (not the old one left)
        if found and um < far[0]:
            defs[n] = [third]
            note(n, f"on {bottom}-{top} it went {far[0]:.1f} um round, {far[1]:.1f} x the {gaps[n]:.1f} um between its "
                    f"pins: routed again with {', '.join(m for m in layers if m not in (bottom, top))} (its pins' "
                    f"metal) beside them, {um:.1f} um")
        else:
            _rip(layout, cell, out3.get("added") or {}, {n})
            _put_back_net(layout, cell, js, tech, n, taken, check=False)
            note(n, f"on {bottom}-{top} it goes {far[0]:.1f} um round; with its pins' metal it was no shorter"
                    if found else
                    f"on {bottom}-{top} it goes {far[0]:.1f} um round; with its pins' metal it found no route")

    for net in bus.nets:
        res["nets"][net]["status"] = "not_routed" if net in left else "routed"
        if net in left:
            res["problems"].append(f"bus {bus.name}: no path on {bottom}-{top} for {net} (a bus routes only on "
                                   f"its layers); {left[net]} pieces are left")
    if len(left) == len(bus.nets):
        raise _Stop("no_path", f"bus {bus.name}: no path on {bottom}-{top} for any of its nets (a bus routes only "
                               f"on its layers)", log_path=out.get("log_path"))
    return defs


def _def_len(paths, net):
    """um: `net`'s wire length (vias 0) in the routed DEFs `paths`."""
    return sum(abs(q[0] - p[0]) + abs(q[1] - p[1]) for layer, pts, _w in _def_paths({net: paths}, net)
               if not layer.startswith("via:") for p, q in zip(pts, pts[1:]))


def _order_problems(bus, sts, pairs, sense, defs):
    """Messages naming two adjacent nets of the bus whose runs swap sides
    between two stations (their pins are in one order across the bus at one
    and in the other at the next), run in the other order than the bus's at
    both, or cross (their centerlines, any metal, meet in plan view)."""
    out = []
    for a, b in pairs:
        n, sense_ab = sense[(a, b)]
        where = f"between the stations at {_fmt_pt(_centroid(sts[a]))} and {_fmt_pt(_centroid(sts[b]))}"
        for x, y in zip(bus.nets, bus.nets[1:]):
            here, there = _side(sts[a], x, y, n), _side(sts[b], x, y, n)
            if here and there and here != there:
                out.append(f"bus {bus.name}: {x} and {y} swap sides {where}")
            elif here == there == -sense_ab:
                out.append(f"bus {bus.name}: {x} and {y} run in the other order than the bus's {where}")
    lines = {n: [db.DEdge(db.DPoint(*pts[0]), db.DPoint(*pts[-1]))
                 for layer, pts, _w in _def_paths(defs, n) if not layer.startswith("via:")] for n in bus.nets}
    for x, y in zip(bus.nets, bus.nets[1:]):
        hit = next((p for p in (e.intersection_point(f) for e in lines.get(x, ()) for f in lines.get(y, ()))
                    if p is not None), None)
        if hit is not None:
            out.append(f"bus {bus.name}: the runs of {x} and {y} cross near {_fmt_pt((hit.x, hit.y))}")
    return out


def _def_paths(defs, net):
    """def_net_paths of `net` over its routed DEFs (_hop_runs': {net: [path]}), those that exist."""
    return [p for d in defs.get(net, ()) if os.path.exists(d) for p in ka.def_net_paths(d, net)]


def _chains(paths):
    """`paths` (def_net_paths' wires and cuts) in connected pieces: [paths],
    each a piece's wires joined at their ends or by the cuts, with those cuts.
    ValueError on a diagonal wire."""
    cuts = [(layer, tuple(pts[0])) for layer, pts, _w in paths if layer.startswith("via:")]
    raw = [p for p in paths if not p[0].startswith("via:")]
    if not raw:
        return []
    wires, wide = ks._wires(raw)
    reach = wide / 2 + ks._EPS
    parent = list(range(len(wires)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(len(wires)):
        for k in range(i + 1, len(wires)):
            if ks._join(wires[i], wires[k], reach, [c for _l, c in cuts]) is not None:
                parent[find(i)] = find(k)
    groups = collections.defaultdict(list)
    for i, wire in enumerate(wires):
        groups[find(i)].append(wire)
    out = []
    for group in groups.values():
        piece = [(wire["layer"], [wire["a"], wire["b"]], wide) for wire in group]
        ends = [p for wire in group for p in (wire["a"], wire["b"])]
        piece += [(layer, [c], 0) for layer, c in cuts if any(math.dist(c, p) <= reach for p in ends)]
        out.append(piece)
    return out


def _run_length(piece):
    return sum(abs(pts[1][0] - pts[0][0]) + abs(pts[1][1] - pts[0][1]) for layer, pts, _w in piece
               if not layer.startswith("via:"))


def _piece_pair(piece, net, sts, order):
    """j: the station pair (order[j], order[j + 1]) a run piece of `net` serves
    -- the station whose pin of the net is nearest the piece, and its nearer
    neighbour in the chain."""
    ends = [p for layer, pts, _w in piece if not layer.startswith("via:") for p in pts]
    near = [min(math.dist(sts[i][net], e) for e in ends) for i in order]
    j = min(range(len(order)), key=near.__getitem__)
    if j == len(order) - 1 or (j > 0 and near[j - 1] < near[j + 1]):
        j -= 1
    return j


def _hop_shields(layout, cell, js, bus, sts, order, sense, defs):
    """Draw the shield lines beside the routed runs (`defs`, _hop_runs'):
    for each run's piece on the bus's layers, the lines the pattern puts
    beside its net, one pitch to each side (klayout_bus_split.split of the piece as G S G, turning and
    changing layer with the run), on the side of travel the bus's order puts
    them. Lines nearer each other than the spacing become one piece; then
    every piece is carved around the other metal there (its MinSpacing), and
    what is left narrower than a line or under MinArea goes, so does a
    conductor shorter than SHIELD_MIN_PITCHES pitches. Each conductor left
    gets one label of the shield net. (marks [(metal, x, y)] of the
    labels, cover -- the share of the planned lines' area drawn --, the same
    share of each shielded net's own planned lines {net: cover}, and
    problems: a run's lines that could not be planned.)"""
    bottom, top = kb.bus_layers(bus, js)
    cut_names = {"via:" + v["Layer"] for v in ks._cut_stack(js, bottom, top)}
    shielded = _shielded(bus)
    g = _grid(js)
    snap = lambda v: round(round(v / g) * g, 6)
    dbu, w = layout.dbu, bus.width
    planned_lines, problems, lost = [], [], collections.Counter()
    for net in bus.nets:
        before, after = shielded[net]
        if not (before or after):
            continue
        paths = [(layer, [(snap(x), snap(y)) for x, y in pts], width)
                 for layer, pts, width in _def_paths(defs, net)
                 if layer in (bottom, top) or layer in cut_names]
        try:
            pieces = _chains(paths)
        except ValueError as e:
            problems.append(f"bus {bus.name}: no shield lines beside the run of {net}: {e}")
            lost[net] += (before + after) * _run_length(paths)
            continue
        mini = dataclasses.replace(bus, nets=[net], pattern="GSG")
        for piece in pieces:
            j = _piece_pair(piece, net, sts, order)
            _n, later_left = sense[(order[j], order[j + 1])]
            start = sts[order[j]][net]
            try:
                right, _run, left = ks.split(piece, mini, js, start)
            except ValueError as e:
                problems.append(f"bus {bus.name}: no shield lines beside the run of {net} near "
                                f"{_fmt_pt(piece[0][1][0])}: {e}")
                lost[net] += (before + after) * _run_length(piece)
                continue
            if later_left < 0:
                right, left = left, right
            planned_lines += [(net, ln) for ln, keep in ((right, before), (left, after)) if keep]

    planned = collections.defaultdict(db.Region)
    per_net = collections.defaultdict(lambda: collections.defaultdict(db.Region))
    cuts = {}
    for net, ln in planned_lines:
        regs, cs = ks._region(ln, js, w, dbu)
        for m, r in regs.items():
            planned[m] += r
            per_net[net][m] += r
        for name, box in cs:
            cuts[(name, box.left, box.bottom)] = (name, box)
    keepout = ka.device_keepout(layout, cell)
    grid = max(1, _to(g, dbu))
    half_w = _to(w / 2, dbu) - 1
    drawn = {}
    for m, r in planned.items():
        e = _entry(js, m)
        sp = _to(_min_spacing_nm(js, m) / _NM, dbu)
        h = -(-sp // (2 * grid)) * grid                  # half the spacing, up to the grid
        r = r.merged().sized(h).sized(-h)                # lines nearer than the spacing: one piece
        other = (ka.metal_region(layout, cell, (e["GdsLayerNo"], (e.get("GdsDatatype") or {}).get("Draw", 0)))
                 + keepout).merged()
        r = (r - other.sized(sp)).sized(-half_w).sized(half_w).merged()   # carved; slivers go
        least = (e.get("MinArea") or 0) / (_NM * _NM) / (dbu * dbu)
        drawn[m] = db.Region([p for p in r.each() if p.area() >= least])
        planned[m] = planned[m].merged()
    plan = _ShieldPlan(planned, {n: per_net[n] for n in bus.nets if any(shielded[n])}, lost, drawn, w, dbu)

    # a line's cut stays where both its pads are whole, clear of the other kept cuts of its layer
    kept_cuts = []
    for name, box in cuts.values():
        v = _entry(js, name)
        whole = all((db.Region(box.enlarged(_to(ks._enclosure(v, m), dbu), _to(ks._enclosure(v, m), dbu)))
                     - drawn.get(m, db.Region())).is_empty() for m in v["Stack"] if m)
        gap = _to(min(v.get("SpaceX") or 0, v.get("SpaceY") or 0) / _NM, dbu)
        if whole and all(n2 != name or not b2.enlarged(gap, gap).overlaps(box) for n2, b2 in kept_cuts):
            kept_cuts.append((name, box))

    pieces = [(m, p) for m, r in drawn.items() for p in r.each()]
    parent = list(range(len(pieces)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    cut_of = []
    for name, box in kept_cuts:
        joined = [i for i, (m, p) in enumerate(pieces) if m in _entry(js, name)["Stack"]
                  and p.bbox().contains(box.center()) and db.Region(p).interacting(db.Region(box)).count()]
        for i in joined[1:]:
            parent[find(i)] = find(joined[0])
        cut_of.append(joined[0] if joined else None)
    # a conductor shorter than SHIELD_MIN_PITCHES pitches shields little and needs a tie of its own: not drawn
    groups = collections.defaultdict(list)
    for i in range(len(pieces)):
        groups[find(i)].append(i)
    least = SHIELD_MIN_PITCHES * kb.pitch(bus) / dbu
    short = {root for root, members in groups.items()
             if sum(pieces[i][1].area() for i in members) / (w / dbu) < least}
    for root in short:
        for i in groups[root]:
            m, p = pieces[i]
            drawn[m] = drawn[m] - db.Region(p)
    plan.fragments = len(short)
    for i, (m, p) in enumerate(pieces):
        if find(i) not in short:
            ks._tag(cell.shapes(ks._layer(layout, js, m)).insert(p), bus.shield, bus)
    for (name, box), i in zip(kept_cuts, cut_of):
        if i is None or find(i) not in short:
            ks._tag(cell.shapes(ks._layer(layout, js, name)).insert(box), bus.shield, bus)
    marks = []
    for root in sorted(r for r in groups if r not in short):
        m, p = max((pieces[i] for i in groups[root]), key=lambda mp: mp[1].area())
        marks.append(_mark(layout, cell, js, bus, m, p))
    return marks, plan, problems


@dataclasses.dataclass
class _ShieldPlan:
    """_hop_shields' lines: as planned ({metal: Region}, all and per net),
    the run length (um) per net whose lines could not be planned, and what
    was drawn ({metal: Region})."""
    planned: dict
    per_net: dict
    lost: collections.Counter
    drawn: dict
    width: float                       # a line's width, um
    dbu: float
    fragments: int = 0                 # conductors left out for being shorter than SHIELD_MIN_PITCHES pitches

    def cover(self):
        """(the share of the planned lines drawn, {shielded net: the share of its own}). A shielded
        net with no line planned beside it is not shielded: 0 (so is the whole with none planned
        for any); 1.0 only when the pattern shields no net."""
        def share(plan, gone):
            total = sum(r.area() for r in plan.values()) + gone * self.width / (self.dbu * self.dbu)
            kept = sum((self.drawn[m] & r.merged()).area() for m, r in plan.items() if m in self.drawn)
            return round(kept / total, 3) if total else 0.0
        if not self.per_net:
            return 1.0, {}
        return share(self.planned, sum(self.lost.values())), {n: share(r, self.lost[n])
                                                               for n, r in self.per_net.items()}


def _mark(layout, cell, js, bus, metal, poly):
    """A label of the shield net inside `poly` (on `metal`), at the centre of
    its largest box, on the metal's Net datatype (else its Label datatype),
    tagged as the bus's; its (metal, x, y) dbu."""
    box = max((p.bbox() for p in db.Region(poly).decompose_trapezoids_to_region().each()), key=lambda b: b.area())
    e = _entry(js, metal)
    dt = e.get("GdsDatatype") or {}
    kind = dt.get("Net", dt.get("Label"))
    if kind is None:
        raise _Stop("refused", f"bus {bus.name}: layers.json gives {metal} no Net or Label datatype to name a line")
    c = box.center()
    sh = cell.shapes(layout.layer(e["GdsLayerNo"], kind)).insert(db.Text(bus.shield, db.Trans(c.x, c.y)))
    sh.set_property(ka.ROUTE_NET_PROP, bus.shield)
    sh.set_property(ka.PROP_ORIGIN, kb.ORIGIN_PREFIX + bus.name)
    return metal, c.x, c.y
