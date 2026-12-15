"""Standard-cell rows for a leaf cell (spike; spec:
docs/superpowers/specs/2026-10-14-stdcell-rows-design.md).

stdcell_rows.py <leaf.lvs.sp> <out.gds> [--rows K] [--lib DIR]

All PMOS of the leaf in a row above all NMOS. A run of neighbouring devices whose
facing ends carry one net is one bare multi-finger FET strip (the PDK's nfet/pfet
PCell with nf = the run's fingers and no met1 pins, bench/primitives/_klayout_strip.py),
so the run shares diffusion. Every finger is one finger of a device, every S/D column
carries one net. An N and a P device with the same gate net are a column pair: the
narrower centred under the wider, their aligned fingers joined by straight poly
across the channel. A device's fingers are tied by a poly bar over their gate heads.
VSS / VDD columns are strapped in li1 to a p-tap / n-tap rail below / above the row;
every other column and each gate carries a met1 pad labelled with its net, for the
router. K rows are mirrored in turn and share their rails.
"""
import argparse
import collections
import json
import pathlib
import re
import sys

import klayout.db as db

_HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent))
from bench.pdk.klrun import run_klayout  # noqa: E402

STRIP_SCRIPT = _HERE.parent / "primitives" / "_klayout_strip.py"
PITCH = 640                     # finger pitch: l 150 + inter_sd_l 490
SUPPLY = {"n": "VSS", "p": "VDD"}

# layers (sky130)
DIFF, TAP, NWELL, POLY = (65, 20), (65, 44), (64, 20), (66, 20)
LICON, LI, MCON, MET1 = (66, 44), (67, 20), (67, 44), (68, 20)
NSDM, PSDM, NPC = (93, 44), (94, 20), (95, 20)
MET1_LABEL = (68, 5)            # a port's pin label (LVS pin)
MET1_NET = (68, 23)             # an internal net's name, for the router only

# row geometry (nm), N strip at y 0: N diff 200..620, gate heads above; P strip at
# Y_P: gate heads 210..540 above its origin, diff 740..1160
Y_P = 1250
N_POLY_X, P_POLY_X = 500, 690           # first finger's poly centre in each strip
PTAP = (-480, -70)                      # p-tap below the N row (diff to tap 270)
PSDM_PTAP = (-605, 75)
NSDM_ROW = (75, 745)
PSDM_ROW = (Y_P + 615, Y_P + 1285)
NTAP = (2680, 3090)                     # above the P row's psdm, diff to tap 270
NSDM_NTAP = (2555, 3215)
NWELL_ROW = (Y_P, 3270)                 # encloses the n-tap by 180
AXIS = (NTAP[0] + NTAP[1]) // 2         # row 2 mirrors about the n-tap's centre
ROW_PITCH = 2 * (AXIS - (PTAP[0] + PTAP[1]) // 2)


def parse(sp):
    """[{name, kind n|p, d, g, s, w, l, f}] and the ports, from an xschem LVS netlist."""
    devs, ports = [], []
    for line in open(sp):
        t = line.split()
        if not t:
            continue
        if t[0].lower() == ".subckt":
            ports = t[2:]
        elif t[0].upper().startswith("XM") and "_DUM" not in t[0].upper():   # an array flow's dummies
            p = {k.lower(): v for k, v in re.findall(r"(\w+)\s*=\s*([\w.\-+]+)", line)}
            nf, m = int(p.get("nf", 1)), int(p.get("m", 1))
            devs.append({"name": t[0], "kind": "p" if "pfet" in t[5] else "n", "d": t[1], "g": t[2],
                         "s": t[3], "w": float(p["w"]) / nf, "l": float(p["l"]), "f": nf * m})
    return devs, ports


def units(devs):
    """Column pairs (an N and a P on one gate net) and lone devices: [{"n": dev|None, "p": dev|None}]."""
    ns = [d for d in devs if d["kind"] == "n"]
    ps = [d for d in devs if d["kind"] == "p"]
    out, used = [], set()
    for n in ns:
        mate = next((p for p in ps if p["g"] == n["g"] and p["name"] not in used
                     and {n["d"], n["s"]} & {p["d"], p["s"]}), None)
        if mate is None:
            mate = next((p for p in ps if p["g"] == n["g"] and p["name"] not in used), None)
        if mate:
            used.add(mate["name"])
        out.append({"n": n, "p": mate})
    out += [{"n": None, "p": p} for p in ps if p["name"] not in used]
    return out


def _nets(u):
    return {x for d in (u["n"], u["p"]) if d for x in (d["d"], d["g"], d["s"])}


def order(us):
    """A greedy Euler-path-like sequence: each next unit shares an end net with the
    previous one in as many rows as it can, ties broken by connectivity."""
    left = list(us)
    # start from a unit on an input port's gate, else the first
    seq = [left.pop(0)]
    while left:
        last = seq[-1]

        def score(u):
            sh = sum(1 for r in "np" if u[r] and last[r] and
                     ({u[r]["d"], u[r]["s"]} & {last[r]["d"], last[r]["s"]}))
            return 10 * sh + len((_nets(u) & _nets(last)) - set(SUPPLY.values()))
        best = max(left, key=score)
        left.remove(best)
        seq.append(best)
    return seq


def _width(u):
    return max(u["n"]["f"] if u["n"] else 0, u["p"]["f"] if u["p"] else 0) + 1


def split(us, k):
    """k rows of near-equal width: units dealt widest first to the shortest row (each row then
    ordered by itself), a unit kept with a neighbour it shares a non-supply net with where
    that costs no balance."""
    rows, load = [[] for _ in range(k)], [0] * k
    for u in sorted(us, key=_width, reverse=True):
        i = min(range(k), key=lambda j: (load[j], -sum(len((_nets(u) & _nets(v)) - set(SUPPLY.values()))
                                                         for v in rows[j])))
        rows[i].append(u)
        load[i] += _width(u)
    return [order(r) for r in rows]


def columns(row):
    """Place one row's units on finger columns. Returns {kind: [(dev, first col, left net, other net)]}.
    A unit spans its wider device; the narrower slides within it: left to meet the previous
    device of its row where their nets match, else right so the next one can meet it."""
    last = {"n": None, "p": None}          # (last col, end net)
    placed = {"n": [], "p": []}
    cursor = 0
    for u in row:
        width = max(u[r]["f"] for r in "np" if u[r])
        rows_here = [r for r in "np" if u[r]]

        def options(r, s):
            """[(shares, offset)] legal for row r at unit start s."""
            d, out = u[r], []
            for o in range(width - d["f"] + 1):
                first = s + o
                if last[r] is None:
                    out.append((0, o))
                elif first == last[r][0] + 1:
                    if last[r][1] in (d["d"], d["s"]):
                        out.append((1, o))
                elif first >= last[r][0] + 2:
                    out.append((0, o))
            return out
        s = cursor
        while not all(options(r, s) for r in rows_here):
            s += 1
        for r in rows_here:
            d = u[r]
            # sharing first, else as far right as it goes (so the next device can share)
            sh, o = max(options(r, s), key=lambda t: (t[0], t[1]))
            first = s + o
            if sh:
                a = last[r][1]
            else:                      # fresh start: the supply at the ends where it can be
                a = SUPPLY[r] if SUPPLY[r] in (d["d"], d["s"]) else d["s"]
            b = d["d"] if a == d["s"] else d["s"]
            placed[r].append((d, first, a, b))
            last[r] = (first + d["f"] - 1, a if d["f"] % 2 == 0 else b)
        cursor = s + width
    return placed


def runs(placed):
    """Consecutive devices in a row that share their facing column: one strip each."""
    out = []
    for d, first, a, b in placed:
        if out and out[-1][-1][1] + out[-1][-1][0]["f"] == first:
            out[-1].append((d, first, a, b))
        else:
            out.append([(d, first, a, b)])
    return out


class Strips:
    """Bare multi-finger strips, generated once each (cached as GDS in `lib`)."""

    def __init__(self, layout, lib):
        self.ly, self.lib, self.cells = layout, pathlib.Path(lib), {}
        self.lib.mkdir(parents=True, exist_ok=True)

    def get(self, kind, w, l, nf):
        key = (kind, w, l, nf)
        if key in self.cells:
            return self.cells[key]
        name = f"STRIP_{kind.upper()}_W{w:g}_L{l:g}_NF{nf}".replace(".", "P")
        gds = self.lib / f"{name}.gds"
        if not gds.exists():
            params = {"type": f"sky130_fd_pr__{kind}fet_01v8", "w": w, "l": l, "bulk": "None", "nf": nf,
                      "m": 1, "inter_sd_l": 0.49, "gate_con_pos": "top" if kind == "n" else "bottom"}
            r = run_klayout(str(STRIP_SCRIPT), [f"{kind}fet", json.dumps(params), str(gds)])
            if r.returncode != 0:
                raise RuntimeError(r.stderr)
        src = db.Layout()
        src.read(str(gds))
        cell = self.ly.create_cell(name)
        cell.copy_tree(src.top_cell())
        self.cells[key] = cell
        return cell


def _shapes(cell, layer, ly):
    out = []
    it = cell.begin_shapes_rec(ly.layer(*layer))
    while not it.at_end():
        if not it.shape().is_text():
            out.append(it.shape().bbox().transformed(it.trans()))
        it.next()
    return out


def build(sp, out, rows=3, lib=None):
    devs, ports = parse(sp)
    chunks = split(units(devs), rows)
    ly = db.Layout()
    ly.dbu = 0.001
    top = ly.create_cell(pathlib.Path(sp).stem.split(".")[0])
    strips = Strips(ly, lib or pathlib.Path(out).with_suffix("").as_posix() + "_lib")
    L = {k: ly.layer(*k) for k in (DIFF, TAP, NWELL, POLY, LICON, LI, MCON, MET1, NSDM, PSDM, NPC, MET1_LABEL,
                                   MET1_NET)}
    L["ports"] = set(ports)
    report = {"rows": []}
    row_cells, extent = [], None
    for ri, chunk in enumerate(chunks):
        mirror = ri % 2 == 1
        base = (ri // 2) * ROW_PITCH + (2 * AXIS if mirror else 0)
        T = db.Trans(db.Trans.M0, 0, base) if mirror else db.Trans(0, base)
        rc = ly.create_cell(f"{top.name}_ROW{ri}")
        placed = columns(chunk)
        xs = []
        gate_heads = []
        heads_by_col = {"n": {}, "p": {}}
        for kind in "np":
            for run in runs(placed[kind]):
                first = run[0][1]
                nf = sum(d["f"] for d, *_ in run)
                d0 = run[0][0]
                cell = strips.get(kind, d0["w"], d0["l"], nf)
                x0 = first * PITCH - (N_POLY_X if kind == "n" else P_POLY_X)
                y0 = 0 if kind == "n" else Y_P
                rc.insert(db.CellInstArray(cell.cell_index(), db.Trans(x0, y0)))
                lis = sorted(_shapes(cell, LI, ly), key=lambda b: b.left)
                diff = _shapes(cell, DIFF, ly)[0]
                cols = [b.moved(x0, y0) for b in lis if b.overlaps(diff)]
                heads = [b.moved(x0, y0) for b in lis if not b.overlaps(diff)]
                polys = sorted([b.moved(x0, y0) for b in _shapes(cell, POLY, ly) if b.overlaps(diff)],
                               key=lambda b: b.left)
                xs += [x0 + diff.left, x0 + diff.right]
                # column nets
                nets = []
                for d, f0, a, b in run:
                    seqn = [a if i % 2 == 0 else b for i in range(d["f"] + 1)]
                    if nets:
                        assert nets[-1] == seqn[0], (d["name"], nets[-1], seqn[0])
                        seqn = seqn[1:]
                    nets += seqn
                assert len(nets) == len(cols), (len(nets), len(cols))
                for net, c in zip(nets, cols):
                    if net == SUPPLY[kind]:         # strap to the rail in li1
                        y_rail = PTAP[1] if kind == "n" else NTAP[0]
                        rc.shapes(L[LI]).insert(db.Box(c.left, min(y_rail, c.bottom), c.right, max(y_rail, c.top)))
                    else:
                        _pad(rc, L, c.center(), net, vertical=True)
                # gates: tie each device's heads in poly, one pad per gate net and pair
                k = 0
                hps = sorted([b.moved(x0, y0) for b in _shapes(cell, POLY, ly) if not b.overlaps(diff)],
                             key=lambda b: b.left)
                for d, f0, a, b in run:
                    hp = hps[k:k + d["f"]]
                    hl = heads[k:k + d["f"]]
                    for i, h in enumerate(hp):
                        heads_by_col[kind][f0 + i] = (h, d)
                    if len(hp) > 1:
                        rc.shapes(L[POLY]).insert(db.Box(hp[0].left, hp[0].bottom, hp[-1].right, hp[0].top))
                    gate_heads.append((kind, d, hl))
                    k += d["f"]
        # straight poly between the aligned fingers of a pair; one gate pad then suffices
        linked = set()
        for col, (hn, dn) in heads_by_col["n"].items():
            hp = heads_by_col["p"].get(col)
            if hp and hp[1]["g"] == dn["g"]:
                c = hn.center().x
                rc.shapes(L[POLY]).insert(db.Box(c - 75, hn.top, c + 75, hp[0].bottom))
                linked.add(hp[1]["name"])
        for kind, d, hl in gate_heads:          # one pad per device; a P linked to its N needs none
            if kind == "p" and d["name"] in linked:
                continue
            _pad(rc, L, hl[len(hl) // 2].center(), d["g"], vertical=False)
        row_cells.append((rc, T))
        extent = rc.bbox() if extent is None else extent + rc.bbox()
        top.insert(db.CellInstArray(rc.cell_index(), T))
        report["rows"].append({"units": [[u[r]["name"] if u[r] else None for r in "np"] for u in chunk],
                               "strips": {k: [[d["name"] for d, *_ in run] for run in runs(placed[k])]
                                          for k in "np"}})
    # every row's implants, nwell, taps and rails span the whole cell (no well notches)
    x_lo, x_hi = extent.left, extent.right
    for rc, T in row_cells:
        for lay, (y0, y1) in ((NSDM, NSDM_ROW), (PSDM, PSDM_ROW), (NWELL, NWELL_ROW),
                              (PSDM, PSDM_PTAP), (NSDM, NSDM_NTAP)):
            rc.shapes(L[lay]).insert(db.Box(x_lo, y0, x_hi, y1))
        for (y0, y1), net in ((PTAP, "VSS"), (NTAP, "VDD")):
            _rail(rc, L, x_lo, x_hi, y0, y1, net, inset=200)    # nwell encloses the n-tap by 180
    ly.write(out)
    bb = top.dbbox()
    report.update(w=bb.width(), h=bb.height(), area=bb.area())
    return report


def _pad(cell, L, center, net, vertical):
    """mcon + met1 pad on li1 at `center`, labelled with `net`."""
    x, y = center.x, center.y
    cell.shapes(L[MCON]).insert(db.Box(x - 85, y - 85, x + 85, y + 85))
    hw, hh = (115, 185) if vertical else (185, 115)          # 0.085 um2 (met1.6: 0.083)
    cell.shapes(L[MET1]).insert(db.Box(x - hw, y - hh, x + hw, y + hh))
    cell.shapes(L[MET1_LABEL if net in L["ports"] else MET1_NET]).insert(db.Text(net, x, y))


def _rail(cell, L, x0, x1, y0, y1, net, inset=0):
    """A tap strip (`inset` from the ends) with licons, and li1, mcons and a met1 rail over
    the full width, labelled `net`."""
    cell.shapes(L[TAP]).insert(db.Box(x0 + inset, y0, x1 - inset, y1))
    cell.shapes(L[LI]).insert(db.Box(x0, y0, x1, y1))
    cell.shapes(L[MET1]).insert(db.Box(x0, y0, x1, y1))
    yc = (y0 + y1) // 2
    x = x0 + inset + 120
    while x + 170 <= x1 - inset - 120:
        cell.shapes(L[LICON]).insert(db.Box(x, yc - 85, x + 170, yc + 85))
        x += 340
    x = x0 + 60
    while x + 170 <= x1 - 60:
        cell.shapes(L[MCON]).insert(db.Box(x, yc - 85, x + 170, yc + 85))
        x += 360
    cell.shapes(L[MET1_LABEL]).insert(db.Text(net, (x0 + x1) // 2, yc))


def strip_params(kind, w, l, nf):
    """The live PCell parameters of one strip (as Strips.get generates it)."""
    return {"type": f"sky130_fd_pr__{kind}fet_01v8", "w": w, "l": l, "bulk": "None", "nf": nf, "m": 1,
            "inter_sd_l": 0.49, "gate_con_pos": "top" if kind == "n" else "bottom",
            "route_to_m1": False, "label_pins": False}


def placement(gds):
    """(instances, shapes, labels) of a cell build() wrote, in the cell's own frame: every
    strip as a live nfet/pfet instance (x, y the lower left of its world box, flip_y for
    a mirrored row), every other shape and label flat -- what the KLayout builder draws."""
    ly = db.Layout()
    ly.read(gds)
    top = ly.top_cell()
    insts, shapes, labels = [], [], []
    for ri in top.each_inst():
        rc, T = ly.cell(ri.cell_index), ri.trans
        for si in rc.each_inst():
            sc = ly.cell(si.cell_index)
            m = re.match(r"STRIP_([NP])_W([\dP]+)_L([\dP]+)_NF(\d+)", sc.name)
            kind = m.group(1).lower()
            w, l = (float(g.replace("P", ".")) for g in m.group(2, 3))
            t = T * si.trans
            box = sc.bbox().transformed(t)
            insts.append({"name": f"{rc.name}_{kind}{len(insts)}", "display_name": f"{rc.name}_{kind}{len(insts)}",
                          "pcell": f"{kind}fet", "params": strip_params(kind, w, l, int(m.group(4))),
                          "x": box.left, "y": box.bottom, "flip_x": False, "flip_y": t.is_mirror(),
                          "w": sc.bbox().width(), "h": sc.bbox().height(), "sig": None, "nodes": None})
        for li in ly.layer_indexes():
            info = ly.get_info(li)
            for sh in rc.shapes(li).each():
                if sh.is_text():
                    p = sh.text.transformed(T)
                    labels.append({"net": p.string, "x": p.x, "y": p.y, "layer": [info.layer, info.datatype]})
                else:
                    b = sh.bbox().transformed(T)
                    shapes.append([info.layer, info.datatype, b.left, b.bottom, b.right, b.top])
    return insts, shapes, labels


def place_leaf(sp, out_gds, rows=3, lib=None):
    """xschem_place.place()'s result for a "style": "stdcell" leaf: the GDS, the placement
    JSON (strips as live PCells, the rest as one decoration cell) and the LVS netlist
    (the leaf's own: the cell draws no dummies)."""
    sp, out_gds = pathlib.Path(sp), pathlib.Path(out_gds)
    rep = build(str(sp), str(out_gds), rows, lib)
    insts, shapes, labels = placement(str(out_gds))
    devs, ports = parse(str(sp))
    lvs = sp.with_name(f"{sp.stem}.lvs.sp")
    lvs.write_text(sp.read_text())
    stem = out_gds.stem
    pj = out_gds.with_name(f"{stem}.sfp_pcells.json")
    top = parse_top(str(sp))
    data = {"top": top, "instances": insts, "labels": [], "label_layer": [68, 5], "pwr_grid_nets": [],
            "fills": [], "symmetric_nets": [], "self_symmetric_nets": [],
            "rings": [{"name": f"STDCELL_{top}", "shapes": shapes, "labels": labels}],
            "lvs_netlist": str(lvs), "route_gap": 0, "mode": "scratch", "style": "stdcell",
            "stdcell": rep}
    pj.write_text(json.dumps(data, indent=1))
    bb = rep["w"], rep["h"]
    return {"gds": str(out_gds), "placement_json": str(pj), "eco": None, "prelegal": {},
            "lvs_netlist": str(lvs), "dummies": [], "cells": {}, "area": bb[0] * bb[1] * 1e6,
            "names": [d["name"] for d in devs], "x": [], "y": []}


def parse_top(sp):
    for line in open(sp):
        t = line.split()
        if t and t[0].lower() == ".subckt":
            return t[1]
    raise ValueError(f"{sp}: no .subckt")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("sp")
    ap.add_argument("out")
    ap.add_argument("--rows", type=int, default=3)
    ap.add_argument("--lib")
    a = ap.parse_args()
    print(json.dumps(build(a.sp, a.out, a.rows, a.lib), indent=1))
