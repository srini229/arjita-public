"""Runs inside `klrun`: an interleaved FET group -- the drawing is
cells/interleave_layout.py (the sky130 PCell package), shared with the
fet_array PCell's interleaved arrangements; see its docstring.

argv = [pcell, params_json, grid_json, labels_json, out_gds, out_sidecar, sym?, ring_net?]
  ring_net    non-empty: fet_array's own guard ring round it (cells/fet_array.add_ring),
              its met1 pads labelled with this (body) net -- re-homed to (0, 0)

Writes the flat GDS (lower-left at 0,0, pins labelled on their met2 tracks)
and the sidecar JSON."""
import json
import os

from cells import interleave_layout
from cells.fet_array import ring_cell

pcell, params_json, grid_json, labels_json, out_gds, out_sidecar, *rest = argv  # noqa: F821
ring_net = rest[1] if len(rest) > 1 else ""
ly, top, side = interleave_layout.build(LIB, pcell, json.loads(params_json), json.loads(grid_json),  # noqa: F821
                                        json.loads(labels_json), sym=bool(rest) and rest[0] == "1",
                                        name=os.path.splitext(os.path.basename(out_gds))[0])
if ring_net:
    ring_cell(ly, top, side, "p" if pcell == "pfet" else "n", ring_net)
ly.write(out_gds)
with open(out_sidecar, "w") as f:
    json.dump(side, f)
print(json.dumps({"w": side["w"], "h": side["h"]}))
