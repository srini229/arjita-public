"""FET multiplier arrays: m copies of an nf-finger FET as F = m*nf fingers of
the same per-finger width, laid out as R stacked rows tied into one device
by stripes the generator draws (bench/primitives/_klayout_array.py).

Concrete names: `<abstract>_X<F>_Y1` is the plain F-finger device
gen_primitive already makes; an array of R > 1 rows is
`<abstract>_X<F>_Y<R>_GS` (gates tied in poly: mirrored rows sharing their
bars, straight poly between them, contacts on the top row), `_GS<N>` (gate
contacts every N rows too) or `_GM` (met1 gate contacts on every row, for
when poly resistance matters more than height); a `B` (gate_bottom) and
`Z` (sym_sd) after a poly tie's tag. netgen merges parallel
devices on both sides, so m=4 nf=2 in the schematic matches 8 fingers in any
row split (checked: inv with m=4 nf=2 vs one 8-finger row, "match uniquely").
"""
import json
import pathlib

from bench.pdk.klrun import run_klayout

_SCRIPT = pathlib.Path(__file__).resolve().parent / "_klayout_array.py"
MIN_ROW_FINGERS = 2      # a row needs a G bar on top; the PCell draws it from nf=2


def row_split(fingers, rows):
    """`fingers` split into `rows` near-equal rows, bottom row first, the
    longer rows at the bottom: 7 in 3 -> [3, 2, 2]. Every row keeps at least
    MIN_ROW_FINGERS (8 in 5 rows is refused)."""
    if not 1 <= rows <= fingers // MIN_ROW_FINGERS:
        raise ValueError(f"{fingers} fingers can't make {rows} rows of >= {MIN_ROW_FINGERS}")
    q, r = divmod(fingers, rows)
    return [q + 1] * r + [q] * (rows - r)


def sidecar_path(gds_path):
    return pathlib.Path(gds_path).with_suffix(".array.json")


# GS: poly tie with mirrored rows sharing their bars and straight poly (was
# GP before that layout -- a new tag, so cached GP arrays aren't reused); a
# number after it: gate contacts every that many rows. GM: metal tie.
GATE_TIES = {"poly": "GS", "metal": "GM"}


def array_name(abstract, fingers, rows, gate_tie="poly", gate_every=0, gate_bottom=False, sym_sd=False,
               gr=False):
    """`<abstract>_X<F>_Y<R>_<GS|GM>[N][B][Z][_GR]`: N gate_every, B
    gate_bottom, Z sym_sd (the last three only for the poly tie); _GR: with
    its own guard ring (fet_array's gr, a designer's canvas edit)."""
    every = gate_every if gate_tie == "poly" and 0 < gate_every < rows else 0
    extra = ("B" if gate_bottom and gate_tie == "poly" else "") + ("Z" if sym_sd and gate_tie == "poly" else "")
    return f"{abstract}_X{fingers}_Y{rows}_{GATE_TIES[gate_tie]}{every or ''}{extra}{'_GR' if gr else ''}"


def generate(entry, fingers, rows, gap, out_gds, gate_tie="poly", gate_every=0, gate_bottom=False, sym_sd=False,
             gr=False):
    """Write the array GDS `out_gds` (+ its .array.json sidecar) for manifest
    `entry` (an nfet/pfet, ring-less). `gate_every`: poly tie, gate contacts
    on every that-many rows from the top (0: top row only); `gate_bottom`,
    `sym_sd`: fet_array_layout.build's. `gr`: with fet_array's own guard
    ring, its pads the pin B. Returns the sidecar dict."""
    out_gds = pathlib.Path(out_gds)
    side = sidecar_path(out_gds)
    proc = run_klayout(str(_SCRIPT), [entry["pcell"], json.dumps(dict(entry["params"])),
                                      json.dumps(row_split(fingers, rows)), str(int(gap)),
                                      "1" if entry.get("diode") else "0", gate_tie,
                                      str(int(gate_every or 0)), str(out_gds), str(side),
                                      "1" if gate_bottom else "0", "1" if sym_sd else "0",
                                      "1" if gr else "0"])
    if proc.returncode != 0 or not out_gds.exists() or not side.exists():
        raise RuntimeError(f"array {out_gds.name} failed:\n{proc.stdout[-2000:]}\n{proc.stderr[-4000:]}")
    return json.loads(side.read_text())


# The stripes beside the rows: G li1 (230) + S and D met1 (320 each) and
# their spacings -- roughly what an array adds to its widest row.
STRIPES_NM = 1500
# A ring-less array can't be split across islands, so keep its smaller side
# within twice LU.2/LU.3's 15 um tap reach (less the ring's own inset).
LU_SAFE_NM = 28000
ASPECTS = (4.0, 2.0, 1.0, 0.5, 0.25)          # width / height targets


def pick_rows(fingers, row_w, row_h, gap):
    """Row counts to build for a `fingers`-finger device whose single row is
    row_w x row_h nm: R = 1 plus, per target aspect in ASPECTS, the R whose
    estimated array comes closest -- only arrays whose smaller side is
    LU-safe. Sorted, no duplicates."""
    import math

    def size(r):
        if r == 1:
            return row_w, row_h
        w = row_w * math.ceil(fingers / r) / fingers + STRIPES_NM
        return w, r * row_h + (r - 1) * gap

    cands = [r for r in range(2, fingers // MIN_ROW_FINGERS + 1)
             if min(size(r)) <= LU_SAFE_NM]
    out = {1}
    for target in ASPECTS:
        if cands:
            out.add(min(cands, key=lambda r: abs(math.log(size(r)[0] / size(r)[1] / target))))
    return sorted(out)
