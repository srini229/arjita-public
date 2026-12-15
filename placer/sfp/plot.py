"""Render a placement, optionally with pin locations and signal-flow paths.

The baseline's draw_placement shows rectangles only. The SSF objective scores
how straight a path is, which is invisible without the path overlay -- so the
path layer is the point of this module, not a decoration.
"""
import itertools
import logging

from pythonic_placer_wrapper import Rect, Transformation

log = logging.getLogger(__name__)

MODULE_FILL = "#4C78A8"
PIN_FILL = "#F58518"
SSF_COLORS = ["#E45756", "#54A24B", "#B279A2", "#FF9DA6"]
CRF_COLOR = "#9C9C9C"


def template_pin_rects(template):
    """Pin rectangles for a template, from pin_bbox or, failing that, terminals.

    Not every producer carries pin_bbox: the baseline's own output
    (inputs/*.scaled_placement.netlist.json) ships `terminals` only. Terminal
    dicts spell the net key `netName` in the library leaf JSONs and `name` in
    the placement JSON, so accept both.
    """
    pb = template.get("pin_bbox")
    if pb:
        return {net: rect for net, rect in pb.items() if rect}
    rects = {}
    for term in template.get("terminals") or []:
        if term.get("netType") not in (None, "pin"):
            continue
        net = term.get("netName") or term.get("name")
        r = term.get("rect")
        if not net or not r:
            continue
        cur = rects.get(net)
        rects[net] = list(r) if cur is None else [
            min(cur[0], r[0]), min(cur[1], r[1]),
            max(cur[2], r[2]), max(cur[3], r[3])]
    return rects


def instance_boxes(placement_data, module_name):
    """Absolute rectangles and pin rectangles for every instance in a module."""
    leaves = {x["concrete_name"]: x for x in placement_data["leaves"]}
    modules = {x["concrete_name"]: x for x in placement_data["modules"]}
    if module_name not in modules:
        raise KeyError(
            f"no module named {module_name!r}; available modules: "
            f"{sorted(modules)}")
    module = modules[module_name]

    out = []
    for inst in module["instances"]:
        cn = inst["concrete_template_name"]
        template = leaves.get(cn) or modules.get(cn)
        if template is None:
            raise ValueError(
                f"instance {inst.get('instance_name')!r} references "
                f"concrete_template_name {cn!r}, which is not present in "
                f"either placement_data['leaves'] or placement_data['modules']")
        tr = Transformation(**inst["transformation"])
        rect = tr.hitRect(Rect(*template["bbox"])).canonical().toList()
        pins = {}
        for net, pr in template_pin_rects(template).items():
            pins[net] = tr.hitRect(Rect(*pr)).canonical().toList()
        out.append({"name": inst["instance_name"], "rect": rect, "pins": pins})
    return out


def _render_matplotlib(boxes, bbox, show_pins, show_paths, paths, out, title):
    import matplotlib
    if out is not None:
        matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    fig, ax = plt.subplots(figsize=(8, 8))
    for b in boxes:
        llx, lly, urx, ury = b["rect"]
        ax.add_patch(Rectangle((llx, lly), urx - llx, ury - lly,
                               facecolor=MODULE_FILL, edgecolor="#22304A",
                               alpha=0.45, linewidth=1.2))
        ax.text((llx + urx) / 2, (lly + ury) / 2, b["name"],
                ha="center", va="center", fontsize=7, color="#12203A")
        if show_pins:
            for net, (px0, py0, px1, py1) in b["pins"].items():
                ax.add_patch(Rectangle((px0, py0), max(px1 - px0, 1),
                                       max(py1 - py0, 1),
                                       facecolor=PIN_FILL, edgecolor="none"))
    if show_paths and paths:
        for i, pts in enumerate(paths.get("ssf", [])):
            color = SSF_COLORS[i % len(SSF_COLORS)]
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            ax.plot(xs, ys, color=color, linewidth=2.0, marker="o",
                    markersize=3, label=f"SSF {i}")
            for a, b_ in zip(pts[:-1], pts[1:]):
                ax.annotate("", xy=b_, xytext=a,
                            arrowprops=dict(arrowstyle="->", color=color, lw=1.6))
        for pts in paths.get("crf", []):
            ax.plot([p[0] for p in pts], [p[1] for p in pts],
                    color=CRF_COLOR, linewidth=1.4, linestyle="--")
        if paths.get("ssf"):
            ax.legend(loc="upper right", fontsize=7)

    ax.set_xlim(bbox[0], bbox[2])
    ax.set_ylim(bbox[1], bbox[3])
    ax.set_aspect("equal")
    ax.set_title(title or "")
    if out is not None:
        fig.savefig(out, bbox_inches="tight", dpi=150)
    return fig


def _render_plotly(boxes, bbox, show_pins, show_paths, paths, title):
    import plotly.graph_objects as go

    fig = go.Figure()
    for b in boxes:
        llx, lly, urx, ury = b["rect"]
        fig.add_shape(type="rect", x0=llx, y0=lly, x1=urx, y1=ury,
                      line=dict(color="#22304A", width=1.5),
                      fillcolor=MODULE_FILL, opacity=0.45)
        if show_pins:
            for net, (px0, py0, px1, py1) in b["pins"].items():
                fig.add_shape(type="rect", x0=px0, y0=py0, x1=px1, y1=py1,
                              line=dict(width=0), fillcolor=PIN_FILL)
    fig.add_trace(go.Scatter(
        x=[(b["rect"][0] + b["rect"][2]) / 2 for b in boxes],
        y=[(b["rect"][1] + b["rect"][3]) / 2 for b in boxes],
        text=[b["name"] for b in boxes], mode="text",
        textfont=dict(size=11), hoverinfo="text"))
    if show_paths and paths:
        for i, pts in enumerate(paths.get("ssf", [])):
            fig.add_trace(go.Scatter(
                x=[p[0] for p in pts], y=[p[1] for p in pts],
                mode="lines+markers", name=f"SSF {i}",
                line=dict(color=SSF_COLORS[i % len(SSF_COLORS)], width=3)))
        for i, pts in enumerate(paths.get("crf", [])):
            fig.add_trace(go.Scatter(
                x=[p[0] for p in pts], y=[p[1] for p in pts],
                mode="lines", name="CRF", legendgroup="crf",
                showlegend=i == 0,
                line=dict(color=CRF_COLOR, width=2, dash="dash")))
    fig.update_xaxes(range=[bbox[0], bbox[2]])
    fig.update_yaxes(range=[bbox[1], bbox[3]], scaleanchor="x")
    fig.update_layout(title=title or "")
    return fig


def render(placement_data, module_name, *, backend="matplotlib",
           show_pins=False, show_paths=False, paths=None, out=None, title=None):
    """Render one module's placement. Returns the figure object."""
    boxes = instance_boxes(placement_data, module_name)
    modules = {x["concrete_name"]: x for x in placement_data["modules"]}
    bbox = modules[module_name].get("bbox")
    if not bbox:
        xs = list(itertools.chain.from_iterable(
            (b["rect"][0], b["rect"][2]) for b in boxes))
        ys = list(itertools.chain.from_iterable(
            (b["rect"][1], b["rect"][3]) for b in boxes))
        bbox = [min(xs), min(ys), max(xs), max(ys)]

    if backend == "matplotlib":
        return _render_matplotlib(boxes, bbox, show_pins, show_paths, paths,
                                  out, title or module_name)
    if backend == "plotly":
        return _render_plotly(boxes, bbox, show_pins, show_paths, paths,
                              title or module_name)
    raise ValueError(f"unknown backend {backend!r}; use 'matplotlib' or 'plotly'")


def resolve_named_paths(placement_data, module_name, named_paths):
    """Convert derived (instance_name, formal) path chains into absolute points.

    `named_paths` is `[(weight, [(instance_name, formal), ...]), ...]`, as
    produced by `place_module`'s `ssf_paths`/`crf_paths`. Each pin is resolved
    via `instance_boxes`, whose `pins` dict is keyed by formal pin name; the
    centre of the resolved rect is the point used. A pin the placement does
    not carry (e.g. a PG pin dropped from pin_bbox) is skipped with a debug
    log rather than raising, since a single missing pin should not sink the
    whole overlay. A resulting chain of fewer than 2 points is dropped -- it
    has no segment to draw.
    """
    boxes = instance_boxes(placement_data, module_name)
    by_name = {b["name"]: b for b in boxes}

    out = []
    for _weight, pins in named_paths:
        chain = []
        for instance_name, formal in pins:
            inst = by_name.get(instance_name)
            rect = inst["pins"].get(formal) if inst else None
            if rect is None:
                log.debug("resolve_named_paths: no pin geometry for %s/%s in %s",
                         instance_name, formal, module_name)
                continue
            llx, lly, urx, ury = rect
            chain.append(((llx + urx) / 2.0, (lly + ury) / 2.0))
        if len(chain) >= 2:
            out.append(chain)
    return out
