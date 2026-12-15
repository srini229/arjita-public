#!/usr/bin/env python3
"""Centre-tapped octagonal spiral inductor for sky130 -- the PDK ships
sky130_fd_pr__ind_03_90 / ind_05_125 / ind_05_220 as SPICE models only, with
no layout or generator anywhere (open_pdks, skywater-pdk cells/ind_*, the
Cadence library), and Magic leaves them to script-generated subcells.

    python3 -m bench.primitives.gen_inductor --turns 3 --outer 90 --width 5 --space 3 \
        -o ind.gds [--spice ind.sp --name IND_T3_D90 --freq 2.4e9] [--fasthenry-deck ind.inp]

--fasthenry-deck writes the FastHenry input this uses (ports a->ct and
b->ct), to run by hand: `fasthenry ind.inp` writes Zc.mat.

Geometry (every edge 0/45/90 degrees, every vertex on the 5 nm grid):
  - N concentric octagonal met5 rings (`outer` = the outer edge's size
    across flats), each split on the vertical axis;
  - neighbouring rings change sides through an X of two 45-degree traces,
    alternately at the top and the bottom: one stays on met5, the other
    drops to met4 through via4 arrays set back from the X (which one
    alternates from crossing to crossing, so neither half always gets it);
  - a and b leave the outer ring at the bottom; the centre tap (the middle
    of the innermost ring) goes out along the axis on met3, under every
    crossing, and up to a met5 pad outside the spiral;
  - the PDK's inductor marker (82/24) over the spiral; pins a, b, ct on met4
    pads (the router's top layer).
The geometry itself is in bench/pdk/sky130_klayout_pdk/python/cells/
draw_ind_spiral.py, shared with the KLayout PCell ind_spiral (library
skywater130).
DRC-clean with the sky130B deck from 2 to 6 turns, 60 to 250 um, widths from
the 1.6 um minimum to 10 um (bench/tests/test_gen_inductor.py).

The electrical model comes from FastHenry (xictools) on the same centreline:
each half's L and R and their mutual inductance, plus the met5 capacitance
to substrate from Magic's sky130 extraction values -- written as a SPICE
subckt `a b ct sub` (spice_model).
"""
import argparse
import dataclasses
import importlib.util
import math
import os
import re
import shutil
import subprocess
import tempfile

import klayout.db as db

# the geometry lives with the KLayout PCell (bench/pdk/.../cells); loaded by
# path -- importing the cells package registers a KLayout library
_DRAW = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "pdk", "sky130_klayout_pdk",
                     "python", "cells", "draw_ind_spiral.py")
_spec = importlib.util.spec_from_file_location("draw_ind_spiral", _DRAW)
geom = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(geom)
GRID, M3, V3, M4, V4, M5, M4_PIN, M4_LABEL, IND = (geom.GRID, geom.M3, geom.V3, geom.M4, geom.V4, geom.M5,
                                                   geom.M4_PIN, geom.M4_LABEL, geom.IND)
SHEET, THICK, ZMID = geom.SHEET, geom.THICK, geom.ZMID
# met5 to substrate (Magic's sky130B extraction, nominal): aF/um^2, aF/um
M5_AREA_CAP, M5_FRINGE_CAP = 5.99, 36.83
FASTHENRY = shutil.which("fasthenry") or "/usr/local/xictools/bin/fasthenry"


@dataclasses.dataclass
class Inductor:
    layout: object                 # klayout.db.Layout (dbu 1 nm)
    cell: object                   # its top cell
    pins: dict                     # name -> klayout.db.Box (met4 pads, nm)
    info: dict
    centreline: tuple              # (segments, extra) for the FastHenry model


def build(turns, outer, width, space, lead=None, name="IND"):
    """The inductor in a layout of its own (dimensions in um)."""
    ly = db.Layout()
    ly.dbu = 0.001
    top = ly.create_cell(name)
    pins, info, centreline = geom.draw(ly, top, turns, outer, width, space, lead)
    return Inductor(ly, top, pins, info, centreline)


def _fasthenry_input(ind, freq):
    """FastHenry deck: two ports, a -> ct and b -> ct."""
    segs, (gap, wid, half, lead) = ind.centreline
    nodes, lines, edges = {}, [], []

    def node(layer, xy):
        if (layer, xy) not in nodes:
            nodes[(layer, xy)] = f"N{len(nodes)}"
            lines.append(f"{nodes[(layer, xy)]} x={xy[0] / 1000:.4f} y={xy[1] / 1000:.4f} z={ZMID[layer]:.3f}")
        return nodes[(layer, xy)]

    for item in segs:
        if item[0] == "via":
            _v, xy, (la, lb) = item
            edges.append((node(la, xy), node(lb, xy), "via"))
        else:
            layer, a, b = item
            edges.append((node(layer, a), node(layer, b), layer))
    out = [f"* {ind.cell.name}: centreline model", ".units um"] + lines
    for i, (na, nb, kind) in enumerate(edges):
        if kind == "via":
            # a vertical bar of the trace's cross-section: via stacks are
            # short and wide, their resistance is small next to the turns'
            out.append(f"E{i} {na} {nb} w={wid / 1000:.3f} h={wid / 1000:.3f} sigma=20 wx=1 wy=0 wz=0")
        else:
            sigma = 1.0 / (SHEET[kind] * THICK[kind])          # 1/(um*ohm), .units um
            out.append(f"E{i} {na} {nb} w={wid / 1000:.3f} h={THICK[kind]:.3f} sigma={sigma:.3f} nwinc=5 nhinc=1")
    xa, xb = -(gap // 2 + wid // 2), gap // 2 + wid // 2
    ct_side = 1 if ind.info["ct_side"] == "top" else -1
    a, b = node("m5", (xa, -(half + lead))), node("m5", (xb, -(half + lead)))
    ct = node("m5", (0, ct_side * (half + lead)))
    out += [f".external {a} {ct}", f".external {b} {ct}", f".freq fmin={freq:g} fmax={freq:g} ndec=1", ".end"]
    return "\n".join(out) + "\n"


def fasthenry(ind, freq=2.4e9, workdir=None):
    """Series model at `freq` from FastHenry: {L1, R1 (a-ct), L2, R2 (ct-b),
    M (mutual, positive when the halves add up in series), L_ab, R_ab}."""
    if not (shutil.which(FASTHENRY) or os.path.exists(FASTHENRY)):
        raise RuntimeError(f"fasthenry not found ({FASTHENRY}); it comes with xictools")
    with tempfile.TemporaryDirectory() as tmp:
        wd = str(workdir) if workdir else tmp
        with open(os.path.join(wd, "ind.inp"), "w") as f:
            f.write(_fasthenry_input(ind, freq))
        r = subprocess.run([FASTHENRY, "ind.inp"], cwd=wd, capture_output=True, text=True)
        path = os.path.join(wd, "Zc.mat")
        if r.returncode != 0 or not os.path.exists(path):
            raise RuntimeError(f"fasthenry failed: {r.stdout[-1000:]}{r.stderr[-1000:]}")
        text = open(path).read()
    block = text[text.index("Impedance matrix for frequency"):].splitlines()[1:3]
    z = [[complex(re.sub(r"\s+", "", c).replace("j", "") + "j") for c in re.findall(r"[-+]?[\d.]+(?:e[-+]?\d+)?\s*[-+]\s*[\d.]+(?:e[-+]?\d+)?j", row)]
         for row in block]
    w = 2 * math.pi * freq
    L = [[z[i][j].imag / w for j in range(2)] for i in range(2)]
    R = [[z[i][j].real for j in range(2)] for i in range(2)]
    # ports a->ct and b->ct: driving a->b sends +I through port 1 and -I
    # through port 2, so Z_ab = Z11 + Z22 - 2 Z12; the halves aid when L12 < 0
    return {"freq": freq, "L1": L[0][0], "L2": L[1][1], "M": -L[0][1], "R1": R[0][0], "R2": R[1][1],
            "L_ab": L[0][0] + L[1][1] - 2 * L[0][1], "R_ab": R[0][0] + R[1][1] - 2 * R[0][1]}


def substrate_cap(ind):
    """met5 to substrate, F (area + fringe, Magic's sky130B values)."""
    m5 = db.Region(ind.cell.begin_shapes_rec(ind.layout.layer(*M5))).merged()
    area_um2, perim_um = m5.area() * 1e-6, m5.perimeter() * 1e-3
    return (area_um2 * M5_AREA_CAP + perim_um * M5_FRINGE_CAP) * 1e-18


def spice_model(name, ind, fh):
    """SPICE subckt `name a b ct sub`: each half R + L, coupled by K, and
    the substrate capacitance split a/4, ct/2, b/4."""
    k = fh["M"] / math.sqrt(fh["L1"] * fh["L2"])
    c = substrate_cap(ind)
    i = ind.info
    return "\n".join([
        f"* {name}: {i['turns']} turns, {i['outer_um']:g} um, width {i['width_um']:g} um, space {i['space_um']:g} um "
        f"(bench/primitives/gen_inductor.py); FastHenry at {fh['freq'] / 1e9:g} GHz: "
        f"L_ab {fh['L_ab'] * 1e9:.3f} nH, R_ab {fh['R_ab']:.3f} ohm; C_sub {c * 1e15:.1f} fF",
        f".subckt {name} a b ct sub",
        f"R1 a n1 {fh['R1']:.6g}",
        f"L1 n1 ct {fh['L1']:.6g}",
        f"L2 ct n2 {fh['L2']:.6g}",
        f"R2 n2 b {fh['R2']:.6g}",
        f"K12 L1 L2 {k:.6g}",
        f"Ca a sub {c / 4:.6g}",
        f"Cct ct sub {c / 2:.6g}",
        f"Cb b sub {c / 4:.6g}",
        f".ends {name}", ""])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--turns", type=int, default=3)
    ap.add_argument("--outer", type=float, default=90.0, help="outer size across flats, um")
    ap.add_argument("--width", type=float, default=5.0, help="trace width, um")
    ap.add_argument("--space", type=float, default=3.0, help="trace spacing, um")
    ap.add_argument("--name", default="IND")
    ap.add_argument("-o", "--out", default="ind.gds")
    ap.add_argument("--spice", help="also write the FastHenry-based SPICE model here")
    ap.add_argument("--freq", type=float, default=2.4e9)
    ap.add_argument("--fasthenry-deck", help="write the FastHenry input deck here")
    a = ap.parse_args(argv)
    ind = build(a.turns, a.outer, a.width, a.space, name=a.name)
    ind.layout.write(a.out)
    print(ind.info)
    if a.fasthenry_deck:
        with open(a.fasthenry_deck, "w") as f:
            f.write(_fasthenry_input(ind, a.freq))
    if a.spice:
        fh = fasthenry(ind, a.freq)
        with open(a.spice, "w") as f:
            f.write(spice_model(a.name, ind, fh))
        print({k: (round(v * 1e9, 4) if k[0] in "LM" else round(v, 4)) for k, v in fh.items() if k != "freq"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
