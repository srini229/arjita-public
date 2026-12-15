"""Post-process a generated FET GDS into a diode-connected variant.

A diode-connected device (drain net == gate net) needs its own D and G
shorted. The single-FET primitives keep D and G as separate pins the maze
router cannot join (their access rects sit on opposite sides of the cell's
own OBS -- hanan_router reports `pin escape SAT infeasible`). This adds the
real, tiny, local M1 short and collapses the two pins into one.
"""
import json
import pathlib

import gdstk

_M1 = (68, 20)


def sidecar_path(gds_path):
    """<cell>.bridge beside a diode-connected cell's GDS: its bridge, as JSON
    (not *.json: lib/*.json are the cells' abstracts, and tools collect them)."""
    p = pathlib.Path(gds_path)
    return p.with_name(p.stem + ".bridge")


def read_bridge(gds_path):
    """The met1 bridge [x0, y0, x1, y1] (nm, relative to the cell's lower-left
    corner -- the frame a placement and the live build home a device in), or
    None when the cell is not a diode-connected one (or predates the sidecar)."""
    side = sidecar_path(gds_path)
    return json.loads(side.read_text())["bridge"] if side.exists() else None
_M1_LBL_DT = 5


def _labelled_m1_bbox(cell, text):
    """bbox (nm) of the M1 draw polygon enclosing the M1 label `text`."""
    lbl = next(l for l in cell.labels
               if l.text == text and l.layer == 68 and l.texttype == _M1_LBL_DT)
    lx, ly = lbl.origin
    for p in cell.polygons:
        if (p.layer, p.datatype) != _M1:
            continue
        (x0, y0), (x1, y1) = p.bounding_box()
        if x0 - 1e-9 <= lx <= x1 + 1e-9 and y0 - 1e-9 <= ly <= y1 + 1e-9:
            return (x0, y0, x1, y1)
    raise ValueError(f"no M1 polygon under the {text!r} label")


def add_bridge(gds_path):
    """In-place: add an M1 rect spanning D+G, drop the 'D' M1 label.
    Returns the bridge bbox in nm."""
    lib = gdstk.read_gds(str(gds_path))
    src = lib.top_level()[0]
    d = _labelled_m1_bbox(src, "D")
    g = _labelled_m1_bbox(src, "G")
    # A full D..G bounding-box rect shorts any M1 pin that happens to sit
    # between them (e.g. the S pin on a narrow nf=1 FET, where the labelled
    # G polygon is a full-width gate strap). When D and G already overlap in
    # x, bridge only the vertical gap over that shared corridor -- widened to
    # the narrower pin's full x-extent so the M1 stays above min-width -- and
    # rely on the cell's own D/G polygons for the rest of each net. Fall back
    # to the bbox rect only when there is no x-overlap to bridge through.
    ox0, ox1 = max(d[0], g[0]), min(d[2], g[2])
    if ox1 > ox0:
        narrower = d if (d[2] - d[0]) <= (g[2] - g[0]) else g
        bx0, bx1 = narrower[0], narrower[2]
        by0, by1 = min(d[1], g[1]), max(d[3], g[3])
    else:
        bx0, by0 = min(d[0], g[0]), min(d[1], g[1])
        bx1, by1 = max(d[2], g[2]), max(d[3], g[3])

    out = gdstk.Cell(src.name)
    for p in src.polygons:
        out.add(p)
    for pth in src.paths:
        out.add(pth)
    for l in src.labels:
        if l.text == "D" and l.layer == 68 and l.texttype == _M1_LBL_DT:
            continue
        # any other D label (the met2 strap of a narrow multi-finger FET) is
        # now the gate net: shorted to G, so it is one more G terminal
        text = "G" if l.text == "D" else l.text
        out.add(gdstk.Label(text, l.origin, layer=l.layer, texttype=l.texttype))
    out.add(gdstk.rectangle((bx0, by0), (bx1, by1), layer=68, datatype=20))

    new = gdstk.Library()
    new.add(out)
    new.write_gds(str(gds_path))
    # the live build draws the same bridge on the device's own PCell
    (lx, ly), _hi = out.bounding_box()
    sidecar_path(gds_path).write_text(json.dumps({"bridge": [
        round((bx0 - lx) * 1000), round((by0 - ly) * 1000),
        round((bx1 - lx) * 1000), round((by1 - ly) * 1000)]}))
    return (round(bx0 * 1000), round(by0 * 1000),
            round(bx1 * 1000), round(by1 * 1000))
