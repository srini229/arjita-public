"""What a linked layout shows now, for incremental placement (ECO spec,
Piece 3): <work_dir>/link/layout_state-<stem>.json. Only klayout.db, so it
imports headless (and inside KLayout, where pya is the same module).

Every device wrapper cell the builder (sfp_layout_builder.py) makes carries
persisted cell meta "arjita_inst" (JSON: name, display_name, pcell, params,
array, sig, nodes, w, h); the layout carries "arjita_route_gap". x/y are NOT
read from KLayout's PCell bbox: they are recovered by inverting the builder's
transform, so they are in the placement JSON's frame and a hand move shows up
as a change of the instance's displacement."""
import itertools
import json
import os
import sys

import klayout.db as db

INST_KEY = "arjita_inst"
ROUTE_GAP_KEY = "arjita_route_gap"
VERSION = 1

# the builder's code table, inverted: (flip_x, flip_y) <-> Trans code
_CODES = {(False, False): db.Trans.R0, (True, False): db.Trans.M90,
          (False, True): db.Trans.M0, (True, True): db.Trans.R180}
_FLIPS = {}
for _f, _c in _CODES.items():
    _t = db.Trans(_c, 0, 0)
    _FLIPS[(_t.angle, _t.is_mirror())] = _f
# any other code -> the closest flip pair (rotations by 90/270 lose the
# rotation; the diagonal mirrors count as a mirror in x)
_NEAREST = {(1, False): (False, False), (3, False): (False, False),
            (1, True): (True, False), (3, True): (True, False)}
_TMP_SEQ = itertools.count()


def _flips(t):
    """((flip_x, flip_y), True if t is not one of the builder's four codes)."""
    key = (t.angle, t.is_mirror())
    if key in _FLIPS:
        return _FLIPS[key], False
    return _NEAREST.get(key, (False, False)), True


def _meta(cell):
    try:
        v = cell.meta_info_value(INST_KEY)
    except Exception:
        return None
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return None
    return v if isinstance(v, dict) else None


def read(layout, top_cell, ts=0.0, log=None):
    """The layout's state (the Global Constraints shape). `log` is called with a
    message for an instance whose transformation is not one of the builder's
    (a hand rotation, a complex one): it is read as the frame where it really
    is, flagged "odd" -- an ECO moves it back to the placement's (eco_plan)."""
    instances = {}
    for inst in top_cell.each_inst():
        if inst.is_regular_array():
            continue
        meta = _meta(layout.cell(inst.cell_index))
        if meta is None or "w" not in meta or "h" not in meta:
            continue                       # rings, arrays' templates, hand-made cells
        w, h = int(meta["w"]), int(meta["h"])
        params = meta.get("params")
        if meta.get("pcell") == "fet_array":
            # a live array: its parameters and outline as the canvas has them
            # now (a hand edit of rows etc. is kept by the next incremental
            # placement; the PCell draws homed at the wrapper's origin)
            cell = layout.cell(inst.cell_index)
            kids = [k for k in cell.each_inst() if k.is_pcell()]
            if len(kids) == 1:
                params = {k: list(v) if isinstance(v, (list, tuple)) else v
                          for k, v in kids[0].pcell_parameters_by_name().items()}
                bb = cell.bbox()
                w, h = bb.width(), bb.height()
        name = meta.get("name") or meta.get("display_name")
        if inst.is_complex():
            trans, (fx, fy), odd = inst.cplx_trans, (False, False), True
        else:
            trans = inst.trans
            (fx, fy), odd = _flips(trans)
        if odd:
            # the placement frame where it really is: its real footprint
            fb = trans * db.Box(0, 0, w, h)
            x, y, w, h = fb.left, fb.bottom, fb.width(), fb.height()
            msg = (f"layout_state: {name} has transformation {trans}, not the placer's; read as "
                   f"its footprint {fb} -- the next ECO update turns it back")
            (log or (lambda m: print(m, file=sys.stderr)))(msg)
        else:
            mb = db.Trans(_CODES[(fx, fy)], 0, 0) * db.Box(0, 0, w, h)
            x, y = trans.disp.x + mb.left, trans.disp.y + mb.bottom
        instances[name] = {
            "display_name": meta.get("display_name", name),
            "x": x, "y": y, "w": w, "h": h,
            "flip_x": fx, "flip_y": fy,
            "pcell": meta.get("pcell"), "params": params,
            "array": meta.get("array"), "sig": meta.get("sig"), "nodes": meta.get("nodes"),
            "bridge": meta.get("bridge"),
        }
        if odd:
            instances[name]["odd"] = True
    state = {"version": VERSION, "ts": ts, "top": top_cell.name, "instances": instances}
    try:
        gap = layout.meta_info_value(ROUTE_GAP_KEY)
    except Exception:
        gap = None
    if isinstance(gap, (int, float)):
        state["route_gap"] = gap
    return state


def write(path, state):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".tmp-{os.getpid()}-{next(_TMP_SEQ)}")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, path)


def same_content(a, b):
    """Equal apart from the timestamp."""
    return a is not None and b is not None and \
        {k: v for k, v in a.items() if k != "ts"} == {k: v for k, v in b.items() if k != "ts"}
