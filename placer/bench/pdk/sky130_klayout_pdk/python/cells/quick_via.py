########################################################################################################################
# Quick via placement for skywater130 :
# places vias_gen PCells over a selected shape, auto-detecting the layers (Shift+V = via up, V = via down,
# Ctrl+M = via between two selected shapes, spanning their layers).
# Vias are sized to the overlap between the selection and the shapes on the adjacent layer of the via pair
# (one via per disjoint overlap); with no overlapping shape a minimum-size via is centered on the selection.
########################################################################################################################

import pya

from .layers_def import (
    poly_layer, diff_layer, tap_layer, nsdm_layer, psdm_layer,
    li_layer, m1_layer, m2_layer, m3_layer, m4_layer, m5_layer,
)

# drawing layers that a via stack can start or end on, mapped to the
# vias_gen PCell layer names
LAYER_TO_NAME = {
    poly_layer: "poly",
    diff_layer: "diff",
    tap_layer: "tap",
    li_layer: "li",
    m1_layer: "metal1",
    m2_layer: "metal2",
    m3_layer: "metal3",
    m4_layer: "metal4",
    m5_layer: "metal5",
}

METAL_STACK = ["li", "metal1", "metal2", "metal3", "metal4", "metal5"]
BASE_LAYERS = ["poly", "n_diff", "p_diff", "n_tap", "p_tap"]

# vias_gen PCell layer names mapped back to their drawing layers
NAME_TO_LAYER = {
    "poly": poly_layer,
    "n_diff": diff_layer,
    "p_diff": diff_layer,
    "n_tap": tap_layer,
    "p_tap": tap_layer,
    "li": li_layer,
    "metal1": m1_layer,
    "metal2": m2_layer,
    "metal3": m3_layer,
    "metal4": m4_layer,
    "metal5": m5_layer,
}


def _has_shapes(layout, cell, layer_spec, bbox):
    index = layout.find_layer(layer_spec[0], layer_spec[1])
    if index is None:
        return False
    return not pya.RecursiveShapeIterator(layout, cell, index, bbox).at_end()


def _classify_base(layout, cell, bbox, layer_name):
    # diff and tap need an implant layer to tell the n_ and p_ flavors apart
    if layer_name == "diff":
        if _has_shapes(layout, cell, psdm_layer, bbox):
            return "p_diff"
        return "n_diff"
    if layer_name == "tap":
        if _has_shapes(layout, cell, nsdm_layer, bbox):
            return "n_tap"
        return "p_tap"
    return layer_name


def _base_under(layout, cell, bbox):
    if _has_shapes(layout, cell, poly_layer, bbox):
        return "poly"
    if _has_shapes(layout, cell, diff_layer, bbox):
        return _classify_base(layout, cell, bbox, "diff")
    if _has_shapes(layout, cell, tap_layer, bbox):
        return _classify_base(layout, cell, bbox, "tap")
    return None


def resolve_via(layout, cell, bbox, layer_name, direction):
    """
    resolves the (start_layer, end_layer) pair for a via placed over bbox where :
    layer_name : the detected layer of the selected shape ("poly", "diff", "tap", "li", "metal1".."metal5")
    direction : +1 to via up one level, -1 to via down one level
    returns (start_layer, end_layer) or (None, error message)
    """

    name = _classify_base(layout, cell, bbox, layer_name)

    if direction > 0:
        if name in BASE_LAYERS:
            return (name, "li")
        if name == "metal5":
            return (None, "metal5 is the top metal - cannot via up")
        return (name, METAL_STACK[METAL_STACK.index(name) + 1])

    if name in BASE_LAYERS:
        return (None, name + " is a base layer - cannot via down")
    if name == "li":
        base = _base_under(layout, cell, bbox)
        if base is None:
            return (None, "no poly/diff/tap found under the li shape to via down to")
        return (base, "li")
    return (METAL_STACK[METAL_STACK.index(name) - 1], name)


def _stack_rank(name):
    # position on the via stack : base layers below li, then the metals
    if name in BASE_LAYERS:
        return 0
    return 1 + METAL_STACK.index(name)


def resolve_pair(layout, cell, bbox1, bbox2, name1, name2):
    """
    resolves the (start_layer, end_layer) pair for a via between two shapes :
    name1/name2 : the detected layers of the shapes ("poly", "diff", "tap",
    "li", "metal1".."metal5"), in any order; bbox1/bbox2 locate the implants
    that tell the n_/p_ diff and tap flavors apart
    returns (start_layer, end_layer) or (None, error message)
    """

    a = _classify_base(layout, cell, bbox1, name1)
    b = _classify_base(layout, cell, bbox2, name2)
    if a == b:
        return (None, "both shapes are on the same layer (" + a + ") - select shapes on two different layers")
    if a in BASE_LAYERS and b in BASE_LAYERS:
        return (None, "cannot place a via between two base layers (" + a + " and " + b + ")")
    if _stack_rank(a) < _stack_rank(b):
        return (a, b)
    return (b, a)


def pair_overlap_boxes(poly1, poly2):
    """
    computes the boxes to place vias over between two shapes : one box per
    disjoint overlap between the two polygons; empty if they do not overlap
    """

    overlap = (pya.Region(poly1) & pya.Region(poly2)).merged()
    return [p.bbox() for p in overlap.each()]


def via_boxes(layout, cell, shape, other_name):
    """
    computes the boxes to place vias over : one box per disjoint overlap
    between the selected shape and the shapes on the adjacent layer of the
    via pair (other_name). If the adjacent layer has no overlapping shape,
    returns a single zero-size box at the selection center - coercion in
    place_via_over grows it to a minimum-size via.
    """

    overlap = pya.Region()
    spec = NAME_TO_LAYER[other_name]
    index = layout.find_layer(spec[0], spec[1])
    if index is not None:
        others = pya.Region(
            pya.RecursiveShapeIterator(layout, cell, index, shape.bbox())
        )
        overlap = (pya.Region(shape.polygon) & others).merged()

    boxes = [p.bbox() for p in overlap.each()]
    if not boxes:
        c = shape.bbox().center()
        boxes = [pya.Box(c.x, c.y, c.x, c.y)]
    return boxes


def _sky130_lib():
    lib = pya.Library.library_by_name("skywater130")
    if lib is None:
        import cells
        cells.sky130()
        lib = pya.Library.library_by_name("skywater130")
    return lib


def place_via_over(layout, cell, bbox, start_layer, end_layer):
    """
    instantiates a vias_gen PCell covering bbox (a pya.Box in dbu) in cell,
    centered over the bbox, and returns the created instance
    """

    lib = _sky130_lib()
    dbu = layout.dbu
    params = {
        "l": bbox.width() * dbu,
        "w": bbox.height() * dbu,
        "start_layer": start_layer,
        "end_layer": end_layer,
    }
    pcell_decl = lib.layout().pcell_declaration("vias_gen")
    # add_pcell_variant does not run the PCell's coerce step, so apply it
    # here - it bumps undersized l/w up to the legal minimum via size
    values = [params.get(p.name, p.default) for p in pcell_decl.get_parameters()]
    values = pcell_decl.coerce_parameters(layout, values)
    params = {p.name: v for p, v in zip(pcell_decl.get_parameters(), values)}
    via_cell = layout.add_pcell_variant(lib, pcell_decl.id(), params)
    # center the via over the shape - if l/w got coerced up to the legal
    # minimum the via grows symmetrically around the selection
    disp = bbox.center() - layout.cell(via_cell).bbox().center()
    return cell.insert(pya.CellInstArray(via_cell, pya.Trans(disp.x, disp.y)))


def via_from_selection(direction):
    """
    interactive entry point for the Shift+V / V macros : places a via
    up (direction=+1) or down (direction=-1) over every selected shape
    """

    view = pya.LayoutView.current()
    if view is None:
        return
    cv = view.active_cellview()
    if cv is None or not cv.is_valid():
        return
    layout = cv.layout()

    placed = 0
    errors = []
    view.transaction("via up" if direction > 0 else "via down")
    try:
        for obj in view.each_object_selected():
            if obj.is_cell_inst() or obj.cv_index != cv.index():
                continue
            shape = obj.shape
            if not (shape.is_box() or shape.is_polygon() or shape.is_path()):
                continue
            info = layout.get_info(shape.layer)
            name = LAYER_TO_NAME.get((info.layer, info.datatype))
            if name is None:
                errors.append("shape on layer %s is not on the via stack" % info.to_s())
                continue
            cell = layout.cell(obj.cell_index())
            bbox = shape.bbox()
            start, end = resolve_via(layout, cell, bbox, name, direction)
            if start is None:
                errors.append(end)
                continue
            # size the via(s) to where the selection overlaps shapes on the
            # adjacent layer of the via pair, not to the whole selection
            other = end if direction > 0 else start
            for via_box in via_boxes(layout, cell, shape, other):
                place_via_over(layout, cell, via_box, start, end)
                placed += 1
    finally:
        view.commit()

    if placed == 0 and not errors:
        errors.append("select a box, polygon or path to place a via on")
    if errors:
        pya.MessageBox.warning("Quick via", "\n".join(sorted(set(errors))), pya.MessageBox.Ok)
    else:
        mw = pya.MainWindow.instance()
        if mw is not None:
            mw.message("placed %d via(s)" % placed, 5000)


def via_between_selection():
    """
    interactive entry point for the Ctrl+M macro : places a via between the
    two selected shapes, spanning their layers and sized to their overlap
    """

    view = pya.LayoutView.current()
    if view is None:
        return
    cv = view.active_cellview()
    if cv is None or not cv.is_valid():
        return
    layout = cv.layout()

    picks = []
    for obj in view.each_object_selected():
        if obj.is_cell_inst() or obj.cv_index != cv.index():
            continue
        shape = obj.shape
        if not (shape.is_box() or shape.is_polygon() or shape.is_path()):
            continue
        info = layout.get_info(shape.layer)
        name = LAYER_TO_NAME.get((info.layer, info.datatype))
        if name is None:
            continue
        # into the current top cell's coordinates, so shapes inside
        # instances work too
        picks.append((obj.trans() * shape.polygon, name))

    def warn(msg):
        pya.MessageBox.warning("Quick via", msg, pya.MessageBox.Ok)

    if len(picks) != 2:
        warn("select exactly two shapes on via-stack layers to place a via between them")
        return

    (poly1, name1), (poly2, name2) = picks
    cell = cv.cell
    start, end = resolve_pair(layout, cell, poly1.bbox(), poly2.bbox(), name1, name2)
    if start is None:
        warn(end)
        return
    boxes = pair_overlap_boxes(poly1, poly2)
    if not boxes:
        warn("the selected shapes do not overlap - no via placed")
        return

    view.transaction("via between")
    try:
        for box in boxes:
            place_via_over(layout, cell, box, start, end)
    finally:
        view.commit()
    mw = pya.MainWindow.instance()
    if mw is not None:
        mw.message("placed %d via(s)" % len(boxes), 5000)
