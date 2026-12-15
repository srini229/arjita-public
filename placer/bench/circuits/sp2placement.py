"""SPICE subckt + annotations -> ALIGN-format placement input.

See docs/superpowers/specs/2026-09-04-sky130-circuits-design.md (B1).
"""
import json
import pathlib
import re

import yaml

_SUBCKT_RE = re.compile(r"^\.subckt\s+(\S+)\s+(.*)$", re.IGNORECASE)
_PARAM_TOKEN_RE = re.compile(r"(\w+)=")
# spiral inductor (bench/primitives/gen_inductor.py, PCell ind_spiral): the
# geometry is in the model name, um with "p" for the decimal point --
# ind_t<turns>_d<outer>_w<width>_s<space>, nodes a b ct sub like the PDK's
# own sky130_fd_pr__ind_* models (which ship without a layout)
IND_MODEL_RE = re.compile(r"^ind_t(\d+)_d(\d+(?:p\d+)?)_w(\d+(?:p\d+)?)_s(\d+(?:p\d+)?)$")
IND_FORMALS = ("a", "b", "ct", "sub")


def _parse_x_line(line):
    # Terminal-node count varies by device: sky130 FETs are 4-terminal
    # X-cards (d g s b), while res_poly/mim_cap are 2-terminal (PLUS
    # MINUS). Rather than assume a fixed count, find the model-name token
    # (the first token containing "sky130_fd_pr" that isn't itself a
    # "key=value" param token) and take everything between the instance
    # name and it as the node list. resolve_device (via _pcell_for_type)
    # is the single place that decides FET-vs-2-terminal from this model
    # name -- this function does not guess a "kind" itself.
    tokens = line.split()
    name = tokens[0]
    model_idx = next((i for i, t in enumerate(tokens)
                       if ("sky130_fd_pr" in t and not _PARAM_TOKEN_RE.match(t))
                       or IND_MODEL_RE.match(t)),
                      None)
    if model_idx is None:
        raise ValueError(
            f"X-card {name!r} has no sky130_fd_pr model-name token -- only "
            f"sky130_fd_pr devices (and ind_t*_d*_w*_s* spiral inductors) are "
            f"supported by sp2placement (line: {line!r})")
    nodes = tokens[1:model_idx]
    model = tokens[model_idx]
    ind = IND_MODEL_RE.match(model)
    if ind:
        if len(nodes) != len(IND_FORMALS):
            raise ValueError(f"X-card {name!r}: an inductor has nodes {' '.join(IND_FORMALS)} (line: {line!r})")
        num = lambda v: float(v.replace("p", "."))
        return {"name": name, "nodes": nodes, "type": model, "formals": IND_FORMALS,
                "turns": int(ind.group(1)), "outer": num(ind.group(2)),
                "width": num(ind.group(3)), "space": num(ind.group(4))}
    param_str = " ".join(tokens[model_idx + 1:])

    # Split "key=val key=val ..." where a value may itself contain spaces
    # (e.g. bulk=guard ring) by cutting at each "key=" token boundary.
    matches = list(_PARAM_TOKEN_RE.finditer(param_str))
    params = {}
    for i, m in enumerate(matches):
        key = m.group(1).lower()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(param_str)
        params[key] = param_str[start:end].strip()

    def _require_float(key):
        if key not in params:
            raise ValueError(
                f"X-card {name!r} is missing required param {key!r} "
                f"(line: {line!r})")
        return float(params[key])

    result = {
        "name": name,
        "nodes": nodes,
        "type": model,
        "l": _require_float("l"),
        "w": _require_float("w"),
    }
    if "nf" in params:
        result["nf"] = int(params["nf"])
        result["bulk"] = params.get("bulk")
        if "fet" in model.lower() and result["nf"] > 1:
            # sky130_fd_pr FET models (and xschem's netlists of them) give W
            # as the device's TOTAL width; the PCell's w is the width of one
            # finger. Passing W through drew every multi-finger device nf
            # times too wide (netgen: layout W 8 vs schematic 2 at nf=4).
            # Snapped to the 5 nm manufacturing grid (40/60 -> 0.665).
            result["w_total"] = result["w"]
            result["w"] = round(result["w"] / result["nf"] * 200) / 200
    if "fet" not in model.lower() and len(nodes) == 2:
        # res/cap: name the pins, so the xschem flow labels them (with no
        # formals it assumed D/G/S/B and left PLUS/MINUS unlabelled)
        result["formals"] = ("PLUS", "MINUS")
    if "m" in params and "fet" in model.lower():
        # multiplier: m parallel copies of the nf-finger device. Laid out as
        # m*nf fingers of the same per-finger width (one row, or an array of
        # rows -- bench/primitives/gen_array.py); netgen merges parallel
        # devices on both sides, so the counts needn't match one-to-one.
        result["m"] = int(float(params["m"]))
        if result["m"] < 1:
            raise ValueError(f"X-card {name!r}: m={params['m']} must be >= 1")
    return result


def parse_subckt(sp_path):
    """Parse a single `.subckt ... .ends` block of `X`-card sky130 devices."""
    top = None
    ports = []
    instances = []
    in_subckt = False
    for raw in pathlib.Path(sp_path).read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("*"):
            continue
        m = _SUBCKT_RE.match(line)
        if m:
            top = m.group(1)
            ports = m.group(2).split()
            in_subckt = True
            continue
        if line.lower().startswith(".ends"):
            in_subckt = False
            continue
        if line.upper().startswith("X"):
            instances.append(_parse_x_line(line))
            continue
        if in_subckt:
            raise ValueError(f"{sp_path}: unrecognized card in .subckt: {line!r}")
    if top is None:
        raise ValueError(f"{sp_path}: no .subckt line found")
    return {"top": top, "ports": ports, "instances": instances}


def load_annotations(yaml_path):
    """Load and default-fill the sp2placement annotations file (spec §3.1)."""
    raw = yaml.safe_load(pathlib.Path(yaml_path).read_text())
    raw.setdefault("power_ports", [])
    raw.setdefault("ground_ports", [])
    raw.setdefault("clock_ports", [])
    raw.setdefault("symmetry", [])
    for group in raw["symmetry"]:
        group.setdefault("pairs", [])
        group.setdefault("selfsym", [])
    raw.setdefault("symmetric_nets", [])
    raw["symmetric_nets"] = _parse_symmetric_nets(raw["symmetric_nets"])
    return raw


def _parse_symmetric_nets(raw):
    """Normalise the optional ``symmetric_nets:`` yaml key.

    Each entry -> ``{"axis": "V"|"H", "net1": str, "net2": str}``; ``axis``
    defaults to ``"V"``.  Accepts a mapping (``{axis, net1, net2}``) or a
    2-/3-item sequence (``[net1, net2]`` or ``[net1, net2, axis]``).
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"symmetric_nets must be a list, got {type(raw).__name__}")
    out = []
    for entry in raw:
        if isinstance(entry, dict):
            if "net1" not in entry or "net2" not in entry:
                raise ValueError(
                    f"symmetric_nets entry missing net1/net2: {entry!r}")
            axis = entry.get("axis", "V")
            net1, net2 = entry["net1"], entry["net2"]
        elif isinstance(entry, (list, tuple)):
            if len(entry) not in (2, 3):
                raise ValueError(
                    f"symmetric_nets entry must be [net1, net2] or "
                    f"[net1, net2, axis]: {entry!r}")
            net1, net2 = entry[0], entry[1]
            axis = entry[2] if len(entry) == 3 else "V"
        else:
            raise ValueError(f"malformed symmetric_nets entry: {entry!r}")
        axis = str(axis).upper()
        if axis not in ("V", "H"):
            raise ValueError(
                f"symmetric_nets axis must be 'V' or 'H', got {axis!r}")
        if not isinstance(net1, str) or not isinstance(net2, str) or not net1 or not net2:
            raise ValueError(f"symmetric_nets entry has non-string net: {entry!r}")
        if net1 == net2:
            raise ValueError(
                f"symmetric_nets pair references the same net twice: {net1!r}")
        out.append({"axis": axis, "net1": net1, "net2": net2})
    return out


def _pcell_for_type(spice_type):
    if "nfet" in spice_type:
        return "nfet"
    if "pfet" in spice_type:
        return "pfet"
    if "res_generic_po" in spice_type or "res_poly" in spice_type:
        return "res_poly"
    if "cap_mim" in spice_type:
        return "mim_cap"
    if IND_MODEL_RE.match(spice_type):
        return "ind_spiral"
    raise ValueError(f"unrecognized device type {spice_type!r}")


def _mim_cap_pcell_type(spice_type):
    """The mim_cap PCell's own `type` param takes exactly one of two
    PCell-internal strings ("sky130_fd_pr__model__cap_mim" /
    "..._cap_mim_m4"), NOT the SPICE X-card model name
    ("sky130_fd_pr__cap_mim_m3_1"/"_m3_2"). draw_mim_cap's PLUS/MINUS met1
    pin drop (bench/pdk/.../draw_cap.py) only fires when `type` matches one
    of those two internal strings exactly -- passing the raw SPICE name
    through silently skips the pin drop and produces a GDS with no
    PLUS/MINUS pins at all. Only the m3 (met3/met4) variant's SPICE model
    exists in this PDK; there is no cap_mim_m4 subckt to map to the m4
    PCell type.
    """
    if "cap_mim_m3" in spice_type:
        return "sky130_fd_pr__model__cap_mim"
    raise ValueError(f"no mim_cap PCell type mapping for {spice_type!r}")


def _device_key(entry):
    p = entry["params"]
    # res_poly's PCell param is `len`, not `l` (see resolve_device) -- fall
    # back to it so this doesn't KeyError on a res_poly entry.
    length = p.get("l", p.get("len", p.get("outer")))
    # `kind` defaults to "fet" for every entry that predates this task (no
    # explicit `kind:` in manifest.yaml, same default gen_primitive.py's
    # load_manifest applies) -- and is included so a res/cap can never
    # collide on key with a FET that coincidentally matches every other
    # field.
    return (entry["pcell"], p["type"], p.get("w", p.get("width")), length, p.get("bulk"),
            entry.get("kind", "fet"), entry.get("diode", False))


def _abstract_name(pcell, w, l):
    def fmt(v):
        # Whole-valued floats render without the trailing ".0" (matches the
        # existing manifest's W1/W2/L1 naming); fractional values keep their
        # digits with "." -> "P" (0.15 -> "0P15", 0.3 -> "0P3").
        if float(v).is_integer():
            return str(int(v))
        return str(v).replace(".", "P")
    prefix = {"nfet": "NFET", "pfet": "PFET",
              "res_poly": "RES", "mim_cap": "CAP"}[pcell]
    return f"{prefix}_W{fmt(w)}_L{fmt(l)}"


# {path: (stat key, parsed manifest)}: resolve_device runs once per instance,
# and a round-trip (comment-preserving) YAML parse of the manifest took ~0.1 s
# each -- about a second of every placement for strong_arm_latch's 9 devices.
# Keyed on mtime + size, so an edit from outside is reloaded; resolve_device
# updates the entry itself after writing the file.
_MANIFEST_CACHE = {}


def _stat_key(path):
    st = pathlib.Path(path).stat()
    return st.st_mtime_ns, st.st_size


def _load_manifest_cached(manifest_path, manifest_yaml):
    key, hit = _stat_key(manifest_path), _MANIFEST_CACHE.get(str(manifest_path))
    if hit and hit[0] == key:
        return hit[1]
    raw = manifest_yaml.load(manifest_path.read_text())
    _MANIFEST_CACHE[str(manifest_path)] = (key, raw)
    return raw


# A cell's abstract (<cell>.json) records the entry params it was drawn with
# under this key. An entry's params are shared by all its finger counts and
# are what the placement JSON hands KLayout to draw (xschem_place's
# _load_device_params), while a device's outline and label positions come from
# the cached cell: the two must be the same drawing.
DRAWN_WITH = "drawn_with"


def _plain(params):
    """A manifest entry's params as plain JSON values (round-trip YAML types
    otherwise)."""
    return json.loads(json.dumps(dict(params)))


def _cell_job(entry, nf, lib_dir):
    """(name, draw, finish) for klrun.draw_cells: the entry's `nf`-finger
    cell -- GDS, abstract, LEF -- (re)drawn from the entry's params as they
    are when it runs, which the abstract records (DRAWN_WITH)."""
    from bench.primitives import gen_primitive, gen_layers, abstract as _abstract

    concrete = gen_primitive.concrete_name(entry["abstract"], nf, 1)
    gds_path = lib_dir / f"{concrete}.gds"
    # `kind` defaults to "fet" for pre-existing entries that carry no explicit
    # `kind:` field (matches gen_primitive.py's load_manifest default).
    loadable_entry = {"abstract": entry["abstract"], "pcell": entry["pcell"],
                       "kind": entry.get("kind", "fet"), "params": entry["params"],
                       "pins": entry["pins"], "variants": [(nf, 1)],
                       "diode": bool(entry.get("diode", False)),
                       "group": None}

    def draw():
        gen_primitive.draw(loadable_entry, (nf, 1), lib_dir)

    def finish():
        gen_primitive.bridge(loadable_entry, gds_path)
        layers = gen_layers.build()
        leaf = _abstract.abstract_gds(str(gds_path), layers, set(entry["pins"]))
        leaf[DRAWN_WITH] = _plain(entry["params"])
        (lib_dir / f"{concrete}.json").write_text(json.dumps(leaf, indent=1))
        _abstract.write_lef(str(gds_path), layers, str(lib_dir / f"{concrete}.lef"))

    return concrete, draw, finish


def _draw_cell(entry, nf, lib_dir):
    """(Re)draw the entry's `nf`-finger cell now (_cell_job)."""
    from bench.pdk import klrun
    klrun.draw_cells([_cell_job(entry, nf, lib_dir)])


def _cell_is_stale(entry, nf, lib_dir):
    """Whether the entry's cached `nf`-finger cell was drawn with other params
    than the entry has now (or has no readable abstract).

    A cell from before the record (DRAWN_WITH) is trusted, with one exception:
    the single-finger cell of a FET entry whose gate contacts are "top". Until
    the fix that added the record, resolve_device turned an entry "top" at its
    first multi-finger device and left the single-finger cell it had already
    cached as drawn ("alternating": taps above and below, 350 nm taller), so
    such a cell may be either drawing. A multi-finger cell is drawn after the
    turn, and nothing else changes an entry's params."""
    from bench.primitives import gen_primitive

    leaf_path = lib_dir / f"{gen_primitive.concrete_name(entry['abstract'], nf, 1)}.json"
    try:
        leaf = json.loads(leaf_path.read_text())
    except (OSError, ValueError):
        return True
    if DRAWN_WITH not in leaf:
        return (entry.get("kind", "fet") == "fet" and nf == 1
                and entry["params"].get("gate_con_pos") == "top")
    return leaf[DRAWN_WITH] != _plain(entry["params"])


def resolve_device(instance, manifest_path, lib_dir, diode=False, gate_tie="poly", gate_every=0, want=None,
                   serpentine=False):
    """Look up (or create) the A-manifest device + variant this instance
    needs, generating the concrete GDS/JSON/LEF if it doesn't exist yet.
    `want`: layout-only fet_array parameters to offer an array for too
    (_array_variants).

    See docs/superpowers/specs/2026-09-04-sky130-circuits-design.md §3.2.
    """
    return resolve_devices([{"instance": instance, "diode": diode, "gate_every": gate_every, "want": want}],
                           manifest_path, lib_dir, gate_tie=gate_tie, serpentine=serpentine)[0]


def resolve_devices(requests, manifest_path, lib_dir, gate_tie="poly", serpentine=False, also=()):
    """resolve_device for every one of `requests` ([{"instance", "diode",
    "gate_every", "want"}]): their records, in order.

    The manifest first, for all of them (_device_entry). Then the cells
    `lib_dir` lacks, in two rounds of KLayout runs side by side
    (klrun.draw_cells) instead of one run after another: every device's own
    cell -- and `also`, more cell jobs for that round (the interleaved
    groups') -- then the arrays of the m > 1 devices, which are sized from
    their single row's outline."""
    from bench.pdk import klrun
    from bench.primitives import gen_primitive, _diode_short

    manifest_path = pathlib.Path(manifest_path)
    lib_dir = pathlib.Path(lib_dir)
    heads = [_device_entry(r["instance"], manifest_path, lib_dir, r.get("diode", False)) for r in requests]

    def row_gds(entry, nf):
        return lib_dir / f"{gen_primitive.concrete_name(entry['abstract'], nf, 1)}.gds"

    cells = list(also)
    for entry, nf, _pcell, _pcell_type in heads:
        gds_path = row_gds(entry, nf)
        if (not gds_path.exists() or (entry.get("diode") and not _diode_short.sidecar_path(gds_path).exists())
                or _cell_is_stale(entry, nf, lib_dir)):
            # (a diode cell from before its bridge sidecar: the live build needs
            # it; a cell drawn with other params than the entry's: _cell_is_stale)
            cells.append(_cell_job(entry, nf, lib_dir))
    klrun.draw_cells(cells)

    arrays, cells = [], []
    for r, (entry, nf, pcell, _pcell_type) in zip(requests, heads):
        names = None
        if pcell in ("nfet", "pfet") and r["instance"].get("m", 1) > 1:
            names, jobs = _array_cells(entry, lib_dir, nf, row_gds(entry, nf), gate_tie,
                                       r.get("gate_every", 0), want=r.get("want"))
            cells += jobs
        arrays.append(names)
    klrun.draw_cells(cells)

    out = []
    for r, (entry, nf, pcell, pcell_type), names in zip(requests, heads, arrays):
        concretes = [gen_primitive.concrete_name(entry["abstract"], nf, 1)]
        pins = entry["pins"]
        if names is not None:
            if (r.get("want") or {}).get("gr") and names:
                # a designer's own guard ring: only ringed arrays (the single row
                # has none), whose ring pads are the body pin B
                concretes, pins = names, dict(pins, B="B")
            else:
                concretes += names
        if serpentine and pcell == "res_poly" and "res_generic_po" in pcell_type:
            # the placer's cell choice may fold it (xschem_place); off for the
            # other callers, whose cell is the straight resistor
            concretes += _serpentine_variants(entry, lib_dir)
        # `kind` defaults to "fet" for pre-existing entries that predate this
        # task and carry no explicit `kind:` field (matches gen_primitive.py's
        # load_manifest default).
        out.append({"abstract": entry["abstract"], "nf": nf, "pins": pins,
                    "kind": entry.get("kind", "fet"), "concretes": concretes})
    return out


def _device_entry(instance, manifest_path, lib_dir, diode=False):
    """(entry, nf, pcell, pcell type): the A-manifest device this instance
    needs, looked up or created, with its [nf, 1] variant -- the manifest
    written when that changed it. Its cells are resolve_devices' to draw."""
    from bench.primitives import gen_primitive
    from ruamel.yaml import YAML
    from ruamel.yaml.comments import CommentedMap, CommentedSeq

    # Round-trip YAML (load+dump) used only for manifest.yaml mutation below:
    # it must preserve the file's comments and flow-style mappings, which
    # plain yaml.safe_load/safe_dump destroys. Imported locally so importing
    # this module never requires ruamel.yaml to be installed.
    _manifest_yaml = YAML()
    _manifest_yaml.preserve_quotes = True
    _manifest_yaml.width = 4096  # long flow mappings must not line-wrap
    _manifest_yaml.indent(mapping=2, sequence=4, offset=2)  # matches manifest.yaml's
                                                              # existing "  - abstract:" style

    raw = _load_manifest_cached(manifest_path, _manifest_yaml)
    raw.setdefault("devices", CommentedSeq())

    # `instance.get("kind")` (if present at all) is leftover test-fixture
    # context and must never be consulted here -- _pcell_for_type(type) on
    # the real sky130 model-name string is the single authoritative source
    # of whether this instance is a FET or a 2-terminal res/cap device.
    pcell = _pcell_for_type(instance["type"])
    is_fet = pcell in ("nfet", "pfet")
    # The PCell's own `type` param value -- identity for nfet/pfet/res_poly
    # (their PCell type choices literally are the sky130 SPICE model
    # names), but translated for mim_cap (see _mim_cap_pcell_type).
    pcell_type = (_mim_cap_pcell_type(instance["type"]) if pcell == "mim_cap"
                  else instance["type"])
    is_ind = pcell == "ind_spiral"

    if diode and not is_fet:
        raise ValueError(
            f"diode=True is only valid for a FET instance; {instance['type']!r} "
            f"resolves to pcell {pcell!r} (a 2-terminal res/cap device)")

    if is_fet:
        m = instance.get("m", 1)
        nf = instance.get("nf", 1) * m          # all the device's fingers
        bulk = instance.get("bulk") or "guard ring"
        if m > 1 and bulk != "None":
            raise ValueError(
                f"{instance['name']}: m={m} is laid out as a ring-less finger "
                f"array; it needs island body rings (xschem_place --rings island)")
        key = (pcell, pcell_type, instance["w"], instance["l"], bulk, "fet", diode)
    elif is_ind:
        nf, bulk = 1, None
        key = (pcell, pcell_type, instance["width"], instance["outer"], None, "ind", False)
    else:
        if pcell == "mim_cap" and (instance["l"] > 2.6 or instance["w"] > 2.6):
            raise ValueError(
                f"mim_cap l={instance['l']}/w={instance['w']} exceeds the "
                f"~2.6um single-unit DRC ceiling (P3's route_to_m1 clearance "
                f"doesn't scale for sky130's wide-metal rule above that size) "
                f"-- tile multiple smaller unit caps in the circuit netlist "
                f"instead of one large one")
        nf = 1
        bulk = None
        kind_for_key = "res" if pcell == "res_poly" else "cap"
        key = (pcell, pcell_type, instance["w"], instance["l"], bulk,
               kind_for_key, False)

    entry = None
    for d in raw["devices"]:
        if _device_key(d) == key:
            entry = d
            break

    created_entry = False
    if entry is None:
        abstract_name = (instance["type"].upper() if is_ind
                         else _abstract_name(pcell, instance["w"], instance["l"]))
        ringless = is_fet and bulk == "None"
        if diode:
            abstract_name += "_DIODE"
        if ringless:
            # no guard ring / body tap of its own: the island ring the
            # placer flow draws around a group of these is their body contact
            abstract_name += "_NR"
        for d in raw["devices"]:
            if d["abstract"] == abstract_name and _device_key(d) != key:
                raise ValueError(
                    f"abstract name {abstract_name!r} already used by a "
                    f"different device: existing key {_device_key(d)!r}, "
                    f"new key {key!r} -- _abstract_name needs to encode more "
                    f"of the device identity")
        if is_fet:
            params = CommentedMap({"type": instance["type"], "w": instance["w"],
                                    "l": instance["l"], "bulk": bulk})
            if diode:
                pins = CommentedMap({"G": "G", "S": "S", "B": "B"})
            else:
                pins = CommentedMap({"D": "D", "G": "G", "S": "S", "B": "B"})
            if ringless:
                del pins["B"]
            kind = "fet"
        elif is_ind:
            params = CommentedMap({"type": pcell_type, "turns": instance["turns"], "outer": instance["outer"],
                                    "width": instance["width"], "space": instance["space"]})
            pins = CommentedMap({"a": "a", "b": "b", "ct": "ct"})      # sub: the substrate, no pin
            kind = "ind"
        elif pcell == "res_poly":
            params = CommentedMap({"type": pcell_type, "len": instance["l"],
                                    "w": instance["w"], "gr": True})
            pins = CommentedMap({"PLUS": "PLUS", "MINUS": "MINUS"})
            kind = "res"
        else:  # mim_cap
            params = CommentedMap({"type": pcell_type, "l": instance["l"],
                                    "w": instance["w"]})
            pins = CommentedMap({"PLUS": "PLUS", "MINUS": "MINUS"})
            kind = "cap"
        params.fa.set_flow_style()
        pins.fa.set_flow_style()
        variants = CommentedSeq()
        variants.fa.set_flow_style()
        entry = CommentedMap({"abstract": abstract_name, "pcell": pcell,
                               "kind": kind, "params": params, "pins": pins,
                               "variants": variants})
        if diode:
            entry["diode"] = True
        raw["devices"].append(entry)
        created_entry = True

    # nf>1 needs gate_con_pos="top" (not the pcell's "alternating" default) or
    # the multi-finger gate splits into disjoint nets -- force it on the
    # entry's params regardless of whether this is a brand-new entry or an
    # existing single-finger entry that is only now being asked for nf>1.
    # Meaningless for res/cap (nf is always 1 there).
    params_changed = False
    if is_fet and nf > 1 and entry["params"].get("gate_con_pos") != "top":
        entry["params"]["gate_con_pos"] = "top"
        entry["params"].setdefault("inter_sd_l", 0.49)
        params_changed = True

    variant = [nf, 1]
    variant_added = False
    if variant not in [list(v) for v in entry["variants"]]:
        rt_variant = CommentedSeq(variant)
        rt_variant.fa.set_flow_style()
        entry["variants"].append(rt_variant)
        variant_added = True

    if created_entry or variant_added or params_changed:
        with manifest_path.open("w") as f:
            _manifest_yaml.dump(raw, f)
        _MANIFEST_CACHE[str(manifest_path)] = (_stat_key(manifest_path), raw)

    if params_changed:
        # The cells the entry had cached were drawn with its old gate
        # contacts. Redrawn here, not on their next use: a single-finger
        # device an earlier call resolved for this very netlist is not
        # resolved again, and its params in the placement JSON are the
        # entry's as they end up. (A cell this resolve_devices call has yet to
        # draw is not there to redraw: it is drawn "top" once.)
        # (After the manifest is written: if this is cut short, the entry is
        # "top" and _cell_is_stale redraws its single-finger cell on next use.)
        for vnf, vm in [list(v) for v in entry["variants"]]:
            if vm == 1 and (lib_dir / f"{gen_primitive.concrete_name(entry['abstract'], vnf, 1)}.gds").exists():
                _draw_cell(entry, vnf, lib_dir)

    return entry, nf, pcell, pcell_type


def _serpentine_variants(entry, lib_dir):
    """Concrete names of the meander cells (gen_serpentine) offered for a
    poly resistor besides its straight PCell: the leg counts
    gen_serpentine.pick_legs_set picks, each generated (GDS + .array.json +
    LEF/JSON) on first use. Not manifest variants, like the FET arrays.
    res_generic_po only: the meander draws poly + the 66/13 body marker,
    not the implants other poly resistors carry over their body."""
    import json
    from bench.primitives import gen_layers, gen_serpentine, gen_array, abstract as _abstract

    p = entry["params"]
    out = []
    for legs in gen_serpentine.pick_legs_set(float(p["len"]), float(p["w"])):
        concrete = gen_serpentine.serpentine_name(entry["abstract"], legs)
        gds = lib_dir / f"{concrete}.gds"
        side = gen_array.sidecar_path(gds)
        if (not gds.exists() or not side.exists()        # or drawn before the poly.9 gaps
                or json.loads(side.read_text()).get("serpentine", {}).get("rev") != gen_serpentine.REV):
            gen_serpentine.generate(p["type"], float(p["w"]), float(p["len"]), legs, gds)
            layers = gen_layers.build()
            leaf = _abstract.abstract_gds(str(gds), layers, set(entry["pins"]))
            (lib_dir / f"{concrete}.json").write_text(json.dumps(leaf, indent=1))
            _abstract.write_lef(str(gds), layers, str(lib_dir / f"{concrete}.lef"))
        out.append(concrete)
    return out


def _array_variants(entry, lib_dir, fingers, row_gds, gate_tie, gate_every=0, want=None):
    """_array_cells' names, the arrays it finds missing drawn now."""
    from bench.pdk import klrun
    out, cells = _array_cells(entry, lib_dir, fingers, row_gds, gate_tie, gate_every, want=want)
    klrun.draw_cells(cells)
    return out


def _array_cells(entry, lib_dir, fingers, row_gds, gate_tie, gate_every=0, want=None):
    """(names, cell jobs for klrun.draw_cells): the names of the multi-row
    arrays offered for a `fingers`-finger FET, and a job for each one
    `lib_dir` lacks.

    Concrete names of the multi-row arrays (gen_array) offered for a
    `fingers`-finger FET besides its single row `row_gds`: the row counts
    gen_array.pick_rows picks from the single row's size, each generated
    (GDS + .array.json + LEF/JSON) on first use. Not recorded as manifest
    variants: gen_primitive.main() would rebuild a [fingers, rows] variant as
    one plain PCell under the array's name. `want` (layout-only fet_array
    parameters, as a canvas edit left them: rows, gate_tie, gate_every,
    gate_bottom, sym_sd): that array too, when its rows fit `fingers`; its
    row gap stays the island's. want["gr"]: every array with its own guard
    ring (gen_array's _GR cells, pin B on the ring's pads)."""
    import json
    from bench.primitives import gen_layers, gen_array, abstract as _abstract
    from bench.circuits import island_rings as ir

    gap = ir.GAP_PP if entry["pcell"] == "pfet" else ir.GAP_NN
    row = json.loads((lib_dir / f"{row_gds.stem}.json").read_text())["bbox"]

    gr = bool((want or {}).get("gr"))       # every variant with the designer's own ring
    cells = []

    def _make(rows, tie, every, bottom, sym):
        concrete = gen_array.array_name(entry["abstract"], fingers, rows, tie, every, bottom, sym, gr)
        gds = lib_dir / f"{concrete}.gds"
        side = gen_array.sidecar_path(gds)
        if (not gds.exists() or not side.exists()
                or "nrows" not in json.loads(side.read_text())):     # pre-live-array sidecar
            spec = {"pcell": entry["pcell"], "params": dict(entry["params"]),
                    "diode": bool(entry.get("diode", False))}
            pins = set(entry["pins"]) | ({"B"} if gr else set())

            def draw():
                gen_array.generate(spec, fingers, rows, gap, gds, tie, every, bottom, sym, gr)

            def finish():
                layers = gen_layers.build()
                leaf = _abstract.abstract_gds(str(gds), layers, pins)
                (lib_dir / f"{concrete}.json").write_text(json.dumps(leaf, indent=1))
                _abstract.write_lef(str(gds), layers, str(lib_dir / f"{concrete}.lef"))

            cells.append((concrete, draw, finish))
        return concrete

    out = [_make(rows, gate_tie, gate_every, False, False)
           for rows in gen_array.pick_rows(fingers, row[2] - row[0], row[3] - row[1], gap) if rows > 1]
    rows = int((want or {}).get("rows") or 1)
    if 2 <= rows <= fingers // gen_array.MIN_ROW_FINGERS:
        concrete = _make(rows, want.get("gate_tie", gate_tie), int(want.get("gate_every") or 0),
                         bool(want.get("gate_bottom", False)), bool(want.get("sym_sd", False)))
        if concrete not in out:
            out.append(concrete)
    return out, cells


def _fa_map(instance, pins):
    # pins maps formal (D/G/S/B, or PLUS/MINUS) -> formal; A's single-device
    # cells use an identity map, so the SPICE node order lines up directly
    # with the nodes list `_parse_x_line` produced (d,g,s,b for FETs;
    # PLUS,MINUS for 2-terminal res/cap).
    if "formals" in instance:                     # an interleaved group: its nets are its pins
        return [{"formal": pins[f], "actual": n} for f, n in zip(instance["formals"], instance["nodes"])
                if f in pins]                     # an inductor's sub is no pin
    if set(pins) == {"PLUS", "MINUS"}:
        return [{"formal": "PLUS", "actual": instance["nodes"][0]},
                {"formal": "MINUS", "actual": instance["nodes"][1]}]
    if set(pins) in ({"G", "S", "B"}, {"G", "S"}):          # diode-connected FET
        d, g, s, b = instance["nodes"]
        assert d == g, "diode fa_map on a non-diode instance"
        out = [{"formal": "G", "actual": g}, {"formal": "S", "actual": s}]
        return out + ([{"formal": "B", "actual": b}] if "B" in pins else [])
    # a ring-less FET (_NR) has no B pin: its body is the island ring's net
    formals = [f for f in ("D", "G", "S", "B") if f in pins]
    return [{"formal": pins[f], "actual": instance["nodes"][("D", "G", "S", "B").index(f)]}
            for f in formals]


def build_outputs(parsed, annotations, manifest_path, lib_dir, gate_tie="poly", layout_params=None,
                  serpentine=False):
    """Resolve every instance and emit the sfp.netlist-consumable pair
    (netlist_json dict, .map lines). See spec §3.3. `layout_params`:
    {instance name: {live_arrays.LAYOUT_ONLY key: value}}, the layout-only
    fet_array parameters an incremental placement adopts from the canvas --
    their array (or group row count) is offered too."""
    layout_params = layout_params or {}
    if annotations["top"] != parsed["top"]:
        raise ValueError(
            f"annotations top {annotations['top']!r} does not match "
            f".subckt top {parsed['top']!r}")

    instance_names = {inst["name"] for inst in parsed["instances"]}
    for group in annotations["symmetry"]:
        for pair in group["pairs"]:
            for name in pair:
                if name not in instance_names:
                    raise ValueError(
                        f"symmetry annotation references unknown instance "
                        f"{name!r} (not in .subckt {parsed['top']!r})")
        for name in group["selfsym"]:
            if name not in instance_names:
                raise ValueError(
                    f"symmetry annotation references unknown instance "
                    f"{name!r} (not in .subckt {parsed['top']!r})")

    port_names = set(parsed["ports"])
    for key in ("power_ports", "ground_ports", "clock_ports"):
        for name in annotations[key]:
            if name not in port_names:
                raise ValueError(
                    f"{key} annotation references unknown port {name!r} "
                    f"(not in .subckt {parsed['top']!r} ports)")

    # every instance's cells, the missing ones drawn together (resolve_devices)
    resolved_by_name = {}
    group_cells, requests = [], []
    for inst in parsed["instances"]:
        if "members" in inst:                   # an interleaved group (interleave_groups.merge)
            from bench.circuits import interleave_groups
            r, jobs = interleave_groups.cells(inst, lib_dir,
                                              want_rows=layout_params.get(inst["name"], {}).get("rows"),
                                              want_gr=bool(layout_params.get(inst["name"], {}).get("gr")))
            resolved_by_name[inst["name"]] = r
            group_cells += jobs
            continue
        requests.append({"instance": inst,
                         "diode": "nf" in inst and inst["nodes"][0] == inst["nodes"][1],
                         # gate_contacts=N on the device: its arrays get gate contacts every N rows
                         "gate_every": int(inst.get("gate_contacts", 0) or 0),
                         "want": layout_params.get(inst["name"])})
    records = resolve_devices(requests, manifest_path, lib_dir, gate_tie=gate_tie, serpentine=serpentine,
                              also=group_cells)
    for req, r in zip(requests, records):
        resolved_by_name[req["instance"]["name"]] = r
    seen_map_lines = {}
    for inst in parsed["instances"]:
        r = resolved_by_name[inst["name"]]
        for concrete in r.get("concretes", [f"{r['abstract']}_X{r['nf']}_Y1"]):
            seen_map_lines[concrete] = f"{r['abstract']} {concrete}.gds"

    instances_json = []
    for inst in parsed["instances"]:
        r = resolved_by_name[inst["name"]]
        instances_json.append({
            "instance_name": inst["name"],
            "abstract_template_name": r["abstract"],
            "fa_map": _fa_map(inst, r["pins"]),
        })

    constraints = []
    if annotations["power_ports"]:
        constraints.append({"constraint": "PowerPorts",
                             "ports": annotations["power_ports"], "propagate": True})
    if annotations["ground_ports"]:
        constraints.append({"constraint": "GroundPorts",
                             "ports": annotations["ground_ports"], "propagate": True})
    if annotations["clock_ports"]:
        constraints.append({"constraint": "ClockPorts",
                             "ports": annotations["clock_ports"], "propagate": True})
    for group in annotations["symmetry"]:
        pairs = [list(p) for p in group["pairs"]] + [[s] for s in group["selfsym"]]
        constraints.append({"constraint": "SymmetricBlocks", "pairs": pairs,
                             "direction": group["axis"]})

    # Spread: a matched-capacitor array (>= 2 ``kind: cap`` instances wired
    # across the same net pair) is given a horizontal edge-to-edge minimum
    # separation. Without it the placer area-packs the identical cells
    # wall-to-wall and their met3 bottom plates share an edge -> magic merges
    # the plates on extraction and the array collapses to a single node,
    # dropping the other terminal's net (issue L8). 400 nm clears m3.spacing
    # (300 nm) with margin.
    cap_arrays = {}
    for inst in parsed["instances"]:
        r = resolved_by_name[inst["name"]]
        if r["kind"] == "cap" and len(set(inst["nodes"])) == 2:
            cap_arrays.setdefault(frozenset(inst["nodes"]), []).append(inst["name"])
    for names in cap_arrays.values():
        if len(names) >= 2:
            # vertical: stack the array in a column. Analog floorplans that
            # carry a big resistor bar (feedback dividers) end up very tall and
            # narrow, and a horizontal cap strip fights that aspect hard enough
            # to make routing intractable; a vertical strip runs with the grain.
            constraints.append({"constraint": "Spread",
                                "instances": sorted(names),
                                "direction": "vertical", "distance": 400})

    # DeviceCluster: keep FET instances sharing the exact same SPICE model
    # (well type AND Vt flavor both -- sky130_fd_pr__pfet_01v8 vs
    # ..._pfet_01v8_lvt are different groups, since inst["type"] is the
    # raw model string) in a non-interleaving band, so wirelength-driven
    # placement doesn't scatter same-implant devices across the floorplan.
    # Observed on a real strong-arm-latch: a reset pfet sharing CLK with
    # the tail nfet ended up sandwiched inside an NMOS stack, between two
    # separate PMOS rows, with nothing in the objective valuing same-well
    # grouping. Soft preference (sfp.costs.DeviceCluster), opt-in via
    # NLPConfig.use_cluster -- harmless, inert data for any other consumer.
    #
    # `groups` list ORDER is the bottom-to-top rank DeviceCluster chains
    # (its own docstring): nfet types sort before pfet types (a plain
    # substring check on the raw model name -- every sky130 FET model here
    # spells it out, e.g. "sky130_fd_pr__nfet_01v8"), then alphabetically
    # by model name so multiple Vt flavors of the same well get a fixed,
    # reproducible order too (untested beyond that determinism -- no
    # benchmark circuit here currently mixes Vt flavors of one well type).
    fet_type_groups = {}
    for inst in parsed["instances"]:
        if resolved_by_name[inst["name"]]["kind"] == "fet":
            fet_type_groups.setdefault(inst["type"], []).append(inst["name"])
    ranked_types = sorted(fet_type_groups, key=lambda t: ("pfet" in t, t))
    device_clusters = [sorted(fet_type_groups[t]) for t in ranked_types
                       if len(fet_type_groups[t]) >= 2]
    if device_clusters:
        constraints.append({"constraint": "DeviceCluster", "groups": device_clusters,
                             "direction": "V"})

    # symmetric_nets: route-time mirror-symmetry guide for matched nets (e.g. a
    # differential pair's two halves).  sfp.netlist does NOT consume this key
    # (it acts only on SymmetricBlocks); the sole consumer is hanan_router,
    # which reads a DIFFERENT representation -- a per-module NDR pair-array --
    # so bench.harness.run_flow translates this constraint dict into that NDR.
    net_set = set(parsed["ports"])
    for inst in parsed["instances"]:
        net_set.update(inst["nodes"])
    for sn in annotations.get("symmetric_nets", []):
        for name in (sn["net1"], sn["net2"]):
            if name not in net_set:
                raise ValueError(
                    f"symmetric_nets annotation references unknown net "
                    f"{name!r} (not in .subckt {parsed['top']!r})")
        constraints.append({"constraint": "SymmetricNets",
                             "direction": sn["axis"],
                             "pairs": [[sn["net1"], sn["net2"]]],
                             "net1": sn["net1"], "net2": sn["net2"]})

    # global_signals: the placer (sfp.placer.analytical_place) reads this as a
    # list of {prefix, formal, actual} dicts, NOT bare net names -- ground is
    # supply0, power is supply1, matching inputs_symm_1/*.netlist.json and the
    # ALIGN examples. load_input_data itself never touches the field, which is
    # why the round-trip tests didn't catch the bare-string form.
    global_signals = [
        {"prefix": "global_power", "formal": f"supply{i}", "actual": net}
        for i, net in enumerate(annotations["ground_ports"] + annotations["power_ports"])
    ]

    netlist_json = {
        "global_signals": global_signals,
        "modules": [{
            "name": parsed["top"],
            "parameters": parsed["ports"],
            "constraints": constraints,
            "instances": instances_json,
        }],
    }
    return {"netlist_json": netlist_json,
            "map_lines": sorted(seen_map_lines.values()),
            # the concrete cells each instance may be placed as: its single
            # device, plus (m > 1) the finger arrays of other aspect ratios
            "concretes": {name: r.get("concretes", [f"{r['abstract']}_X{r['nf']}_Y1"])
                          for name, r in resolved_by_name.items()}}


def main(sp_path, yaml_path, manifest_path, lib_dir, out_dir):
    """CLI entry: `python3 -m bench.circuits.sp2placement <sp> <yaml> <out_dir>`
    (manifest_path/lib_dir default to A's committed bench/primitives/{manifest.yaml,lib})."""
    import json

    parsed = parse_subckt(sp_path)
    ann = load_annotations(yaml_path)
    out = build_outputs(parsed, ann, manifest_path, lib_dir)

    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = pathlib.Path(sp_path).stem
    (out_dir / f"{stem}.netlist.json").write_text(
        json.dumps(out["netlist_json"], indent=2))
    (out_dir / f"{stem}.map").write_text(
        "\n".join(out["map_lines"]) + "\n")
    print(f"wrote {stem}.netlist.json + .map to {out_dir}")


if __name__ == "__main__":
    import sys
    _here = pathlib.Path(__file__).resolve().parent
    default_manifest = _here.parent / "primitives" / "manifest.yaml"
    default_lib = _here.parent / "primitives" / "lib"
    sp_arg, yaml_arg, out_arg = sys.argv[1], sys.argv[2], sys.argv[3]
    main(sp_arg, yaml_arg, str(default_manifest), str(default_lib), out_arg)
