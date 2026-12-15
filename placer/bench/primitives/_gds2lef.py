#!/usr/bin/env python3
"""GDS -> router LEF. Adapted from hanan_router/bin/gds2lef.py to be importable.

`gds_to_lef(gds_path, layers, out_path, scale)` takes the layers *dict* (as
produced by `bench.primitives.gen_layers.build()` or loaded from
`lib/sky130.layers.json`) and writes a bare concatenation of MACRO blocks in
the format `hanan_router` / `inputs_symm_1/*.lef` expect:

  * per-MACRO `UNITS / DATABASE MICRONS UNITS 1000; / END UNITS`
  * all coordinates as integer nanometres (scale = 1000 * micron)
  * `OBS` carries every routing-layer draw shape not claimed by a pin label
  * no top-level `VERSION` / `END LIBRARY`
"""
import argparse
import json
from collections import defaultdict

import gdstk


def _i(v):
    return int(round(v))


def gds_to_lef(gds_path, layers, out_path, scale=1000.0):
    if isinstance(layers, str):
        with open(layers) as fp:
            layers = json.load(fp)

    rev_map = {}
    routing_layers = set()
    # sky130 pr_boundary is 235/4 (layers_def.py pr_bound_layer); overridden
    # below if the layers dict carries an explicit Boundary entry.
    boundary_key = (235, 4)
    for entry in layers.get("Abstraction", []):
        name = entry.get("Layer")
        gno = entry.get("GdsLayerNo")
        dtmap = entry.get("GdsDatatype", {})
        if name is None or gno is None:
            continue
        for purpose, dt in dtmap.items():
            rev_map[(gno, dt)] = (name, purpose.lower())
        if "Direction" in entry:
            routing_layers.add(name)
        if name == "Boundary":
            boundary_key = (gno, dtmap.get("Draw", 0))

    lib = gdstk.read_gds(gds_path)

    def s(v):
        return _i(v * scale)

    lef_macros = []
    for cell in lib.top_level():
        boundary_rects = []
        draw_rects = defaultdict(list)
        pin_rects = defaultdict(list)
        blockage_rects = defaultdict(list)
        labels = []

        for poly in cell.polygons:
            key = (poly.layer, poly.datatype)
            bb = poly.bounding_box()
            rect = (bb[0][0], bb[0][1], bb[1][0], bb[1][1])
            if key == boundary_key:
                boundary_rects.append(rect)
                continue
            if key not in rev_map:
                continue
            lname, purpose = rev_map[key]
            if purpose == "draw":
                draw_rects[lname].append(rect)
            elif purpose == "pin":
                pin_rects[lname].append(rect)
            elif purpose in ("blockage", "obs"):
                blockage_rects[lname].append(rect)

        for lbl in cell.labels:
            key = (lbl.layer, lbl.texttype)
            if key in rev_map and rev_map[key][1] == "label":
                lx, ly = lbl.origin
                labels.append((lbl.text, lx, ly, rev_map[key][0]))

        if boundary_rects:
            bx0, by0, bx1, by1 = boundary_rects[0]
            width, height = s(bx1 - bx0), s(by1 - by0)
        else:
            bb = cell.bounding_box()
            if bb is not None:
                (cx0, cy0), (cx1, cy1) = bb
                width, height = s(cx1 - cx0), s(cy1 - cy0)
            else:
                width = height = 0

        pin_shapes = defaultdict(lambda: defaultdict(list))
        assigned = set()
        for (text, lx, ly, llayer) in labels:
            candidates = pin_rects.get(llayer) or draw_rects.get(llayer, [])
            for rect in candidates:
                x0, y0, x1, y1 = rect
                if x0 <= lx <= x1 and y0 <= ly <= y1 and (llayer, rect) not in assigned:
                    pin_shapes[text][llayer].append(rect)
                    assigned.add((llayer, rect))

        anon = 0
        for lname, rects in pin_rects.items():
            for rect in rects:
                if (lname, rect) not in assigned:
                    anon += 1
                    pin_shapes[f"PIN{anon}"][lname].append(rect)
                    assigned.add((lname, rect))

        # OBS: declared blockage shapes + every draw shape not claimed by a pin
        obs = defaultdict(list)
        for lname, rects in blockage_rects.items():
            obs[lname].extend(rects)
        for lname, rects in draw_rects.items():
            if lname not in routing_layers:
                continue
            for rect in rects:
                if (lname, rect) not in assigned:
                    obs[lname].append(rect)

        lef_macros.append({
            "name": cell.name,
            "width": width,
            "height": height,
            "pins": pin_shapes,
            "obs": obs,
        })

    out = []
    for m in lef_macros:
        name = m["name"]
        out.append(f"MACRO {name}")
        out.append("  UNITS ")
        out.append(f"    DATABASE MICRONS UNITS {_i(scale)};")
        out.append("  END UNITS ")
        out.append("  ORIGIN 0 0 ;")
        out.append(f"  FOREIGN {name} 0 0 ;")
        out.append(f"  SIZE {m['width']} BY {m['height']} ;")
        for pin_name in sorted(m["pins"]):
            layers_dict = m["pins"][pin_name]
            out.append(f"  PIN {pin_name}")
            out.append("    DIRECTION INOUT ;")
            out.append("    USE SIGNAL ;")
            out.append("    PORT")
            for lname in sorted(layers_dict):
                out.append(f"      LAYER {lname} ;")
                for (x0, y0, x1, y1) in layers_dict[lname]:
                    out.append(f"        RECT {s(x0)} {s(y0)} {s(x1)} {s(y1)} ;")
            out.append("    END")
            out.append(f"  END {pin_name}")
        if m["obs"]:
            out.append("  OBS")
            for lname in sorted(m["obs"]):
                for (x0, y0, x1, y1) in m["obs"][lname]:
                    out.append(f"    LAYER {lname} ;")
                    out.append(f"      RECT {s(x0)} {s(y0)} {s(x1)} {s(y1)} ;")
            out.append("  END")
        out.append(f"END {name}")
        out.append("")

    with open(out_path, "w") as fp:
        fp.write("\n".join(out) + "\n")
    return out_path


def _main():
    ap = argparse.ArgumentParser(description="Convert GDS cells to LEF macros")
    ap.add_argument("-g", "--gds", required=True)
    ap.add_argument("-l", "--layers", required=True)
    ap.add_argument("-o", "--out", default="out.lef")
    ap.add_argument("-s", "--scale", type=float, default=1000.0)
    args = ap.parse_args()
    gds_to_lef(args.gds, args.layers, args.out, args.scale)
    print(f"wrote {args.out}")


if __name__ == "__main__":
    _main()
