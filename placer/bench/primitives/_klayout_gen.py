"""Runs inside `klrun`. Reads argv = [pcell, params_json, nf, m, out_gds, kind]."""
import json
import os
import pya

pcell, params_json, nf, m, out_gds, kind = argv          # noqa: F821 (klrun injects)
_cell_name = os.path.splitext(os.path.basename(out_gds))[0]
params = json.loads(params_json)
if kind == "fet":
    params.setdefault("gate_con_pos", "alternating")
    params["nf"] = int(nf)
    params["m"] = int(m)
    params["route_to_m1"] = True
    # label_pins stays at its default (True): abstract_gds() below matches
    # these very S/D/G/B text labels to shapes to derive this device's pin
    # terminals, so the cached lib/*.gds this script writes must keep them.
    # The labels are a problem only in the FINAL assembled/placed output
    # that hanan_router scans for net names -- that's handled downstream
    # (xschem_place.py's _assemble() / sfp_build_pcells.py), not here.

ly = pya.Layout(); ly.dbu = 0.001
top = ly.create_cell(_cell_name)
decl = LIB.layout().pcell_declaration(pcell)                 # noqa: F821
pv = ly.add_pcell_variant(LIB, decl.id(), params)            # noqa: F821
top.insert(pya.CellInstArray(pv, pya.Trans()))
ly.flatten(top.cell_index(), -1, True)

bb = top.bbox()
top.transform(pya.Trans(pya.Trans.R0, -bb.left, -bb.bottom))
ly.write(out_gds)
print(json.dumps({"w": bb.width(), "h": bb.height()}))
