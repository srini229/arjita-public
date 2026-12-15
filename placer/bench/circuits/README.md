# The xschem flow (`placer/bench/circuits`)

The schematic's netlist goes through the placer and comes back as a KLayout
layout of live PCells, linked to the schematic.

* `xschem_place.py` -- what **Arjita > Place & Legalize...** runs: device cells
  (`sp2placement.py`, `../primitives/`), global placement (`../../sfp/`,
  `../../place.py`), legalization, the placement file KLayout builds from.
  `hier_place.py` does the same bottom-up for a hierarchical schematic;
  `eco.py` works out what an incremental placement keeps.
* `xschem_macros/` -- xschem's **Arjita** menu (`symm_shortcut.tcl`, then
  `sfp_place.tcl` and what it sources: the two files `install.sh` prints for
  xschemrc); `xschem_symbols/` -- the flow's own symbols (`ind_spiral.sym`).
* `klayout_macros/` -- the KLayout side: the builder (`sfp_build_pcells.py`,
  `sfp_layout_builder.py`), the link (`arjita_link_app.py`, `eco_apply.py`) and
  the **Arjita** menu entries (`arjita_*.lym`). `arjita_link.py` is the link's
  record and mailbox, shared by both sides.
* `topology.py`, `topologies.yaml` -- **Detect primitives** and **Save
  schematic as topology...**; `circuit_classes.py`, `classes/` -- circuit
  classes.
* `run_magic_lvs_ind.sh`, `lvs_inductors.py` -- Magic LVS with spiral
  inductors made comparable (`$MAGIC_LVS_SCRIPT`).

## The xschem <-> KLayout link

Place & Legalize opens KLayout once and then keeps it in step: each new
placement of the schematic is sent to the KLayout linked to it, through a
mailbox beside the schematic (`arjita_work/link/`). The link is saved with
the layout (KLayout meta info, plus `<layout>.arjita.json`), so a layout
saved and reopened later -- in any KLayout with the link macros installed --
links itself again.

When the schematic has no layout yet, the KLayout that Place & Legalize
starts saves its first build as `<schematic>.oas` beside the schematic
(in `arjita-gui`, inside the working folder), so **File > Save** writes there
and the launcher's **Save** packs it into the `.arjita`. An existing file of
that name is never overwritten: the status bar says so, and File > Save As...
picks another.

- **Arjita > Open Schematic** (KLayout): brings the schematic up in xschem (asks a
  running xschem, or starts one).
- **Arjita > Link to Schematic...** (KLayout): links a layout that has no link yet.
- **Arjita > Place & Legalize...** (Ctrl+Shift+P) opens a dialog: **Auto
  place on save** and the **Effort** (auto, fast, normal, high) are kept for
  the session, also when the dialog is closed without placing; **From
  scratch** is off every time it opens. **Place** (or Return) places.
- **Place & Legalize** (and a save, with **Auto place on save**
  ticked: it is off by default) is incremental when the
  linked layout has been built: KLayout writes what its layout shows now
  (hand moves included) and the placer starts from it. Unchanged devices
  keep their position and their wiring. A device you resized -- with its
  symmetric partner or interleave group -- is placed again, pushing its
  neighbours as little as it can. A device you added is placed near what it
  connects to; one you removed is deleted. Nothing is auto-routed.
- What is ripped up: the wiring of every net whose connections changed, and
  any wiring touching the changed area. A supply net appears among the
  changed nets whenever a device on it comes or goes, so it is ripped only near the change; its
  other wiring stays. Power-grid straps that go are reported (run Generate
  Power Grid again).
- Hand-drawn wiring (metal and vias you drew in the top cell) is tagged to
  the net it reaches and then treated like router wiring: kept, or ripped
  with its net. A shape that touches two nets (a short) or reaches none
  (floating) is reported and left as drawn, never deleted. Untagged wiring
  in the changed area is reported too.
- Your own labels and fill boxes are never deleted: the builder marks the
  ones it draws and replaces only those. The exception is a net's own label
  sitting on wiring that is ripped with it, where a supply is ripped near the
  change or a bus goes as a whole (shield lines included; route it again as
  one bus); the summary counts those. In a
  layout built before the marking, texts and boxes identical to the
  builder's, and ring cells by name, are replaced; the first update (while
  the layout has no marked decorations) says in the summary dialog / xschem
  message how many others were kept.
- Placing an unchanged schematic again does nothing: no Undo step, no change
  to the layout.
  Otherwise the update is one Undo step (Edit > Undo takes all of it back).
- When the incremental placement cannot keep the layout and falls back to a
  full re-placement, KLayout treats it like a from-scratch placement: it
  asks first when the layout has wiring.
- After an update, KLayout shows a summary dialog (kept / resized / added /
  removed / moved devices, the nets to route again, hand-drawn shapes
  removed, shorts and floating pieces) -- a status-bar line when nothing
  was ripped -- and selects the ripped nets in the Nets panel. xschem shows
  the counts, the nets to route again and the notes in a message (shorts and
  floating pieces only in KLayout). Route them with right-click Route or
  Route All Nets.
- **From scratch**, ticked in the Place & Legalize dialog, places everything
  anew and rebuilds the layouts linked to that schematic. If a layout has
  any wiring -- routed nets, a power grid, metal or vias you drew in its
  top cell -- you are asked first; Edit > Undo brings it back. A
  hierarchical schematic is always placed from scratch.
- Every device is a live PCell of the `skywater130` library. A multiplier
  (m > 1) the placer draws in several rows, and every interleaved group
  (`interleave=`, `interleave_sym=1`), is one `fet_array` instance:
  Arrangement `array`, `interleave` or `interleave_sym`, with the group's
  `source` and one `devices` line per member. A one-row m > 1 device stays an
  `nfet`/`pfet`. The instance draws exactly the cell the placer chose.
- Edit an array on the canvas (double-click it): `rows`, `gate_tie`,
  `gate_every`, `gate_bottom`, `sym_sd`, `label_pins` and `gr` (the array's
  own guard ring) are layout choices. The next incremental placement keeps
  them, with the new outline. A row count the group or array does not offer
  is chosen again, with a note. `device`, `type`, `w`, `l`, `fingers`,
  `diode`, `bulk`, the arrangement, `source` and `devices` come from the
  schematic: an edit to one of them is put back, and the summary says so
  (`gap`, the space between rows, is the placer's and is set again without a
  note). A from-scratch placement ignores both kinds.
  - A matched pair (`symm=`) keeps one shape: make a layout edit on both
    devices. An edit on one alone is not kept -- the pair's cell is chosen
    again, one for both -- and the summary says so.
  - `label_pins` (Label S/G/D) on a plain array is put back, with a note:
    its S/G/D texts would make the router join same-named terminals of
    different devices. An interleaved group labels its real nets; there it
    is kept.
  - After a `rows` edit, `<stem>.lvs.sp` (its dummy devices) is stale until
    the next placement: run Place & Legalize before LVS.
  - `rows` = 1 turns the device into a plain `nfet`/`pfet` at the next
    placement; only a from-scratch placement (or a schematic change to that
    device) makes it multi-row again.
- A hierarchical schematic is built live too, bottom-up: each leaf cell from
  its own placement file (`arjita_work/<top>_hier/<leaf>/`), the composite
  levels as instances of them. When a leaf's placement file is missing (an
  unpacked bundle without its work files), the builder loads the placed GDS
  instead and says so.
- A KLayout in viewer mode changes nothing: switch to editor mode and run
  Place & Legalize again (or save the schematic, with Auto place on save
  ticked). Several schematics can share a folder; each
  placement goes to its own layout.
- The `<layout>.arjita.json` sidecar is written when you save the layout.

Install the KLayout macros once, with `install.sh` at this repository's root:
it symlinks them into `~/.klayout/pymacros`; the macros find this checkout
through the symlink (their own location first: a shell's `$SFP_ROOT`,
`$HANAN_ROUTER_DIR` or `$ARJITA_ROOT` may still name an older checkout), else
through `$SFP_ROOT` (a copied macro).

## Design bundles (.arjita)

A `.arjita` file is one zip per cell: its schematic, symbol, its own layout
level (OASIS, with sub-cells as abstracts), floorplan entry and a manifest.
A hierarchical design is a nested tree of them, one folder per cell; a cell
used again elsewhere is a small `.arjita-ref` pointer, not a copy. The
primitive cache, the PDK and the link's heartbeats are never bundled; the
placer's work files (`arjita_work`) only with `--with-cache` (never its
`link/` mailbox, `*.log` files or the router's kept logs, `route_logs/`). The top
bundle also carries the design folder's other files (testbenches, models,
`topologies.yaml`, notes; subfolders too) as `extras/`, restored at the same
paths; `info` lists them. Not carried: hidden files and folders (any path
component starting with `.`), `arjita_work/`, symbolic links,
`.arjita`/`.arjita-ref` files, `.bak`, every `*.lock*` name, `<cell>.oas` and
its `.arjita.json`; skipped with a warning: files over 50 MB, files named
`xschemrc`, and a file whose path differs only in case from another's
(`Notes.txt` and `notes.txt`: the first in sorted order is kept). `unpack`
refuses a bundle whose extras have a hidden component or differ only in case
(before writing anything). More than 500 extra files, or more than 200 MB of
them in total, is refused with a message naming the folder, the count and the
size: pack with `--no-extras`, or move the design into its own folder. Every
pack reports `carried N extra files (X MB)`. `unpack --force` into an existing
folder checks every path it will write (a folder where a file goes, a file or
symbolic link on the way) before the first write.

The CLI and the launcher live in `gui/` at this repository's root (on PATH
after `source env.sh`). From the root:

    arjita pack demo/4_ldo/ldo.sch -o designs       # -> designs/ldo/ldo.arjita (+ children, if any)
    arjita unpack designs/ldo/ldo.arjita -o work/ldo [--open]
    arjita info designs/ldo/ldo.arjita               # the cell tree

`pack` also takes `--with-cache`, `--single` (this level only),
`--no-extras` (none of the folder's other files) and `--force` (write over a
bundle already there).
`unpack --open` starts xschem on the schematic and KLayout on the layout,
which links itself. The same is in the menus: xschem's **Arjita > Export
design (.arjita)... / Import design (.arjita)...**, and KLayout's **Arjita >
Export design (.arjita)** for a linked layout; both ask to save unsaved
edits first (or export the saved file), always carry the extras, and show the
extras line or the refusal.

**`arjita-gui [design.arjita]`** (`gui/bin/arjita-gui`) opens a design like a document. It
unpacks it into a private working folder (`~/.cache/arjita/work/`, or
`$ARJITA_WORK_ROOT`, or the folder chosen in **Settings...**) and starts xschem
on it, and KLayout when the design has a layout (Place & Legalize starts it
otherwise). The window shows
the cell tree and three tabs: the Arjita log, xschem (its output, plus a
line under it that sends Tcl to xschem, e.g. `xschem load ...`) and KLayout
(its output, live). There the link prints every status message, note, dialog
text and placement or ECO summary as one line starting `arjita-link: `, e.g.
`arjita-link: Linked to <schematic>`, and Export `arjita-export: `. The
router's macros (Route All Nets, Route Net, the Nets right-click and panel)
print the router's own log as it routes, `hanan_router: <line>`, then one
`route: <net>: completed (3 pieces -> 1, 12 shape(s) added)` line per net
(Route Net on a single net: `route: '<net>' completed: 3 pieces -> 1, 12
shape(s) added.`), the summary and every dialog's text (`pwr-grid: ` and
`lvs: ` for those macros; the status bar and dialogs are unchanged). Both
tools run with `PYTHONUNBUFFERED=1` (KLayout's embedded Python would otherwise
hold its output until it exits), as do `unpack --open` and the KLayout that
Place & Legalize starts (its output: `arjita_work/klayout_launch.log` beside
the schematic). `$ARJITA_KLAYOUT_ARGS` (shell-split) adds arguments to
KLayout's command line in the launcher and `unpack --open`, e.g.
`ARJITA_KLAYOUT_ARGS="-d 10"` for KLayout's own debug log (`-d 21` and up is
very verbose).
- **Save** (Ctrl+S) packs the working folder back into the same tree. Only
  the levels that changed are rewritten (an edited cell and its parents),
  and each rewritten file keeps one `.bak`. Save packs the layout KLayout
  last *saved*: if KLayout or xschem still holds unsaved edits, it asks you
  to save there first. Only the top level's layout is taken from KLayout:
  edits in a KLayout linked to a child cell's schematic (e.g. after
  `xschem load` of a child and Place & Legalize) are not saved. The title
  shows `*` while the working folder differs from the file, including a
  file you added to it (it travels as an extra). A KLayout that sends no
  link heartbeat, or cannot tell, counts as possibly unsaved: Save and Quit
  ask. Save uses the extras limits too: over them, it says so and writes
  nothing. Save, Save As..., New and Export write the extras line to the log.
- **The lock**: an open design has `<name>.arjita.lock` beside it. A second
  launcher on the same file offers a read-only copy (Save As... can keep its
  changes elsewhere). The dialog names the lock file and offers **Remove
  stale lock...** (after a confirmation) for a lock no launcher holds any
  more, e.g. one left by a container that has gone: its host cannot be
  checked, so it is never removed on its own. It is never offered (and never
  done) for a live lock: one of this host whose launcher's pid runs, or one
  whose working folder (`<work>/arjita_work/link/`) has a fresh heartbeat
  from xschem or KLayout -- checked when offering and again when removing.
  Open also refuses (for Recover and Discard alike) a working folder in
  which another session still beats: the folder is left as it is.
- **Settings...** (toolbar) chooses two folders, each with a Browse...
  button: **Working folders**, where opened designs are unpacked (default
  `~/.cache/arjita/work`), and **Primitive cache**, where the placer keeps
  the device cells it generates (default `~/.cache/arjita/primitives`). They
  are kept in `${XDG_CONFIG_HOME:-~/.config}/arjita/settings.json` (written
  atomically; a missing or unreadable file means the defaults, and an
  unreadable one is reported in the Arjita tab). Each value is the
  environment variable when it is set (`$ARJITA_WORK_ROOT`,
  `$ARJITA_PRIMITIVE_CACHE`; the field is then read-only and says "set by
  $VAR"), else the file's, else the default; an empty field means the
  default. Save creates the folders and refuses one it cannot create or
  write, and a working-folder location that is, is inside or contains a
  folder of the open design. A new working-folder location is used from the
  next Open: the open design keeps its folder until it is closed, and
  unsaved changes left in the old location are offered for recovery only
  with the old location set. The primitive cache reaches xschem and KLayout
  as `$ARJITA_PRIMITIVE_CACHE` when the launcher next starts them (Restart
  in their tab, or the next Open), so the placements they start use it; an
  xschem started outside the launcher reads only the environment variable.
  A cell missing from the cache is drawn by its own KLayout run, about a
  second each; a placement draws the ones it lacks side by side, one run
  per CPU (`$ARJITA_DRAW_JOBS` for another number; 1: one after another).
- **In a container**, set `ARJITA_WORK_ROOT` to a mounted folder, so the
  working folders (and the recovery of unsaved edits) survive the container;
  a stale lock from a previous container is removed from the lock dialog.
- **A running placement** (Place & Legalize, or the automatic one after a
  schematic save) writes into the working folder: Save, Save As... and Quit
  first ask to wait for it or stop it.
- **Quit** asks Save / Discard / Cancel when something is unsaved, then
  stops xschem (and its placement) and KLayout and removes the lock. A
  KLayout that xschem's Place & Legalize started is not the launcher's: close
  it yourself (the launcher keeps the folder while it runs). If the launcher
  dies, the working folder stays; the next Open offers to recover it when it
  differs from the saved design.
- **Restart** (under each tool's tab) asks first when that tool has unsaved
  edits.
- Save As..., New from schematic... and Export... (with the cache, this
  level only, or without "Include the other files in the design folder",
  on by default) are on the toolbar.

The launcher needs PyQt5: `pip install PyQt5` (in the Arjita image, the
Debian package `python3-pyqt5`).
