# Build a placement produced by bench/circuits/xschem_place.py as LIVE,
# editable PCell instances inside this KLayout session, and keep rebuilding
# in place (via the xschem link) whenever xschem re-places -- run via:
#   klayout -e -rd placement_json=<path> -rr sfp_build_pcells.py
# (-rr, not -r: -r exits KLayout once the script returns; -rr keeps the
# app -- and its Qt event loop, which the link's timer needs -- running.)
#
# xschem's Place & Legalize passes -rd schematic=<.sch> -rd sfp_root=<repo>:
# the view is linked to that schematic (arjita_link_app.py) and rebuilt each
# time xschem sends placement_ready -- also after the layout is saved and
# reopened in another KLayout, where the autorun macro arjita_link.lym links
# it again.
#
# A stream file (GDS/OASIS) cannot carry PCell-ness: writing then re-reading
# a PCell instance yields a plain, non-parametric cell (confirmed
# empirically -- is_pcell_variant() is False on any cell read back from one,
# and pya.SaveLayoutOptions has no PCell/library-preserving option, since a
# stream format only stores geometry, never the executable PCell class
# needed to regenerate it from params). The only way to end up with
# instances KLayout's GUI can still "Edit PCell Parameters" on is to build
# them directly inside a live session, which is what this script does --
# it never goes through xschem_place.py's own flat-GDS output at all.
import json
import os
import sys

import pya

try:
    placement_json
except NameError:
    pya.MessageBox.warning(
        "sfp: build pcells",
        "No placement_json script variable set -- launch with:\n"
        "klayout -e -rd placement_json=<path> -rr sfp_build_pcells.py",
        pya.MessageBox.Ok)
    sys.exit(1)

# Stashed on the singleton Application instance (shared by every macro in
# this same, long-running KLayout process) so a separately-invoked macro
# -- "Generate Power Grid" -- can find this session's sidecar path without
# its own -rd launch argument. Only this script ever sets it, so the most
# recent value always matches whichever schematic is actually live.
pya.Application.instance()._sfp_placement_json = placement_json

lib = pya.Library.library_by_name("skywater130")
if lib is None:
    pya.MessageBox.warning("sfp: build pcells",
        "PCell library 'skywater130' is not registered in this KLayout "
        "session (expected to auto-load at startup).", pya.MessageBox.Ok)
    sys.exit(1)

mw = pya.Application.instance().main_window()
cv = mw.create_layout(1)  # mode 1: new view
ly = cv.layout()
ly.dbu = 0.001
top = ly.create_cell("sfp_top")
cv.cell = top
view = cv.view()


def _macros_dir():
    """bench/circuits/klayout_macros of this checkout: -rd sfp_root= (xschem
    passes its own checkout), else the checkout this script is in, else
    $SFP_ROOT (a shell's may name an older checkout: last), else the Arjita
    image's."""
    here = globals().get("__file__")
    mine = os.path.join(os.path.dirname(os.path.realpath(here)), "..", "..", "..") if here else None
    roots = [globals().get("sfp_root"), mine, os.environ.get("SFP_ROOT"),
             "/opt/arjita/placer", "/opt/arjita/signal_flow_placer"]
    for r in roots:
        d = os.path.join(r, "bench", "circuits", "klayout_macros") if r else None
        if d and os.path.isfile(os.path.join(d, "sfp_layout_builder.py")):
            return os.path.normpath(d)
    raise RuntimeError("signal_flow_placer not found: set $SFP_ROOT")


if _macros_dir() not in sys.path:
    sys.path.insert(0, _macros_dir())
import sfp_layout_builder  # noqa: E402

_builder = sfp_layout_builder.PlacementBuilder(view, cv, lib)


def _rebuild():
    try:
        mtime = os.path.getmtime(placement_json)
    except OSError:
        return
    if _builder.built_mtime is not None and mtime == _builder.built_mtime:
        return
    try:
        data = json.loads(open(placement_json).read())
    except (OSError, ValueError):
        return          # mid-write: the next tick retries
    if isinstance(data, dict):
        data["_json_dir"] = os.path.dirname(os.path.abspath(placement_json))   # a hierarchy's block files
    _builder.built_mtime = mtime
    try:
        mw.message(_builder.build(data), 6000)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        try:
            mw.message(f"sfp: rebuild FAILED: {exc} -- traceback in the launch log; "
                       f"the watcher is still running, fix the cause and save again.", 10000)
        except Exception:
            pass


try:
    import arjita_link_app  # noqa: E402
    import arjita_link as al  # noqa: E402  (arjita_link_app put bench/circuits on sys.path)

    _schematic = schematic if "schematic" in globals() else os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(placement_json))),
        os.path.basename(placement_json).replace("_placed.sfp_pcells.json", ".sch"))

    def _top_name():
        """The record's top cell = the placement's top (the .subckt name):
        the placement JSON's own "top" if it exists; else the built cell's
        name; else the <top>_placed.sfp_pcells.json file name; else the
        schematic stem (arjita_link_app also corrects a wrong guess when the
        first placement arrives and the cell is still empty)."""
        try:
            t = json.loads(open(placement_json).read()).get("top")
            if t:
                return t
        except (OSError, ValueError, AttributeError):
            pass
        if top.name != "sfp_top":
            return top.name
        base = os.path.basename(placement_json)
        suffix = "_placed.sfp_pcells.json"
        if base.endswith(suffix):
            return base[:-len(suffix)]
        return os.path.splitext(os.path.basename(_schematic))[0]

    _top = _top_name()
    if top.name != _top:
        top.name = _top      # the cell the first placement will rebuild under this name
    # the mailbox is where xschem wrote the placement (an absolute
    # $sfp_work_dir is not beside the schematic)
    arjita_link_app.manager().adopt(view, cv.index(), al.make_record(
        _schematic, _top, placement_json=placement_json,
        work_dir=os.path.dirname(os.path.abspath(placement_json))), builder=_builder)
except Exception as _exc:
    import traceback
    traceback.print_exc()
    mw.message(f"sfp: link to xschem unavailable: {_exc} -- placements will not "
               "refresh this window", 10000)

_rebuild()  # the previous placement, if there is one, while this one runs
