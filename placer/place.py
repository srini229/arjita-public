#!/usr/bin/env python3
"""One entry point for every placer in this repo, chosen by --placer.

    python3 place.py --placer auto -v top.netlist.json -t TOP -m top.map -i lib -o out.json

All of them take the same ALIGN-style inputs (-v/-t/-m/-i/-o); anything
after a bare `--` is passed to the chosen placer's own CLI untouched (e.g.
`-- --plot out.png` for the analytical placer, `-- --area-slack 0.1` for
pythonic). The existing scripts stay as they are and keep working on their
own; this only dispatches to them.

Placers (PLACERS):
  race (default)    start every available placer at once and keep the first
                    one to finish successfully; the rest are stopped
  auto              for a top module of <= AUTO_EXACT_MAX instances the exact
                    pythonic placer -- pythonic-cpsat, else pythonic-ilp where
                    python-mip finds Gurobi -- analytical above that
  analytical        sfp analytical NLP + legalization (analytical_placer.py)
  analytical-qp       ... seeded from a boundary-pinned quadratic solve
  analytical-bstar    ... seeded from a B*-tree simulated anneal
  analytical-nossf    ... without the signal-flow term
  pythonic-cpsat    sequence-pair placer, OR-Tools CP-SAT exact packing
                    (pythonic_placer_wrapper.py --solver cpsat)
  pythonic-ilp        ... ILP (python-mip + Gurobi) over sequence pairs, SA fallback
  pythonic-enum       ... enumerative sequence pairs, an ILP (Gurobi) per pair

The race's winner depends on timing, so it can differ between runs or
machines; it is printed. pythonic-ilp/-enum only join when python-mip can
load Gurobi (their ILP is built with mip.GRB).

bench/circuits/xschem_place.py uses the same names (--placer) for its own
placement step; see placer_for().
"""
import argparse
import json
import logging
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

log = logging.getLogger(__name__)

# The exact placers solve small modules to optimality quickly and degrade
# fast with size; sfp.placer's own small-module CP-SAT dispatch uses the same
# bound (NLPConfig.cpsat_direct_threshold).
AUTO_EXACT_MAX = 9

PLACERS = {
    "race": "every available placer at once, the first to finish wins",
    "auto": "pythonic-cpsat / -ilp (Gurobi) up to AUTO_EXACT_MAX instances, analytical above",
    "analytical": "sfp analytical NLP + legalization",
    "analytical-qp": "analytical, seeded from a boundary-pinned QP",
    "analytical-bstar": "analytical, seeded from a B*-tree anneal",
    "analytical-nossf": "analytical without the signal-flow term",
    "pythonic-cpsat": "sequence-pair placer, CP-SAT exact packing",
    "pythonic-ilp": "sequence-pair placer, ILP (python-mip), SA fallback",
    "pythonic-enum": "sequence-pair placer, enumerative pairs",
}

# pythonic_placer_wrapper.placer_wrapper's own (sa, solver) for each variant:
# its `sa` flag really means "not enumerative" -- with the mip solver that
# selects the ILP placer (annealing only if no ILP finds a solution)
PYTHONIC = {"pythonic-cpsat": (False, "cpsat"),
            "pythonic-ilp": (True, "mip"),
            "pythonic-enum": (False, "mip")}

ANALYTICAL_FLAGS = {"analytical": [], "analytical-qp": ["--qp-init"],
                    "analytical-bstar": ["--bstar-init"], "analytical-nossf": ["--no-ssf"]}


def placer_for(name, n_instances):
    """The concrete placer `name` resolves to for a module of
    `n_instances` (only "auto" depends on it; "race" stays "race")."""
    if name not in PLACERS:
        raise ValueError(f"unknown placer {name!r}; choose from {', '.join(PLACERS)}")
    if name == "auto":
        # CP-SAT first: it minimizes true area natively and, given the island
        # ring gaps, won or tied everywhere but one case within 3% (the user's
        # m=20 strong_arm_latch: 250.9 um2 in 7 s vs the Gurobi ILP's 294.1 in 86 s)
        if n_instances > AUTO_EXACT_MAX:
            return "analytical"
        if ensure_cpsat():
            return "pythonic-cpsat"
        return "pythonic-ilp" if gurobi_mip_ok() else "analytical"
    return name


def _find_gurobi_home():
    """Point GUROBI_HOME at a Gurobi install found on LD_LIBRARY_PATH when it
    is unset -- python-mip only looks for the library there (or by a
    version-numbered name that misses Gurobi 12), so a machine with Gurobi on
    its library path but no GUROBI_HOME couldn't run the ILP placers."""
    import glob
    if os.environ.get("GUROBI_HOME"):
        return
    for d in os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep):
        if d and glob.glob(os.path.join(d, "libgurobi[0-9][0-9]*.so")):
            os.environ["GUROBI_HOME"] = os.path.dirname(os.path.normpath(d))
            return


def gurobi_mip_ok():
    """True if python-mip can build a Gurobi model (pythonic-ilp/-enum)."""
    _find_gurobi_home()
    try:
        import mip
        mip.Model(solver_name=mip.GRB)
        return True
    except Exception:        # ImportError when mip finds no Gurobi library
        return False


def race_members():
    """The placers a race starts: every one that can run here."""
    members = list(ANALYTICAL_FLAGS)
    if ensure_cpsat():
        members.append("pythonic-cpsat")
    if gurobi_mip_ok():
        members += ["pythonic-ilp", "pythonic-enum"]
    return members


def race(common, extra, workdir, members=None, time_limit=None, poll=0.2):
    """Run each member as `place.py --placer <member>` in its own process
    group; the first to exit 0 with its output written wins, the others are
    killed. Returns (winner, its output path) or (None, None)."""
    import signal
    import subprocess
    import time
    members = members or race_members()
    out_i = common.index("-o") + 1
    procs = {}
    for m in members:
        cmd = list(common)
        cmd[out_i] = os.path.join(workdir, f"race_{m}.json")
        cmd = [sys.executable, os.path.abspath(__file__), "--placer", m] + cmd
        if extra:
            cmd += ["--"] + extra
        log_f = open(os.path.join(workdir, f"race_{m}.log"), "w")
        procs[m] = (subprocess.Popen(cmd, stdout=log_f, stderr=subprocess.STDOUT, cwd=_HERE,
                                     start_new_session=True), cmd[cmd.index("-o") + 1], log_f)
    t0, winner = time.time(), (None, None)
    try:
        while procs and winner[0] is None:
            if time_limit and time.time() - t0 > time_limit:
                break
            for m, (p, out, _f) in list(procs.items()):
                rc = p.poll()
                if rc is None:
                    continue
                if rc == 0 and os.path.exists(out):
                    winner = (m, out)
                    break
                print(f"place.py race: {m} failed (rc={rc}, log {out[:-5]}.log)", file=sys.stderr)
                del procs[m]
            else:
                time.sleep(poll)
    finally:
        for m, (p, _out, f) in procs.items():
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            p.wait()
            f.close()
    return winner


def ensure_cpsat():
    """True if OR-Tools CP-SAT imports in this process. Goes through
    sfp.warmstart's loader, which preloads the ortools wheel's own
    libortools.so first -- a bare `import ortools.sat...` fails where another
    OR-Tools build on LD_LIBRARY_PATH shadows it, and pythonic_placer_wrapper
    imports it bare."""
    from sfp.warmstart import _get_cp_model
    return _get_cp_model() is not None


def run_pythonic(input_data, top, name, area_slack=0.0, ilp_objective=None):
    """pythonic_placer_wrapper.pythonic_placer on ALIGN-style `input_data`
    (as sfp.netlist.load_input_data returns it) with the variant `name`
    selects; returns its placement_data (best solution: `<top>_0`). The ILP
    minimizes true area W*H (via gurobipy) unless `ilp_objective` -- or
    $SFP_ILP_OBJECTIVE -- is "perimeter" (python-mip's linear W+H proxy).
    Area is the objective that matters, even where the proxy happens to come
    out smaller after the xschem flow's ring gaps (multiplier test 74.0 vs
    81.1 um2; tied on inv and strong_arm_latch). The placer's own exit()
    calls (overlap check, no solution) are raised as RuntimeError so a
    caller can fall back instead of being terminated."""
    ilp_objective = ilp_objective or os.environ.get("SFP_ILP_OBJECTIVE", "area")
    area_slack = float(os.environ.get("SFP_AREA_SLACK", area_slack))
    sa, solver = PYTHONIC[name]
    if solver == "cpsat" and not ensure_cpsat():
        raise RuntimeError("pythonic-cpsat needs OR-Tools CP-SAT, which does not import here")
    if solver == "mip" and not gurobi_mip_ok():
        raise RuntimeError(f"{name} needs Gurobi through python-mip, which does not load here "
                           "(set GUROBI_HOME, or put Gurobi's lib directory on LD_LIBRARY_PATH)")
    from pythonic_placer_wrapper import pythonic_placer
    try:
        return pythonic_placer(top, input_data, not sa, solver=solver, area_slack=area_slack,
                               ilp_objective=ilp_objective)
    except SystemExit as exc:
        raise RuntimeError(f"{name} gave up (exit {exc.code!r}); see its log above") from None


def restrict_variants(input_data, allowed):
    """A copy of ALIGN-style `input_data` in which each top-module instance
    may only be placed as one of `allowed[instance]` (concrete cell names):
    every instance gets its own abstract name and its own copies of those
    leaves. The xschem flow lists every finger count of a device type under
    one abstract name, so without this the pythonic placer was free to give
    an instance another instance's cell (a different nf)."""
    import copy
    atn, ctn = "abstract_template_name", "concrete_template_name"
    leaves = {leaf[ctn]: leaf for leaf in input_data["leaves"]}
    out = copy.deepcopy(input_data)
    new_leaves = []
    for inst in out["modules"][0]["instances"]:
        name = inst["instance_name"]
        own = f"{inst[atn]}__{name}"
        inst[atn] = own
        for cell in allowed[name]:
            leaf = copy.deepcopy(leaves[cell])
            leaf[atn] = leaf["abstract_name"] = own
            leaf[ctn] = leaf["concrete_name"] = f"{cell}__{name}"
            new_leaves.append(leaf)
    out["leaves"] = new_leaves
    return out


def pythonic_result(placement_data, top):
    """({instance: chosen concrete cell}, {instance: (x, y) lower-left}) of
    the pythonic placer's best solution (`<top>_0`), cell names as given to
    restrict_variants."""
    from sfp.seed import resolve_absolute_positions
    top_concrete = f"{top}_0"
    module = next(m for m in placement_data["modules"] if m["concrete_name"] == top_concrete)
    cells = {inst["instance_name"]: inst["concrete_template_name"].rsplit("__", 1)[0]
             for inst in module["instances"]}
    return cells, resolve_absolute_positions(placement_data, top_concrete)


def _top_instance_count(verilog_path, top):
    with open(verilog_path) as f:
        modules = json.load(f)["modules"]
    return len(next(m for m in modules if m["name"] == top)["instances"])


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    extra = []
    if "--" in argv:
        k = argv.index("--")
        argv, extra = argv[:k], argv[k + 1:]
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="\n".join(f"  {k:18s}{v}" for k, v in PLACERS.items()))
    ap.add_argument("--placer", choices=list(PLACERS), default="race")
    ap.add_argument("--race-members", default="",
                    help="comma-separated placers to race (default: every available one)")
    ap.add_argument("--time-limit", type=float, default=0.0,
                    help="race: give up after this many seconds (default: no limit)")
    ap.add_argument("-n", "--netlist", "-v", "--verilog", dest="verilog", metavar="NETLIST_JSON", required=True,
                    help="<top>.netlist.json (-v/--verilog: the old name)")
    ap.add_argument("-t", "--top", required=True)
    ap.add_argument("-m", "--map", required=True)
    ap.add_argument("-i", "--inputs", required=True)
    ap.add_argument("-o", "--output", default="placement_output.json")
    args = ap.parse_args(argv)
    common = ["-v", args.verilog, "-t", args.top, "-m", args.map, "-i", args.inputs, "-o", args.output]

    name = placer_for(args.placer, _top_instance_count(args.verilog, args.top))
    print(f"place.py: --placer {args.placer} -> {name}", file=sys.stderr)

    if name == "race":
        import shutil
        import tempfile
        members = [m for m in args.race_members.split(",") if m] or None
        with tempfile.TemporaryDirectory(prefix="place_race_") as wd:
            winner, out = race(common, extra, wd, members, args.time_limit or None)
            if winner is None:
                print("place.py race: no placer finished", file=sys.stderr)
                return 1
            shutil.copy(out, args.output)
        print(f"place.py race: {winner} finished first -> {args.output}", file=sys.stderr)
        return 0

    if name in ANALYTICAL_FLAGS:
        import analytical_placer
        sys.argv = ["analytical_placer.py"] + common + ANALYTICAL_FLAGS[name] + extra
        return analytical_placer.main()
    if name in PYTHONIC:
        sa, solver = PYTHONIC[name]
        if solver == "cpsat":
            ensure_cpsat()
        else:
            gurobi_mip_ok()                 # sets GUROBI_HOME from LD_LIBRARY_PATH if needed
        import runpy
        sys.argv = (["pythonic_placer_wrapper.py"] + common + ["--solver", solver]
                    + (["-s"] if sa else []) + extra)
        runpy.run_path(os.path.join(_HERE, "pythonic_placer_wrapper.py"), run_name="__main__")
        return 0
    raise AssertionError(name)


if __name__ == "__main__":
    sys.exit(main() or 0)
