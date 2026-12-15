"""xschem menu -> sfp placer bridge.

Given a SPICE netlist produced by xschem in LVS mode (``set lvs_netlist 1``
before ``xschem netlist``, which wraps the top level in an active
``.subckt``/``.ends``), resolve/generate every device's PCell, run the
analytical placer + legalizer, and write a labeled GDS.

Reuses bench.circuits.sp2placement (device resolution, PCell generation,
manifest.yaml caching) and sfp.netlist/sfp.nlp/sfp.legalize (the analytical
placer) unmodified -- this module only does the netlist->problem->GDS glue.

CLI: python3 -m bench.circuits.xschem_place <netlist.sp> [--power NET,...]
     [--ground NET,...] [--annotations PATH] [--manifest PATH]
     [--lib-dir PATH] [--out PATH]
"""
import argparse
import dataclasses
import itertools
import json
import logging
import math
import os
import pathlib
import re
import shutil
import sys
import time
from types import SimpleNamespace

import numpy as np
import yaml

_BENCH_DIR = pathlib.Path(__file__).resolve().parents[1]  # .../signal_flow_placer/bench
_REPO_ROOT = _BENCH_DIR.parent                             # .../signal_flow_placer
# Robust to being exec'd from any cwd (e.g. xschem's), not just the repo
# root -- `python3 -m bench.circuits.xschem_place` only resolves the
# `bench` package via cwd, which a Tcl `exec` cannot rely on.
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from bench.circuits.sp2placement import (
    parse_subckt, load_annotations, build_outputs, _pcell_for_type, _abstract_name)
from sfp.netlist import load_input_data, build_module_problem, scale_problem, ATN
from sfp.nlp import NLPConfig, global_place
from sfp import repack as sfp_repack
from sfp import shape_fit
from sfp.legalize import legalize
from bench.circuits import island_rings as ir
from bench.primitives import gen_array
from bench.primitives import _diode_short
from bench.circuits.net_symmetry import match_symmetric_nets, self_symmetric_axis
from bench.circuits import interleave_groups
from bench.circuits import live_arrays
from bench.circuits import eco
from bench.circuits import circuit_classes
from bench.primitives import gen_interleave
from sfp.bstar import hpwl
import place as place_dispatch                   # the repo root's place.py

log = logging.getLogger(__name__)

# `pya` here is only used for _assemble()'s flat-GDS output (reading cached
# device GDS files and re-homing/labeling them) -- live PCell instantiation
# happens separately, inside KLayout's own process, via
# bench/circuits/klayout_macros/sfp_build_pcells.py (a stream file cannot
# carry PCell-ness, so this module never generates PCells itself).
import pya

_DEFAULT_MANIFEST = _BENCH_DIR / "primitives" / "manifest.yaml"
_DEFAULT_LIB = _BENCH_DIR / "primitives" / "lib"
_LABEL_LAYER = (68, 5)  # met1 pin/label datatype, per bench/primitives/lib/sky130.layers.json
# Internal (non-port) nets are named on met1.net instead: the router and the
# KLayout macros read it (layers.json "Net"), but Magic ignores x/23, so the
# course's LVS (`port makeall`) never turns an internal net into a pin.
_NET_LABEL_LAYER = (68, 23)


def _label_layer_for(net, ports, gds_layer=None):
    """(layer, datatype) of `net`'s label: pin datatype for a port, .net for
    an internal net; on met1 unless `gds_layer` says otherwise."""
    layer, dt = _LABEL_LAYER if net in ports else _NET_LABEL_LAYER
    return (gds_layer or layer, dt)


# terminal layer name (leaf JSON) -> GDS layer, and the layers a pin's label
# may sit on, most preferred first: S/D on a met2 bar when the cell has one
_LABEL_GDS_LAYER = {"M1": 68, "M2": 69, "M3": 70, "M4": 71}     # M4: a spiral inductor's pins
_LABEL_LAYER_PREF = {"S": ("M2", "M1"), "D": ("M2", "M1")}


def _default_cache_dir():
    return pathlib.Path(os.environ.get("ARJITA_PRIMITIVE_CACHE")
                        or pathlib.Path.home() / ".cache" / "arjita" / "primitives")


_ALWAYS_FROM_REPO = {"sky130.layers.json"}


def user_primitive_cache(cache_dir=None, repo_manifest=_DEFAULT_MANIFEST, repo_lib=_DEFAULT_LIB):
    """(manifest, lib_dir) of the per-user primitive cache the xschem flow resolves devices into.

    resolve_device appends every new device size it meets to its manifest and writes the generated
    GDS/LEF/JSON into its lib, so pointing it at the repo's bench/primitives made placing any
    schematic edit the checkout (and fails outright on a read-only install). The cache starts as a
    copy of the repo's; afterwards each call merges in repo entries whose abstract name the cache
    lacks and lib files it doesn't have. Nothing already in the cache is overwritten, so a repo
    change to an EXISTING entry's params doesn't propagate -- delete the cache to reseed."""
    cache = pathlib.Path(cache_dir) if cache_dir else _default_cache_dir()
    lib = cache / "lib"
    lib.mkdir(parents=True, exist_ok=True)
    manifest = cache / "manifest.yaml"
    repo_manifest = pathlib.Path(repo_manifest)
    if not manifest.exists():
        shutil.copyfile(repo_manifest, manifest)
    else:
        mine = yaml.safe_load(manifest.read_text()) or {}
        have = {d.get("abstract") for d in mine.get("devices", [])}
        new = [d for d in (yaml.safe_load(repo_manifest.read_text()) or {}).get("devices", [])
               if d.get("abstract") not in have]
        if new:
            mine.setdefault("devices", []).extend(new)
            manifest.write_text(yaml.safe_dump(mine, sort_keys=False))
    for f in pathlib.Path(repo_lib).iterdir():
        # generated cells: copied once, never overwritten; the layer table
        # is configuration and always follows the repo (a stale copy without
        # the Net datatype left the router blind to every internal net)
        if f.is_file() and (f.name in _ALWAYS_FROM_REPO or not (lib / f.name).exists()):
            shutil.copy2(f, lib / f.name)
    return manifest, lib

_SYMM_RE = re.compile(r"^([VH])(\d+):(.+)$")


def _group_symmetry(symm_by_instance):
    """{instance_name: "V1:diffpair", ...} -> annotations["symmetry"] groups
    (matches bench.circuits.sp2placement.load_annotations's schema exactly).
    Axis prefix (V1, V2, ...) groups instances sharing one symmetry axis;
    the role suffix after ':' distinguishes different pairs/selfsyms on
    that same axis (not required to be globally unique) -- convention
    validated against strong_arm_latch.yaml earlier in this project."""
    axes = {}
    for name, val in symm_by_instance.items():
        if not val:
            continue
        m = _SYMM_RE.match(val.strip())
        if not m:
            raise ValueError(
                f"instance {name!r} has malformed symm={val!r} "
                f"(expected <V|H><digits>:<role>)")
        direction, axis_num, role = m.group(1), m.group(2), m.group(3)
        axes.setdefault((direction, axis_num), {}).setdefault(role, []).append(name)

    symmetry = []
    for (direction, axis_num), roles in axes.items():
        pairs, selfsym = [], []
        for role, names in roles.items():
            if len(names) == 2:
                pairs.append(names)
            elif len(names) == 1:
                selfsym.append(names[0])
            else:
                raise ValueError(
                    f"symm axis {direction}{axis_num} role {role!r} has "
                    f"{len(names)} instances {names} -- expected exactly 1 "
                    f"(self-symmetric) or 2 (a pair)")
        symmetry.append({"pairs": pairs, "selfsym": selfsym, "axis": direction})
    return symmetry


def _load_device_params(manifest_path):
    """abstract_template_name -> (pcell_kind, params_dict), read straight
    from manifest.yaml -- the params resolve_device already derived and
    cached (e.g. gate_con_pos="top" forced for nf>1), not re-guessed."""
    raw = yaml.safe_load(pathlib.Path(manifest_path).read_text())
    return {d["abstract"]: (d["pcell"], dict(d["params"])) for d in raw.get("devices", [])}


def _auto_pg_ports(sp_path):
    """Bidirectional top-level ports, from the ``.PININFO name:DIR`` comment
    xschem's LVS-mode netlist emits (DIR is O/I/B for opin/ipin/iopin).
    xschem's convention marks supply rails as ``iopin``, so a ``:B`` port is
    a reasonable, netlist-native stand-in for "power or ground" without
    guessing at net *names* (which don't generalize across schematics)."""
    for line in pathlib.Path(sp_path).read_text().splitlines():
        line = line.strip()
        if line.startswith("*.PININFO"):
            return [tok.split(":")[0] for tok in line.split()[1:]
                    if tok.endswith(":B")]
    return []


def _safe_pin_offsets(parsed, variant_map, variant_index):
    """{(instance_index, formal): (dx, dy)} in each instance's own local,
    unflipped frame -- like sfp.netlist's pin_offsets, but anchored on ONE
    real terminal rect (the largest, by area) instead of the merged
    pin_bbox across all of a formal's rects. A multi-tap pin (e.g. an nf=1
    gate with two separate contact taps under "alternating" gate_con_pos)
    can have NO drawn geometry at its merged bbox's centroid at all --
    confirmed empirically on sky130's nfet_01v8 -- which would place a net
    label floating over nothing, useless for hanan_router's net resolution
    (it requires the label to sit on real metal of that net)."""
    offsets = {}
    for i, inst in enumerate(parsed["instances"]):
        formal_order = inst.get("formals", ("D", "G", "S", "B"))
        abstract, _ = _concrete_name(inst)
        leaf = variant_map[abstract][variant_index[inst["name"]]]
        bbox = leaf["bbox"]
        best = {}
        for t in leaf.get("terminals", []):
            if t.get("netType") != "pin":
                continue
            formal = t.get("netName")
            if formal not in formal_order:
                continue
            r = t["rect"]
            layer = t.get("layer", "M1")
            if layer not in _LABEL_GDS_LAYER:
                continue
            # the label goes on the layer that joins the terminal: a narrow
            # multi-finger FET's S/D are tied by a met2 bar (each finger only
            # has a met1 pad), so there the met2 bar; otherwise met1. Largest
            # rect on that layer wins.
            pref = _LABEL_LAYER_PREF.get(formal, ("M1",))
            rank = len(pref) - pref.index(layer) if layer in pref else 0
            key = (rank, (r[2] - r[0]) * (r[3] - r[1]))
            if formal not in best or key > best[formal][0]:
                best[formal] = (key, r, layer)
        for formal, (_, r, layer) in best.items():
            offsets[(i, formal)] = ((r[0] + r[2]) / 2.0 - bbox[0],
                                     (r[1] + r[3]) / 2.0 - bbox[1],
                                     _LABEL_GDS_LAYER[layer])
    return offsets


def _label_world_pos(dx0, dy0, x, y, w, h, flip_x, flip_y):
    """Local (unflipped) pin offset -> world label position, accounting for
    the instance's own flip: mirroring an instance about its own bbox also
    mirrors where a given local point ends up, exactly like the inv.sch
    spike's assembly step (and bench/circuits/klayout_macros/
    sfp_build_pcells.py's instance-placement transform) already do for the
    device body -- labels need the same treatment or they land in the
    pre-flip position once an instance is actually flipped."""
    ex = w - dx0 if flip_x else dx0
    ey = h - dy0 if flip_y else dy0
    return int(x + ex), int(y + ey)


def _maybe_orient_power_up(problem, legal, ann):
    """Mirror the WHOLE legalized placement vertically (a single rigid
    transform of every instance's position AND its own flip_y together, so
    all pairwise non-overlap/legality is preserved exactly -- an isometry)
    if the supply nets ended up upside down, so the layout mimics the
    schematic's usual convention of power at the top, ground at the
    bottom. Classifies supply nets by name substring (VDD/VCC vs VSS/GND)
    within the already-verified bidirectional-port set only -- if neither
    side can be classified, leaves the placement untouched rather than
    guessing."""
    power_nets, ground_nets = [], []
    for net in set(ann["power_ports"]) | set(ann["ground_ports"]):
        u = net.upper()
        if "VDD" in u or "VCC" in u:
            power_nets.append(net)
        elif "VSS" in u or "GND" in u:
            ground_nets.append(net)
    if not power_nets or not ground_nets:
        return legal.y, legal.flip_y

    def _avg_center_y(nets):
        idxs = {i for net in nets for (i, _formal) in problem.nets.get(net, [])}
        if not idxs:
            return None
        return sum(legal.y[i] + problem.H[i] / 2.0 for i in idxs) / len(idxs)

    power_y, ground_y = _avg_center_y(power_nets), _avg_center_y(ground_nets)
    if power_y is None or ground_y is None or power_y > ground_y:
        return legal.y, legal.flip_y

    total_h = max(legal.y[i] + problem.H[i] for i in range(problem.n))
    new_y = [float(total_h - (legal.y[i] + problem.H[i])) for i in range(problem.n)]
    new_flip_y = [not bool(f) for f in legal.flip_y]
    return new_y, new_flip_y


def _seed_init_arrays(problem, seed_by_instance, cfg):
    """(x, y) init arrays for sfp.nlp.global_place, built from the
    schematic's own canvas arrangement -- a SEED for the NLP's own
    signal-flow-aware optimization to start from, not a literal placement
    (global_place is free to move everything; this just gives it a better
    starting point than random noise when the schematic's rough layout
    already reflects real design intent, e.g. a differential pair drawn
    side by side).

    xschem canvas coordinates are in xschem's own arbitrary grid units,
    with no fixed relationship to real device sizes -- but global_place's
    `init` doesn't need real units either: per nlp.py's random_init, it
    operates in a space centered on 0 with std sqrt(0.01*area_total),
    independent of any circuit's real physical size. Centering the schema-
    tic's positions on their own centroid and rescaling (uniformly, to
    preserve aspect ratio/relative arrangement) so their pooled spread
    matches that same std puts the seed where global_place expects it,
    while still carrying the schematic's actual relative arrangement.

    Returns None (caller should fall back to random init) if the seed
    doesn't cover every instance in `problem` -- a stale/incomplete seed
    is a worse starting point than random, not a partial one worth using.
    """
    if any(name not in seed_by_instance for name in problem.names):
        return None
    xs = np.array([seed_by_instance[name][0] for name in problem.names], dtype=float)
    ys = np.array([seed_by_instance[name][1] for name in problem.names], dtype=float)
    xs -= xs.mean()
    ys -= ys.mean()
    spread = np.sqrt(np.var(xs) + np.var(ys))
    sigma = np.sqrt(0.01 * cfg.area_total)
    if spread < 1e-9:
        # every instance at the same schematic position (or only one
        # instance) -- no relative arrangement to carry, fall back.
        return None
    factor = sigma / spread
    return xs * factor, ys * factor


def _concrete_name(instance):
    """(abstract_template_name, concrete_template_name) for one parsed
    instance, matching resolve_device's own naming convention exactly
    (bench/circuits/sp2placement.py: `_abstract_name` + f"_X{nf}_Y1");
    an interleaved group: interleave_groups.abstract_name + "_R1"."""
    if "members" in instance:
        abstract = interleave_groups.abstract_name(instance)
        return abstract, f"{abstract}_R1"
    pcell = _pcell_for_type(instance["type"])
    nf = instance.get("nf", 1)
    if pcell == "ind_spiral":                      # resolve_device: named after its model
        abstract = instance["type"].upper()
        return abstract, f"{abstract}_X1_Y1"
    abstract = _abstract_name(pcell, instance["w"], instance["l"])
    if pcell in ("nfet", "pfet"):
        if "nf" in instance and instance["nodes"][0] == instance["nodes"][1]:
            abstract += "_DIODE"          # build_outputs' diode test, same suffix order
        if instance.get("bulk") == "None":
            abstract += "_NR"
    return abstract, f"{abstract}_X{nf}_Y1"


# Clearance around each device (nm, split evenly on all four sides), so two
# neighbours end up (halo_a + halo_b) / 2 apart. Each primitive draws its own
# guard ring just inside its outline, which sets what neighbours may do:
#  - NMOS: p-tap ring 125 nm in. Two abutting NMOS put their taps 250 nm
#    apart (< diff/tap.3's 270 nm); an NMOS abutting a PMOS puts p+ implant
#    against the PMOS nwell ("Can't overlap those layers").
#  - PMOS: nwell reaches the outline. Two PMOS must ABUT so their nwells
#    merge -- any sliver under 1.27 um is nwell.2a / hvi.5.
# So PMOS get no halo and everything else DEVICE_HALO_NM: NMOS-NMOS 80 nm,
# NMOS-PMOS 40 nm, PMOS-PMOS 0 -- each measured Magic-DRC clean on inv and
# strong_arm_latch (40 nm everywhere still failed PMOS-PMOS).
DEVICE_HALO_NM = 80
# The exact placers' area objective (W*H) is indifferent to a long strip: the
# LDO's eight devices came out one row, 246 x 5 um. Their bounding box keeps
# W/H within this window (whitespace allowed), so a compact block wins.
ASPECT_WINDOW = (0.5, 2.0)


def _device_halos(parsed, problem, halo):
    """Per-instance halo (nm) in problem order: 0 for pfets, `halo` otherwise;
    a spiral inductor keeps half its keep-out (ir.GAP_IND) on every side."""
    type_by_name = {inst["name"]: inst.get("type", "") for inst in parsed["instances"]}
    keep = ir.keepouts(parsed, problem.names)
    return np.array([max(0.0 if "pfet" in type_by_name.get(n, "") else float(halo), k / 2.0)
                     for n, k in zip(problem.names, keep)])


def _padded(problem, halos):
    """`problem` with device i grown by halos[i] (centred): placing and
    legalizing this, then shifting each device by halos[i]/2, leaves
    (halos[i] + halos[j]) / 2 between neighbours. Centred growth keeps
    symmetry pairs (same device type, same halo) and self-symmetric axes
    exactly where they were."""
    h = np.asarray(halos, dtype=float)
    return dataclasses.replace(
        problem, W=problem.W + h, H=problem.H + h,
        pin_offsets={(i, f): (dx + h[i] / 2, dy + h[i] / 2)
                     for (i, f), (dx, dy) in problem.pin_offsets.items()})


_NWELL = (64, 20)
_PSDM = (94, 20)
_NSDM = (93, 44)
_PSD_SPACING_NM = 380      # n/psd.1/.2: p+ implant width and spacing
_MFG_GRID_NM = 5           # x.1b manufacturing grid


def _psdm_fill(ly, top):
    """psdm boxes (nm) bridging every gap under 0.38 um between p+ implant
    shapes of the assembled layout -- in practice the tap rings of two NMOS
    cells the halo leaves 80 nm apart (n/psd.2, KLayout's "psdm.1"). From the
    real flattened implant geometry (an NMOS's psdm is only its ring), and
    never over nsdm."""
    def flat(spec):
        li = ly.find_layer(*spec)
        return pya.Region(top.begin_shapes_rec(li)).merged() if li is not None else pya.Region()
    psdm, nsdm = flat(_PSDM), flat(_NSDM)
    half = _PSD_SPACING_NM // 2
    fill = (psdm.sized(half).sized(-half) - psdm - nsdm).merged()
    fill = _repair_implant(psdm, fill, nsdm, _PSD_SPACING_NM, _PSD_SPACING_NM)
    return sorted((b.left, b.bottom, b.right, b.top)
                  for b in (p.bbox() for p in fill.decompose_trapezoids_to_region().each()))
_NWELL_MERGE_NM = 1270     # nwell.2a: separate nwells must be >= 1.27 um apart
_NWELL_MIN_WIDTH_NM = 840  # nwell.1
_NWELL_KEEPOFF_NM = {"nfet": 40, "other": 340}   # nfet: measured NP clearance;
                                                 # other: nwell.? to N+ diff 0.34


def _nwell_fill(parsed, problem, legal):
    """nwell boxes (nm, x0 y0 x1 y1) bridging every gap under 1.27 um between
    PMOS cells, so their nwells merge instead of tripping nwell.2a / hvi.5.

    Each PMOS primitive's nwell is exactly its outline, and PMOS get no halo,
    but the legalizer is still free to leave two of them a small gap apart --
    and "0 or >= 1.27 um" is not something it can express. So: close the union
    of PMOS outlines by half the merge distance, keep the part that is new,
    and cut it back from every other device (40 nm off an nfet, the NMOS-PMOS
    clearance that measured DRC-clean; 340 nm off anything else)."""
    type_by_name = {inst["name"]: inst.get("type", "") for inst in parsed["instances"]}
    pmos, keepoff = pya.Region(), pya.Region()
    for i, name in enumerate(problem.names):
        box = pya.Box(int(round(legal.x[i])), int(round(legal.y[i])),
                      int(round(legal.x[i] + problem.W[i])), int(round(legal.y[i] + problem.H[i])))
        t = type_by_name.get(name, "")
        if "pfet" in t:
            pmos.insert(box)
        else:
            keepoff.insert(box.enlarged(_NWELL_KEEPOFF_NM["nfet" if "nfet" in t else "other"]))
    pmos.merge()
    half = _NWELL_MERGE_NM // 2
    fill = (pmos.sized(half).sized(-half) - pmos - keepoff).merged()
    fill = _repair_implant(pmos, fill, keepoff, _NWELL_MERGE_NM, _NWELL_MIN_WIDTH_NM)
    return sorted((b.left, b.bottom, b.right, b.top)
                  for b in (p.bbox() for p in fill.decompose_trapezoids_to_region().each()))


def _repair_implant(base, fill, keepoff, space, width, rounds=4):
    """Grow `fill` until base + fill has no spacing violation under `space`
    and no width violation under `width` (both euclidean, as the DRC decks
    check them), never into `keepoff`; repair boxes snap outward to the
    manufacturing grid. Closing alone misses corner-to-corner gaps and
    leaves pinches where offset cells abut (a 0.25 um nwell neck, nwell.1)."""
    g = _MFG_GRID_NM
    on_grid = lambda bx: pya.Box(bx.left // g * g, bx.bottom // g * g,
                                 -(-bx.right // g) * g, -(-bx.top // g) * g)
    for _ in range(rounds):
        tot = (base + fill).merged()
        sp, wd = tot.space_check(space), tot.width_check(width)
        if sp.is_empty() and wd.is_empty():
            break
        add = pya.Region()
        for ep in sp.each():
            add.insert(on_grid(ep.bbox()))
        for ep in wd.each():
            add.insert(on_grid(ep.bbox().enlarged(width // 2, width // 2)))
        fill = ((fill + add) - base - keepoff).merged()
    return fill


def place(sp_path, manifest_path=_DEFAULT_MANIFEST, lib_dir=_DEFAULT_LIB,
          annotations_path=None, power_ports=None, ground_ports=None, out_path=None,
          halo=DEVICE_HALO_NM, rings="island", route_gap=None, cells=None, gate_tie="poly",
          placer="auto", aspect=ASPECT_WINDOW, cell_choice="search", previous=None,
          from_scratch=False, starts=1, preset=None, serpentine=True, style=None, rows=3, aspect_term=False,
          repack=0.0, repack_below=None, repack_stall=2.0, sch_path=None, _eco=None):
    """Place the subckt in `sp_path` (see the module docstring). `cells`
    ({instance: concrete cell name}) pins those instances to one of their
    candidate cells -- e.g. one finger-array shape of an m > 1 FET -- instead
    of letting the placer choose. `aspect` ((low, high), or None for no
    bound): the exact placers keep W/H of their bounding box within it --
    area alone is indifferent to a strip. `gate_tie` joins a finger array's rows'
    gates in poly ("poly") or with met1 gate contacts on every row ("metal",
    for when poly resistance matters). `placer`: a place.py name
    (XSCHEM_PLACERS) for the global placement -- "auto" (default): the exact
    pythonic CP-SAT (else Gurobi ILP) placer up to place.AUTO_EXACT_MAX devices,
    in this process, the analytical NLP above that; "race" starts the
    analytical NLP and every pythonic placer that can run here (CP-SAT
    where it imports, ILP/enumerative where python-mip finds Gurobi) at
    once and keeps the first to finish; "auto" picks pythonic-cpsat up to
    place.AUTO_EXACT_MAX devices, analytical above. Legalization (island ring
    gaps, symmetry) then runs on whichever result as before.
    `cell_choice` (analytical placement; m > 1 devices' array shapes):
    "search" (default) tries cells on the global placement -- every
    combination when they fit VARIANT_TIME_BUDGET_S, else one at a time;
    "continuous" lets each shape slide along its candidates' fitted curve
    (W - w0) * (H - h0) = K (sfp.shape_fit) during the global placement,
    snaps it to the nearest real cell and legalizes among that cell and its
    neighbours on the curve; "continuous+search" runs the full search from
    the snapped cells instead.
    `serpentine`: poly resistors (res_generic_po) may also be placed as
    meanders (gen_serpentine) -- the cell choice picks among the straight
    cell and a few leg counts, like a FET's finger-array shapes.
    `preset`: a named analytical-placement setting (NLP_PRESETS), e.g.
    "compact"; None keeps the stock objective and schedule.
    `starts` (analytical placement from scratch): global placements from
    that many seeds at once, in parallel processes; the one that legalizes
    smallest goes on to the cell choice (with `aspect_term`, smallest among
    those inside the `aspect` window).
    `aspect_term` (analytical placement): the global placement's bounding
    box is held inside the `aspect` window (sfp.costs.AspectWindow) --
    area alone is indifferent to a strip.
    `repack` (seconds; 0 = off): after the cell choice, a CP-SAT repack of
    the legalized placement (sfp.repack -- blocks may move and change
    neighbours, gaps and symmetry kept), kept when it legalizes smaller.
    It holds the `aspect` window after an exact placer or with `aspect_term`.
    `repack_below` (a utilization, e.g. 0.7): only repack when the legalized
    placement's device area over its box is below it.
    `repack_stall` (seconds; 0 = off): stop the repack early once its
    objective has not improved for that long (`repack` stays the cap).
    `previous` (a layout state dict, or the path of one --
    link/layout_state-<stem>.json, or eco.state_from_placement of an earlier
    placement JSON): place incrementally, analytical placer only -- the global
    placement anchored to the previous positions (_anchored_global), then a
    weighted displacement legalization (_legalize_incremental): unchanged
    devices stay where that state has them, a resized one keeps the side of
    its outline that faces its neighbours (eco.resize_alignment), and the
    placement JSON and the result carry an `eco` block. A missing or unreadable `previous`, or
    `from_scratch`, places from scratch (`eco` None). `_eco` is internal: the
    block a from-scratch fallback of an incremental placement writes. `sch_path`: the cell's
    schematic; a K {} block naming a circuit class (circuit_classes) puts "class" and "traits" in
    the placement JSON. `style` "stdcell":
    the subckt as `rows` standard-cell rows (stdcell_rows.place_leaf), no placer run."""
    if style == "stdcell":
        # standard-cell rows (stdcell_rows.py): P over N, shared diffusion, no placer run
        from bench.circuits import stdcell_rows
        sp = pathlib.Path(sp_path)
        out = pathlib.Path(out_path) if out_path else sp.with_name(f"{sp.stem}_placed.gds")
        return stdcell_rows.place_leaf(sp, out, int(rows), pathlib.Path(lib_dir) / "stdcell_strips")
    if style not in (None, "", "default"):
        raise ValueError(f"style {style!r}: choose 'stdcell' or leave it out")
    call = dict(locals())          # the arguments, for the from-scratch fallback
    route_bus = _route_bus(sch_path)       # before any work or output: a malformed one stops the run here
    sp_path = pathlib.Path(sp_path)
    manifest_path = pathlib.Path(manifest_path)
    lib_dir = pathlib.Path(lib_dir)
    lib_dir.mkdir(parents=True, exist_ok=True)
    out_path = pathlib.Path(out_path) if out_path else None

    parsed = parse_subckt(str(sp_path))

    if annotations_path:
        ann = load_annotations(annotations_path)
    else:
        if power_ports is None and ground_ports is None:
            # no explicit override: auto-detect from the netlist's own
            # bidirectional-port markers rather than treating every net as
            # a plain signal net (which is legal but placement quality
            # suffers when a supply rail gets optimized like a signal).
            ground_ports = _auto_pg_ports(sp_path)
            power_ports = []
        symmetry = []
        symm_path = sp_path.with_name(f"{sp_path.stem}.symm.json")
        if symm_path.exists():
            symm_by_instance = json.loads(symm_path.read_text())
            # xschem's `instance_list` (what the Tcl sidecar writer walks)
            # includes every instance in the schematic, including port pins
            # (opin/ipin/iopin) that never had symm= set -- if `getprop`
            # returns anything non-empty-but-meaningless for those instead
            # of a clean "", _group_symmetry's strict <V|H><num>:<role>
            # regex would reject it and hard-fail the ENTIRE placement over
            # a property on an instance the annotation was never about.
            # Restricting to known device instances first keeps the regex
            # check meaningful (it still catches a real typo on an actual
            # device) without that collateral failure mode.
            device_names = {inst["name"] for inst in parsed["instances"]}
            symm_by_instance = {k: v for k, v in symm_by_instance.items() if k in device_names}
            symmetry = _group_symmetry(symm_by_instance)
        ann = {"top": parsed["top"], "ports": parsed["ports"],
               "power_ports": list(power_ports or []), "ground_ports": list(ground_ports or []),
               "clock_ports": [], "symmetry": symmetry, "symmetric_nets": []}

    # Optional: the schematic's own raw instname (e.g. "M2") per netlist
    # name (e.g. "XM2") -- xschem's spiceprefix=X convention means those
    # differ for every sky130 device symbol here, so without this map the
    # GDS wrapper cell _assemble()/sfp_build_pcells.py name after each
    # instance (netlist name, needed for correct net/label keying) would
    # never match what the schematic itself calls that device on canvas.
    # Sidecar convention matches symm.json/seed.json: auto-detected, always
    # safe to be absent (falls back to the netlist name unchanged).
    display_name_by_instance = {}
    display_names_path = sp_path.with_name(f"{sp_path.stem}.display_names.json")
    if display_names_path.exists():
        display_name_by_instance = json.loads(display_names_path.read_text())

    # Optional: nets the schematic marked with `pwr_grid=1` on their own
    # net-label property (xschem side: sfp_place.tcl's
    # sfp_write_pwr_grid_json) -- carried through to the .sfp_pcells.json
    # sidecar so the "Generate Power Grid" KLayout macro knows which nets
    # to build a strap mesh for, without having to re-derive that from the
    # netlist. Sidecar convention matches symm.json/seed.json/
    # display_names.json: auto-detected, always safe to be absent.
    # With them, the labels' shield=<quiet net> pairs (read_pwr_grid).
    pwr_grid_nets, pwr_grid_shield = read_pwr_grid(sp_path)

    # gate_contacts=N on a FET (<stem>.gate_contacts.json, written by
    # sfp_place.tcl): its multiplier arrays get gate contacts every N rows
    gc_path = sp_path.with_name(f"{sp_path.stem}.gate_contacts.json")
    if gc_path.exists():
        gate_contacts = json.loads(gc_path.read_text())
        gc = {k: int(v) for k, v in gate_contacts.items() if int(v or 0) > 0}
        # a symmetric pair keeps one cell choice (mirrored shapes): both get
        # the larger count
        for g in ann["symmetry"]:
            for a, b in g["pairs"]:
                if a in gc or b in gc:
                    gc[a] = gc[b] = max(gc.get(a, 0), gc.get(b, 0))
        for inst in parsed["instances"]:
            if inst["name"] in gc:
                inst["gate_contacts"] = gc[inst["name"]]

    # each device's identity and nets, for change detection (eco): before the
    # interleave merge, so a group's signature is its members'
    sig_by_name = {inst["name"]: eco.device_signature(inst) for inst in parsed["instances"]}
    nodes_by_name = {inst["name"]: list(inst["nodes"]) for inst in parsed["instances"]}

    # Devices marked interleave=<group> in the schematic (<stem>.interleave.json,
    # written by sfp_place.tcl) become one common-centroid cell each
    marks = {k: v for k, v in interleave_groups.read_groups(sp_path).items()
             if k in {inst["name"] for inst in parsed["instances"]}}
    if marks:
        if rings != "island":
            raise ValueError("interleaved groups are ring-less cells: they need --rings island")
        parsed["instances"], ann["symmetry"] = interleave_groups.merge(
            parsed["instances"], marks, ann["symmetry"])
        # interleave_sym on any member: the group's cell keeps its devices
        # matched (mirrored halves, interleave.plans_sym)
        sym_marks = interleave_groups.read_sym(sp_path)
        for inst in parsed["instances"]:
            if "members" in inst and sym_marks & set(inst["members"]):
                inst["sym"] = True
        for inst in parsed["instances"]:
            if "members" in inst:
                display_name_by_instance[inst["name"]] = f"ILV_{inst['group']}"
        log.info("interleaved: %s", {g: sorted(m for m, gg in marks.items() if gg == g)
                                      for g in sorted(set(marks.values()))})
    for inst in parsed["instances"]:
        if "members" in inst:
            sig_by_name[inst["name"]] = eco.group_signature([sig_by_name[m] for m in inst["members"]])
            nodes_by_name[inst["name"]] = [n for m in inst["members"] for n in nodes_by_name[m]]
    current = {inst["name"]: {"sig": sig_by_name[inst["name"]], "nodes": nodes_by_name[inst["name"]]}
               for inst in parsed["instances"]}
    prev, classes = _previous_state(previous, from_scratch, current, ann["symmetry"])
    incremental = classes is not None
    # an unchanged array's layout-only fet_array parameters, as the canvas
    # has them now (placed so, or edited by hand): kept; the electrical ones
    # come from the schematic
    layout_params, eco_notes, rechoose = {}, [], set()
    if incremental:
        inst_by_name = {inst["name"]: inst for inst in parsed["instances"]}
        for name in classes["kept"]:
            was = prev["instances"].get(name) or {}
            if was.get("pcell") == "fet_array" and isinstance(was.get("params"), dict):
                want = {k: was["params"][k] for k in live_arrays.LAYOUT_ONLY if k in was["params"]}
                if want.get("label_pins") and "members" not in inst_by_name[name]:
                    # a plain array's own S/G/D texts sit on the router's label
                    # layer: two arrays' same-named labels would be joined (an
                    # interleaved group labels its real nets)
                    want["label_pins"] = False
                    eco_notes.append(f"{display_name_by_instance.get(name, name)}: Label S/G/D put back "
                                     f"(the router would join same-named labels)")
                layout_params[name] = want
        # a symmetric pair keeps one cell choice (mirrored shapes): a layout
        # edit is adopted only when both members carry it; otherwise neither
        # keeps its canvas shape and the pair's cell is chosen again, together
        kept = set(classes["kept"])

        def _layout(n):
            return {k: v for k, v in layout_params.get(n, {}).items() if k != "gap"}
        for g in ann["symmetry"]:
            for a, b in g["pairs"]:
                if (a in kept and b in kept and (a in layout_params or b in layout_params)
                        and _layout(a) != _layout(b)):
                    layout_params.pop(a, None)
                    layout_params.pop(b, None)
                    rechoose |= {a, b}
                    na, nb = (display_name_by_instance.get(n, n) for n in (a, b))
                    eco_notes.append(f"{na}, {nb}: a matched pair -- a layout edit must be made on both; "
                                     f"not kept, the pair's cell was chosen again")

    if rings == "island":
        # FETs without their own guard ring: one shared ring per island
        # (bench/circuits/island_rings.py) is their body contact instead
        for inst in parsed["instances"]:
            if "fet" in inst.get("type", ""):
                inst["bulk"] = "None"
        # a fet_array a designer gave its own guard ring (gr, kept like any
        # layout edit): its cells carry the ring, and it is in no island
        for inst in parsed["instances"]:
            if layout_params.get(inst["name"], {}).get("gr"):
                inst["own_ring"] = True
    out = build_outputs(parsed, ann, manifest_path, lib_dir, gate_tie=gate_tie, layout_params=layout_params,
                        serpentine=serpentine)

    stem = sp_path.stem
    verilog_path = sp_path.with_name(f"{stem}.netlist.json")
    map_path = sp_path.with_name(f"{stem}.map")
    verilog_path.write_text(json.dumps(out["netlist_json"], indent=2))
    map_path.write_text("\n".join(out["map_lines"]) + "\n")

    input_data = load_input_data(str(verilog_path), str(map_path), str(lib_dir))
    module = input_data["modules"][0]

    variant_map = {}
    for leaf in input_data["leaves"]:
        variant_map.setdefault(leaf[ATN], []).append(leaf)

    # each instance's candidate cells: its single device, plus (m > 1) finger
    # arrays of other aspect ratios (sp2placement._array_variants); start from
    # the most square one, _choose_variants may swap it
    abstract_by_instname = {inst["name"]: _concrete_name(inst)[0] for inst in parsed["instances"]}
    candidates, variant_index = {}, {}
    adopted = set()                 # kept arrays drawn by the cell their canvas values ask for
    for inst in parsed["instances"]:
        variants = variant_map[abstract_by_instname[inst["name"]]]
        cand = [i for i, v in enumerate(variants) if v["concrete_name"] in out["concretes"][inst["name"]]]
        if (incremental and (len(cand) > 1 or inst["name"] in layout_params) and inst["name"] in classes["kept"]
                and inst["name"] not in rechoose and not (cells and inst["name"] in cells)):
            # a kept m > 1 device keeps its array shape (the cell choice only
            # runs for added and resized devices) -- the canvas's, if edited
            same = _previous_cell(prev["instances"][inst["name"]], [variants[i] for i in cand], lib_dir)
            if same is None:
                log.info("eco: %s's previous array shape is not among its cells now; its cell is chosen again",
                         inst["name"])
                if inst["name"] in layout_params:
                    eco_notes.append(f"{display_name_by_instance.get(inst['name'], inst['name'])}: the layout's "
                                     f"rows {layout_params[inst['name']].get('rows')} no longer fit it; "
                                     f"its cell was chosen again")
            else:
                cand = [cand[same]]
                if inst["name"] in layout_params:
                    adopted.add(inst["name"])
        if cells and inst["name"] in cells:
            pinned = [i for i in cand if variants[i]["concrete_name"] == cells[inst["name"]]]
            if not pinned:
                raise ValueError(f"cells: {inst['name']} has no candidate {cells[inst['name']]!r}; "
                                 f"choose from {[variants[i]['concrete_name'] for i in cand]}")
            cand = pinned
        candidates[inst["name"]] = cand
        variant_index[inst["name"]] = min(cand, key=lambda i: _squareness(variants[i]))

    global_signals = set(ann["power_ports"]) | set(ann["ground_ports"])
    # devices in a symmetry group: an island mixing them with others is split
    # (island_rings.device_groups), so its ring stays symmetric without a pocket
    sym_names = {n for g in ann["symmetry"] for p in g["pairs"] for n in p} | \
        {n for g in ann["symmetry"] for n in g["selfsym"]}
    island = rings == "island"

    # use_cluster: pull same-well/same-Vt FET groups (sp2placement.py's
    # DeviceCluster constraint, built from each instance's raw SPICE model
    # name) toward a shared row -- off by default in sfp.nlp (established
    # benchmark placements predate it), on here since this pipeline is new
    # and this is exactly the "PMOS devices placement is a bit off" case it
    # was built for.
    if preset is not None and preset not in NLP_PRESETS:
        raise ValueError(f"preset {preset!r}: choose from {', '.join(NLP_PRESETS)}")
    cfg = NLPConfig(**dict({"seed": 0, "use_cluster": True}, **NLP_PRESETS.get(preset, {})))
    window = tuple(aspect or ASPECT_WINDOW)
    if aspect_term:
        cfg = dataclasses.replace(cfg, w_aspect=1.0, aspect_lo=window[0], aspect_hi=window[1])

    def _start_key(problem, legal):
        """How a start's legalized placement ranks (smaller is better):
        outside the aspect window (with aspect_term), then area, then wirelength."""
        w, h = float(legal.width), float(legal.height)
        outside = aspect_term and max(math.log(w / h / window[1]), math.log(window[0] * h / w)) > 0.1
        return outside, w * h, hpwl(problem, legal.x, legal.y)

    # Optional seed: the schematic's own canvas arrangement, as a starting
    # point for global_place's optimization (NOT a literal placement --
    # it's still free to move everything; this just replaces random_init's
    # noise with the schematic's actual relative arrangement when one is
    # available). Sidecar convention matches symm.json: auto-detected,
    # always safe to be absent (falls back to the normal random start).
    seed_by_instance = None
    seed_path = sp_path.with_name(f"{sp_path.stem}.seed.json")
    if seed_path.exists():
        seed_raw = json.loads(seed_path.read_text())
        for inst in parsed["instances"]:                 # a group starts at its members' mean
            pts = [seed_raw[m] for m in inst.get("members", []) if m in seed_raw]
            if pts:
                seed_raw[inst["name"]] = [sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)]
        device_names = {inst["name"] for inst in parsed["instances"]}
        seed_by_instance = {k: v for k, v in seed_raw.items() if k in device_names}

    def _setup(vi):
        """(problem, groups, halos, padded) for one choice of cells."""
        problem = build_module_problem(module, vi, variant_map, global_signals)
        if island:
            # ring-less devices; the legalizer keeps island-aware gaps instead of
            # per-device halos, and one ring per island is drawn after placement
            groups = ir.device_groups(parsed, problem.names, symmetric=sym_names)
            halos = np.zeros(problem.n)
            padded = dataclasses.replace(problem, pair_gaps=ir.pair_gaps(
                groups, route_gap, keepout=ir.keepouts(parsed, problem.names), own=ir.own_rings(parsed, problem.names)))
        else:
            groups = None
            halos = _device_halos(parsed, problem, halo)
            padded = _padded(problem, halos)   # everything up to the final shift uses these
        return problem, groups, halos, padded

    def _global(vi, start=0):
        """Analytical global placement for one choice of cells: (problem,
        groups, halos, padded, x, y). `start` > 0: another start -- the NLP
        seed plus `start`, from a random init (the schematic's arrangement,
        when there is one, is start 0's)."""
        problem, groups, halos, padded = _setup(vi)
        scaled = scale_problem(padded, cfg.area_total)
        c = dataclasses.replace(cfg, seed=cfg.seed + start) if start else cfg
        init = _seed_init_arrays(padded, seed_by_instance, c) if seed_by_instance and not start else None
        res = global_place(scaled, [], [], c, init=init)
        return problem, groups, halos, padded, res.x / scaled.scale, res.y / scaled.scale

    def _global_starts(vi):
        """_global for `starts` starts at once, each in its own forked
        process: the one whose legalization is smallest (then shortest
        wirelength). The starts' spread is wide where the NLP doesn't
        converge -- bias_mirror_bank's 32 seeds legalized 2330..4109 um2 --
        and runs side by side cost about the wall time of one."""
        if starts <= 1:
            return _global(vi)

        def one(k):
            st = _global(vi, k)
            legal = _legalize_on_grid(st[3], st[4], st[5])
            return k, _start_key(st[0], legal), st[4], st[5]

        done = _run_all({k: (lambda k=k: one(k)) for k in range(starts)})
        k, key, x, y = min(done.values(), key=lambda r: r[1])
        log.info("global placement: best of %d start(s) is start %d (legalized %.0f um2; all %s)", len(done), k,
                 key[1] / 1e6, sorted(round(r[1][1] / 1e6) for r in done.values()))
        return _setup(vi) + (x, y)

    def _continuous(vi, start=0):
        """The analytical placement with each multi-cell group's shape
        continuous on its candidates' fitted curve (sfp.shape_fit: padded
        sizes, (W - w0) * (H - h0) = K, the core log aspect within theirs),
        then each group snapped to the candidate nearest its (W, H):
        (variant_index, state, near) -- the state with the snapped cells
        about the continuous centres, `near` per grouped instance the
        snapped candidate and its neighbours on the curve. `start` as _global's."""
        problem, groups, halos, padded = _setup(vi)
        scaled = scale_problem(padded, cfg.area_total)
        s = scaled.scale
        index = {n: i for i, n in enumerate(padded.names)}
        cgroups = _choice_groups(candidates, ann["symmetry"])
        kmax = max((len(candidates[g[0]]) for g in cgroups), default=0)
        dims = {n: [] for g in cgroups for n in g}       # per candidate: padded (W, H)
        for k in range(kmax):
            pk = _setup({n: c[min(k, len(c) - 1)] for n, c in candidates.items()})[3]
            for n in dims:
                if k < len(candidates[n]):
                    dims[n].append((float(pk.W[index[n]]), float(pk.H[index[n]])))
        area = np.array(scaled.W * scaled.H, dtype=float)
        w0, h0 = np.zeros(padded.n), np.zeros(padded.n)
        lo, hi, curves = [], [], {}
        for g in cgroups:
            curve = curves[g[0]] = shape_fit.fit(dims[g[0]], offsets=CONTINUOUS_FIT_OFFSETS)
            for n in g:
                area[index[n]] = curve.K * s ** 2
                w0[index[n]], h0[index[n]] = curve.w0 * s, curve.h0 * s
            lo.append(curve.lo); hi.append(curve.hi)
        spec = {"groups": [[index[n] for n in g] for g in cgroups], "area": area, "w0": w0, "h0": h0,
                "lo": lo, "hi": hi, "area_weight": CONTINUOUS_AREA_WEIGHT, "min_outer": CONTINUOUS_MIN_OUTER}
        c = dataclasses.replace(cfg, seed=cfg.seed + start) if start else cfg
        init = _seed_init_arrays(padded, seed_by_instance, c) if seed_by_instance and not start else None
        res = global_place(scaled, [], [], c, init=init, shapes=spec)
        snapped, near = dict(vi), {}
        for g in cgroups:
            i = index[g[0]]
            k = shape_fit.nearest(dims[g[0]], res.W[i] / s, res.H[i] / s)
            nb = shape_fit.neighbours(dims[g[0]], curves[g[0]], k)
            for n in g:
                snapped[n] = candidates[n][k]
                near[n] = [candidates[n][j] for j in nb]
        cont = dataclasses.replace(padded, W=res.W / s, H=res.H / s)
        x, y = res.x / s, res.y / s
        _p, _g, _h, new = _setup(snapped)
        log.info("cell choice: continuous shapes snapped to %s",
                 {g[0]: candidates[g[0]].index(snapped[g[0]]) for g in cgroups})
        return snapped, (_p, _g, _h, new, x + (cont.W - new.W) / 2.0, y + (cont.H - new.H) / 2.0), near

    def _continuous_starts(vi):
        """_continuous for `starts` starts at once (_global_starts' way): the
        one whose snapped cells legalize best (_start_key)."""
        if starts <= 1:
            return _continuous(vi)

        def one(k):
            snapped, st, near = _continuous(vi, k)
            legal = _legalize_on_grid(st[3], st[4], st[5])
            return k, _start_key(st[0], legal), snapped, st[4], st[5], near

        done = _run_all({k: (lambda k=k: one(k)) for k in range(starts)})
        k, key, snapped, x, y, near = min(done.values(), key=lambda r: r[1])
        log.info("global placement (continuous shapes): best of %d start(s) is start %d (legalized %.0f um2; "
                 "all %s)", len(done), k, key[1] / 1e6, sorted(round(r[1][1] / 1e6) for r in done.values()))
        return snapped, _setup(snapped) + (x, y), near

    def _pythonic(name):
        """The pythonic sequence-pair placer on this circuit, each instance
        limited to its own candidate cells (it picks among a multiplier's
        shapes itself): (variant_index, x, y) -- device lower-left corners."""
        allowed = {n: [variant_map[abstract_by_instname[n]][i]["concrete_name"] for i in c]
                   for n, c in candidates.items()}
        data = place_dispatch.restrict_variants(input_data, allowed)
        # the room island rings need between devices (device mode: the halos),
        # so its own area objective sees the real spacing
        names = [inst["instance_name"] for inst in module["instances"]]
        if island:
            gaps = ir.pair_gaps(ir.device_groups(parsed, names, symmetric=sym_names), route_gap,
                                keepout=ir.keepouts(parsed, names), own=ir.own_rings(parsed, names))
        else:
            h = _device_halos(parsed, SimpleNamespace(names=names), halo)
            gaps = {frozenset((i, j)): (h[i] + h[j]) / 2.0
                    for i in range(len(names)) for j in range(i + 1, len(names))}
        data["modules"][0]["constraints"] = list(data["modules"][0]["constraints"]) + [
            {"constraint": "PairGap", "instances": [names[i] for i in sorted(pair)], "distance": int(round(g))}
            for pair, g in gaps.items() if g > 0] + (
            [{"constraint": "AspectRatio", "ratio_low": aspect[0], "ratio_high": aspect[1]}] if aspect else [])
        pdata = place_dispatch.run_pythonic(data, parsed["top"], name)
        cells, pos = place_dispatch.pythonic_result(pdata, parsed["top"])
        vi = {n: next(i for i in candidates[n]
                      if variant_map[abstract_by_instname[n]][i]["concrete_name"] == cells[n])
              for n in candidates}
        names = [inst["instance_name"] for inst in module["instances"]]
        return vi, np.array([pos[n][0] for n in names], float), np.array([pos[n][1] for n in names], float)

    if incremental and route_gap is None and prev.get("route_gap") is not None:
        # the previous placement's island gap: the rule below follows the
        # device count (auto: an exact placer up to place.AUTO_EXACT_MAX), so
        # one device more or less would respace every kept island
        route_gap = int(prev["route_gap"])
    chosen = place_dispatch.placer_for(placer, len(parsed["instances"]))
    if route_gap is None and chosen.startswith("pythonic"):
        # tighter packing needs more in-island routing room (ir.EXACT_ROUTE_GAP);
        # _setup's legalization uses the same, so it can't squeeze them back
        route_gap = ir.EXACT_ROUTE_GAP
    if chosen not in XSCHEM_PLACERS:
        raise ValueError(f"placer {placer!r}: the xschem flow supports {', '.join(XSCHEM_PLACERS)}")
    if incremental:
        # only the analytical placer takes anchors; the route gap above still
        # follows the requested placer, so the island gaps match the previous
        # placement's (which that placer made)
        chosen, cell_choice = "analytical", "search"
    winner = chosen
    if chosen == "race":
        jobs = {"analytical": lambda: (variant_index,) + tuple(_global(variant_index)[4:])}
        # availability without importing: OR-Tools loaded in this process
        # before the fork deadlocks CP-SAT in the forked worker (it hung until
        # the race timed out); each worker imports it fresh instead
        import importlib.util
        if importlib.util.find_spec("ortools") is not None:
            jobs["pythonic-cpsat"] = lambda: _pythonic("pythonic-cpsat")
        if place_dispatch.gurobi_mip_ok():
            jobs["pythonic-ilp"] = lambda: _pythonic("pythonic-ilp")
            jobs["pythonic-enum"] = lambda: _pythonic("pythonic-enum")
        try:
            winner, result = _race(jobs)
        except RuntimeError as exc:
            log.warning("%s; placing with the analytical placer instead", exc)
            winner, result = "analytical", None
    elif chosen == "analytical":
        result = None
    else:
        try:
            result = _pythonic(chosen)
        except RuntimeError as exc:
            if placer not in ("auto",):
                raise
            # auto: the exact placer failed -- the analytical one always places
            log.warning("%s failed (%s); placing with the analytical placer instead", chosen, exc)
            winner, result = "analytical", None
    log.info("placement: %s", winner)

    if incremental:
        # (and a pair whose layout edit was put back: its cell is chosen again)
        changed = set(classes["resized"]) | set(classes["added"]) | rechoose
        targets = eco.start_centres(prev["instances"], classes, nodes_by_name, supplies=global_signals)

        state = _setup(variant_index)
        # a resized device's new cell goes where the devices beside it were,
        # not about its old centre (eco.resize_alignment) -- here, and below
        # for every cell the choice tries
        align = eco.resize_alignment(prev["instances"], classes, ann["symmetry"])
        frac = np.array([align.get(n, (0.5, 0.5)) for n in state[0].names], dtype=float)
        for i, n in enumerate(state[0].names):
            if n in align:
                targets[n] = eco.aligned_centre(prev["instances"][n], float(state[0].W[i]), float(state[0].H[i]),
                                                align[n])
        state += _anchored_global(state[3], cfg, targets, classes)

        def _resized(vi, base=state):
            problem, groups, halos, padded = _setup(vi)
            bp = base[3]
            return (problem, groups, halos, padded,
                    base[4] + (bp.W - padded.W) * frac[:, 0], base[5] + (bp.H - padded.H) * frac[:, 1])

        # the cell choice only for groups with an added or resized device (a
        # kept m > 1 device has one candidate, its previous shape); no
        # _refine_after_choice: it re-runs the global placement unanchored
        variant_index, state = _choose_variants(
            _resized, variant_index, candidates,
            [g for g in _choice_groups(candidates, ann["symmetry"]) if changed & set(g)], state=state)
    elif winner == "analytical":
        continuous = cell_choice in ("continuous", "continuous+search")
        if continuous:
            variant_index, state, near = _continuous_starts(variant_index)
        else:
            state = _global_starts(variant_index) if result is None else _setup(variant_index) + result[1:]

        def _resized(vi, base=state):
            """A cell choice evaluated on the existing global placement: each
            device keeps its centre, only its size changes (re-running the
            global placement per candidate took 6 x 6.8 s for an m=20 tail)."""
            problem, groups, halos, padded = _setup(vi)
            bp = base[3]
            return (problem, groups, halos, padded,
                    base[4] + (bp.W - padded.W) / 2.0, base[5] + (bp.H - padded.H) / 2.0)

        start_index = dict(variant_index)
        if cell_choice == "continuous":
            # the snapped cell or a neighbour on its curve, by legalization
            near = dict(candidates, **(near if CONTINUOUS_NEIGHBOURS else {n: [variant_index[n]] for n in near}))
            variant_index, state = _choose_variants(_resized, variant_index, near,
                                                    _choice_groups(near, ann["symmetry"]), state=state)
        else:
            variant_index, state = _choose_variants(_resized, variant_index, candidates,
                                                    _choice_groups(candidates, ann["symmetry"]),
                                                    state=state)
        # the chosen state is the one the search scored (legalized from the
        # resized placement); a fresh global placement with the new shapes
        # came out far worse on an m=20 tail (665 vs 244 um2). A short
        # refinement WARM-started from it is another matter: with the cells'
        # real shapes the placement legalizes close to where it is, instead
        # of jumping (strong_arm_latch with interleave groups: blocks moved
        # 5.9 um on average at legalization, 0.65 after) -- kept only if it
        # legalizes no larger. After continuous shapes the cells always
        # changed (snapped).
        if variant_index != start_index or continuous or ALWAYS_REFINE:
            state = _refine_after_choice(state, cfg)
    else:
        variant_index, px, py = result
        problem, groups, halos, padded = _setup(variant_index)
        # its devices' corners -> the padded boxes' corners (halos centred)
        state = (problem, groups, halos, padded, px - px.min() - halos / 2, py - py.min() - halos / 2)
    problem, groups, halos, padded, x, y = state
    final_mode = "area"
    if repack and not incremental:
        # the exact placers hold the aspect window; the repack keeps it for them too
        x, y, final_mode = _repacked(padded, x, y, repack,
                                     window if aspect_term or winner != "analytical" else None,
                                     key=lambda legal: _start_key(problem, legal)[:2], below=repack_below,
                                     stall=repack_stall)
    prelegal = {n: (float(x[i]), float(y[i]), float(padded.W[i]), float(padded.H[i]))
                for i, n in enumerate(padded.names)}

    # Label anchor points: NOT problem.pin_offsets (sfp.netlist's merged
    # pin_bbox centroid, fine for wirelength but can fall in a real gap
    # between a pin's disjoint contact taps -- confirmed on sky130's nfet
    # gate under "alternating" gate_con_pos). One real terminal rect per
    # pin instead, so every label sits on actual drawn metal.
    label_offsets = _safe_pin_offsets(parsed, variant_map, variant_index)

    device_params = _load_device_params(manifest_path)
    concrete_by_instname = {name: variant_map[abstract_by_instname[name]][variant_index[name]]["concrete_name"]
                            for name in abstract_by_instname}
    pcell_spec_by_instname = {}
    bridge_by_instname = {}
    for inst in parsed["instances"]:
        if "members" in inst:
            # an interleaved group: one live fet_array instance (its
            # interleaved arrangement draws this very cell)
            concrete = concrete_by_instname[inst["name"]]
            side = json.loads(gen_interleave.sidecar_path(lib_dir / f"{concrete}.gds").read_text())
            pcell_spec_by_instname[inst["name"]] = ("fet_array", live_arrays.group_params(inst, side), side)
            continue
        abstract, _ = _concrete_name(inst)
        pcell, params = device_params[abstract]
        params = dict(params)
        params["nf"] = inst.get("nf", 1) * inst.get("m", 1)     # all fingers, on one row
        # a multi-row finger array (m > 1): one live fet_array instance
        side = gen_array.sidecar_path(lib_dir / f"{concrete_by_instname[inst['name']]}.gds")
        array = json.loads(side.read_text()) if side.exists() else None
        if array is not None and "serpentine" in array:
            # a meander poly resistor (gen_serpentine): built from its drawn
            # shapes (the placement JSON's "array"), no live PCell of its own
            params.setdefault("label_pins", False)
            pcell_spec_by_instname[inst["name"]] = (pcell, params, array)
            continue
        if array is not None:
            pcell_spec_by_instname[inst["name"]] = ("fet_array",
                                                    live_arrays.array_params(pcell, params, array), array)
            continue
        params.setdefault("m", 1)
        params.setdefault("route_to_m1", True)
        # xschem_place.py stamps the real net name onto each pin's met1
        # label itself (see _label_world_pos below); a formal pin-name
        # label (S/D/G/B) from the PCell on that same layer would make
        # hanan_router's net-completion scanner treat two different
        # instances' same-named terminal as one net to short together.
        params.setdefault("label_pins", False)
        if pcell in ("nfet", "pfet"):
            # manifest.yaml only stores gate_con_pos when resolve_device
            # had to override it (nf>1 -> "top"); the PCell itself has no
            # such default when instantiated directly (bypassing
            # _klayout_gen.py's own params.setdefault for the same key),
            # so replicate that default here or nf=1 devices lose their G
            # pin entirely (see bench/primitives/_klayout_gen.py:10).
            params.setdefault("gate_con_pos", "alternating")
        pcell_spec_by_instname[inst["name"]] = (pcell, params, array)
        # a diode-connected device: its cell's met1 drain-gate bridge, which
        # the live PCell does not draw (sfp_layout_builder adds it)
        bridge = _diode_short.read_bridge(lib_dir / f"{concrete_by_instname[inst['name']]}.gds")
        if bridge:
            bridge_by_instname[inst["name"]] = bridge
    for name, want in layout_params.items():
        spec = pcell_spec_by_instname.get(name)
        if spec is None or spec[0] != "fet_array":
            continue
        if name in adopted:
            # the canvas's own layout-only values: they draw the cell placed,
            # whose sidecar may hold another canvas's (a metal-tie cell's name
            # ignores the poly-only options) -- written, the KLayout update
            # keeps the instance instead of rebuilding it and ripping its nets
            spec[1].update({k: v for k, v in want.items() if k != "gap"})
        else:                                           # the canvas's pin labels, if toggled there
            spec[1]["label_pins"] = bool(want.get("label_pins", spec[1]["label_pins"]))
    inst_of = {inst["name"]: inst for inst in parsed["instances"]}
    for name, spec in pcell_spec_by_instname.items():  # what the live instance will hold
        if spec[0] == "fet_array":
            if spec[1].get("gr") and "members" not in inst_of[name]:
                spec[1]["bulk"] = inst_of[name]["nodes"][3]      # the ring's pads: the body net
            spec[1].update(live_arrays.coerce(spec[1]))

    out_gds = out_path or sp_path.with_name(f"{parsed['top']}_placed.gds")
    fallback = None
    for attempt in range(4):
        if incremental:
            try:
                legal, used = _legalize_incremental(
                    padded, x, y, prev["instances"], classes, sym_names, ann["symmetry"],
                    centres={n: eco.aligned_centre(prev["instances"][n], float(problem.W[i]), float(problem.H[i]),
                                                   align[n])
                             for i, n in enumerate(problem.names) if n in align})
            except RuntimeError as exc:
                log.warning("eco: displacement legalization failed (%s); placing from scratch", exc)
                block = {"kept": [], "resized": [], "added": sorted(current), "removed": sorted(prev["instances"]),
                         "moved": {}, "nets_changed": eco.nets_changed(prev["instances"], current),
                         "fallback": "scratch", "notes": eco_notes}
                return place(**dict(call, previous=None, from_scratch=False, _eco=block))
            fallback = fallback or used
            # no power-up mirroring: it would move every kept device
            oriented_y, oriented_flip_y = legal.y, legal.flip_y
        else:
            legal = _legalize_on_grid(padded, x, y, mode=final_mode)
            # Orient so a supply net (VDD/VCC-like) ends up above a ground net
            # (VSS/GND-like), mimicking the schematic's usual top-power/
            # bottom-ground convention -- a single rigid vertical mirror of every
            # instance's position AND its own flip_y together, so legality
            # (no new overlaps) is preserved exactly.
            oriented_y, oriented_flip_y = _maybe_orient_power_up(padded, legal, ann)
        # back from padded footprints to the real devices: each sits centred
        # in its padded box (flips mirror about the box centre, so this holds
        # for flipped devices too); island mode has no padding
        legal = SimpleNamespace(x=np.asarray(legal.x, dtype=float) + halos / 2,
                                 y=np.asarray(oriented_y, dtype=float) + halos / 2,
                                 flip_x=legal.flip_x, flip_y=oriented_flip_y,
                                 width=legal.width, height=legal.height)
        ring_list = (_ring_cells(ir.rings(problem, legal, groups, ir.symmetry_axes(problem, legal)),
                                 set(parsed["ports"])) if island else [])
        nwell_fill = [] if island else _nwell_fill(parsed, problem, legal)
        gds_path, psdm_fill = _assemble(parsed, problem, legal, concrete_by_instname, lib_dir,
                                        label_offsets, display_name_by_instance, out_gds,
                                        nwell_fill=nwell_fill, rings=ring_list,
                                        psdm_bridge=not island)
        if not island:
            break
        far = _lu_far_groups(gds_path, problem, legal, groups)
        if not far:
            break
        if attempt == 3:
            log.warning("LU.2/LU.3 still violated after splitting islands %s", sorted(map(str, far)))
            break
        for key in far:     # one more ring: halve every island with a device out of tap reach
            groups = ir.split_group(groups, key, problem, legal)
        padded = dataclasses.replace(problem, pair_gaps=ir.pair_gaps(
            groups, route_gap, keepout=ir.keepouts(parsed, problem.names), own=ir.own_rings(parsed, problem.names)))
    # NOT "<stem>.placement.json": hanan_router's own tooling
    # (klayout_autocomplete.py / the router binary) auto-discovers any file
    # matching that exact convention in its working directory as ITS OWN
    # placement/netlist input -- confirmed empirically (routing a GDS next
    # to a file named that way reads this file's completely different
    # schema as the router's own data, producing nonsense pin/net
    # information and catastrophically wrong routing -- "almost all nets
    # shorting" was this, not a labeling bug). "sfp_pcells.json" cannot
    # collide with that convention.
    placement_json_path = gds_path.with_name(gds_path.stem + ".sfp_pcells.json")
    # nets that mirror like the devices do -- the router routes each pair's
    # second net as the mirror of its first (hanan_router symmetric_nets)
    sym_pairs, sym_self, _rejected = match_symmetric_nets(
        parsed["instances"], ann["symmetry"],
        skip_nets=set(ann["power_ports"]) | set(ann["ground_ports"]))
    lvs_netlist, dummies = _write_lvs_netlist(sp_path, parsed, pcell_spec_by_instname)
    eco_block = _eco
    if incremental:
        eco_block = dict(classes, moved=_moved(problem, legal, prev["instances"], classes),
                         nets_changed=eco.nets_changed(prev["instances"], current), fallback=fallback,
                         notes=eco_notes)
        log.info("eco: %d kept, %d resized, %d added, %d removed, %d moved%s", len(classes["kept"]),
                 len(classes["resized"]), len(classes["added"]), len(classes["removed"]),
                 len(eco_block["moved"]), f" (fallback: {fallback})" if fallback else "")
    if eco_block is not None:
        # the power and ground ports: in nets_changed whenever any device on
        # them comes or goes, so the KLayout update rips them only where the
        # layout changed (klayout_macros/eco_apply.nets_to_rip)
        eco_block = dict(eco_block, supplies=sorted(set(ann["power_ports"]) | set(ann["ground_ports"])))
    _write_placement_json(parsed, problem, legal, pcell_spec_by_instname, label_offsets,
                           display_name_by_instance, pwr_grid_nets, placement_json_path,
                           pwr_grid_shield=pwr_grid_shield,
                           symmetric_nets=sym_pairs, self_symmetric_nets=sym_self,
                           fills=[(_NWELL, b) for b in nwell_fill] + [(_PSDM, b) for b in psdm_fill],
                           rings=ring_list, lvs_netlist=lvs_netlist, current=current, eco_block=eco_block,
                           route_gap=ir.ROUTE_GAP if route_gap is None else route_gap,
                           mode="scratch" if from_scratch else "eco", bridges=bridge_by_instname,
                           cell_class=circuit_classes.class_record(sch_path),
                           route_bus=route_bus)
    return {"gds": str(gds_path), "placement_json": str(placement_json_path),
            "eco": eco_block,
            # what legalization started from: {name: (x, y, w, h)}, nm (the GIFs' last global frame)
            "prelegal": prelegal,
            "lvs_netlist": lvs_netlist, "dummies": dummies,
            "cells": dict(concrete_by_instname),
            "area": float(legal.width * legal.height),
            "names": problem.names, "x": [int(v) for v in legal.x],
            "y": [int(v) for v in legal.y]}


MFG_GRID_NM = 5     # sky130 manufacturing grid (x.1b offgrid)


REFINE_OUTERS = 20


# Incremental placement (eco). Legalization weights: a kept device stays put,
# a resized one moves before it, an added one absorbs most of the movement.
ECO_LEGAL_WEIGHTS = {"kept": 10.0, "resized": 3.0, "added": 1.0}
# global placement: spring weights per class (added devices are free)
ECO_ANCHOR_WEIGHTS = {"kept": 1.0, "resized": 0.3}
ECO_MAX_OUTER = 15
# The spring's stiffness reference (sfp.nlp.global_place anchors["ref_len"]):
# at this displacement the anchors' pull matches the wirelength's at the
# start -- a fraction of the median anchored device's smaller side (the nlp
# default is the whole side; smaller = stiffer). Measured on a 5-device OTA
# (bench/tests/test_xschem_place_eco.py), total drift of the kept devices'
# centres in global placement with nothing changed: 3.8 um at 1.0, 1.25 um
# at 0.25, 0.26 um at 0.05, 0.05 um at 0.01. 0.05 keeps the context still to
# within a few grid steps per device while a resized device (spring x 0.3)
# can still slide off an overlap; 0.01 all but freezes those too.
ECO_ANCHOR_REF_FRAC = 0.05
ECO_MOVED_NM = 5     # a device has moved when |dx| or |dy| reaches this (the grid)


def _previous_state(previous, from_scratch, current, symmetry):
    """(previous layout state, eco classes) for an incremental placement, or
    (None, None) to place from scratch: `from_scratch`, no `previous`, a
    missing/unreadable one, or one sharing no unchanged device with `current`
    ({name: {"sig", "nodes"}}). A symmetric pair with a resized member is
    resized as a whole (an interleave group is one instance already)."""
    if from_scratch or previous is None:
        return None, None
    prev = previous if isinstance(previous, dict) else eco.read_layout_state(previous)
    if not (isinstance(prev, dict) and isinstance(prev.get("instances"), dict)):
        log.info("eco: previous layout state %s missing or unreadable; placing from scratch",
                 previous if not isinstance(previous, dict) else "(dict)")
        return None, None
    classes = eco.expand_groups(eco.classify(prev["instances"], current),
                                [set(p) for g in symmetry for p in g["pairs"]])
    if not classes["kept"]:
        log.info("eco: no device of the previous layout is unchanged; placing from scratch")
        return None, None
    return prev, classes


def _array_shape(rows, gate_tie, gate_every, gate_bottom, sym_sd):
    """What tells a finger array's cells apart, as gen_array.array_name
    normalizes it (the metal tie ignores the poly-only options; gate_every
    only counts below the row count)."""
    poly = gate_tie == "poly"
    every = int(gate_every or 0)
    return (rows, gate_tie, every if poly and 0 < every < (rows or 0) else 0,
            bool(gate_bottom) and poly, bool(sym_sd) and poly)


def _previous_cell(prev_inst, leaves, lib_dir):
    """Index in `leaves` (one instance's candidate cells) of the cell the
    previous instance shows: a fet_array's layout parameters (as placed, or
    as edited on the canvas -- rows=1 is the single row), an older
    placement's array rows, or the single row. None if no candidate draws
    it."""
    prev_inst = prev_inst or {}
    p = prev_inst.get("params") or {}
    if prev_inst.get("pcell") == "fet_array":
        want = _array_shape(p.get("rows"), p.get("gate_tie"), p.get("gate_every"), p.get("gate_bottom"),
                            p.get("sym_sd"))
        for k, leaf in enumerate(leaves):
            side_path = gen_array.sidecar_path(lib_dir / f"{leaf['concrete_name']}.gds")
            if not side_path.exists():
                side_path = gen_interleave.sidecar_path(lib_dir / f"{leaf['concrete_name']}.gds")
            if not side_path.exists():
                # the single row (no sidecar; an interleaved group's cells all
                # have one): what a canvas edit to rows=1 asks for
                if p.get("rows") == 1:
                    return k
                continue
            side = json.loads(side_path.read_text())
            if "grid" in side:                                       # an interleaved group
                if len(side["grid"]) == p.get("rows"):
                    return k
            elif _array_shape(side.get("nrows"), side.get("gate_tie"), side.get("gate_every"),
                              side.get("gate_bottom"), side.get("sym_sd")) == want:
                return k
        return None
    prev_array = prev_inst.get("array") or {}
    want = json.loads(json.dumps([prev_array.get("rows"), prev_array.get("serpentine")]))
    for k, leaf in enumerate(leaves):
        side = gen_array.sidecar_path(lib_dir / f"{leaf['concrete_name']}.gds")
        array = json.loads(side.read_text()) if side.exists() else {}
        if [array.get("rows"), array.get("serpentine")] == want:     # a meander: its folding too
            return k
    return None


def _anchored_global(padded, cfg, targets, classes):
    """(x, y), padded corners in nm: the global placement started at
    `targets` ({name: device centre, nm}) with kept and resized devices held
    near theirs by sfp.nlp's Anchors."""
    scaled = scale_problem(padded, cfg.area_total)
    s = scaled.scale
    cx = np.array([targets[n][0] for n in padded.names], dtype=float)
    cy = np.array([targets[n][1] for n in padded.names], dtype=float)
    weight = {n: ECO_ANCHOR_WEIGHTS[c] for c in ECO_ANCHOR_WEIGHTS for n in classes[c]}
    idx = [i for i, n in enumerate(padded.names) if n in weight]
    anchors = None
    if idx:
        ref = ECO_ANCHOR_REF_FRAC * float(np.median(np.minimum(scaled.W[idx], scaled.H[idx])))
        anchors = {"idx": idx, "tx": cx[idx] * s, "ty": cy[idx] * s,
                   "w": [weight[padded.names[i]] for i in idx], "ref_len": ref}
    init = ((cx - padded.W / 2.0) * s, (cy - padded.H / 2.0) * s)
    # no DeviceCluster: the existing layout already decides the NMOS/PMOS
    # banding, and its penalty multiplier keeps ascending while the bands
    # overlap -- against the fixed-multiplier springs it tore an OTA laid out
    # in one row apart (kept devices 2 um off, a resized pair 2.7 um down,
    # area 61 vs 39 um2 without it)
    res = global_place(scaled, [], [], dataclasses.replace(cfg, max_outer=ECO_MAX_OUTER, use_cluster=False),
                       init=init, anchors=anchors)
    return res.x / s, res.y / s


def _legalize_incremental(padded, x, y, prev_instances, classes, sym_names=(), symmetry=(), centres=None):
    """(legal, fallback): displacement legalization of an incremental
    placement, weights ECO_LEGAL_WEIGHTS. The legalizer takes its separation
    topology from where devices start, so it runs from several starts and
    keeps the legal result with the lowest weighted displacement
    sum w_i (|dx_i| + |dy_i|) from the targets (kept devices: their previous
    positions; resized ones: `centres` ({name: device centre}), their new
    cell on its previous outline (eco.resize_alignment) -- a size put back
    then puts the device back; the rest: the global placement (x, y)):
      - "previous": kept and resized devices on their targets (a still-legal
        layout then comes back unchanged), added ones from (x, y), the
        non-symmetric of them in the nearest free slot (_free_slot);
      - "global": every device from (x, y);
      - "de-overlapped": "previous" with resized and added devices moved
        clear of the kept ones (_deoverlap: a symmetric pair as a pair,
        mirrored about its axis).
    Identical starts run once. Only if every start fails (RuntimeError, or
    keep_frame's ValueError past BIG_M) do the kept devices within one
    device pitch of a changed one get weight 1 and every start run again
    (fallback "neighbours"); RuntimeError if that fails too. Kept devices
    keep their previous flips (a flip mirrors a device about its own box, so
    legality is unaffected)."""
    kept = set(classes["kept"])
    cls = {n: c for c in ECO_LEGAL_WEIGHTS for n in classes[c]}
    gx, gy = np.array(x, dtype=float), np.array(y, dtype=float)
    tx, ty = gx.copy(), gy.copy()                    # the targets
    for i, n in enumerate(padded.names):
        if n in kept:
            d = prev_instances[n]
            tx[i] = d["x"] + d["w"] / 2.0 - padded.W[i] / 2.0
            ty[i] = d["y"] + d["h"] / 2.0 - padded.H[i] / 2.0
        elif n in (centres or {}):
            tx[i] = centres[n][0] - padded.W[i] / 2.0
            ty[i] = centres[n][1] - padded.H[i] / 2.0
    # an added device the global placement left in a gap too small for it:
    # the legalizer would order it between its neighbours as it lies and push
    # them apart (an added nfet in a 5-device OTA row moved four kept devices
    # 4.1 um). So it starts in the free slot nearest to where it was put.
    px, py = tx.copy(), ty.copy()
    added = set(classes["added"])
    fixed = [i for i, n in enumerate(padded.names) if n not in added]
    for i, n in enumerate(padded.names):
        if n in added and n not in sym_names:
            px[i], py[i] = _free_slot(padded, px, py, i, fixed)
            fixed.append(i)
    starts = []
    for name, sx, sy in (("previous", px, py), ("global", gx, gy),
                         ("de-overlapped",) + _deoverlap(padded, tx, ty, classes, symmetry)):
        if not any(np.allclose(sx, ox) and np.allclose(sy, oy) for _n, ox, oy in starts):
            starts.append((name, sx, sy))

    def best_of(w):
        best, errors = None, []
        for name, sx, sy in starts:
            try:
                legal = _legalize_on_grid(padded, sx, sy, mode="displacement", weights=w, keep_frame=True)
            except (RuntimeError, ValueError) as exc:
                errors.append(f"{name}: {exc}")
                continue
            cost = float(np.sum(w * (np.abs(np.asarray(legal.x) - tx) + np.abs(np.asarray(legal.y) - ty))))
            log.info("eco: legalized from the %s start, weighted displacement %.0f", name, cost)
            if best is None or cost < best[0] - 1e-6:
                best = (cost, name, legal)
        if best is None:
            raise RuntimeError("; ".join(errors))
        log.info("eco: kept the %s start's legalization", best[1])
        return best[2]

    w = np.array([ECO_LEGAL_WEIGHTS[cls[n]] for n in padded.names])
    fallback = None
    try:
        legal = best_of(w)
    except RuntimeError as exc:
        pitch = float(np.median(np.concatenate([padded.W, padded.H])))
        changed = [j for j, n in enumerate(padded.names) if n not in kept]
        near = [i for i, n in enumerate(padded.names) if n in kept and any(
            math.hypot(max(0.0, px[j] - (px[i] + padded.W[i]), px[i] - (px[j] + padded.W[j])),
                       max(0.0, py[j] - (py[i] + padded.H[i]), py[i] - (py[j] + padded.H[j]))) <= pitch
            for j in changed)]
        log.warning("eco: displacement legalization failed (%s); retrying with %s free to move",
                    exc, [padded.names[i] for i in near])
        w = w.copy()
        w[near] = 1.0
        legal = best_of(w)
        fallback = "neighbours"
    fx, fy = list(legal.flip_x), list(legal.flip_y)
    for i, n in enumerate(padded.names):
        d = prev_instances[n] if n in kept else {}
        if d.get("flip_x") is not None and d.get("flip_y") is not None:
            fx[i], fy[i] = bool(d["flip_x"]), bool(d["flip_y"])
    return dataclasses.replace(legal, flip_x=fx, flip_y=fy), fallback


def _deoverlap(padded, x, y, classes, symmetry):
    """(x, y) with every resized and added device moved to the nearest
    position that keeps its pair_gaps gap from the kept devices (and from
    those already moved): a symmetric pair together, mirrored about its
    group's axis (from the group's kept devices, else the pair's own); a
    self-symmetric device along its axis; any other device by _free_slot."""
    x, y = np.array(x, dtype=float), np.array(y, dtype=float)
    names = list(padded.names)
    index = {n: i for i, n in enumerate(names)}
    kept = set(classes["kept"])
    fixed = [index[n] for n in names if n in kept]
    todo = {n for n in names if n not in kept}
    W, H = np.asarray(padded.W, dtype=float), np.asarray(padded.H, dtype=float)

    def frame(vertical):
        # (u: the mirrored coordinate, v: the shared one) and their sizes
        return (x, y, W, H) if vertical else (y, x, H, W)

    def axis_of(g, u, U):
        for s in g.get("selfsym", []):
            if s in kept and s in index:
                return u[index[s]] + U[index[s]] / 2.0
        for a, b in g.get("pairs", []):
            if a in kept and b in kept and a in index and b in index:
                ia, ib = index[a], index[b]
                return (u[ia] + U[ia] / 2.0 + u[ib] + U[ib] / 2.0) / 2.0
        return None

    for resized_first in (True, False):
        for g in symmetry:
            vertical = g.get("axis", "V") != "H"
            u, v, U, V = frame(vertical)
            for a, b in g.get("pairs", []):
                if a not in todo or b not in todo or ((a in classes["resized"]) != resized_first):
                    continue
                ia, ib = index[a], index[b]
                axis = axis_of(g, u, U)
                if axis is None:
                    axis = (u[ia] + U[ia] / 2.0 + u[ib] + U[ib] / 2.0) / 2.0
                _place_pair(padded, u, v, U, V, ia, ib, axis, fixed)
                fixed += [ia, ib]
                todo -= {a, b}
            for s in g.get("selfsym", []):
                if s not in todo or ((s in classes["resized"]) != resized_first):
                    continue
                i = index[s]
                axis = axis_of(g, u, U)
                if axis is not None:
                    u[i] = axis - U[i] / 2.0
                _place_pair(padded, u, v, U, V, i, None, u[i] + U[i] / 2.0, fixed)
                fixed.append(i)
                todo.discard(s)
        for n in names:
            if n in todo and ((n in classes["resized"]) == resized_first):
                i = index[n]
                x[i], y[i] = _free_slot(padded, x, y, i, fixed)
                fixed.append(i)
                todo.discard(n)
    return x, y


def _place_pair(padded, u, v, U, V, ia, ib, axis, fixed):
    """Moves (in place, u/v frame: u mirrored about `axis`, v shared) device
    ia and its mirror ib -- or a self-symmetric ia alone (ib None, centred on
    the axis) -- to the nearest positions clear of every `fixed` device by
    its pair_gaps gap. Candidates: the current spread / shared centre, and
    every value abutting a fixed device (for either member), at least far
    enough apart that the two keep their own gap. Unchanged if none fits."""
    gaps = getattr(padded, "pair_gaps", None) or {}
    f = np.asarray(fixed, dtype=int)
    if f.size == 0:
        return
    members = [ia] if ib is None else [ia, ib]
    gap = {i: np.array([float(gaps.get(frozenset((i, int(j))), 0.0)) for j in f]) for i in members}
    ca = u[ia] + U[ia] / 2.0
    side = 1.0 if ib is None or ca >= u[ib] + U[ib] / 2.0 else -1.0
    d0 = 0.0 if ib is None else abs(ca - axis)
    cv0 = float(np.mean([v[i] + V[i] / 2.0 for i in members]))
    if ib is None:
        ds = np.array([0.0])
    else:
        dmin = (U[ia] + U[ib]) / 4.0 + float(gaps.get(frozenset((ia, ib)), 0.0)) / 2.0
        cand = [d0, dmin]
        for i, sgn in ((ia, side), (ib, -side)):
            for c in np.concatenate([u[f] + U[f] + gap[i] + U[i] / 2.0, u[f] - gap[i] - U[i] / 2.0]):
                cand.append(sgn * (c - axis))
        ds = np.unique(np.array(cand))
        ds = ds[ds >= dmin - 1e-6]
    cvs = [cv0]
    for i in members:
        cvs += list(v[f] + V[f] + gap[i] + V[i] / 2.0) + list(v[f] - gap[i] - V[i] / 2.0)
    cvs = np.unique(np.array(cvs))
    dd, cc = (a.ravel() for a in np.meshgrid(ds, cvs))
    order = np.argsort(np.hypot(dd - d0, cc - cv0), kind="stable")
    dd, cc = dd[order], cc[order]
    eps = 1e-6
    for s in range(0, len(dd), 4096):
        d, c = dd[s:s + 4096, None], cc[s:s + 4096, None]
        clash = np.zeros(d.shape[0], dtype=bool)
        for i, sgn in zip(members, (side, -side)):
            pu = axis + sgn * d - U[i] / 2.0
            pv = c - V[i] / 2.0
            g = gap[i]
            clash |= np.any(((pu < u[f] + U[f] + g - eps) & (u[f] < pu + U[i] + g - eps))
                            & ((pv < v[f] + V[f] + g - eps) & (v[f] < pv + V[i] + g - eps)), axis=1)
        free = np.flatnonzero(~clash)
        if free.size:
            k = free[0]
            for i, sgn in zip(members, (side, -side)):
                u[i] = axis + sgn * float(d[k, 0]) - U[i] / 2.0
                v[i] = float(c[k, 0]) - V[i] / 2.0
            return


def _free_slot(padded, x, y, i, fixed, grid=MFG_GRID_NM):
    """Lower-left corner nearest (x[i], y[i]) where device i keeps its
    pair_gaps gap (0 for none) on at least one axis from every device in
    `fixed`: candidates are its own position (on the grid) and every
    position abutting a fixed device at that gap, in each axis."""
    if not fixed:
        return x[i], y[i]
    f = np.asarray(fixed, dtype=int)
    gaps = getattr(padded, "pair_gaps", None) or {}
    g = np.array([float(gaps.get(frozenset((i, int(j))), 0.0)) for j in f])
    W, H = np.asarray(padded.W, dtype=float), np.asarray(padded.H, dtype=float)
    x0, y0 = round(x[i] / grid) * grid, round(y[i] / grid) * grid
    xs = np.unique(np.concatenate([[x0], x[f] + W[f] + g, x[f] - W[i] - g]))
    ys = np.unique(np.concatenate([[y0], y[f] + H[f] + g, y[f] - H[i] - g]))
    cx, cy = (a.ravel() for a in np.meshgrid(xs, ys))
    order = np.argsort(np.hypot(cx - x[i], cy - y[i]), kind="stable")
    cx, cy = cx[order], cy[order]
    eps = 1e-6
    for s in range(0, len(cx), 4096):              # nearest first, in chunks
        px, py = cx[s:s + 4096, None], cy[s:s + 4096, None]
        clash = (((px < x[f] + W[f] + g - eps) & (x[f] < px + W[i] + g - eps))
                 & ((py < y[f] + H[f] + g - eps) & (y[f] < py + H[i] + g - eps)))
        free = np.flatnonzero(~np.any(clash, axis=1))
        if free.size:
            return float(px[free[0], 0]), float(py[free[0], 0])
    return x[i], y[i]


def _moved(problem, legal, prev_instances, classes):
    """{name: [dx, dy]} (nm): kept and resized devices whose lower-left corner
    moved by ECO_MOVED_NM or more from the previous state's."""
    moved = {}
    keep = set(classes["kept"]) | set(classes["resized"])
    for i, n in enumerate(problem.names):
        if n in keep:
            dx = int(round(legal.x[i] - prev_instances[n]["x"]))
            dy = int(round(legal.y[i] - prev_instances[n]["y"]))
            if abs(dx) >= ECO_MOVED_NM or abs(dy) >= ECO_MOVED_NM:
                moved[n] = [dx, dy]
    return moved


def _refine_after_choice(state, cfg, outers=REFINE_OUTERS):
    """`state` (problem, groups, halos, padded, x, y) after the cell choice,
    its global placement refined for up to `outers` outer iterations with
    the chosen cells' shapes, starting where it is -- or `state` itself when
    the refined one legalizes larger (or not at all)."""
    problem, groups, halos, padded, x, y = state
    scaled = scale_problem(padded, cfg.area_total)
    res = global_place(scaled, [], [], dataclasses.replace(cfg, max_outer=outers),
                       init=(x * scaled.scale, y * scaled.scale))
    refined = (problem, groups, halos, padded, res.x / scaled.scale, res.y / scaled.scale)

    def area(st):
        try:
            legal = _legalize_on_grid(st[3], st[4], st[5])
        except RuntimeError:
            return None
        return float(legal.width) * float(legal.height)

    a_ref, a_old = area(refined), area(state)
    if a_ref is None or (a_old is not None and a_ref > a_old * (1 + 1e-9)):
        log.info("refinement after the cell choice legalized larger (%s vs %s); kept the choice's placement",
                 a_ref, a_old)
        return state
    return refined


# --effort: what each level sets unless given explicitly -- the analytical
# placement's parallel starts, the CP-SAT repack's limit (seconds; it also
# stops once it has not improved for --repack-stall) and the utilization it
# runs below. The 8 small/medium sky130 testcases (32 starts, 103 s in all
# without a repack): 5 s -10.9% area for +24 s, 20 s -11.7% for +65 s; the
# dense ones (utilization >= 0.7) gained nothing.
EFFORT = {
    "fast": {"starts": 4, "repack": 0.0, "repack_below": None},
    "normal": {"starts": 8, "repack": 5.0, "repack_below": 0.7},
    "high": {"starts": 32, "repack": 20.0, "repack_below": 0.8},
}


# The command line's defaults, from a sweep of every preset x effort over the
# ten sky130 testcases (2026-11-14): compact_sym was the smallest preset on all
# of them, every layout symmetric. high was best up to ldo_flat (157 devices:
# 16.4k um2 against 18.9k at normal; the eight small/medium ones geo-mean 1.006
# of the per-testcase best against 1.033 at normal), but on sar_adc_6b (471)
# all 32 starts ran into STARTS_TIMEOUT_S, where normal placed it best (5.7k).
# So "auto": high up to AUTO_HIGH_MAX_DEVICES devices, normal above (a
# hierarchy's leaves each by their own count). --preset stock / --effort none:
# the old defaults (the stock objective, 1 start, no repack).
DEFAULT_PRESET = "compact_sym"
DEFAULT_EFFORT = "auto"
AUTO_HIGH_MAX_DEVICES = 300


def effort_options(effort, n_devices=None):
    """place() keyword arguments for an --effort level (None: {}); "auto"
    is high for up to AUTO_HIGH_MAX_DEVICES devices (or an unknown count),
    normal above."""
    if effort == "auto":
        effort = "high" if n_devices is None or n_devices <= AUTO_HIGH_MAX_DEVICES else "normal"
    return dict(EFFORT[effort]) if effort else {}


def _device_count(netlist):
    """The devices of a flat netlist's top sub-circuit (None if it has none)."""
    from bench.circuits import hier_place
    subckts = hier_place.parse_text(pathlib.Path(netlist).read_text())
    return len(subckts[hier_place.top_subckt(subckts)]["insts"]) if subckts else None


# --repack: not above this many blocks -- ldo_flat (157) and sar_adc_6b (471)
# found no solution in 20 s (8.4k and 85k gap pairs), so it would only cost the time
REPACK_MAX_BLOCKS = 150


def _repacked(padded, x, y, timeout, window=None, key=None, below=None, stall=None):
    """(x, y, legalization mode): the global placement's positions ("area"),
    or a CP-SAT repack of their legalization (sfp.repack) when that ranks
    better by `key` (of a legalization; default its area). With a `window`
    the repack holds W/H inside it, and its result is legalized by
    displacement -- it is legal already, and the area-mode legalizer would
    re-pack it out of the window. `below`: only when the legalization's
    utilization (device area over its box) is under it. `stall`: stop CP-SAT
    once it has not improved for that many seconds. CP-SAT runs in a
    forked process: OR-Tools loaded here would deadlock a later fork that
    runs it (place()'s race, a hierarchy's next leaf)."""
    key = key or (lambda legal: float(legal.width) * float(legal.height))
    if padded.n > REPACK_MAX_BLOCKS:
        log.info("repack: skipped, %d blocks (above %d)", padded.n, REPACK_MAX_BLOCKS)
        return x, y, "area"
    try:
        legal = _legalize_on_grid(padded, x, y)
    except RuntimeError:
        return x, y, "area"
    util = float(np.sum(padded.W * padded.H)) / (float(legal.width) * float(legal.height))
    if below is not None and util >= below:
        log.info("repack: skipped, utilization %.2f (not below %.2f)", util, below)
        return x, y, "area"
    t0 = time.monotonic()
    try:
        out = _run_all({"repack": lambda: sfp_repack.repack(padded, legal.x, legal.y, timeout=timeout,
                                                             grid=MFG_GRID_NM, window=window,
                                                             stall=stall or None)},
                       timeout=timeout + 120)["repack"]
    except RuntimeError as exc:
        log.info("repack: %s", exc)
        return x, y, "area"
    if out is None:
        return x, y, "area"
    mode = "area" if window is None else "displacement"
    try:
        again = _legalize_on_grid(padded, *out, mode=mode)
    except RuntimeError:
        log.info("repack: its result did not legalize; kept the placement")
        return x, y, "area"
    better = key(again) < key(legal)
    log.info("repack (%.1f s, utilization %.2f): legalized %.0f um2 (W/H %.2f) -> %.0f um2 (W/H %.2f)%s",
             time.monotonic() - t0, util, float(legal.width) * float(legal.height) / 1e6, legal.width / legal.height,
             float(again.width) * float(again.height) / 1e6, again.width / again.height,
             "" if better else "; kept the placement")
    return (out[0], out[1], mode) if better else (x, y, "area")


def _legalize_on_grid(problem, x, y, mode="area", weights=None, keep_frame=False):
    """legalize() with every position on the manufacturing grid. Sizes and
    gaps are grid multiples already, but a pin offset (a terminal rect's
    centre) needn't be, and wirelength-driven placement lines pins up
    exactly -- a 16-stage m=32 chain put one array at x = 33387 nm (5458
    off-grid shapes). So legalize with the pin offsets snapped; if a position
    still comes out off the grid, floor every coordinate: each separation
    constraint has a grid-multiple constant, so flooring both sides keeps
    it (a symmetry pair may then sit one grid step off its mirror -- warned).
    `mode`/`weights`/`keep_frame` go to legalize(); with `keep_frame` the
    result's width/height are its extent (it need not start at 0)."""
    g = MFG_GRID_NM
    snapped = dataclasses.replace(problem, pin_offsets={
        k: (round(dx / g) * g, round(dy / g) * g) for k, (dx, dy) in problem.pin_offsets.items()})
    if mode == "area" and weights is None and not keep_frame:
        legal = legalize(snapped, x, y)
    else:
        legal = legalize(snapped, x, y, mode=mode, weights=weights, keep_frame=keep_frame)
    lx, ly = np.asarray(legal.x), np.asarray(legal.y)
    if keep_frame:
        legal = dataclasses.replace(
            legal, width=int(np.max(lx + problem.W) - np.min(lx)), height=int(np.max(ly + problem.H) - np.min(ly)))
    if np.any(lx % g) or np.any(ly % g):
        log.warning("legalized positions off the %d nm grid, floored: %s", g,
                    [(n, int(a), int(b)) for n, a, b in zip(problem.names, lx, ly) if a % g or b % g])
        lx, ly = lx // g * g, ly // g * g
        legal = dataclasses.replace(
            legal, x=lx, y=ly,
            width=int(np.max(lx + problem.W) - np.min(lx)), height=int(np.max(ly + problem.H) - np.min(ly)))
    return legal


# placers the xschem flow can run (place.py names); "race" runs the ones
# available at once and keeps the first to finish
XSCHEM_PLACERS = ("race", "analytical", "pythonic-cpsat", "pythonic-ilp", "pythonic-enum")


RACE_TIMEOUT_S = 600


def _race(jobs, timeout=RACE_TIMEOUT_S):
    """(name, result) of the first of `jobs` ({name: zero-arg callable}) to
    return, each run in a forked process; the others are stopped. A job that
    raises drops out; if every one fails, or none answers within `timeout`
    seconds, RuntimeError. (Forking a process with threads can, rarely,
    deadlock a child; the timeout keeps that from hanging the flow.)"""
    import multiprocessing as mp
    import queue
    import time
    ctx = mp.get_context("fork")
    q = ctx.Queue()

    def work(name, fn):
        try:
            q.put((name, True, fn()))
        except BaseException as exc:      # noqa: BLE001 -- reported to the parent
            q.put((name, False, f"{type(exc).__name__}: {exc}"))

    procs = {n: ctx.Process(target=work, args=(n, fn), daemon=True) for n, fn in jobs.items()}
    for p in procs.values():
        p.start()
    try:
        failed, t_end = [], time.time() + timeout
        while len(failed) < len(procs):
            try:
                name, ok, payload = q.get(timeout=max(t_end - time.time(), 0.01))
            except queue.Empty:
                raise RuntimeError(f"placement race: no placer finished in {timeout} s") from None
            if ok:
                return name, payload
            log.warning("placement race: %s failed (%s)", name, payload)
            failed.append(name)
        raise RuntimeError(f"placement race: every placer failed ({', '.join(failed)})")
    finally:
        for p in procs.values():
            if p.is_alive():
                p.kill()
            p.join()


# Named analytical-placement settings (place(preset=...), --preset).
# "compact": the minimal objective -- overlap + wirelength (+ symmetry), no
# signal-flow, current-flow, self-symmetric repulsion or device-cluster terms --
# with the bounding-box and compactness terms and a multiplier schedule found
# by Bayesian optimization (optuna TPE, 40 trials, 2026-10-10): legalized area
# plus a small time cost on bias_mirror_bank, two_stage_ota and ring_vco, 8
# paired seeds each. Against the same objective's stock schedule (w_bbox=1,
# 200 outer iterations), on 16 fresh seeds and on two circuits it never saw
# (folded_cascode_ota, strongarm_comparator), it legalized 2-23% smaller on
# each of those five (bias_mirror_bank 2915 -> 2240 um2, 16 of 16 seeds) and
# ran 5-60x faster; on the larger circuits (4 seeds, exact-parallel devices
# merged) sc_filter -16%, ldo_flat -7%, ldo -4%, but bandgap +4% (0 of 4
# seeds smaller), each 3-10x faster. What mattered: a 6x larger Adam step
# (alpha), 75 inner steps per outer iteration instead of 300 (the
# multipliers update 4x as often), a weaker bounding-box pull (w_bbox 3.7)
# and faster objective-multiplier decay (zeta 0.95). Tuned with symmetry
# constraints off (with them on, see "compact_sym" below). Against the menu's
# default (the full objective) it has not been measured.
NLP_PRESETS = {
    "compact": dict(use_ssf=False, use_crf=False, use_srep=False, use_cluster=False, use_pwl=False,
                    w_swl=0.3, gap_overlap=True, max_outer=40, max_inner=75, alpha=0.02875,
                    eta=0.04542, ovl_growth=1.109, zeta=0.9506, w_bbox=3.747, w_grav=0.4025),
}
# "compact_sym": the same objective, its schedule re-tuned WITH symmetry constraints on (optuna TPE,
# 2026-10-11: 100 trials, then 60 more that could also move the Adam -> gradient-descent switch; one
# start, bias_mirror_bank / two_stage_ota / ring_vco x 16 paired seeds). The study ran a C++ port of
# global_place (same arithmetic, not in this repo); this Python path matches it to rounding, which on
# larger circuits can still pick a different arrangement. With symmetry on, "compact" ends at its cap
# with O_ASYM 0.4-1.5 (79 of 80 fresh runs) and some starts fail to legalize ("infeasible from the
# placed positions and from a symmetry-canonical ordering"). Against it, one start on fresh seeds and
# on two circuits the study never saw: bias_mirror_bank -18%, two_stage_ota -8%, ring_vco -25%,
# folded_cascode_ota -22%, strongarm_comparator -16% (geometric means, 16 seeds each; 12-15 of 16
# paired seeds smaller; converged on 80 of 80 runs, no failures vs 3). It was picked from 8 finalists
# on those seeds; the last 4 were within 6% of each other. With 4 starts on the larger circuits:
# sar_adc_6b -46%, ldo_flat -13%, bandgap -9%, ldo -7%, sc_filter no gain. What mattered: a ~20x
# larger initial asymmetry multiplier (w_asym), Adam for the whole run (t_gd past max_outer *
# max_inner -- plain descent with delta * gradient blew up to NaN once the symmetry multiplier grew),
# 275 inner steps (4.6x compact's total, so slower), a stronger bounding-box pull (w_bbox 0.6) and
# almost no compactness term. Values kept at full precision: the runs are chaotic, so rounding would
# be a different setting from the one validated.
NLP_PRESETS["compact_sym"] = dict(
    NLP_PRESETS["compact"], eta=0.006964862343599562, ovl_growth=1.174130112552556, alpha=0.05625698956341735,
    max_inner=275, zeta=0.9496780391613896, w_bbox=0.6044205272182012, w_grav=0.009011993741943697,
    max_outer=50, w_asym=21.802903457770483, asym_growth=1.0447698599948725, t_gd=10 ** 6)


STARTS_TIMEOUT_S = 1800


def _run_all(jobs, timeout=STARTS_TIMEOUT_S):
    """{name: result} of every one of `jobs` ({name: zero-arg callable})
    that returns, each run in a forked process (_race's way, but waiting
    for all). A job that raises drops out; RuntimeError if every one fails
    or `timeout` seconds pass first."""
    import multiprocessing as mp
    import queue
    ctx = mp.get_context("fork")
    q = ctx.Queue()

    def work(name, fn):
        try:
            q.put((name, True, fn()))
        except BaseException as exc:      # noqa: BLE001 -- reported to the parent
            q.put((name, False, f"{type(exc).__name__}: {exc}"))

    procs = {n: ctx.Process(target=work, args=(n, fn), daemon=True) for n, fn in jobs.items()}
    for p in procs.values():
        p.start()
    done, failed, t_end = {}, [], time.time() + timeout
    try:
        while len(done) + len(failed) < len(procs):
            try:
                name, ok, payload = q.get(timeout=max(t_end - time.time(), 0.01))
            except queue.Empty:
                break
            if ok:
                done[name] = payload
            else:
                log.warning("start %s failed (%s)", name, payload)
                failed.append(name)
    finally:
        for p in procs.values():
            if p.is_alive():
                p.kill()
            p.join()
    if not done:
        raise RuntimeError(f"every one of {len(procs)} start(s) failed or timed out")
    return done


def _squareness(leaf):
    w = leaf["bbox"][2] - leaf["bbox"][0]
    h = leaf["bbox"][3] - leaf["bbox"][1]
    return max(w, h) / max(min(w, h), 1)


def _choice_groups(candidates, symmetry):
    """Instances whose cell is chosen together: a symmetry pair (same device,
    so mirrored shapes stay mirrored) or one instance alone -- only those
    with more than one candidate. Netlist order: largest-first was measured
    worse (LDO: cost 0.772 vs 0.762, exhaustive optimum 0.753; 56-device
    biquad with multipliers: 0.930 vs 0.927) -- the one-at-a-time search
    settles the biggest device against everything else's starting shapes."""
    tied, groups = set(), []
    for g in symmetry:
        for pair in g["pairs"]:
            a, b = pair
            if len(candidates[a]) > 1 and candidates[a] == candidates[b]:
                groups.append([a, b])
                tied |= {a, b}
    groups += [[n] for n, c in candidates.items() if len(c) > 1 and n not in tied]
    return groups


# Seconds the cell choice may start new tries for (was a count of 24). A try
# re-legalizes the resized placement: the LDO's full pass of 22 took 0.08 s,
# a 56-device biquad with seven m>1 devices 16 tries in under 20 s -- the
# budget only bounds circuits where tries get expensive.
VARIANT_TIME_BUDGET_S = 20.0
# Above this many cell combinations the exhaustive search is not even listed
# (a try costs >= ~1 ms, so the budget could never cover them): one group at a time
MAX_EXHAUSTIVE_COMBOS = 50000

# cell_choice="continuous": sfp.nlp._ShapeSearch's area_weight and min_outer
CONTINUOUS_AREA_WEIGHT = 1.0
CONTINUOUS_MIN_OUTER = 1
# cell_choice="continuous", its parts (for measuring them apart): the fitted
# curve's offsets (False: the plain W * H = A), legalizing among the snapped
# cell's neighbours (False: the snapped cell alone); and the refinement after
# the cell choice for every cell choice, not only when a cell changed
CONTINUOUS_FIT_OFFSETS = True
CONTINUOUS_NEIGHBOURS = True
ALWAYS_REFINE = False


def _choose_variants(global_place_for, variant_index, candidates, choice_groups, state=None,
                     budget_s=VARIANT_TIME_BUDGET_S, clock=time.monotonic):
    """(variant_index, global-placement state) for the cell choice with the
    lowest legalized area + wirelength (each relative to the starting
    choice): one coordinate-descent pass over `choice_groups` in their
    order, every other candidate of a group tried with the rest fixed; no
    new try once `budget_s` seconds have gone. `state`: the starting
    choice's placement, if already computed."""
    t0 = clock()
    state = state if state is not None else global_place_for(variant_index)
    if not choice_groups:
        return variant_index, state

    def measure(st):
        problem, _g, _h, padded, x, y = st
        try:
            legal = _legalize_on_grid(padded, x, y)
        except RuntimeError:
            return None
        return float(legal.width * legal.height), hpwl(problem, legal.x, legal.y)

    ref = measure(state)
    if ref is None:
        return variant_index, state
    cost = lambda m: m[0] / max(ref[0], 1) + m[1] / max(ref[1], 1)
    best, best_cost, evals, cut = dict(variant_index), 2.0, 1, False

    def trial_of(ks):
        t = dict(variant_index)
        for group, k in zip(choice_groups, ks):
            for name in group:
                t[name] = candidates[name][k]
        return t

    # Every combination when they fit the budget: one change at a time can
    # stall where only a joint change helps (the LDO: 0.762 against the
    # 0.753 of all 2304). The first try is timed to decide. Counted before
    # listed: 22 poly resistors with 4-6 cells each (bandgap's serpentines)
    # are ~5^22 combinations, and listing them ran a 128 GB machine out of memory.
    sizes = [len(candidates[g[0]]) for g in choice_groups]
    n_combos = math.prod(sizes)
    start_ks = tuple(candidates[g[0]].index(variant_index[g[0]]) for g in choice_groups)
    rest = ([ks for ks in itertools.product(*map(range, sizes)) if ks != start_ks]
            if n_combos <= MAX_EXHAUSTIVE_COMBOS else [])
    combos = range(n_combos)
    if rest:
        t_try = clock()
        first = trial_of(rest[0])
        st = global_place_for(first)
        evals += 1
        m = measure(st)
        if m is not None and cost(m) < best_cost - 1e-6:
            best, best_cost, state = first, cost(m), st
        t_try = clock() - t_try
        if t_try * (len(rest) - 1) <= budget_s - (clock() - t0):
            for ks in rest[1:]:
                if clock() - t0 >= budget_s:
                    cut = True
                    break
                trial = trial_of(ks)
                st = global_place_for(trial)
                evals += 1
                m = measure(st)
                if m is not None and cost(m) < best_cost - 1e-6:
                    best, best_cost, state = trial, cost(m), st
            log.info("cell choice: all %d combination(s)%s: cost %.3f of the most-square start", len(combos),
                     " (stopped at the budget)" if cut else "", best_cost / 2)
            return best, state
    for group in choice_groups:
        for k in range(len(candidates[group[0]])):
            if candidates[group[0]][k] == best[group[0]]:
                continue
            if clock() - t0 >= budget_s:
                cut = True
                break
            trial = dict(best)
            for name in group:
                trial[name] = candidates[name][k]
            st = global_place_for(trial)
            evals += 1
            m = measure(st)
            if m is not None and cost(m) < best_cost - 1e-6:
                best, best_cost, state = trial, cost(m), st
        if cut:
            break
    log.info("cell choice after %d placement(s)%s: cost %.3f of the most-square start", evals,
             f" (stopped at its {budget_s:.0f} s budget)" if cut else "", best_cost / 2)
    return best, state


def _write_lvs_netlist(sp_path, parsed, pcell_spec_by_instname):
    """(path, [dummy device lines]): the schematic netlist plus the
    dummies the finger arrays carry (a short row's missing fingers, left
    unconnected). Magic extracts them, so LVS needs them in the schematic too
    -- "<stem>.lvs.sp" until they're added to the xschem schematic itself;
    each on its own floating nets, body on the device's body net."""
    lines = []
    by_name = {inst["name"]: inst for inst in parsed["instances"]}
    for name, (_pcell, _params, array) in pcell_spec_by_instname.items():
        if not array:
            continue
        inst = by_name[name]
        if "members" in inst:
            # an interleaved group's dummy units: drain, gate and source on the
            # group's source (gen_interleave ties them off there)
            s = inst["labels"]["s"]
            for k in range(array.get("dummies", 0)):
                lines.append(f"X{name[1:]}_DUM{k} {s} {s} {s} {inst['body']} {inst['type']} "
                             f"L={inst['l']} W={round(inst['w'] * 2, 6):g} nf=2")
            continue
        for k, row in enumerate(r for r in array["rows"] if r.get("dummy")):
            tag = f"{name}_DUM{k}"
            w = round(inst["w"] * row["nf"], 6)
            card = tag if tag.upper().startswith("X") else f"X{tag}"   # a subckt X-card
            lines.append(f"{card} {tag}_D {tag}_G {tag}_S {inst['nodes'][3]} {inst['type']} "
                         f"L={inst['l']} W={w:g} nf={row['nf']}")
    out = sp_path.with_name(f"{sp_path.stem}.lvs.sp")
    if not lines:
        # still written: the LVS netlist always matches THIS placement (a stale
        # one from an earlier placement, other sizes, once failed LVS)
        out.write_text(sp_path.read_text())
        return str(out), []
    text = sp_path.read_text().splitlines()
    end = max(i for i, l in enumerate(text) if l.strip().lower().startswith(".ends"))
    out.write_text("\n".join(text[:end] + ["* finger-array dummies (xschem_place): add to the schematic"]
                             + lines + text[end:]) + "\n")
    return str(out), lines


def _instance_trans(x, y, flip_x, flip_y, w, h):
    """World transform for one instance, guaranteeing its WORLD bbox is
    exactly [x, y]-[x+w, y+h] regardless of flip -- pya.Trans(code, tx, ty)
    mirrors about the ORIGIN first and translates second, so for a
    re-homed cell (local bbox [0,0]-[w,h]) a naive pya.Trans(M0, x, y)
    does NOT keep the world bbox at [y, y+h]; it shifts it to [y-h, y]
    (confirmed empirically -- this exact bug produced a real, overlapping
    placement the first time flip_y=True was ever exercised in this
    codebase). Deriving the correct translation by actually transforming
    the local bbox is robust against re-deriving that formula wrong again.
    Must match bench/circuits/klayout_macros/sfp_build_pcells.py's own
    copy of this logic exactly, or the flat-GDS output here and the live-
    PCell macro's output would disagree on flipped instances."""
    if flip_x and flip_y:
        code = pya.Trans.R180
    elif flip_x:
        code = pya.Trans.M90
    elif flip_y:
        code = pya.Trans.M0
    else:
        code = pya.Trans.R0
    bare = pya.Trans(code, 0, 0)
    mirrored_bbox = bare * pya.Box(0, 0, int(w), int(h))
    return pya.Trans(code, x - mirrored_bbox.left, y - mirrored_bbox.bottom)


def _region_boxes(region):
    """Rectangles (x0, y0, x1, y1) covering a Manhattan Region."""
    return [(b.left, b.bottom, b.right, b.top)
            for b in (p.bbox() for p in region.decompose_trapezoids_to_region().each())]


def _ring_cells(ring_regions, ports):
    """island_rings.rings() output as plain data for _assemble and the live
    KLayout macro: ONE cell per (well kind, body net) holding all of that
    net's rings and, for PMOS, its nwell -- Magic derives a tap's type (n-tap
    inside nwell) per cell, so a ring cell without its well extracts the
    n-tap as n+ diffusion and floats the PMOS body. One body-net label per
    met1 landing pad (pin or .net datatype, as for device labels)."""
    cells = {}
    for r in ring_regions:
        kind = "P" if r["kind"] in ("p", "nwell") else "N"
        c = cells.setdefault((kind, r["net"]), {"name": f"RING_{kind}_{r['net']}",
                                                "shapes": [], "labels": []})
        for layer, reg in sorted(r["shapes"].items()):
            c["shapes"] += [[layer[0], layer[1]] + list(b) for b in _region_boxes(reg)]
        if r.get("label", True) and not r["shapes"].get(ir.MET1, ir.db.Region()).is_empty():
            # on a met1 landing pad -- every pad, so each one is a router target
            for b in _region_boxes(r["shapes"][ir.MET1]):
                c["labels"].append({"net": r["net"], "x": (b[0] + b[2]) // 2, "y": (b[1] + b[3]) // 2,
                                    "layer": list(_label_layer_for(r["net"], ports))})
    return [cells[k] for k in sorted(cells)]


def _lu_far_groups(gds_path, problem, legal, groups):
    """Groups owning a device whose diffusion fails LU.2/LU.3 in the
    assembled layout (island_rings.lu_violations)."""
    ly = pya.Layout()
    ly.read(str(gds_path))
    lu2, lu3 = ir.lu_violations(ly, ly.top_cell())
    bad = (lu2 + lu3).merged()
    if bad.is_empty():
        return set()
    far = set()
    for i, g in enumerate(groups):
        if g is None:
            continue
        box = pya.Box(int(legal.x[i]), int(legal.y[i]),
                      int(legal.x[i] + problem.W[i]), int(legal.y[i] + problem.H[i]))
        if not bad.interacting(pya.Region(box)).is_empty():
            far.add(g)
    log.info("LU reach: %d island(s) need another ring: %s", len(far), sorted(map(str, far)))
    return far


def read_pwr_grid(sp_path):
    """(nets, {net: quiet net}) from the netlist's <stem>.pwr_grid.json
    (sfp_place.tcl's sfp_write_pwr_grid_json): the nets whose labels carry
    pwr_grid=1, and the labels' shield= pairs. A net given two quiet nets is
    an error; ([], {}) without the sidecar."""
    path = pathlib.Path(sp_path).with_name(f"{pathlib.Path(sp_path).stem}.pwr_grid.json")
    if not path.exists():
        return [], {}
    data = json.loads(path.read_text())
    shield = {}
    for net, quiet in data.get("shield", []):
        if shield.get(net, quiet) != quiet:
            raise ValueError(f"net {net} has shield={shield[net]} and shield={quiet} on its labels: "
                             "give it one quiet net")
        shield[net] = quiet
    return list(data.get("nets", [])), shield


def _route_bus(sch_path):
    """The cell's route_bus list from its schematic's K {} block, or None.  Only that key is read:
    the flat path ignores the block's other floorplan keys.  A malformed value is a ValueError
    naming the schematic."""
    if sch_path is None:
        return None
    raw = circuit_classes.k_props(pathlib.Path(sch_path).read_text()).get("route_bus")
    if raw is None:
        return None
    from bench.circuits import hier_place          # hier_place imports this module
    try:
        return hier_place._floorplan_value("route_bus", raw) or None
    except ValueError as exc:
        raise ValueError(f"{sch_path}: property route_bus={raw}: {exc}") from None


def _write_placement_json(parsed, problem, legal, pcell_spec_by_instname, label_offsets,
                           display_name_by_instance, pwr_grid_nets, out_path, fills=(), rings=(),
                           symmetric_nets=(), self_symmetric_nets=(), lvs_netlist=None, current=None,
                           eco_block=None, route_gap=None, mode=None, bridges=None, pwr_grid_shield=None,
                           cell_class=None, route_bus=None):
    """Everything bench/circuits/klayout_macros/sfp_build_pcells.py needs to
    build this placement as LIVE, editable PCell instances inside KLayout's
    own running session -- a stream file (GDS/OASIS) cannot carry PCell-ness
    (confirmed empirically: is_pcell_variant() is False on any cell read
    back from one), so an in-session macro is the only way to get that.
    `current` ({name: {"sig", "nodes"}}): each instance's signature and nets
    (eco), written on every instance; `eco_block`: the incremental
    placement's eco block, written when given; `route_gap`: the island
    route gap used (nm), which an incremental placement reuses."""
    fa_by_instname = {inst["name"]: inst["nodes"] for inst in parsed["instances"]}
    formal_order = ("D", "G", "S", "B")
    formals_by_instname = {inst["name"]: inst["formals"] for inst in parsed["instances"] if "formals" in inst}

    instances = []
    labels = []
    ports = set(parsed["ports"])
    for i, name in enumerate(problem.names):
        pcell, params, side = pcell_spec_by_instname[name]
        x, y = int(legal.x[i]), int(legal.y[i])
        fx, fy = bool(legal.flip_x[i]), bool(legal.flip_y[i])
        instances.append({"name": name, "pcell": pcell, "params": params,
                           "display_name": display_name_by_instance.get(name, name),
                           "x": x, "y": y, "flip_x": fx, "flip_y": fy,
                           "w": int(problem.W[i]), "h": int(problem.H[i])})
        if current is not None:
            instances[-1].update(sig=current[name]["sig"], nodes=list(current[name]["nodes"]))
        if side and "serpentine" in side:
            # a meander resistor: sfp_layout_builder draws these shapes
            instances[-1]["array"] = {k: side[k] for k in ("rows", "shapes", "serpentine")}
        if bridges and name in bridges:
            # a diode-connected device: the met1 bridge the live build adds
            instances[-1]["bridge"] = bridges[name]
        nodes = fa_by_instname[name]
        for j, formal in enumerate(formals_by_instname.get(name, formal_order)):
            offs = label_offsets.get((i, formal))
            if offs is None:
                continue
            dx0, dy0, gl = offs
            wx, wy = _label_world_pos(dx0, dy0, x, y, problem.W[i], problem.H[i], fx, fy)
            labels.append({"net": nodes[j], "x": wx, "y": wy,
                           "layer": list(_label_layer_for(nodes[j], ports, gl))})

    # each self-symmetric net with its axis position (nm), which the router
    # cannot infer from a partner: [net, axis, position]
    centres = {name: (legal.x[i] + problem.W[i] / 2.0, legal.y[i] + problem.H[i] / 2.0)
               for i, name in enumerate(problem.names)}
    self_sym_entries = []
    for net, axis in self_symmetric_nets:
        pos = self_symmetric_axis(net, axis, parsed["instances"], centres)
        self_sym_entries.append([net, axis] + ([int(pos) if float(pos).is_integer() else float(pos)]
                                               if pos is not None else []))
    data = {"top": parsed["top"], "instances": instances,
            "labels": labels, "label_layer": list(_LABEL_LAYER),
            "pwr_grid_nets": list(pwr_grid_nets),
            # {net: quiet net}: Generate Power Grid's shield lines beside the net's straps
            "pwr_grid_shield": dict(pwr_grid_shield or {}),
            "fills": [{"layer": list(layer), "box": list(b)}
                      for layer, b in fills],
            "rings": list(rings),
            # [net1, net2, axis]: routed as mirror images
            "symmetric_nets": [list(p) for p in symmetric_nets],
            # [net, axis]: symmetric onto itself (informational:
            # the router has no single-net mirroring yet)
            "self_symmetric_nets": self_sym_entries,
            # the netlist this placement must match in LVS
            # (hanan_router's "Run Magic LVS (placement)")
            "lvs_netlist": lvs_netlist}
    if route_gap is not None:
        data["route_gap"] = route_gap
    if eco_block is not None:
        # what changed against the layout's previous state (incremental
        # placement): the linked KLayout applies just that
        data["eco"] = eco_block
    if mode is not None:
        # the request ("scratch": --from-scratch, else "eco"): the linked
        # KLayout trusts it over its message's, which a newer placement
        # written to this same file may have outdated
        data["mode"] = mode
    if cell_class is not None:
        # the cell's circuit class and traits (circuit_classes.class_record); a generic cell has neither key
        data.update(cell_class)
    if route_bus:
        # the buses the schematic's K {route_bus=...} asks for (hier_place._route_bus_value); none: no key
        data["route_bus"] = route_bus
    out_path.write_text(json.dumps(data, indent=1))


def _assemble(parsed, problem, legal, concrete_by_instname, lib_dir, label_offsets,
               display_name_by_instance, out_path, nwell_fill=(), rings=(), psdm_bridge=True):
    ly = pya.Layout()
    ly.dbu = 0.001
    top = ly.create_cell(parsed["top"])
    ports = set(parsed["ports"])

    fa_by_instname = {inst["name"]: inst["nodes"] for inst in parsed["instances"]}
    # positional formal order used by every FET instance in this module
    # (matches sp2placement._fa_map's non-diode branch: D, G, S, B); an
    # interleaved group lists its own (its nets)
    formal_order = ("D", "G", "S", "B")
    formals_by_instname = {inst["name"]: inst["formals"] for inst in parsed["instances"] if "formals" in inst}

    cell_cache = {}
    for i, name in enumerate(problem.names):
        concrete = concrete_by_instname[name]
        if concrete not in cell_cache:
            src_path = lib_dir / f"{concrete}.gds"
            # find the source GDS's own top-cell name via a throwaway
            # Layout, then merge the file into `ly` -- Layout.read()
            # reconciles layers by (gds layer, datatype), so this is safe
            # even after earlier reads populated other layers/cells.
            probe_ly = pya.Layout()
            probe_ly.read(str(src_path))
            src_top_name = probe_ly.top_cell().name

            ly.read(str(src_path))
            imported_top = ly.cell(src_top_name)
            # The cached lib/*.gds keeps its PCell's own formal-pin-name
            # labels (S/D/G/B, ...) on this exact layer -- abstract_gds()
            # needs them to derive this device's pin terminals when the
            # device is first resolved. But this assembled, top-level
            # output is what hanan_router scans for net names to complete,
            # on this same (gds, datatype): two different instances' own
            # "S" (or "D", "G", "B") label would read as one net and the
            # router would short them together trying to connect its own
            # islands. Strip them here, once per unique template, right
            # before stamping the real net-name labels below.
            for li in ly.layer_indexes():   # every formal label, any layer
                texts = [sh for sh in imported_top.shapes(li).each() if sh.is_text()]
                for sh in texts:
                    imported_top.shapes(li).erase(sh)
            bb = imported_top.bbox()
            # re-home to a local (0, 0) origin: a PCell's own bbox need not
            # start at (0, 0), but the placer's `problem.W/H` assume a
            # zero-based frame per instance. Just the offset is cached here
            # (not a wrapping cell for it) -- it's a plain translation, so
            # it composes directly into the per-instance wrapper's own
            # transform below instead of costing its own hierarchy level.
            cell_cache[concrete] = (imported_top, -bb.left, -bb.bottom)
        template_cell, home_dx, home_dy = cell_cache[concrete]

        # Per-instance wrapper cell named after the schematic instance (not
        # the shared template), so the canvas shows e.g. "M2" instead of a
        # generic template name -- lets each instance be told apart even
        # when several share the same cached template (same device size).
        # Named from the SCHEMATIC's own instname (display_name), not the
        # netlist name `name` itself -- xschem's spiceprefix=X convention
        # means those differ ("M2" vs "XM2"), and `name` is kept for the
        # net-name labels below, which do need the netlist-derived names.
        inst_cell = ly.create_cell(display_name_by_instance.get(name, name))
        inst_cell.insert(pya.CellInstArray(template_cell.cell_index(),
                                            pya.Trans(home_dx, home_dy)))

        x, y = int(legal.x[i]), int(legal.y[i])
        fx, fy = bool(legal.flip_x[i]), bool(legal.flip_y[i])
        trans = _instance_trans(x, y, fx, fy, problem.W[i], problem.H[i])
        top.insert(pya.CellInstArray(inst_cell.cell_index(), trans))

        nodes = fa_by_instname[name]
        for j, formal in enumerate(formals_by_instname.get(name, formal_order)):
            offs = label_offsets.get((i, formal))
            if offs is None:
                continue
            dx0, dy0, gl = offs
            wx, wy = _label_world_pos(dx0, dy0, x, y, problem.W[i], problem.H[i], fx, fy)
            top.shapes(ly.layer(*_label_layer_for(nodes[j], ports, gl))).insert(
                pya.Text(nodes[j], wx, wy))

    li_nwell = ly.layer(*_NWELL)
    for b in nwell_fill:
        top.shapes(li_nwell).insert(pya.Box(*b))
    # body-contact ring cells, one per island (instantiated at the origin)
    for r in rings:
        rc = ly.create_cell(r["name"])
        for L, D, x0, y0, x1, y1 in r["shapes"]:
            rc.shapes(ly.layer(L, D)).insert(pya.Box(x0, y0, x1, y1))
        top.insert(pya.CellInstArray(rc.cell_index(), pya.Trans()))
        for lb in r["labels"]:
            top.shapes(ly.layer(*lb["layer"])).insert(pya.Text(lb["net"], lb["x"], lb["y"]))
    psdm_fill = _psdm_fill(ly, top) if psdm_bridge else []
    li_psdm = ly.layer(*_PSDM)
    for b in psdm_fill:
        top.shapes(li_psdm).insert(pya.Box(*b))

    ly.write(str(out_path))
    return out_path, psdm_fill


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("netlist")
    ap.add_argument("--power", default=None,
                     help="comma-separated power net names; omit to auto-detect "
                          "bidirectional (iopin) ports from the netlist")
    ap.add_argument("--ground", default=None,
                     help="comma-separated ground net names; omit to auto-detect")
    ap.add_argument("--annotations")
    ap.add_argument("--manifest", help="default: the per-user primitive cache's "
                    "($ARJITA_PRIMITIVE_CACHE, else ~/.cache/arjita/primitives)")
    ap.add_argument("--lib-dir", help="default: the per-user primitive cache's")
    ap.add_argument("--out")
    ap.add_argument("--rings", choices=("island", "device"), default="island",
                    help="island: ring-less devices + one body-contact ring per island "
                         "(default); device: every FET carries its own guard ring")
    ap.add_argument("--island-route-gap", type=int, default=None, metavar="NM",
                    help="island mode: minimum gap between devices of one island, for "
                         f"routing (default {ir.ROUTE_GAP} nm; less packs tighter but can "
                         "leave gate pins with no room for a via)")
    ap.add_argument("--placer", choices=XSCHEM_PLACERS + ("auto",), default="auto",
                    help="auto (default): the exact pythonic placer -- CP-SAT, else the "
                         "ILP with Gurobi -- up to 9 devices, analytical above; race: the analytical NLP "
                         "and the pythonic placers at once, first to finish wins; or one by name")
    ap.add_argument("--aspect", type=float, nargs=2, default=ASPECT_WINDOW, metavar=("LOW", "HIGH"),
                    help="exact placers (and --aspect-term, --repack): keep the block's width/height within LOW..HIGH "
                         f"(default {ASPECT_WINDOW[0]:g} {ASPECT_WINDOW[1]:g})")
    ap.add_argument("--gate-tie", choices=("poly", "metal"), default="poly",
                    help="m > 1 finger arrays: join the rows' gates in poly (default) or "
                         "with met1 gate contacts on every row (lower gate resistance)")
    ap.add_argument("--no-serpentine", action="store_true",
                    help="poly resistors only as the straight PCell (no meander cell candidates)")
    ap.add_argument("--preset", choices=sorted(NLP_PRESETS) + ["stock"], default=DEFAULT_PRESET,
                    help="analytical placement: a named objective + schedule (compact: tuned for small "
                         "legalized area, fast, with symmetry constraints off; compact_sym: the same tuned "
                         f"with them on; stock: the untuned one; see NLP_PRESETS); default: {DEFAULT_PRESET}")
    ap.add_argument("--effort", choices=sorted(EFFORT) + ["auto", "none"], default=DEFAULT_EFFORT,
                    help="how hard to try, as --starts / --repack / --repack-below (given ones win): "
                         + "; ".join(f"{k}: {v['starts']} starts, " + (f"repack {v['repack']:g} s below {v['repack_below']:g}"
                                                                     if v["repack"] else "no repack")
                                     for k, v in EFFORT.items())
                         + f"; auto: high up to {AUTO_HIGH_MAX_DEVICES} devices, normal above; none: 1 start, "
                           f"no repack (default: {DEFAULT_EFFORT}). A hierarchical schematic's leaves take it too, "
                           "auto by each leaf's own device count")
    ap.add_argument("--starts", type=int, default=None, metavar="N",
                    help="analytical placement: N global placements from different seeds at once "
                         "(parallel processes), the one that legalizes smallest kept (default 1)")
    ap.add_argument("--cell-choice", choices=("search", "continuous", "continuous+search"), default="search",
                    help="analytical placement: how m > 1 devices' array shapes are chosen (see place())")
    ap.add_argument("--aspect-term", action="store_true",
                    help="analytical placement: hold the bounding box's width/height inside --aspect's "
                         "window, and prefer starts that legalize inside it")
    ap.add_argument("--repack-below", type=float, default=None, metavar="UTIL",
                    help="--repack only when the legalized placement's utilization (device area over "
                         "its box) is below UTIL, e.g. 0.7")
    ap.add_argument("--repack-stall", type=float, default=2.0, metavar="SECONDS",
                    help="--repack stops early once CP-SAT has not improved for SECONDS (default 2; 0: "
                         "run to the --repack limit)")
    ap.add_argument("--repack", type=float, default=None, metavar="SECONDS",
                    help="after the cell choice: a CP-SAT repack of the legalized placement for up to "
                         "SECONDS, kept when it legalizes smaller (default 0: off)")
    ap.add_argument("--sch-dir", help="the schematic's directory: a hierarchical schematic's leaf schematics "
                    "(symm=, interleave=) and its floorplan.json (bench/circuits/hier_place.py)")
    ap.add_argument("--previous", metavar="PATH",
                    help="the layout's state (link/layout_state-<stem>.json): place incrementally -- "
                         "unchanged devices stay, the placement JSON gets an eco block; a missing "
                         "file places from scratch")
    ap.add_argument("--from-scratch", action="store_true", help="ignore --previous: place everything anew")
    args = ap.parse_args(argv)
    args.preset = None if args.preset == "stock" else args.preset
    args.effort = None if args.effort == "none" else args.effort
    given = {k: getattr(args, k) for k in ("starts", "repack", "repack_below") if getattr(args, k) is not None}
    from bench.circuits import hier_place
    hier_top = hier_place.hierarchical_top(args.netlist)
    n_devices = None if hier_top or args.effort != "auto" else _device_count(args.netlist)
    for k, default in (("starts", 1), ("repack", 0.0), ("repack_below", None)):
        if getattr(args, k) is None:
            setattr(args, k, effort_options(args.effort, n_devices).get(k, default))
    if hier_top:
        # a hierarchical schematic: leaves placed, the rest tiled; the KLayout
        # macro loads the finished GDS (placement JSON "static_gds")
        if args.previous and not args.from_scratch:
            log.warning("--previous: a hierarchical schematic is placed from scratch (no incremental placement)")
        try:
            sch_dir = args.sch_dir or str(pathlib.Path(args.netlist).resolve().parent)
            out = pathlib.Path(args.out or pathlib.Path(args.netlist).with_name(f"{hier_top}_placed.gds"))
            plan = hier_place.load_floorplan(sch_dir, hier_top)
            # the effort level itself: hier_place resolves it per leaf (auto by its size)
            leaf = dict(given, repack_stall=args.repack_stall, preset=args.preset,
                        **({"effort": args.effort} if args.effort else {}))
            r = hier_place.place_hierarchy(args.netlist, hier_top, plan, out.parent / f"{hier_top}_hier",
                                           sch_dir=sch_dir, out_gds=out, leaf_opts=leaf)
            pj = out.with_name(f"{out.stem}.sfp_pcells.json")
            hier = r["hierarchy"]
            for c in hier["cells"].values():
                if "placement" in c:
                    c["placement"] = os.path.relpath(c["placement"], pj.parent).replace(os.sep, "/")
            top_sch = pathlib.Path(sch_dir) / f"{hier_top}.sch"
            top_class = circuit_classes.class_record(top_sch if top_sch.exists() else None)
            pj.write_text(json.dumps({"top": hier_top, "static_gds": str(out),
                                      "mode": "scratch" if args.from_scratch else "eco",
                                      **(top_class or {}),
                                      "cells": {n: list(wh) for n, wh in r["cells"].items()},
                                      "hierarchy": hier,
                                      # floorplan.json with the cells' schematic properties over it:
                                      # Route Hierarchy reads its per-cell hints from here
                                      "floorplan": plan}, indent=1))
            print(json.dumps({"status": "ok", "gds": str(out), "placement_json": str(pj), "hierarchical": True}))
            return 0
        except Exception as exc:
            print("SFP_ERROR: " + " ".join(str(exc).split()), flush=True)
            print(json.dumps({"status": "error", "message": str(exc)}))
            if isinstance(exc, ValueError):
                sys.exit(1)
            raise
    if args.manifest is None or args.lib_dir is None:
        cache_manifest, cache_lib = user_primitive_cache()
        args.manifest = args.manifest or str(cache_manifest)
        args.lib_dir = args.lib_dir or str(cache_lib)

    power = None if args.power is None else [p for p in args.power.split(",") if p]
    ground = None if args.ground is None else [g for g in args.ground.split(",") if g]
    # the cell's schematic, beside the netlist or in --sch-dir, for its circuit class
    sch = pathlib.Path(args.sch_dir or pathlib.Path(args.netlist).resolve().parent) / f"{pathlib.Path(args.netlist).stem}.sch"
    sch_path = sch if sch.exists() else None
    try:
        result = place(args.netlist, manifest_path=args.manifest, lib_dir=args.lib_dir,
                        annotations_path=args.annotations, power_ports=power,
                        ground_ports=ground, out_path=args.out, rings=args.rings,
                        route_gap=args.island_route_gap, gate_tie=args.gate_tie,
                        placer=args.placer, aspect=tuple(args.aspect),
                        cell_choice=args.cell_choice, previous=args.previous,
                        starts=args.starts, preset=args.preset, serpentine=not args.no_serpentine,
                        from_scratch=args.from_scratch, aspect_term=args.aspect_term, repack=args.repack,
                        repack_below=args.repack_below, repack_stall=args.repack_stall,
                        sch_path=sch_path)
        print(json.dumps({"status": "ok", **result}))
        return 0
    except Exception as exc:
        # one line xschem shows as is (sfp_place.tcl), whatever else was printed
        print("SFP_ERROR: " + " ".join(str(exc).split()), flush=True)
        print(json.dumps({"status": "error", "message": str(exc)}))
        if isinstance(exc, ValueError):   # a problem with the input, said in the message
            sys.exit(1)
        raise


if __name__ == "__main__":
    main()
