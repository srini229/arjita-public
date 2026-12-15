"""Emit the hanan_router technology abstraction for sky130 (sky130.layers.json).

This is a deliberately abstracted 6-metal signal-routing view of sky130A
(li1 + met1..met5). The real DRC deck (bench/pdk/.../drc/sky130B.lydrc) stays
the source of truth for legality; this file only feeds the global router and
the primitive extractor.

Sources:
  - width / pitch / preferred-direction: sky130_fd_sc_hd__nom.tlef
    (/cad/share/pdk/sky130A/libs.ref/sky130_fd_sc_hd/techlef/sky130_fd_sc_hd__nom.tlef),
    LAYER routing entries, um -> nm (x1000), snapped to the 5 nm grid.
  - GDS layer/datatype numbers: bench/pdk/sky130_klayout_pdk/python/cells/layers_def.py
    (li=67/20, m1=68/20, m2=69/20, m3=70/20, m4=71/20, m5=72/20; *_lbl datatype 5;
     mcon=67/44, via1=68/44, via2=69/44, via3=70/44, via4=71/44).
  - sheet resistance: sky130 RESISTANCE per-square from the tlef, in milliohm/sq.

UnitR / R convention
  UnitR.Mean and R.Mean are expressed in **milliohm per square** (mOhm/sq).
  hanan_router/test/layers.json (mock FinFET PDK) uses small dimensionless
  integers (metal Mean 6..50, via Mean 6..25); expressing the real sky130
  sheet-R in mOhm/sq keeps the metal values in that same 2-3 digit band
  (met1 = 125, met3 = 47, met5 = 29) so the router's relative weighting is
  unchanged, while li1 (12800 mOhm/sq = 12.8 Ohm/sq) is legitimately an order
  of magnitude worse, as local interconnect really is.
"""
import json
import pathlib

# Layer names follow the hanan_router convention: routing metals are "M<n>" and
# vias "V<n>" (its LEF parser drops any OBS shape whose LAYER token does not
# start with 'M'/'V' -- see hanan_router/src/Netlist.cpp ~L313 -- and several
# escape/adjacency paths key off the same prefix). li1 is deliberately kept as a
# non-M name: it is below `bottom_signal_routing_layer` (M1), the router never
# routes on it, and keeping it non-M/V mirrors the router's own test PDK
# (Poly/Fin/Lisd) so full-device li1 blankets are not treated as obstacles.
# GDS layer/datatype numbers are unchanged (sky130): li=67/20, m1..m5=68..72/20,
# mcon=67/44, via1..via4=68..71/44.
# (name, gds_layer, draw_dt, label_dt, direction, width_nm, pitch_nm, sheetR_mOhm_sq,
#  min_area_nm2 -- the tlef's AREA rule: li.6, m1.6, m2.6, m3.6, m4.4a, m5.4,
#  min_space_nm -- li.3 0.17, m1.2/m2.2 0.14, m3.2/m4.2 0.3, m5.2 1.6, +10 nm
#  for the 5 nm snap. Without it hanan_router spaces wires at pitch - width:
#  met2 0.32 um, which ruled out every legal via1 next to a narrow FET's
#  met2 S/D bars and sent the inverter's input net round the cell)
_METALS = [
    ("li1", 67, 20, 5, "V", 170, 460, 12800, 56100, 180),
    ("M1",  68, 20, 5, "H", 140, 340, 125, 83000, 150),
    ("M2",  69, 20, 5, "V", 140, 460, 125, 67600, 150),
    ("M3",  70, 20, 5, "H", 300, 680, 47, 240000, 310),
    ("M4",  71, 20, 5, "V", 300, 920, 47, 240000, 310),
    ("M5",  72, 20, 5, "H", 1600, 3400, 29, 4000000, 1610),
]
# (name, gds_layer, draw_dt, lower, upper, size_nm, space_nm, enc_a_nm, enc_p_nm)
# hanan_router draws a via's pad on each metal as the cut grown by VencA on
# both x sides and VencP on both y sides (Router.cpp: w + 2*VencA by
# w + 2*VencP), and also offers it turned 90 degrees -- so enc_a / enc_p are
# PER-SIDE enclosures on the two axes, emitted as VencA / VencP:
#   V1: via.4a / m2.4 0.055, via.5a / m2.5 0.085 on the other pair -> 55 / 85
#       (a 0.26 x 0.32 pad: it fits a 0.27 um pin bar lengthwise; the 65 / 90
#       this used to emit made 0.28 x 0.33 pads that fit no such bar, and the
#       router routed off the bar's end instead)
#   V2: m3 enc via2 0.065 (m3.4) dominates m2's 0.040 -> 70 / 90
#   V3: m4 enc via3 0.065 (m4.3) -> 70 / 95
_VIAS = [
    ("V0", 67, 44, "li1", "M1", 170, 190,  40,   0),
    ("V1", 68, 44, "M1",  "M2", 150, 170,  55,  85),
    ("V2", 69, 44, "M2",  "M3", 200, 200,  70,  90),
    ("V3", 70, 44, "M3",  "M4", 200, 200,  70,  95),
    ("V4", 71, 44, "M4",  "M5", 800, 800, 130,   0),
]

LIB_PATH = pathlib.Path(__file__).resolve().parent / "lib" / "sky130.layers.json"


def build() -> dict:
    abstraction = []
    for name, gl, dd, ld, direction, w, p, r, area, space in _METALS:
        abstraction.append({
            "Layer": name,
            "GdsLayerNo": gl,
            # Net: sky130's non-mask "<metal>.net" purpose (x/23). Internal
            # (non-pin) net names go there: the router and KLayout macros read
            # it, Magic ignores it, so it never turns into an LVS port.
            "GdsDatatype": {"Draw": dd, "Pin": ld, "Label": ld, "Net": 23, "Blockage": 6},
            "Direction": direction,
            "Pitch": p,
            "Width": w,
            "MinArea": area,
            "MinSpacing": space,
            "Offset": 0,
            # milliohm/sq -- see module docstring "UnitR / R convention"
            "UnitR": {"L_3Sigma": round(r * 0.8, 3), "Mean": r,
                      "U_3Sigma": round(r * 1.2, 3)},
        })
    for name, gl, dd, lo, hi, size, space, enc_a, enc_p in _VIAS:
        abstraction.append({
            "Layer": name,
            "GdsLayerNo": gl,
            "GdsDatatype": {"Draw": dd},
            "Stack": [lo, hi],
            "WidthX": size,
            "WidthY": size,
            "SpaceX": space,
            "SpaceY": space,
            "VencA_L": enc_a,
            "VencA_H": enc_a,
            "VencP_L": enc_p,
            "VencP_H": enc_p,
            "R": {"L_3Sigma": 3, "Mean": 5, "U_3Sigma": 8},
        })
    return {
        "_comment": "sky130A signal-routing abstraction for hanan_router; "
                    "generated by bench/primitives/gen_layers.py from "
                    "sky130_fd_sc_hd__nom.tlef.",
        "ScaleFactor": 1,
        # SkyWater periphery rule x.1b: drawn data on a 0.005 um grid. The
        # router snaps the grid lines it invents (corridor seeds) onto this.
        "ManufacturingGrid": 5,
        "design_info": {
            "top_signal_routing_layer": "M4",
            "bottom_signal_routing_layer": "M1",
        },
        "Abstraction": abstraction,
    }


def main() -> None:
    LIB_PATH.parent.mkdir(parents=True, exist_ok=True)
    LIB_PATH.write_text(json.dumps(build(), indent=1) + "\n")
    print(f"wrote {LIB_PATH}")


if __name__ == "__main__":
    main()
