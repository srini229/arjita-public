"""Interleaved FET groups: devices that share a source -- a differential
pair, a current mirror -- drawn as one cell of two-finger units in the order
interleave.plan() chose (bench/primitives/_klayout_interleave.py)."""
import json
import pathlib

from bench.pdk.klrun import run_klayout

_SCRIPT = pathlib.Path(__file__).resolve().parent / "_klayout_interleave.py"
# bumped whenever the drawn cell changes, so cached cells (named by a digest
# that includes it, interleave_groups.abstract_name) are regenerated
GEN_VERSION = 2


def sidecar_path(gds_path):
    return pathlib.Path(gds_path).with_suffix(".array.json")


def generate(pcell, params, grid, labels, out_gds, sym=False, ring_net=None):
    """Write `out_gds` (+ its sidecar) for an interleaved group.
    `grid`: rows of device indices (None for a dummy unit); `labels`: {"s":
    the source's pin text, "devices": [{"d", "g"}, ...]}. `sym`: matched
    devices -- the top half mirrors the bottom half (an even row count whose
    grid reflects, interleave.mirror_map). Returns the sidecar."""
    out_gds = pathlib.Path(out_gds)
    side = sidecar_path(out_gds)
    proc = run_klayout(str(_SCRIPT), [pcell, json.dumps(params), json.dumps(grid), json.dumps(labels),
                                      str(out_gds), str(side), "1" if sym else "0", ring_net or ""])
    if proc.returncode != 0 or not out_gds.exists() or not side.exists():
        raise RuntimeError(f"interleaved {out_gds.name} failed:\n{proc.stdout[-2000:]}\n{proc.stderr[-4000:]}")
    return json.loads(side.read_text())
