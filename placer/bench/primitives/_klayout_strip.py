"""Runs inside `klrun`. argv = [pcell, params_json, out_gds]: a bare multi-finger FET --
diffusion with a contact on every S/D column and a gate head on every finger, no met1
pins -- the diffusion strip a standard-cell row (bench/circuits/stdcell_rows.py) is
built from. Prints {"w", "h"}."""
import json
import os
import pya

pcell, params_json, out_gds = argv                            # noqa: F821 (klrun injects)
params = json.loads(params_json)
params["route_to_m1"] = False
params["label_pins"] = False
ly = pya.Layout()
ly.dbu = 0.001
top = ly.create_cell(os.path.splitext(os.path.basename(out_gds))[0])
decl = LIB.layout().pcell_declaration(pcell)                  # noqa: F821
pv = ly.add_pcell_variant(LIB, decl.id(), params)             # noqa: F821
top.insert(pya.CellInstArray(pv, pya.Trans()))
ly.flatten(top.cell_index(), -1, True)
bb = top.bbox()
top.transform(pya.Trans(pya.Trans.R0, -bb.left, -bb.bottom))
ly.write(out_gds)
print(json.dumps({"w": bb.width(), "h": bb.height()}))
