"""Run inside the KLayout that xschem's Place & Legalize opens (arjita_check.lym, an autorun
macro, when $ARJITA_CHECK_OUT is set): once the layout is built, the demo's KLayout steps, each
by triggering the menu entry itself; its dialogs are accepted (OK) and recorded.

  Arjita > Generate Power Grid         ($ARJITA_CHECK_GRID = 1)
  Arjita > Route All Nets              (or the entry $ARJITA_CHECK_ROUTE names, e.g. Route Hierarchy)
  File > Save
  Sky130 > Run Magic LVS (placement)   (not with $ARJITA_CHECK_LVS = 0)

Writes $ARJITA_CHECK_OUT/klayout.json: the two menus' entries, every dialog's text, the layers
with shapes after routing; then KLayout exits. It gives up after $ARJITA_CHECK_TIMEOUT seconds
(540)."""
import json
import os
import time
import traceback

import pya


def arjita_check():
    """Everything in one function: a macro run from its menu entry runs in the caller's
    globals and sets names of its own there (view, cell, mw, ...)."""
    app = pya.Application.instance()
    mw = app.main_window()
    if mw is None:
        return
    out = os.environ["ARJITA_CHECK_OUT"]
    oas = os.path.join(os.environ["ARJITA_CHECK_DIR"], os.environ["ARJITA_CHECK_STEM"] + ".oas")
    grid = os.environ.get("ARJITA_CHECK_GRID") == "1"
    route_entry = os.environ.get("ARJITA_CHECK_ROUTE") or "Route All Nets"
    lvs = os.environ.get("ARJITA_CHECK_LVS", "1") != "0"
    limit = float(os.environ.get("ARJITA_CHECK_TIMEOUT") or 540)
    res = {"modals": [], "steps": [], "menus": {}}
    state = {"i": 0, "quiet": 0, "t0": time.time(), "done": False}

    def entries(name):
        menu = mw.menu()
        return [{"path": p, "title": menu.action(p).title, "shortcut": menu.action(p).effective_shortcut()}
                for p in menu.items(name) if not menu.is_separator(p)]

    def trigger(name, title):
        for e in entries(name):
            if e["title"] == title:
                mw.menu().action(e["path"]).trigger()
                return
        raise RuntimeError(f"no entry {title!r} in menu {name}: {[e['title'] for e in entries(name)]}")

    def layout_cell():
        view = mw.current_view()
        cv = view.active_cellview() if view is not None else None
        if cv is None or not cv.is_valid() or cv.cell is None:
            return None, None
        return cv.layout(), cv.cell

    def built():
        """The placement is built and saved as <schematic>.oas (the builder does both)."""
        return (os.path.isfile(oas) and layout_cell()[1] is not None
                and getattr(app, "_sfp_placement_json", None) is not None)

    def shapes_by_layer():
        ly, _ = layout_cell()
        return sorted("%d/%d" % (ly.get_info(li).layer, ly.get_info(li).datatype) for li in ly.layer_indexes()
                      if any(not c.shapes(li).is_empty() for c in ly.each_cell()))

    def step_menus():
        res["menus"] = {"Arjita": entries("arjita_menu"), "Sky130": entries("Sky130")}
        ly, top = layout_cell()
        res["top"] = top.name
        res["instances"] = top.child_instances()

    def step_grid():
        trigger("arjita_menu", "Generate Power Grid")

    def step_route():
        trigger("arjita_menu", route_entry)

    def step_save():
        res["layers"] = shapes_by_layer()
        mw.call_menu("cm_save")

    def step_lvs():
        trigger("Sky130", "Run Magic LVS (placement)")

    plan = [step_menus] + ([step_grid] if grid else []) + [step_route, step_save] + ([step_lvs] if lvs else [])

    def finish(problem=None):
        if state["done"]:
            return
        state["done"] = True
        if problem:
            res["error"] = problem
        res["seconds"] = round(time.time() - state["t0"], 1)
        timer.stop()
        modal_timer.stop()
        with open(os.path.join(out, "klayout.json"), "w") as f:
            json.dump(res, f, indent=1)
        app.exit(0)

    def close_modal():
        """A modal dialog, if one is up: its texts recorded, then OK (accept)."""
        w = pya.QApplication.activeModalWidget()
        if w is None:
            return
        state["quiet"] = 0
        labels = [c.text for c in w.findChildren() if isinstance(c, pya.QLabel) and c.text]
        text = getattr(w, "text", None)
        res["modals"].append({"after": res["steps"][-1] if res["steps"] else "start", "title": w.windowTitle,
                              "labels": labels + ([text] if isinstance(text, str) and text else [])})
        if hasattr(w, "accept"):
            w.accept()
        else:
            w.close()

    def tick():
        if state["done"]:
            return
        if time.time() - state["t0"] > limit:
            return finish("not finished after %d s (the layout was %sbuilt)" % (limit, "" if built() else "not "))
        if not built() or pya.QApplication.activeModalWidget() is not None:
            state["quiet"] = 0
            return
        state["quiet"] += 1
        if state["quiet"] < 4:              # 2 s with nothing going on: the step before is over
            return
        state["quiet"] = 0
        if state["i"] >= len(plan):
            return finish()
        fn = plan[state["i"]]
        state["i"] += 1
        res["steps"].append(fn.__name__[5:])
        try:
            fn()
        except Exception:
            finish(f"{fn.__name__}: {traceback.format_exc()}")

    timer = pya.QTimer(mw)
    timer.timeout(tick)
    timer.start(500)
    # its own timer: a modal dialog opened from inside tick() keeps tick's timer from firing again
    modal_timer = pya.QTimer(mw)
    modal_timer.timeout(close_modal)
    modal_timer.start(300)
    app._arjita_check_timers = (timer, modal_timer)


arjita_check()
