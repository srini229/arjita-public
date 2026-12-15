"""The placer's finger arrays and interleaved groups as fet_array PCell
parameters (the sky130 library's cells/fet_array.py): the complete set, so
the KLayout canvas places one live instance drawn by the very code the
placer's cell came from -- and a linked layout's live parameters compare
equal to the placement's."""

FET_ARRAY_DEFAULTS = {
    "device": "nfet", "type": "sky130_fd_pr__nfet_01v8", "w": 1.0, "l": 0.15, "fingers": 8, "rows": 2,
    "gate_tie": "poly", "gate_every": 0, "gate_bottom": False, "sym_sd": False, "diode": False,
    "gap": 380, "label_pins": False, "arrangement": "array", "source": "", "devices": [],
    "gr": False, "bulk": "B",
}
# kept across an incremental placement when changed on the canvas; the rest
# come from the schematic (the spec's Global Constraints). gr: a designer's
# own guard ring -- the array then leaves its island (island_rings.own_rings);
# bulk is the schematic's body net, not the canvas's.
LAYOUT_ONLY = ("rows", "gate_tie", "gate_every", "gate_bottom", "sym_sd", "label_pins", "gap", "gr")
MIN_ROW_FINGERS = 2           # fet_array's: a row keeps >= 2 fingers


def complete(params):
    out = dict(FET_ARRAY_DEFAULTS)
    out.update(params)
    return out


def coerce(params):
    """`params` as fet_array's coerce_parameters leaves them, for the values
    the placer writes (the builder places parameters uncoerced, so a written
    value the PCell would change differs from the canvas's after any dialog
    edit): an array's fingers and rows, gate_every >= 0, sym_sd's gate
    contacts at both ends. The model and an interleaved group's rows come
    from the placer's own cells, valid already."""
    out = dict(params)
    if out["arrangement"] == "array":
        out["fingers"] = max(MIN_ROW_FINGERS, int(out["fingers"]))
        out["rows"] = max(1, min(int(out["rows"]), out["fingers"] // MIN_ROW_FINGERS))
    out["gate_every"] = max(0, int(out["gate_every"]))
    if out["sym_sd"]:
        out["gate_bottom"] = True
        out["gate_every"] = 0
    return out


def array_params(pcell, entry_params, side):
    """A plain m>1 array: `pcell` nfet/pfet, its manifest params, the
    gen_array sidecar of the chosen cell."""
    return complete({
        "device": pcell, "type": entry_params["type"], "w": float(entry_params["w"]),
        "l": float(entry_params["l"]), "fingers": int(side["fingers"]), "rows": int(side["nrows"]),
        "gate_tie": side["gate_tie"], "gate_every": int(side["gate_every"]),
        "gate_bottom": bool(side["gate_bottom"]), "sym_sd": bool(side["sym_sd"]),
        "diode": bool(side["diode"]), "gap": int(side["gap"]), "arrangement": "array",
        "gr": bool(side.get("gr", False))})


def group_params(inst, side):
    """An interleaved group (interleave_groups.merge's synthetic instance)
    and the gen_interleave sidecar of the chosen cell."""
    devices = [f"{m} {inst['units'][m]} {lab['d']} {lab['g']}"
               for m, lab in zip(inst["members"], inst["labels"]["devices"])]
    return complete({
        "device": "pfet" if "pfet" in inst["type"] else "nfet", "type": inst["type"],
        "w": float(inst["w"]), "l": float(inst["l"]), "rows": len(side["grid"]),
        "arrangement": "interleave_sym" if inst.get("sym") else "interleave",
        "source": inst["labels"]["s"], "devices": devices,
        **({"gr": True, "bulk": inst["body"]} if side.get("gr") else {})})
