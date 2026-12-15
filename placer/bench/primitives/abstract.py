"""GDS device layout -> ALIGN leaf JSON (sfp) + router LEF."""
import json
import pathlib

import gdstk

from bench.primitives._gds2lef import gds_to_lef

# The router LEF (like inputs_symm_1/*.lef) is integer nm with a per-MACRO
# `DATABASE MICRONS UNITS 1000;` line; sfp leaf JSON is also integer nm.
_LEF_SCALE = 1000.0

# Device (non-routing) layers, from
# bench/pdk/sky130_klayout_pdk/python/cells/layers_def.py. Spec §3.1 wants the
# leaf JSON to carry *every* drawn shape as a `drawing` terminal -- routing
# metal AND device geometry (diff/poly/nsdm/...), with netName null for the
# device layers. These names never become "pin" terminals and never reach the
# LEF (`_gds2lef.py` keys off the routing `layers` dict only).
_DEVICE_LAYERS = {
    (65, 20): "diff",
    (65, 44): "tap",
    (64, 20): "nwell",
    (64, 18): "dnwell",
    (66, 20): "poly",
    (66, 44): "licon",
    (93, 44): "nsdm",
    (94, 20): "psdm",
    (95, 20): "npc",
    (78, 44): "hvtp",
    (125, 44): "lvtn",
    (235, 4): "pr_boundary",
}


def _rev_map(layers):
    # NOTE: Pin and Label share the same datatype for every routing metal, and
    # the insertion order of GdsDatatype (Draw, Pin, Label, Blockage) means the
    # (N, 5) key ends up mapped to "label" -- which is what the label scan
    # below wants. Make that explicit rather than order-dependent.
    rev = {}
    for a in layers["Abstraction"]:
        for purpose, dt in a["GdsDatatype"].items():
            key = (a["GdsLayerNo"], dt)
            if purpose.lower() == "label" or key not in rev:
                rev[key] = (a["Layer"], purpose.lower())
    return rev


def abstract_gds(gds_path, layers, pin_names):
    pin_names = set(pin_names)
    rev = _rev_map(layers)
    lib = gdstk.read_gds(gds_path)
    cell = lib.top_level()[0]
    (x0, y0), (x1, y1) = cell.bounding_box()
    ox, oy = round(x0 * 1000), round(y0 * 1000)      # um -> nm, then shift
    W, H = round((x1 - x0) * 1000), round((y1 - y0) * 1000)

    def to_nm(v):
        return round(v * 1000)

    # labels: (text, x_nm, y_nm, layer_name)
    labels = []
    for lbl in cell.labels:
        key = (lbl.layer, lbl.texttype)
        if key in rev and rev[key][1] == "label":
            labels.append((lbl.text, to_nm(lbl.origin[0]) - ox,
                           to_nm(lbl.origin[1]) - oy, rev[key][0]))

    terminals = []
    drawing_by_layer = {}
    for poly in cell.polygons:
        key = (poly.layer, poly.datatype)
        if key not in rev:
            # Not a routing layer -- but device geometry (diff/poly/nsdm/...)
            # must still ship as a null-net `drawing` terminal (spec §3.1).
            devname = _DEVICE_LAYERS.get(key)
            if devname is not None:
                bb = poly.bounding_box()
                terminals.append({
                    "layer": devname, "netName": None,
                    "rect": [to_nm(bb[0][0]) - ox, to_nm(bb[0][1]) - oy,
                             to_nm(bb[1][0]) - ox, to_nm(bb[1][1]) - oy],
                    "netType": "drawing"})
            continue
        lname, purpose = rev[key]
        if purpose != "draw":
            continue
        bb = poly.bounding_box()
        rect = [to_nm(bb[0][0]) - ox, to_nm(bb[0][1]) - oy,
                to_nm(bb[1][0]) - ox, to_nm(bb[1][1]) - oy]
        net = None
        for text, lx, ly, llayer in labels:
            if llayer == lname and rect[0] <= lx <= rect[2] and rect[1] <= ly <= rect[3]:
                net = text
                break
        terminals.append({"layer": lname, "netName": net, "rect": rect,
                          "netType": "drawing"})
        drawing_by_layer.setdefault(lname, []).append((net, rect))

    # one "pin" terminal per enclosing drawing rect for each formal-pin label
    seen = set()
    for text, lx, ly, llayer in labels:
        if text not in pin_names:
            continue
        for net, rect in drawing_by_layer.get(llayer, []):
            if rect[0] <= lx <= rect[2] and rect[1] <= ly <= rect[3] \
               and (text, tuple(rect)) not in seen:
                terminals.append({"layer": llayer, "netName": text,
                                  "rect": rect, "netType": "pin"})
                seen.add((text, tuple(rect)))

    got = {t["netName"] for t in terminals if t["netType"] == "pin"}
    missing = pin_names - got
    if missing:
        raise RuntimeError(f"{gds_path}: no pin terminal for {sorted(missing)}")

    return {"bbox": [0, 0, W, H], "globalRoutes": [], "globalRouteGrid": [],
            "terminals": terminals}


def write_lef(gds_path, layers, out_lef):
    return gds_to_lef(gds_path, layers, out_lef, scale=_LEF_SCALE)


def main():
    from bench.primitives import gen_primitive
    lib_dir = pathlib.Path(__file__).resolve().parent / "lib"
    layers = json.loads((lib_dir / "sky130.layers.json").read_text())
    by_abstract = {e["abstract"]: e for e in gen_primitive.load_manifest()}
    gdss = sorted(lib_dir.rglob("*.gds"))
    for gds in gdss:
        abstract_name = gds.stem.rsplit("_X", 1)[0]
        entry = by_abstract.get(abstract_name)
        if entry is None:
            print(f"skip {gds.name}: no manifest entry for {abstract_name!r}")
            continue
        pins = set(entry["pins"])
        leaf = abstract_gds(str(gds), layers, pins)
        gds.with_suffix(".json").write_text(json.dumps(leaf, indent=1))
        write_lef(str(gds), layers, str(gds.with_suffix(".lef")))
    print("abstracted", len(gdss), "primitives")


if __name__ == "__main__":
    main()
