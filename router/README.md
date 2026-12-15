# Hanan Grid Router

This is a rectilinear detail router useful for routing and visualizing signal nets on a few blocks (both digital and analog).
It uses a modified version of the [A\* search algorithm](https://en.wikipedia.org/wiki/A*_search_algorithm) at its core, with the routes laid on the [Hanan grid](https://doi.org/10.1137/0114025).

The following back-end-of-line design rules are honored:
* Manhattan spacing between metal and via shapes on each layer.
* Metal widths per layer.
* Single / multi-cut vias.
* User-specified non-default rules (NDR) at a block or net level. A user can override:
  - metal spacing and widths on any layer,
  - the set of routing layers allowed for a net,
  - per-layer routing direction,
  - net/block specific routing obstacles.

Beyond the core router it also provides:
* a **pre-routing pin-escape feasibility check** that proves (via a small SAT solver) that every pin can leave its cell before any net is routed;
* an **automatic net-ordering search** that, when nets are left open, promotes the blocked nets up the routing order and retries (reorder), bounded by a search-work budget and stopped once passes stop improving;
* an **adjacent-obstacle retry** that frees a blocked pin's escape layer;
* optional **multi-threaded routing** that routes non-overlapping nets in parallel (`-threads N`).

In this repository the router is driven from KLayout: the macros in `klayout/pymacros/` call it through `bin/klayout_*.py` (`klayout/README.md`). It also runs on its own, as described here.


# Building the router

Requirements:
  * A C++ compiler with support for C++14 or higher (GCC or Clang).
  * `make`.
  * Boost development headers, e.g. `libboost-dev` on Debian/Ubuntu: the bundled Boost.Polygon (`src/polygon/`) includes `<boost/config.hpp>`.

The router has **no other external dependencies** — the JSON parser, LEF parser, R-Tree and Boost.Polygon are bundled.

Build it in this directory (the repository's `install.sh` does):
  ```
  make -j4
  ```
The build has been verified on Ubuntu (GCC), Fedora (GCC), Debian on WSL (GCC) and macOS (Clang).

`make` produces a `hanan_router` binary in this directory.

`make LFLAGS=-static` links statically, for running in an older container.
Bundled are a frozen copy of the [`nlohmann/JSON`](https://github.com/nlohmann/json) parser (`include/nlohmann/`: netlist, layers and constraints), a copy of the [`RTree`](https://superliminal.com/sources/RTreeTemplate.zip) template used for fast geometric queries (`src/RTree.h`) and Boost.Polygon (`src/polygon/`). The router also has a small LEF parser that understands basic LEF syntax.

The JSON file formats reuse the syntax from the [ALIGN](https://github.com/ALIGN-analoglayout/ALIGN-public) project. A generic version using standard LEF/DEF for the netlist/design rules is a work in progress.


# Usage

```
hanan_router -d <layers.json> -p <netlist.json> -l <lef file> [options]
```

| Option | Required | Description |
|--------|----------|-------------|
| `-d <layers.json>` | yes | Abstracted information for each metal/via layer of the technology. |
| `-p <netlist.json>` | yes | Netlist and placement in JSON: instances with their transforms, and nets (the format of ALIGN's placement output). |
| `-l <lef file>` | yes | LEF with the pin/blockage (OBS) information for each leaf cell. |
| `-ndr <ndr.json>` | no | User-specified non-default rules (see [NDR constraints](#ndr-constraints)). |
| `-o <output dir>` | no | Output directory for the generated LEF/DEF (default `./`). |
| `-r <precision>` | no | Coordinate precision / rounding (default: the layers file's `ManufacturingGrid`, else `1`). |
| `-reorder <N>` | no | Max alternate net-ordering passes to try when nets remain unrouted (default `10`; `0` disables the search). |
| `-reorderbudget <N>` | no | Cap a block's reorder passes so `base-route expansions x passes` stays under `N` (default `15000000`; `0` = uncapped). A block whose first route is already expensive cannot afford ten more of them. See [Search effort](#search-effort). |
| `-maxexp <N>` | no | A\* node-expansion budget per search stage (default `100000`). Lower is faster and leaves more nets open. |
| `-escapepitch <N>` | no | Thin pin-escape points to one per `N` wire pitches, keeping the one nearest each pin rectangle's centre (default `1`; `0` seeds every candidate). See [Pin escape points](#pin-escape-points). |
| `-keepblockedescapes` | no | Seed every pin-escape point, including ones sitting inside a bloated obstacle that no wire can start from. Default is to drop them. |
| `-satfirst` | no | Route the nets whose pins the pre-route escape check could not clear before the rest. Off by default; see [Search effort](#search-effort). |
| `-hopeless <N>` | no | Retire a net the escape check flagged once it has routed nothing in `N` whole attempts (default `3`; `0` never retires). |
| `-abutescape` | no | A shape already touching a pin does not block that pin's escape via on spacing; only a pad that would overlap it does. Off by default; see [Abutting shapes and pin escapes](#abutting-shapes-and-pin-escapes). |
| `-viaalign` | no | When more than one via rotation is legal, pick the one whose pads run along the wires they join rather than the first legal one. Off by default; see [Via selection](#via-selection). |
| `-seedpolys <N>` | no | For a pin split into more than `N` polygons, seed only the `N` nearest the other terminal (default `0` = seed all). |
| `-seedpolysalways` | no | Keep that limit on every attempt; by default the rest are restored for a net still open by attempt 3. |
| `-rsmt` | no | Confine each net to a Borah-Owens-Irwin Steiner corridor over its pins. |
| `-viacost <r\|P\|0>` | no | How a via is priced. `r` (default): the length of the narrower metal it joins that has the same resistance. `P`: at least `P` wire pitches of the cheaper metal. `0`: its bare layer-file resistance. |
| `-padhalo` | no | Also put grid lines where a via pad, not only a wire, clears each obstacle. Off by default; a hierarchy still open at the end is re-routed with them. |
| `-nohalofallback` | no | Do not re-route still-open hierarchies with `-padhalo` lines at the end. |
| `-admissible` | no | Use the admissible distance bound in every A\* search, not only under a corridor guide. |
| `-nopattern` | no | Skip L/Z pattern routing; every wire goes to A\*. |
| `-noviarotate` | no | Offer each single-cut via only as the layer file draws it, not also turned 90 degrees. |
| `-gridprune <pct>` | no | Collapse grid coordinates closer than `pct` percent of the pitch. |
| `-satpoint` | no | The pre-route escape check takes escapes from points along each pin, as the search does. |
| `-reserveexcluded` | no | Keep one escape clear for every pin of a `do_not_route` net, for a later pass. |
| `-noseed` | no | Do not seed grid lines inside corridor bands. |
| `-guidedsym` | no | Route a symmetric pair's second net under the mirror guide only. By default, where the placement mirrored the pair's pins and the first net's pins lie on one side of the axis, the first net is routed clear of every other net's mirror as well, and the second is drawn as its exact mirror. A pair with mirrored pins whose nets must cross the axis gets the first net's mirror clipped clear of the first net, with a crossover the second net's search draws. A pair that cannot be mirrored, or whose mirror would not be legal or does not close, is guided. |
| `-softwires` | no | Measurement only: other nets' wires are not obstacles, only their pins, so the result overlaps nets and is not legal. A net still open this way is limited by its pins or the grid, not by contention for routing space. |
| `-relaxvia` | no | In the final pass, retry a still-unrouted net's escape via with spacing relaxed to as close as 5 to (never on) a shape -- source pins first, then target pins too. |
| `-threads <N>` | no | Route non-overlapping nets in parallel using `N` worker threads (default `1` = sequential). See [Parallel routing](#parallel-routing). |
| `-uu <scale>` | no | Database units per user unit (default `1`): LEF coordinates and every NDR length are multiplied by it, and it is written as the DEF's `UNITS DISTANCE MICRONS`. The placement JSON is read as it is. |
| `-s` | no | Multiply the layers file's dimensions by `-uu` too. |
| `-uil <dir>` | no | Reuse previously-generated interim LEFs from `<dir>` for hierarchical blocks. |
| `-sep <str>` | no | Hierarchy name separator. |
| `-log <file>` | no | Log file name (default `route.log`). |
| `-v [N]` | no | Log verbosity (default `0`). See [Log verbosity](#log-verbosity). |
| `-replay <ATTEMPT_*.lef>` | no | Re-route one wire from a `HANAN_DEBUG_WIRE` dump; needs `-d` only. |
| `-detour` | no | With `-replay`: allow a large detour even without NDR saying so. |
| `-cornerescape` | no | With `-replay`: seed the wire's pin-escape points at the pin's corners and edges, not along its centre track. A normal run ignores the flag: it switches to corner escapes by itself for a hierarchy still open after the first pass. |


## Output

The router generates one LEF and one DEF for each hierarchy in the placement; the interim per-block LEF has the suffix `_interim_hier.lef`. A `route.log` with a detailed activity log is also written.

For every routed module the log contains an authoritative summary line:
```
ROUTE_SUMMARY module=<name> nets=<nets of the module> unrouted=<count>
```
`unrouted=0` means the module routed completely. Single-pin nets (nothing to route) and `do_not_route` nets are never counted as unrouted; `nets=` counts every net of the module. This line is the recommended hook for scripts.

The LEF/DEF can be visualized with [`klayout`](https://klayout.de/).


# Routing behavior

* **Pin-escape feasibility (SAT).** Before routing, the router proves each pin has at least one legal escape (a via up/down or a same-layer stub) without different nets' escapes clashing. Infeasible pins are reported up front at `-v 1` (`pin escape SAT (pre-route) : <module> is infeasible (...)`); a check that fails after routing is reported at every level.
* **Net ordering search.** If a first pass leaves nets open, the router retries with the nets that were blocked promoted up the order (`promoting blocked nets up the routing order`), iterating up to `-reorder N` passes and keeping the order that routes the most nets. It re-routes the best order found if needed (`re-routing with best ordering`).
* **Adjacent-obstacle retry.** When a net's straight wire would cap another net's M1 pin, the blocking pin is projected onto the adjacent metal as an obstacle so the first net detours and leaves the escape free.
* **Coincident-pin merge.** Two different nets whose pins sit on the same point are physically one node; the router warns (`... has pin(s) coincident with net ...; merging them into one connected net`) and merges them so they route connected instead of shorting.
* **Unconnected-pin protection.** Instance pins not wired to any net are added as obstacles so no route lands on them.
* **Symmetric nets.** Net pairs marked `symmetric_nets` are routed mirror-symmetric. Where the placement mirrored the pair's pins and the first net's pins lie on one side of the axis, the first net is routed clear of every other net's mirror too and the second is drawn as its exact mirror. Where the pins are mirrored but the nets must cross the axis (a cross-coupled pair), the second net is the first's mirror less every piece within spacing of the first net, and its own search bridges the pieces, which draws the crossover (log: `crossover mirror`, `SYMMETRY ... crossover`). Otherwise (or with `-guidedsym`) the first net's route, mirrored across the axis, is a soft *deviation-cost* guide for the second net's A\* search (see [Symmetric nets](#symmetric-nets)).
* **Obstacle locality.** A net's search never leaves its pin bounding box expanded by a bounded margin, so the module's obstacles are indexed in an R-tree and each net is given only the obstacles near it. This keeps per-net routing cost proportional to the *local* obstacle count rather than the whole design's, without changing the routed result.

* **Failure shortcuts.** A search that already failed is not run again. The exact problem -- obstacles, entry points and the flags that steer expansion -- is fingerprinted, and a repeat is skipped (`identical problem already failed`). Every search is also checked for reachability first: the free intervals of the Hanan grid are walked from the sources, and if no target segment can be reached the search is skipped outright (`no target is reachable from any source`). Both are exact -- A\* is deterministic, and the reachability walk over-approximates what the search can do, so only a negative answer is acted on.

## Search effort

The reorder search and the A\* budget are both bounded, because a block that is
expensive to route once is expensive to route ten times:

* `-reorderbudget <N>` scales a block's reorder passes by the search work its *first* attempt cost, so small blocks keep all ten and a large one gets fewer (`capping reorder at K pass(es) instead of 10`). It keys off expansions rather than wall time, so a run stays reproducible.
* Passes that stop improving on the best end the loop early (`no improvement in N pass(es); stopping at K/N`).
* Before every search, the free intervals of the Hanan grid are walked from the sources; if no target can be reached the search is skipped as provably hopeless (`no target is reachable from any source`). The walk over-approximates what the search can do, so only the negative answer is acted on.
* The pre-route pin-escape check names the pins with no guaranteed escape. A net it flagged that then routes nothing in `-hopeless N` whole attempts is retired from the reorder loop -- the two signals have to agree, since either alone retires nets that would have routed. `-satfirst` additionally routes the flagged nets first, while the block is empty; that is faster but tends to cost wirelength, so it is off by default.
* `-maxexp <N>` caps the node expansions one search stage may spend. A search that fails spends the whole budget, so this is the main lever on runtime -- and on how many nets are left open. Lowering it is a direct trade.

## Pin escape points

Each pin gets a set of candidate escape points, and the number of them drives
both the size of the Hanan grid and the cost of seeding the search:

* `-escapepitch <N>` drops escape points closer together than `N` wire pitches, keeping the one nearest each pin rectangle's centre (the cheapest under the off-centre escape cost). Every pin rectangle keeps at least one escape in every direction it had one. `-escapepitch 0` restores every candidate.
* Escape points sitting inside an already-bloated obstacle -- which no wire can start from and no route can enter -- are dropped before the search, and the grid is rebuilt without the lines they contributed (`pruned N blocked escape point(s)`). `-keepblockedescapes` turns that off.
* `-seedpolys <N>` limits how many polygons of a multi-polygon pin are seeded, keeping those nearest the other terminal.

## Via selection

Where a technology defines several vias for a layer pair -- typically the same
cut rotated 90 degrees -- the router has to pick one. A via that lands **on a
pin** picks the rotation whose pad overlaps the pin most (`VIAPAD kept/switched`
at `-v 2`). A via **away from a pin** takes the first legal candidate.

`-viaalign` scores the away-from-a-pin case too: +2 when the pad on the node's
own layer runs along the wire arriving there, +1 when the pad on the far layer
runs along that layer's preferred direction. Pin overlap still decides wherever
there is a pin; alignment only breaks its ties.

It is off by default because it has not been shown to pay. On a technology
with square cuts it is a no-op.

### Abutting shapes and pin escapes

A shape that already touches a pin has no spacing to that pin left to protect --
the pin is up against it whatever the via does -- yet the bloated obstacle it
becomes will cover the pin and block every escape via there. `-abutescape` judges
such a shape on overlap alone: the escape pad may sit beside it, but must not run
into it. Abutment is tested against the drawn geometry rather than an un-bloated
copy of the obstacle, because the obstacle rects are merged and split as they are
built and do not un-bloat back to the drawn shape.

It is off by default.

### Blockage covered by a pin

An OBS rect that lies inside one of the macro's own pin polygons -- whether it
repeats the pin rect exactly or merely sits within it -- is the pin redrawn as
blockage. It is dropped as the cell's obstacles are read, unconditionally. It
protects nothing: a pin is already an obstacle to every other net in its own
right, and the pin shape is what the DRC check reports against. Kept, it would
only wall that pin's own escapes in.

## Log verbosity

`-v` takes a level rather than being a switch. `-v` alone means level 1; `-v <N>`
or `HANAN_VERBOSE=<N>` selects it.

| Level | Contents |
|-------|----------|
| `0` (default) | Results only: the `Effective settings` banner, warnings and errors, `ROUTE_SUMMARY` / `OPEN NET` / `OPEN_WIRE`, `WIRELENGTH` per net and total, `SYMMETRY` outcomes, shorts, DRC findings and summaries, a post-route escape check that fails, the open-net debug LEF it wrote, and `RUNTIME` (the total). |
| `1` | Per-net and per-attempt detail: every wire's search (`routing :`, `num src`, `sol found` / `sol not found`, search skips and retries), corridors, pin-escape SAT checks, routing orders, reorder progress, the fallback passes, the via table, timings, `Using options`. |
| `2` | Per-element dumps: every escape point, every via-pad decision, the layer, cost and width tables, the LEF / netlist read trace, the per-wire debug dumps' log copy. |
| `3` | Everything, including the per-layer expansion breakdown of each search. |

The level changes only what is written; the routed result is identical at every
level.

Inside KLayout (the `klayout/pymacros/hanan_*.lym` macros, through
`bin/klayout_autocomplete.py`'s `run_router`), the router's `route.log`,
`err.log` and its own stdout/stderr are echoed to KLayout's stdout while it
runs, one `hanan_router: <line>` each (the log file is written in blocks, so
lines arrive in bursts on a long run). The macros then print one
`route: <net>: ...` line per net, the summary and the text of every dialog
(`pwr-grid: `, `lvs: `, `nets: `, `bus: ` for the power grid, LVS, Nets-panel
and bus macros). Started from the Arjita launcher, all of it shows in its
KLayout tab.

The router runs there at the default level, so the tab gets the results only.
For the detail, start KLayout (or the launcher) with
`HANAN_VERBOSE=1` (or 2, 3) in its environment: `run_router` passes it to the
router (its `verbose=` argument, when given, wins). Whatever the level, each
run's whole `route.log` / `err.log` is kept -- the macros route in a temporary
folder that goes when they finish -- and one `route: full router log: <path>`
line names it:

| Where | When |
|-------|------|
| `$HANAN_ROUTE_LOG_DIR` | when set |
| `<layout folder>/route_logs/` | the layout file sits inside an `arjita_work` tree |
| `<layout folder>/arjita_work/route_logs/` | any other saved layout |
| `~/.cache/hanan_router/logs/` (`$XDG_CACHE_HOME`) | an unsaved layout, or a folder that cannot be written |

Each log is `<YYYYmmdd-HHMMSS>-<cell>.log` (`<cell>-<net>` for one net,
`bus_<name>` for a bus); the newest 50 of a folder are kept. The results also carry it as `"log_path"`.

## Parallel routing

With `-threads N` (`N > 1`) the router routes nets concurrently. Routing order
still matters for nets that compete for the same space, so the router only
parallelizes nets that **cannot** interfere with one another:

* The ordered net list is split into consecutive **batches** of nets whose
  (inflated) pin bounding boxes are mutually disjoint. A net's A\* search stays
  within its pin box expanded by ~50% (clamped to the block), so disjoint
  inflated boxes guarantee disjoint search regions — the routes cannot overlap.
* Batches run one after another (preserving order); the nets **within** a batch
  are routed in parallel by a pool of `N` worker threads that pull nets off a
  shared queue under a mutex, each thread using its own private router state.
* Nets that need full sequential context — pinned `routing_order` nets, excluded
  (`do_not_route`) nets and `large_detour` nets — are never parallelized.

The result is identical to a sequential run: the routed geometry does not depend
on `N`, and `checkShort()` still verifies the final layout. `-threads 1` (the
default) is exactly the original sequential behavior.


# NDR constraints

The optional `-ndr <file>` is a JSON array of per-module objects. Module-level keys apply to all of a module's nets; a `nets` list overrides per net.

```json
[
  {
    "module": "BLOCK_CONC_0",
    "directions":   { "M3": "H", "M4": "V" },
    "use_pin_width": 1,
    "routing_order": ["CLK", "D"],
    "do_not_route": ["EN"],
    "obstacles": [ { "shapes": { "M2": [[100, 0, 160, 400]] } } ],
    "nets": [
      {
        "name": "CLK",
        "widths":           { "M3": 60, "M4": 72 },
        "spaces":           { "M3": 60, "M4": 72 },
        "preferred_layers": ["M3", "M4"],
        "large_detour":     "allowed",
        "virtual_pins":     [ { "M3": [[1250, 190, 1282, 222]] } ]
      }
    ],
    "clock_nets": [ { "name": "CLK", "driver": "U1/Y" } ],
    "symmetric_nets": [ ["INP", "INM"], ["OUTP", "OUTM", { "V": 1250 }] ]
  }
]
```

| Key | Scope | Meaning |
|-----|-------|---------|
| `widths` / `spaces` | module / net | Per-layer non-default metal width / spacing. |
| `preferred_layers` | module / net | Restrict routing to these layers (raises the cost of others). |
| `directions` | module / net | Per-layer routing direction (`H`/`V`/`O`). |
| `large_detour` | net | `"allowed"` lets the net route well outside its pin bounding box. |
| `routing_order` | module | Pin/route these nets first, in the given order. |
| `use_pin_width` | module | Match wire width to the pin width where it helps escape. |
| `do_not_route` | module | A list of net names to exclude from routing (kept as obstacles). |
| `obstacles` | module | Extra routing blockages, as per-layer rectangle lists (`"shapes"`); an entry with a `"nets"` list beside its shapes blocks those nets only. |
| `virtual_pins` | net | Additional routing targets (e.g. a clock spine entry). |
| `clock_nets` | module | Mark a net as a clock with a named driver for ordering. |
| `symmetric_nets` | module | Pairs of nets to route mirror-symmetrically (see [Symmetric nets](#symmetric-nets)). |
| `self_symmetric_nets` | module | Nets to route symmetric about an axis of their own: `["net"]`, or `["net", {"V": x}]` / `["net", {"H": y}]`. |
| `deviation_cost` | module | Weight of the symmetry guide penalty (default `4`); higher hugs the mirror harder. |
| `cap_critical`, `cap_weight` | net | Price the net's capacitance to substrate (see [Capacitance and coupling cost](#capacitance-and-coupling-cost)). |
| `avoid`, `avoid_distance_um`, `avoid_weight` | net | Treat the named nets' metal as soft obstacles for this net (same section). |


## Symmetric nets

`symmetric_nets` takes a list of net-name pairs that should be routed as mirror
images of one another (e.g. the two halves of a differential pair). Each entry is
`["net1", "net2"]`, optionally followed by an explicit mirror axis
`{"V": x}` (a vertical line at `x`) or `{"H": y}` (a horizontal line at `y`),
given in the NDR file's units (multiplied by `-uu`, like every NDR length):

```json
"symmetric_nets": [
  ["INP", "INM"],                 // axis auto-detected from the pins
  ["OUTP", "OUTM", { "V": 1250 }] // explicit vertical mirror axis at x = 1250
]
```

For each pair the router routes `net1` first. By default `net2` is then drawn
as `net1`'s exact mirror where that is legal, or as its mirror with a crossover
where the two nets must cross the axis (see [Routing behavior](#routing-behavior)).
Otherwise, and always with `-guidedsym`, `net1`'s solution mirrored across the
axis is a **guide** for `net2`: a *deviation cost* is added to `net2`'s A\* search
that penalises every node by its distance from the guide, so the search is pulled
toward the mirror. The two nets therefore come out mirror-symmetric wherever the
design allows it, and degrade gracefully (routing a shortest path *near* the
mirror) where obstacles make an exact mirror impossible.

* If no axis is given it is **auto-detected**: the orientation (vertical or
  horizontal) and position are taken from the two nets' pin bounding-box centres.
* Symmetric-pair nets are always routed sequentially (`net1` before `net2`) and
  are never parallelized, regardless of `-threads`.
* The guide is a soft bias, not a hard constraint, so a symmetric net never fails
  to route because of it. For every pair the log reports
  `SYMMETRY module=<m> pair=<n1>,<n2> axis=<V|H>:<pos> maxdev=<d> meandev=<d> mirrored=<share>`,
  where `maxdev`/`meandev` are the residual distance of `net2`'s route from the
  mirror (`0` = a perfect mirror) and `mirrored` is the share of `net2`'s metal
  that lies on `net1`'s mirror image (`1` = all of it). The line ends in `exact`
  for an exact mirror and in `crossover` for a mirror with a crossover. A
  self-symmetric net is reported as `SYMMETRY module=<m> self=<net> ...`.


## Capacitance and coupling cost

Two optional per-net terms, both off unless a net's NDR entry sets them. With them off the router's output is
unchanged byte for byte.

* `"cap_critical": true` with `"cap_weight": λ` (default 1): each unit of the net's wire on layer z costs
  λ · (met1 rate) · C_z / C_met1 more, where C_z is the layer's `UnitC` in the layers file (capacitance to substrate
  of a default-width wire, aF/µm). A per-layer constant, so the grid still contains a minimum-cost route. A layers
  file without `UnitC` turns the term off: this repository's `sky130.layers.json` has none.
* `"avoid": ["CLK", ...]` with `"avoid_distance_um": d` and `"avoid_weight": κ` (default 1): the committed metal
  and pins of each named net, grown by d (default twice the layer spacing) plus half this net's width, is a soft
  zone on its layer where each unit of this net's wire costs κ met1 rates more, and the named nets' metal on the
  layers just above and below is a zone at κ/2. The cost is integrated exactly along each edge, and every zone
  boundary is a grid line of the search, so the grid still contains a minimum-cost route. A net routes after
  the nets it avoids, in every pass of the reorder loop.

At `-v 1` the log reports each use: `CAPCOST net ...`, `COUPLING net ... : avoid ...`, and per connection
`COUPLING grid ...` with how many zone lines are grid lines.


# KLayout Nets panel

`klayout/pymacros/hanan_net_panel.lym` docks a **Nets** panel on KLayout's main
window: every labelled net of the current cell, broken nets first (with their
fragment counts), then by name. Selecting nets highlights them, double-click or
*Zoom to* zooms to them, and *Delete routing* (button and right-click) and
*Route* (right-click) work on the selection.

* **Open by default.** The macro runs when KLayout starts (autorun), so the
  panel is there from the first window, showing `[no layout]` until a layout
  is opened; it follows the current view and cellview from then on. Arjita >
  Nets Panel (Ctrl+Shift+N) brings it back after it was closed. Its dock is
  named `arjita_nets_dock`, so KLayout's saved window state puts it back
  where it was.
* **Tracing** is KLayout's NetTracer seeded at each label of a net, with the
  connectivity of layers.json's via stacks (`ka.NetTraceRule`,
  `ka.trace_nets`). Each net keeps the polygons it has reached in one Region
  per layer, so the "label already reached" check is a single test.
* **A cache in the layout.** The panel's summary -- per net its fragment
  count, bounding box (dbu) and labels, no polygons -- is stored as persisted
  layout meta info `hanan_nets_cache` (`bin/klayout_net_cache.py`), so it is
  saved inside the GDS / OASIS with the layout. Writing it never marks the
  layout modified. It holds a fingerprint of what the nets depend on: per
  conductor, via and label layer the distinct shape count over the hierarchy
  and the hierarchical bounding box, every cell's instance placements, the
  cell name and the dbu. Opening a layout whose cache matches lists its nets
  without tracing; otherwise the cell is traced once and the
  cache written. A net's shapes are traced only when it is selected, and then
  kept for the session.
* **Incremental updates.** Twice a second, while the panel is shown or the
  layout has a cache, the panel compares the fingerprint, a digest of the
  shown (and the edited) cell's own shapes -- which sees a wire end dragged
  inside its layer's extent, a label renamed -- and KLayout's undo state.
  When something changed, the cache is marked stale at once (a save in
  between never keeps old nets); once nothing has changed for a second, the
  conductor and via layers are XORed with the snapshot of the last trace and
  only the nets whose shapes (or, straight after opening from the cache,
  bounding boxes) or labels touch the changed area, or whose labels changed,
  are traced again. A change over 30% of the cell's area, or any failure,
  traces everything. *Refresh* always traces everything. On a big cell the
  digest is taken every few ticks only (it costs ~2 ms per 1000 shapes), so
  an edit the fingerprint cannot see may take a few seconds longer there.
  `HANAN_NETS_DEBUG=1` prints each decision.
