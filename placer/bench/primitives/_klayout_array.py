"""Runs inside `klrun`: one FET multiplier array -- R stacked rows of the same
ring-less FET PCell, wired into one device by drawn stripes (no routing).
The drawing itself is cells/fet_array_layout.py (the sky130 PCell package),
shared with the fet_array PCell; see its docstring for the structure.

argv = [pcell, params_json, rows_json, gap_nm, diode, gate_tie, gate_every, out_gds, out_sidecar,
        gate_bottom, sym_sd, gr?]
  rows_json   [fingers per row, bottom row first]; every row >= 2 fingers
  gap_nm      row clearance for gate_tie "metal" (the island's in-group DRC gap)
  diode       "1": gate and drain tied (the G bars run on to the D stripe)
  gate_tie    "poly": mirrored rows, shared bars, straight poly between rows
              (only gate-contact rows have contacts); "metal": every row has
              gate contacts, tied by an li1 stripe
  gate_every  gate_tie "poly": gate contacts on every N-th row from the top
              (0: the top row only)
  gate_bottom "1": gate_tie "poly", the bottom row gets gate contacts too
  sym_sd      "1": gate_tie "poly", S/D-symmetric gate coupling
  gr          "1": fet_array's own guard ring round it (cells/fet_array.add_ring),
              its met1 pads labelled B -- the cell is then re-homed to (0, 0)

Writes the flat, labelled GDS (lower-left at 0,0) and the sidecar JSON that
sfp_build_pcells.py uses to build the very same array from live PCells.
"""
import json
import os

from cells import fet_array_layout
from cells.fet_array import ring_cell

(pcell, params_json, rows_json, gap, diode, gate_tie, gate_every, out_gds, out_sidecar,
 gate_bottom, sym_sd, *rest) = argv  # noqa: F821
gr = bool(rest) and rest[0] == "1"
ly, top, side = fet_array_layout.build(LIB, pcell, json.loads(params_json), json.loads(rows_json),  # noqa: F821
                                       gap=int(gap), diode=diode == "1", gate_tie=gate_tie,
                                       gate_every=int(gate_every), gate_bottom=gate_bottom == "1",
                                       sym_sd=sym_sd == "1",
                                       name=os.path.splitext(os.path.basename(out_gds))[0])
rows = json.loads(rows_json)
side.update(fingers=sum(rows), nrows=len(rows), gap=int(gap), diode=diode == "1", gr=gr)
if gr:
    ring_cell(ly, top, side, "p" if pcell == "pfet" else "n", "B")
top.write(out_gds)          # the array alone, not the probes' leftover variants
with open(out_sidecar, "w") as f:
    json.dump(side, f)
print(json.dumps({"w": side["w"], "h": side["h"]}))
