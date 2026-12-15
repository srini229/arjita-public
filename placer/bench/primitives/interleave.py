"""The interleave planner -- cells/interleave_plan.py in the sky130 PCell
package, shared with the fet_array PCell. Loaded by file path: importing
the `cells` package itself needs KLayout's pya and registers the library."""
import importlib.util
import pathlib

_PATH = (pathlib.Path(__file__).resolve().parents[1] / "pdk" / "sky130_klayout_pdk" / "python"
         / "cells" / "interleave_plan.py")
_spec = importlib.util.spec_from_file_location("sky130_cells_interleave_plan", _PATH)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

plan = _mod.plan
centroid = _mod.centroid
plans = _mod.plans
mirror_map = _mod.mirror_map
plans_sym = _mod.plans_sym
