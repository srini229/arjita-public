# KLayout integration

Python macros for the KLayout GUI: the power grid, routing with `hanan_router`, and LVS of what is on the canvas:

- `pymacros/hanan_gen_pwr_grid.lym` -- **Generate Power Grid**: a grid of
  straps for the nets the schematic marks with `pwr_grid=1` (xschem's
  **Arjita > Toggle power-grid** sets it). The dialog lists the nets and takes
  the stride (tracks per strap), the widening (strap width as a multiple of
  the layer's width) and the bottom and top grid layers, prefilled from the
  last run (`<stem>.pwr_grid_settings.json` beside the placement). The straps
  are cut around the metal already there, stitched with vias where they cross
  and labelled with their net, so the router treats the grid as one more piece
  of that net: draw it before routing. `shield=<net>` beside `pwr_grid=1` puts
  a strap of that net on each side of the net's straps. One Undo step; the
  router binary is not needed.
- `pymacros/hanan_complete_net.lym` -- **Route Net** (Ctrl+Shift+M; its dialog
  is still titled "Complete Net"): select a shape on a broken net and route
  that net. Optionally follows a corridor drawn as a Path on layer 996/0, with
  a pitch (corridor width) and a guide weight (pull toward the drawn line):
  the corridor drawn for the net, else the nearest free one.
- `pymacros/hanan_complete_all_nets.lym` -- **Route All Nets**: every broken net
  in the open hierarchy, each along the corridor drawn for it; the other nets
  pick the nearest free corridor, if any. A flat placement's buses
  (`route_bus`) are routed first, each as a bus.
- `pymacros/hanan_route_hierarchy.lym` -- **Route Hierarchy**: a hierarchical
  placement (Place & Legalize on the top of a hierarchical schematic),
  bottom-up and every cell once: the leaf cells as Route All Nets routes a
  flat design, each upper cell with its children's labels renamed to the nets
  they meet in it. It needs xschem's netlist of the top schematic (`<top>.sp`)
  beside the placement, asks nothing, and reports the cells routed and, per
  cell, the nets still open and any shorts. One Undo step. For a flat layout
  it points to Route All Nets.
- `pymacros/hanan_create_corridor.lym` -- **Create Corridor** (Ctrl+Shift+C):
  select one net in the Nets panel, run it, and draw the corridor: it makes
  996/0 the current layer and starts the path tool (click the points,
  double-click the last). The finished path is tagged with the net (GDS
  property 102 = `net:<name>`) and the tool goes back to Select. A tagged
  corridor is its net's alone, so corridors that overlap or start at the same
  pin no longer depend on which is nearer. With no net selected the path is a
  free corridor. A second corridor drawn for a net retires its first
  (`net-old:<name>`: it steers nothing; delete it when no longer wanted). To
  see a corridor's net: select it, Q, User Properties.
- `pymacros/hanan_route_bus.lym` -- **Route as Bus...**: the nets of the
  selected shapes (two or more) as one bus. The dialog sets their order, the
  name, the shield pattern (none / edges / every, or G and S typed), layers,
  width, spacing, tolerance, shield net and meander room (prefilled from
  layers.json), and can make a selected path on layer 996/0 the bus's guide.
  OK stores the bus with the flat placement (lost at the next placement unless
  the schematic sets `route_bus` too), routes it and shows the result. Also on
  the canvas right-click: **Route Selected Nets as Bus...**.
- `pymacros/hanan_net_panel.lym` -- **Nets Panel** (Ctrl+Shift+N): every
  labelled net, broken ones first. Right-click on the selected nets: **Route**
  or **Delete routing** (the router-made wires only).
- `pymacros/hanan_net_context_menu.lym` -- runs at startup. Select shapes on
  the nets (a pin, a label, a routed segment), then right-click on one of the
  selected shapes: **Route Selected Nets**, **Delete Routing of Selected
  Nets**, **Shield Selected Nets...** or **Route Selected Nets as Bus...**. A
  routed segment names its net by its tag, so it works even when cut off from
  every label. KLayout 0.30 has no right-click menu on the layout itself, so a
  plugin pops this one up; a right-click anywhere else, or with nothing
  selected, is left to KLayout.
- `pymacros/hanan_run_lvs_placement.lym` -- **Run Magic LVS (placement)**
  (Sky130 menu): Magic and netgen on the layout as it is in KLayout, routing
  included, saved or not. It writes the layout to `<top>_lvs.gds` beside the
  placement's LVS netlist (`<top>.lvs.sp`, which has the dummy devices of the
  arrays that xschem's own netlist lacks; it asks for a netlist only when
  there is none), runs `$MAGIC_LVS_SCRIPT <gds> <netlist> <top>` there and
  shows netgen's verdict from `comp.out`: "Circuits match uniquely.", or "LVS
  FAILED" with the mismatches. Property errors count as a failure. `env.sh`
  sets `$MAGIC_LVS_SCRIPT` to `placer/bench/circuits/run_magic_lvs_ind.sh`;
  unset, it is `/cad/share/pdk/scripts/run_magic_lvs.sh`.

All are thin: the logic is in `../bin/` (`klayout_*.py` and
`gen_pwr_grid.py`). Routing paints wiring only: a
layout saved after routing lists no layer the technology does not have,
besides the corridor layer 996/0.

## Install

    ./install.sh                  # at the repository's root: builds the router,
                                  # symlinks the macros into ~/.klayout/pymacros

Then restart KLayout (or Macros > Macro Development > reload). The macros appear
under the **Arjita** menu (Route as Bus... and Run Magic LVS (placement) under
**Sky130**); open the layout in editor mode (`klayout -e`).

## Locating the router

The macros hard-code no path to the router. Each one looks in its **own
repository first**: the macro's real location (a symlink in `~/.klayout/pymacros`, as
`install.sh` makes, is followed) is `<repo>/router/klayout/pymacros/`, so

- the router binary is `<repo>/router/hanan_router` when it is built; else
  `hanan_router` on `$PATH`; else `$HANAN_ROUTER_DIR/hanan_router`;
- the Python modules a macro uses (its `ROUTER_MODULES`:
  `klayout_autocomplete.py`, `klayout_net_actions.py`, `klayout_net_cache.py`,
  `gen_pwr_grid.py` and so on) come from the first of `<repo>/router/bin`, `$HANAN_ROUTER_DIR/bin` (or the dir
  itself), next to the router binary (`<dir>/bin/` or `<dir>/`) that has
  **every** module that macro needs.

So a shell that still sets `$HANAN_ROUTER_DIR` to an older checkout (whose
`bin/` lacks a newer module such as `klayout_net_cache.py`) does not break the
Nets panel; `$HANAN_ROUTER_DIR` serves macros that were copied elsewhere (the
Docker image copies them into KLayout's own `pymacros`). The modules are put
first on `sys.path` and reloaded on every run; a copy loaded earlier in the
session from another directory is dropped. When nothing has them, the warning
(and its `nets:` / `route:` line on stdout) names the module that failed and
its error, or each directory tried and the files it lacks. The lookup block is
identical in every macro.

`$HANAN_LAYERS_JSON` names the technology's layers.json (the file `-d` takes);
it defaults to `placer/bench/primitives/lib/sky130.layers.json` beside the
router.

`source env.sh` (at the repository's root) sets both. To set them by hand, do
it where KLayout will see them, e.g. in the shell that starts it, or a wrapper:

    export HANAN_ROUTER_DIR=/path/to/arjita/router
    export HANAN_LAYERS_JSON=/path/to/arjita/placer/bench/primitives/lib/sky130.layers.json
    klayout -e design.gds
