"""Circuit classes and traits: the data files in classes/ and their loader.

A trait is one kind of need (matched devices, a regular array, ...) and names the existing settings
and KLayout commands that serve it; a class is a named set of traits plus default values.  Both are
JSON files in classes/ (traits.json holds every trait; one file per class), so adding a class is
adding a file; a user's own classes in ~/.config/arjita/classes/ and in each directory of
$ARJITA_CLASSES (later wins, a class replaced whole by name) are read after the built-in ones.  Plain stdlib; xschem's Tcl and KLayout's macros only render what is read here.
suggest() proposes a class for a cell from its netlist (the parsers and topology load lazily).
"""
import inspect
import json
import logging
import os
import re
import statistics
import sys
from pathlib import Path

log = logging.getLogger(__name__)

CLASSES_DIR = Path(__file__).resolve().parent / "classes"

# The commands every class's KLayout menu carries, whatever its traits.
GENERIC_COMMANDS = ("Route Net", "Route All Nets", "Nets Panel", "Run Magic LVS (placement)",
                    "Export design (.arjita)", "Open Schematic")

SCHEMA_VERSION = 1      # every data file says "version": 1; a higher one is a newer program's

TRAIT_KEYS = {"name", "title", "cell_keys", "instance_keys", "klayout"}
CLASS_REQUIRED = {"version", "name", "title", "order", "traits", "presets", "setup"}
CLASS_KEYS = CLASS_REQUIRED | {"roles"}
ROLE_KEYS = {"title", "preset"}
# A setup id that is applied by the code outside setup_actions (the applier runs Detect first).
NO_ACTION_SETUP = frozenset({"detect"})


class ClassDataError(ValueError):
    """A class or trait data file is malformed; the message names the file."""


class Catalog:
    def __init__(self, traits, classes):
        self.traits = traits        # name -> trait dict, in file order
        self.classes = classes      # name -> class dict, ordered by each file's "order"

    def klayout_commands(self, cls):
        """The class's trait commands (trait order, then each trait's list order) that are not
        generic, then the generic commands, no duplicates."""
        out = []
        for t in self.classes[cls]["traits"]:
            for cmd in self.traits[t]["klayout"]:
                if cmd not in GENERIC_COMMANDS and cmd not in out:
                    out.append(cmd)
        return out + list(GENERIC_COMMANDS)


def _read(f):
    try:
        return json.loads(Path(f).read_text())
    except (OSError, ValueError) as e:
        raise ClassDataError(f"{Path(f).name}: cannot read: {e}") from e


def _check_keys(fname, obj, required, allowed, what):
    if not isinstance(obj, dict):
        raise ClassDataError(f"{fname}: {what} must be an object")
    for k in sorted(required - obj.keys()):
        raise ClassDataError(f"{fname}: {what} is missing '{k}'")
    for k in sorted(obj.keys() - allowed):
        raise ClassDataError(f"{fname}: {what} has unknown key '{k}'")


def _check_version(fname, obj):
    """A data file's schema version: 1 is read, a higher one is a newer program's."""
    v = obj.get("version") if isinstance(obj, dict) else None
    if v is None:
        raise ClassDataError(f"{fname}: is missing 'version'")
    if not isinstance(v, int) or isinstance(v, bool) or v < 1:
        raise ClassDataError(f"{fname}: 'version' must be a positive integer")
    if v > SCHEMA_VERSION:
        raise ClassDataError(f"{fname}: version {v} is newer than this program reads "
                             f"({SCHEMA_VERSION})")


def known_setup_ids():
    """Every setup id a class may name: the ones setup_actions has a function for, and `detect`."""
    return NO_ACTION_SETUP | SETUP.keys()


def _check_str_list(fname, obj, key):
    v = obj[key]
    if not isinstance(v, list) or not all(isinstance(s, str) for s in v):
        raise ClassDataError(f"{fname}: '{key}' must be a list of strings")


def _load_traits(path):
    fname = path.name
    obj = _read(path)
    _check_version(fname, obj)
    _check_keys(fname, obj, {"version", "traits"}, {"version", "traits"}, "the file")
    data = obj["traits"]
    if not isinstance(data, list):
        raise ClassDataError(f"{fname}: 'traits' must be a list of traits")
    traits = {}
    for t in data:
        _check_keys(fname, t, TRAIT_KEYS, TRAIT_KEYS, "a trait")
        for key in ("cell_keys", "instance_keys", "klayout"):
            _check_str_list(fname, t, key)
        if t["name"] in traits:
            raise ClassDataError(f"{fname}: trait '{t['name']}' is defined twice")
        traits[t["name"]] = t
    return traits


def _load_class(path, traits):
    fname = path.name
    c = _read(path)
    _check_version(fname, c)
    _check_keys(fname, c, CLASS_REQUIRED, CLASS_KEYS, "a class")
    if c["name"] != path.stem:
        raise ClassDataError(f"{fname}: name '{c['name']}' must match the file name")
    if not isinstance(c["order"], int) or isinstance(c["order"], bool):
        raise ClassDataError(f"{fname}: 'order' must be an integer")
    _check_str_list(fname, c, "traits")
    _check_str_list(fname, c, "setup")
    for t in c["traits"]:
        if t not in traits:
            raise ClassDataError(f"{fname}: unknown trait '{t}'")
    for i in c["setup"]:
        if i not in known_setup_ids():
            raise ClassDataError(f"{fname}: unknown setup id '{i}'")
    if not isinstance(c["presets"], dict) or not all(
            isinstance(p, dict) and all(isinstance(v, str) for v in p.values())
            for p in c["presets"].values()):
        raise ClassDataError(f"{fname}: 'presets' must map a role to {{key: string value}}")
    if "roles" in c:
        _check_roles(fname, c["roles"], c["presets"])
    return c


def _check_roles(fname, roles, presets):
    """roles: {role: {"title": str, "preset": a key of the class's presets}}."""
    if not isinstance(roles, dict):
        raise ClassDataError(f"{fname}: 'roles' must map a role to {{title, preset}}")
    for role, r in roles.items():
        _check_keys(fname, r, ROLE_KEYS, ROLE_KEYS, f"role '{role}'")
        if not isinstance(r["title"], str) or not isinstance(r["preset"], str):
            raise ClassDataError(f"{fname}: role '{role}': 'title' and 'preset' must be strings")
        if r["preset"] not in presets:
            raise ClassDataError(f"{fname}: role '{role}': preset '{r['preset']}' is not in 'presets'")


def _user_dirs():
    """The user's class directories, in reading order: ~/.config/arjita/classes, then each of
    $ARJITA_CLASSES (colon-separated).  A missing one is skipped."""
    dirs = [Path.home() / ".config" / "arjita" / "classes"]
    dirs += [Path(p) for p in os.environ.get("ARJITA_CLASSES", "").split(os.pathsep) if p]
    return [d for d in dirs if d.is_dir()]


def load(path=None):
    """Read and validate traits.json and every other *.json in `path`, which alone is read when
    given.  Without it: classes/, then the user's directories (a later class of the same name
    replaces an earlier one whole, as topology.load_patterns does for its tags); a user directory
    holds classes only, drawn from the built-in traits and setup ids."""
    d = Path(path) if path is not None else CLASSES_DIR
    tf = d / "traits.json"
    if not tf.is_file():
        raise ClassDataError(f"traits.json: not found in {d}")
    traits = _load_traits(tf)
    classes = {}
    for src in [d] + (_user_dirs() if path is None else []):
        for f in sorted(src.glob("*.json")):
            if f.name == "traits.json":
                if src is d:
                    continue
                raise ClassDataError(f"{f.name}: {src} holds classes only, the traits are built in")
            c = _load_class(f, traits)
            classes[c["name"]] = c
    ordered = sorted(classes.values(), key=lambda c: c["order"])   # stable: ties keep read order
    return Catalog(traits, {c["name"]: c for c in ordered})


# --- a cell's own properties: the K {} block of its .sch ---------------------------------------
#
# Two forms of the same string.  The live form is xschem's schematic property string (`xschem get
# schsymbolprop`; the CLI's `kblock`): key=value tokens, a quoted value holding a quote as \".  The
# file form is that string inside the .sch's K {...}, where xschem's save escapes every \ { } with a
# backslash (and its load drops the backslash before any character).  k_props and set_k_props read
# the file form: they undo the escaping (_unescape) before tokenizing, and splice edits back into the
# file's own bytes.

# key=value of the live form, the value either unquoted (no whitespace, no quote) or quoted, in
# which a quote is \" and a backslash \\.  A token ends at whitespace or the end of the block.
_PROP = re.compile(r'(\w+)=("(?:\\.|[^"\\])*"|[^\s"]+)(?=\s|\Z)', re.S)


class CellOpenError(RuntimeError):
    """The cell's schematic is open in an editor; writing it would be overwritten or lost."""


def _k_block_span(text):
    """(start, end) of the text inside the schematic's K {...} block (the file form; braces nest, a
    backslash escapes the next character, the block may span lines), or None when it has none.  An
    unterminated block ends at the end of the text."""
    m = re.search(r"^K \{", text, re.M)
    if not m:
        return None
    depth, i = 1, m.end()
    while depth and i < len(text):
        if text[i] == "\\":
            i += 1
        else:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
    return m.end(), (i - 1 if depth == 0 else i)


def _unescape(raw):
    """(live, at) of the inside of a K {} block as the file holds it: `live` the string xschem
    loads (a backslash dropped before any character, as its load_ascii_string does), at[i] the
    index in `raw` where live[i] starts (its backslash, when escaped), at[len(live)] == len(raw)."""
    live, at, i = [], [], 0
    while i < len(raw):
        at.append(i)
        if raw[i] == "\\" and i + 1 < len(raw):
            i += 1
        live.append(raw[i])
        i += 1
    at.append(len(raw))
    return "".join(live), at


def _escape(live):
    """The file form of a live string (xschem's save_ascii_string): each \\ { } escaped."""
    return re.sub(r"([\\{}])", r"\\\1", live)


def _scan_props(body):
    """([match of _PROP per token], [text that is no token]) of a live K {} string.  The one
    tokenizer for K blocks: hier_place reads them through k_props, and the writer refuses a block
    with any non-token text."""
    tokens, junk, pos = [], [], 0
    while True:
        pos = len(body) - len(body[pos:].lstrip())
        if pos >= len(body):
            return tokens, junk
        m = _PROP.match(body, pos)
        if m:
            tokens.append(m)
            pos = m.end()
        else:
            word = re.match(r"\S+", body[pos:]).group()
            junk.append(word)
            pos += len(word)


def _cook(raw):
    """A token's value: quotes stripped, an escaped quote (\\") turned into the quote."""
    if raw[:1] != '"':
        return raw
    return re.sub(r"\\(.)", lambda m: '"' if m.group(1) == '"' else m.group(0), raw[1:-1], flags=re.S)


def k_props(sch_text):
    """{key: value string, quotes stripped and escaped quotes unescaped} of the K {} block (undoing
    the file's escaping first), in file order.  Text in the block that is no key=value is skipped
    here (set_k_props refuses it)."""
    span = _k_block_span(sch_text)
    if span is None:
        return {}
    live = _unescape(sch_text[span[0]:span[1]])[0]
    return {m.group(1): _cook(m.group(2)) for m in _scan_props(live)[0]}


def _token(key, value):
    if re.search(r'["{}\\\n]', value):
        raise ValueError(f"property {key}: value {value!r} cannot be written into a K {{}} block")
    return f'{key}="{value}"' if (not value or re.search(r"[\s;,]", value)) else f"{key}={value}"


def set_k_props(sch_text, props):
    """sch_text with `props` ({key: value}; None deletes the key) set in its K {} block.  Other
    keys and their quoting and escaping, and everything outside the block, stay byte for byte; a
    new key is appended.  A value with whitespace, ';' or ',' is written quoted.  Text without a
    K {} block is returned unchanged.  A block with text that is no key=value (an unclosed quote,
    a stray word) raises ValueError rather than be rewritten on a guess."""
    span = _k_block_span(sch_text)
    if span is None:
        return sch_text
    start, end = span
    if sch_text[end:end + 1] != "}":
        raise ValueError("unterminated K {} block")
    return sch_text[:start] + _set_body_props(sch_text[start:end], props, file_form=True) + sch_text[end:]


def _set_body_props(body, props, file_form=False):
    """set_k_props on the inside of a K {} block: the live string (the CLI's kblock), or with
    `file_form` the block as the .sch holds it, tokenized as the live string it stands for and
    edited in its own bytes.  The same refusal of text that is no key=value."""
    read = _unescape if file_form else (lambda b: (b, range(len(b) + 1)))
    write = _escape if file_form else str
    live, at = read(body)
    tokens, junk = _scan_props(live)
    if junk:
        raise ValueError(f"cannot tokenize the K {{}} block at {junk[0]!r}")
    for m in reversed(tokens):          # from the end: the offsets of the tokens before stay valid
        if m.group(1) not in props:
            continue
        value = props[m.group(1)]
        s, e = at[m.start()], at[m.end()]
        if value is not None:
            body = body[:s] + write(_token(m.group(1), value)) + body[e:]
            continue
        if m.start() > 0:               # take the whitespace before the token, else the one after
            s = at[len(live[:m.start()].rstrip(" \t\n"))]
        else:
            e = len(body) - len(body[e:].lstrip(" \t\n"))
        body = body[:s] + body[e:]
    live, at = read(body)
    present = {m.group(1) for m in _scan_props(live)[0]}
    new = [write(_token(k, v)) for k, v in props.items() if v is not None and k not in present]
    if new:
        kept = live.rstrip()
        sep = "\n" if "\n" in kept else " "
        cut = at[len(kept)]
        body = body[:cut] + sep + sep.join(new) + body[cut:] if kept else " ".join(new)
    return body


def _set_file_props(sch, text, props):
    """set_k_props on the text of `sch`, an error naming the file."""
    try:
        return set_k_props(text, props)
    except ValueError as e:
        raise ValueError(f"{sch}: {e}") from None


def cell_class(sch_path, catalog=None):
    """(class, extra traits, warning) of a cell from its K {}: class= (absent: generic) and
    traits="a,b" (names the catalog knows).  An unknown class is ("generic", [], warning); an
    unknown trait is dropped with a warning."""
    cat = catalog or load()
    name = Path(sch_path).name
    props = k_props(Path(sch_path).read_text())
    cls = props.get("class", "generic")
    if cls not in cat.classes:
        return "generic", [], f"unknown class '{cls}' in {name}"
    extra, bad = [], []
    for t in re.split(r"[,\s]+", props.get("traits", "").strip()):
        if not t:
            continue
        if t not in cat.traits:
            bad.append(t)
        elif t not in extra:
            extra.append(t)
    warn = "; ".join(f"unknown trait '{t}' in {name}" for t in bad) or None
    return cls, extra, warn


def class_record(sch_path, catalog=None):
    """{"class": ..., "traits": [...]} for a placement JSON, or None for a generic cell (no class,
    or class=generic).  traits = the class's own, then the cell's extra ones, without repeats.  An
    unknown class is recorded as written, with no traits; its warning is logged.  A cell without a
    class never loads the catalog; for a classed cell, a malformed class file is logged and the
    class is recorded as written (placement goes on)."""
    if sch_path is None:
        return None
    raw = k_props(Path(sch_path).read_text()).get("class", "generic")
    if raw == "generic":
        return None
    try:
        cat = catalog or load()
    except ClassDataError as e:
        log.warning("class '%s' recorded without its traits: %s", raw, e)
        return {"class": raw, "traits": []}
    cls, extra, warn = cell_class(sch_path, cat)
    if warn:
        log.warning(warn)
    if cls == "generic":
        return {"class": raw, "traits": []}
    return {"class": cls, "traits": list(dict.fromkeys(cat.classes[cls]["traits"] + extra))}


def _floorplan_text(key, v):
    """A floorplan.json value as it would be written into K {} (the inverse of
    hier_place._floorplan_value)."""
    if key == "columns":
        return ";".join(" ".join(c) for c in v)
    if key == "route_bus":
        def bus(b):
            opts = [f"{o}={b[k]:g}" for o, k in (("w", "width"), ("s", "space")) if b.get(k) is not None]
            if b.get("layers"):
                opts.append("layers=" + "-".join(b["layers"]))
            opts += [f"{o}={b[k]}" if k == "shield" else f"{o}={b[k]:g}"
                     for o, k in (("tol", "tol"), ("shield", "shield"), ("room", "room")) if b.get(k) is not None]
            return f"{b['name']}:{','.join(b['nets'])}@{','.join([b['pattern']] + opts)}"
        return ";".join(bus(b) for b in v)
    if isinstance(v, dict):
        if key == "route_shield":
            return ",".join(f"{a}:{b}" for a, b in v.items())
        if key == "route_grid":
            return ",".join(v["nets"]) + "@" + "-".join(v["layers"])
        return ",".join(v["nets"]) + "@" + v["side"]       # route_trunk
    if isinstance(v, list):
        return ",".join(str(x) for x in v)
    return str(v)


def effective(sch_path, floorplan_json=None):
    """{key: (value, source)} for every floorplan key (hier_place.FLOORPLAN_KEYS): the cell's own
    K {} value ("K"), else the cell's entry in floorplan.json ("floorplan.json"; keyed by the .sch
    stem, `floorplan_json` a path, ignored when not a file), else ("", "default").  route_shield
    also comes from the shield= of the cell's net labels and pins, as hier_place merges them: with
    a K route_shield the merged value ("K"), else the labels' ("label").  Values are the strings as
    they are written in K {}."""
    # heavy import (klayout), kept lazy
    from bench.circuits.hier_place import FLOORPLAN_KEYS, _floorplan_value, schematic_shields
    sch_path = Path(sch_path)
    text = sch_path.read_text()
    own = k_props(text)
    shields = schematic_shields(text, sch_path)
    plan = {}
    if floorplan_json is not None and Path(floorplan_json).is_file():
        plan = json.loads(Path(floorplan_json).read_text()).get(sch_path.stem, {})
    out = {}
    for key in FLOORPLAN_KEYS:
        if key == "route_shield" and shields:
            try:
                merged = {**_floorplan_value(key, own.get(key, "")), **shields}
            except ValueError:              # a malformed K value: shown as written
                merged = None
            out[key] = ((_floorplan_text(key, merged), "K" if key in own else "label")
                        if merged is not None else (own[key], "K"))
        elif key in own:
            out[key] = (own[key], "K")
        elif key in plan:
            out[key] = (_floorplan_text(key, plan[key]), "floorplan.json")
        else:
            out[key] = ("", "default")
    return out


def _unset(sch_path, text, props, floorplan_json=None, over_bad=False):
    """The `props` a write would add: those the cell's own K {} does not set and, for a floorplan
    key, whose effective() source is "default" (not K, floorplan.json or a label's shield=).  With
    `over_bad`, also those whose own K {} value the placer cannot read (_bad_value), which the
    write replaces."""
    own, eff = k_props(text), effective(sch_path, floorplan_json)
    return {k: v for k, v in props.items()
            if (k not in own and eff.get(k, ("", "default"))[1] == "default")
            or (over_bad and k in own and _bad_value(k, own[k]))}


def write_cell_props(sch_path, props, open_files=(), floorplan_json=None):
    """Write the `props` ({key: value}) the cell does not set yet: keys its own K {} sets, or that
    `floorplan_json` (a path, may be None) or its labels' shield= set, are left as they are.  The
    file as it was goes to <file>.bak.  Returns the keys written ([] and no write when there are
    none); raises CellOpenError when the file is in `open_files` (absolute paths of the schematics
    open in an editor)."""
    sch = Path(sch_path)
    raw = sch.read_bytes()
    text = raw.decode()
    todo = _unset(sch, text, props, floorplan_json)
    if not todo:
        return []
    if sch.resolve() in {Path(f).resolve() for f in open_files}:
        raise CellOpenError(f"{sch} is open in an editor; close it (or save and reload) first")
    out = _set_file_props(sch, text, todo)
    if out == text:
        return []
    sch.with_name(sch.name + ".bak").write_bytes(raw)
    sch.write_bytes(out.encode())
    return list(todo)


# --- Suggest class: a cell's class from its netlist ----------------------------------------------
#
# Each class has a few rules over the cell's own devices (sub-cells only through the dac rule's
# current-steering unit and latch-like check, and the median an LDO's pass device is measured
# against), each adding a score (or, against a class, taking one off) and a reason that names the
# devices or nets.  generic sits at a fixed floor; a class is proposed first only when it beats the
# floor by MARGIN.  A top that only wraps one sub-circuit is read as that sub-circuit.  The weights
# were set on 12 of our circuits (bench/tests/data/classes; lna and the example LDO held out) and
# then on the dev split of an 801-circuit dataset; its test split measures them
# (suggest_eval.py, docs/circuit_classes_eval.md).

GENERIC_FLOOR = 1.0
MARGIN = 1.0

# supplies by name, for a netlist with no *.PININFO (xschem's port directions)
SUPPLY_NAMES = re.compile(r"^(VDD|VCC|VIN|AVDD|VDDA|VPWR|VSS|GND|AVSS|VGND)$", re.I)
CLOCK_NAMES = re.compile(r"^(clk|clock|phi|latch)", re.I)
IN_NAMES = re.compile(r"^(in[pn]?|vin\w*)$", re.I)
OUT_NAMES = re.compile(r"^v?out\w*$", re.I)
INDEXED = re.compile(r"^(.*?)<?(\d+)>?$")
PASS_RATIO = 10.0          # an LDO pass device's W*m over the median FET's
CS_UNITS = 4               # a DAC's current-steering unit cell is instanced at least this often


def _pininfo(text, top):
    """{port: direction (I, O, B)} from the top sub-circuit's *.PININFO lines (with *+ ones)."""
    dirs, inside, cont = {}, False, False
    for line in text.splitlines():
        t = line.split()
        if t and t[0].lower() == ".subckt":
            inside = len(t) > 1 and t[1] == top
            continue
        if t and t[0].lower() == ".ends":
            inside = False
        if not inside:
            continue
        if line.startswith("*.PININFO"):
            toks, cont = t[1:], True
        elif cont and line.startswith("*+"):
            toks = line[2:].split()
        else:
            cont = False
            continue
        for tok in toks:
            port, _, d = tok.rpartition(":")
            dirs[port] = d
    return dirs


def _supplies(text, top, ports):
    """The cell's supply ports: its bidirectional *.PININFO ports, else the supply-like names."""
    dirs = _pininfo(text, top)
    if dirs:
        return [p for p in ports if dirs.get(p) == "B"]
    return [p for p in ports if SUPPLY_NAMES.match(p)]


def _is_device(ref):
    from bench.circuits.sp2placement import IND_MODEL_RE
    return "sky130_fd_pr" in ref or bool(IND_MODEL_RE.match(ref))


def _device_cards(insts):
    """sp2placement's instance dicts for the device cards of a sp2sch.parse_text sub-circuit."""
    from bench.circuits.sp2placement import _parse_x_line
    out = []
    for i in insts:
        if _is_device(i["ref"]):
            params = [f"{k}={v}" for k, v in i["params"].items() if k in ("l", "w", "nf", "m")]
            out.append(_parse_x_line(" ".join([i["name"], *i["nodes"], i["ref"], *params])))
    return out


def _kind(model):
    m = model.lower()
    kind = next((k for k in ("nfet", "pfet", "res", "cap") if k in m), None)
    return kind or ("ind" if "ind" in m else "other")


def _xc_devices(text, subckts, cell, patterns):
    """The devices of the sub-circuit's first cross-coupled pair (topology.detect's XC), or None."""
    from bench.circuits import topology
    sc = subckts[cell]
    found = topology.detect(_device_cards(sc["insts"]), _supplies(text, cell, sc["ports"]), patterns)
    return next((list(g["devices"]) for g in found["groups"] if g["kind"] == "XC"), None)


def _read_netlist(sp_path, unwrap=False):
    """The cell's own devices, ports, supplies, topology groups, sub-circuit instances, its
    latch-like sub-cells and the FETs under it ("below").  The netlist is first put in the form
    read here (spice_prep.prepare: ideal R/C/L cards, .param, ...); each device card is then read
    by the placer's own card parser.  With `unwrap`, a top that is only one instance of a
    sub-circuit (a wrapper) is read as that sub-circuit."""
    # lazy: hier_place imports this module (and klayout); topology and the parsers stay off load()
    from bench.circuits import hier_place, topology
    from bench.circuits.sp2sch import parse_text
    from bench.circuits.spice_prep import prepare
    text = prepare(Path(sp_path).read_text())[0]
    subckts = parse_text(text)
    if not subckts:
        raise ValueError(f"{sp_path}: no .subckt found")
    top = hier_place.top_subckt(subckts)
    while unwrap and len(subckts[top]["insts"]) == 1 and subckts[top]["insts"][0]["ref"] in subckts:
        top = subckts[top]["insts"][0]["ref"]
    children = [i for i in subckts[top]["insts"] if not _is_device(i["ref"])]
    ports, instances = subckts[top]["ports"], _device_cards(subckts[top]["insts"])
    patterns = topology.load_patterns(user=False)      # the built-ins: not the user's own file
    supplies = _supplies(text, top, ports)
    below, todo = [], [i["ref"] for i in children if i["ref"] in subckts]
    while todo:                                       # each sub-circuit under the top, once
        cell = todo.pop()
        if cell not in below:
            below.append(cell)
            todo += [i["ref"] for i in subckts[cell]["insts"] if i["ref"] in subckts]
    latch_cells = {}
    for ref in dict.fromkeys(i["ref"] for i in children):
        xc = _xc_devices(text, subckts, ref, patterns) if ref in subckts else None
        if xc:
            latch_cells[ref] = xc
    return {"top": top, "ports": ports, "supplies": supplies, "instances": instances,
            "fets": topology._fets(instances),
            "groups": topology.detect(instances, supplies, patterns)["groups"],
            "children": children, "latch_cells": latch_cells,
            "text": text, "subckts": subckts, "patterns": patterns,
            "below": topology._fets([d for c in below for d in _device_cards(subckts[c]["insts"])])}


def _largest_fet(net):
    fets = net["fets"]
    if not fets:
        return None
    big = max(fets, key=lambda f: f["width"])
    median = statistics.median(f["width"] for f in fets + net["below"])
    return {"name": big["name"], "type": big["type"], "w_m": round(big["width"], 4),
            "ratio": round(big["width"] / median, 2)}


def _repeated(net):
    """{cell, count, instances} of the sub-circuit the cell instances most, or None."""
    if not net["children"]:
        return None
    refs = [i["ref"] for i in net["children"]]
    cell = max(dict.fromkeys(refs), key=refs.count)
    return {"cell": cell, "count": refs.count(cell),
            "instances": [i["name"] for i in net["children"] if i["ref"] == cell]}


def _features(net):
    devices = {}
    for inst in net["instances"]:
        k = _kind(inst["type"])
        devices[k] = devices.get(k, 0) + 1
    if net["children"]:
        devices["subckt"] = len(net["children"])
    groups = {}
    for g in net["groups"]:
        groups.setdefault(g["kind"], []).append(list(g["devices"]))
    return {"top": net["top"], "hierarchical": bool(net["children"]), "ports": list(net["ports"]),
            "supplies": list(net["supplies"]), "devices": devices, "groups": groups,
            "repeated": _repeated(net), "largest_fet": _largest_fet(net),
            "latch_cells": sorted(net["latch_cells"])}


def features(sp_path):
    """What suggest() reads from a netlist: device counts by kind, topology groups by tag
    ({tag: [[instance, ...]]}), ports and supplies, the most repeated sub-circuit ({cell, count,
    instances} or None), the largest FET's W*m over the median FET's, the sub-cells' FETs included
    ({name, type, w_m, ratio} or None) and the sub-cells with a cross-coupled pair."""
    return _features(_read_netlist(sp_path))


def _groups(net, kind):
    return [g for g in net["groups"] if g["kind"] == kind]


def _pair(g):
    return "/".join(g["devices"])


def _pass_device(net):
    """The LDO's pass device: the largest FET when it is >= PASS_RATIO x the median W*m, between a
    supply and another port -- a PFET's source on the supply, or an NMOS follower's drain; as
    the FET with its "supply" and "out" nets, else None."""
    big = _largest_fet(net)
    if big is None or big["ratio"] < PASS_RATIO:
        return None
    f = next(f for f in net["fets"] if f["name"] == big["name"])
    supply, out = (f["s"], f["d"]) if "pfet" in f["type"] else (f["d"], f["s"])
    if supply in net["supplies"] and out in net["ports"] and out not in net["supplies"]:
        return dict(f, ratio=big["ratio"], supply=supply, out=out)
    return None


def _inverter_output(net):
    """(port, NMOS, PMOS) of an output port driven by a CMOS inverter on an internal net (a logic
    output), or None."""
    sup = set(net["supplies"])
    for q in net["ports"]:
        on = [f for f in net["fets"] if f["d"] == q and f["s"] in sup and f["g"] not in net["ports"]]
        n = [f for f in on if "nfet" in f["type"]]
        pair = next(((a, b) for a in n for b in on if "pfet" in b["type"] and a["g"] == b["g"]),
                    None)
        if q not in sup and pair:
            return q, *pair
    return None


def _comparator(net):
    out = []
    xc = _groups(net, "XC")
    if xc:
        out.append((1.5, "cross-coupled pair " + ", ".join(_pair(g) for g in xc)))
    by_name = {f["name"]: f for f in net["fets"]}
    halves = {}
    for g in xc:
        devs = [by_name[d] for d in g["devices"]]
        halves.setdefault(frozenset(f["d"] for f in devs), []).append((devs[0]["type"], _pair(g)))
    latch = next((h for h in halves.values() if len({_kind(t) for t, _ in h}) == 2), None)
    if latch:
        out.append((0.5, "a latch: cross-coupled inverters " + " and ".join(n for _, n in latch)))
    inv = _inverter_output(net)
    for g in _groups(net, "DP") if xc or inv else []:
        gates = [by_name[d]["g"] for d in g["devices"]]
        if all(n in net["ports"] and n not in net["supplies"] for n in gates):
            if xc:
                out.append((0.5, f"input pair {_pair(g)} on ports {', '.join(gates)} into the "
                                 "cross-coupled pair"))
            else:
                out.append((2.0, f"input pair {_pair(g)} on ports {', '.join(gates)}, its output "
                                 f"squared up by inverter {inv[1]['name']}/{inv[2]['name']} onto "
                                 f"port {inv[0]}"))
            break
    gates = {}
    for f in net["fets"]:
        gates.setdefault(f["g"], []).append(f["name"])
    clocks = [(n, d) for n, d in gates.items() if CLOCK_NAMES.match(n) and len(d) >= 2]
    if clocks:
        out.append((1.0, "; ".join(f"clock {n} drives {len(d)} gates ({', '.join(d)})"
                                   for n, d in clocks)))
    for g in _groups(net, "DP"):
        tail = {by_name[d]["s"] for d in g["devices"]}
        sw = [f for f in net["fets"] if f["d"] in tail and CLOCK_NAMES.match(f["g"])]
        if len(tail) == 1 and sw:
            out.append((1.0, f"differential pair {_pair(g)}: tail {sw[0]['d']} switched by "
                             f"{sw[0]['name']} on {sw[0]['g']}"))
            break
    return out


def _amplifier(net):
    out = []
    dp, cm, xc = _groups(net, "DP"), _groups(net, "CM"), _groups(net, "XC")
    if dp and cm and not xc:
        out.append((1.0, f"differential pair {_pair(dp[0])} and current mirror {_pair(cm[0])}, "
                         "no cross-coupled pair"))
    p = _pass_device(net)
    not_in = set(net["supplies"]) | ({p["supply"]} if p else set())
    by_name = {f["name"]: f for f in net["fets"]}
    for g in dp:
        gates = [by_name[d]["g"] for d in g["devices"]]
        if all(n in net["ports"] and n not in not_in for n in gates):
            out.append((1.0, f"differential pair {_pair(g)} takes its inputs from ports "
                             f"{', '.join(gates)}"))
            break
    drives = _drives_output(net, dp, not_in) if not xc else None
    if drives:
        out.append((0.5, drives))
    inv = _inverter_output(net)
    if inv and out:
        out.append((-1.0, f"but port {inv[0]} is a logic output (inverter "
                          f"{inv[1]['name']}/{inv[2]['name']})"))
    ins = [q for q in net["ports"] if q not in not_in and IN_NAMES.match(q)]
    outs = [q for q in net["ports"] if q not in not_in and OUT_NAMES.match(q)]
    if ins and outs:
        out.append((0.5, f"input ports {', '.join(ins)} and output ports {', '.join(outs)}"))
    caps = {}
    for i in net["instances"]:
        a, b = (i["nodes"] + ["", ""])[:2]
        if _kind(i["type"]) == "cap" and a != b and not {a, b} & set(net["supplies"]):
            caps.setdefault((a, b), []).append(i["name"])
    if caps:
        (a, b), names = next(iter(caps.items()))
        out.append((0.5, f"capacitor {', '.join(names)} between {a} and {b} (compensation)"))
    return out


def _drives_output(net, dp, not_in):
    """Why a differential pair drives an output port: a drain on a port, or on the source of a
    cascode gated by a bias port (one that reaches only gates); else None."""
    terms = {}
    for f in net["fets"]:
        for t in "dgs":
            terms.setdefault(f[t], set()).add(t)
    bias = {q for q in net["ports"] if q not in not_in and terms.get(q) == {"g"}}
    by_name = {f["name"]: f for f in net["fets"]}
    for g in dp:
        for d in g["devices"]:
            n = by_name[d]["d"]
            if n in net["ports"] and n not in not_in:
                return f"differential pair {_pair(g)} drives output port {n}"
            cas = [f for f in net["fets"] if f["s"] == n and f["g"] in bias]
            if len(cas) == 1 and cas[0]["d"] in net["ports"] and cas[0]["d"] not in not_in:
                return (f"differential pair {_pair(g)} drives output port {cas[0]['d']} through "
                        f"cascode {cas[0]['name']}")
    return None


def _series_resistors(net, start, ends):
    """The names of >= 2 resistors in series from net `start` to one of `ends` through non-supply
    nets, or None."""
    res = [i for i in net["instances"] if _kind(i["type"]) == "res" and len(i["nodes"]) == 2]
    supplies = set(net["supplies"])

    def walk(node, used):
        for r in res:
            if r["name"] in used or node not in r["nodes"]:
                continue
            other = r["nodes"][1] if r["nodes"][0] == node else r["nodes"][0]
            if other in ends and used:
                return used + [r["name"]]
            if other not in supplies and other != start:
                found = walk(other, used + [r["name"]])
                if found:
                    return found
        return None
    return walk(start, [])


def _ldo(net):
    p = _pass_device(net)
    if p is None:
        return []
    out = [(2.0, f"pass device {p['name']}: W*m {p['ratio']:g}x the median FET's, from supply "
                 f"{p['supply']} to port {p['out']}")]
    grounds = set(net["supplies"]) - {p["supply"]}
    chain = _series_resistors(net, p["out"], grounds)
    if chain:
        out.append((0.5, f"resistors {', '.join(chain)} in series from {p['out']} to ground"))
    dp = _groups(net, "DP")
    if dp:
        out.append((0.5, f"error amplifier: differential pair {_pair(dp[0])}"))
    sensed = {p["out"]} | _resistor_nets(net, p["out"])
    by_name = {f["name"]: f for f in net["fets"]}
    for g in dp:
        fb = [by_name[d] for d in g["devices"] if by_name[d]["g"] in sensed]
        if fb:
            out.append((1.0, f"feedback: {fb[0]['name']} of {_pair(g)} senses {p['out']} "
                             f"(gate {fb[0]['g']})"))
            break
    return out


def _resistor_nets(net, start):
    """The non-supply nets that resistors join to `start`, however many in series."""
    supplies, seen, todo = set(net["supplies"]), set(), [start]
    while todo:
        n = todo.pop()
        for i in net["instances"]:
            if _kind(i["type"]) == "res" and n in i["nodes"]:
                new = set(i["nodes"]) - supplies - seen - {start}
                seen |= new
                todo += new
    return seen


def _binary_weights(net):
    """[(instance, weight)] of >= 3 otherwise-identical FETs (model, L, finger W) whose finger
    counts (nf x m) run 1, 2, 4, ... units, or None."""
    alike = {}
    for f in net["fets"]:
        alike.setdefault((f["type"], f["l"], f["w"]), []).append(f)
    for fets in alike.values():
        unit = min(f["fingers"] for f in fets)
        by_weight = {}
        for f in fets:
            if f["fingers"] % unit == 0:
                by_weight.setdefault(f["fingers"] // unit, f["name"])
        run, w = [], 1
        while w in by_weight:
            run.append((by_weight[w], w))
            w *= 2
        if len(run) >= 3:
            return run
    return None


def _indexed_ports(net):
    """The longest run (>= 3) of non-supply ports one stem with consecutive indices from 0 or 1."""
    stems = {}
    for q in net["ports"]:
        m = INDEXED.match(q)
        if m and m.group(1) and q not in net["supplies"]:
            stems.setdefault(m.group(1), {})[int(m.group(2))] = q
    best = []
    for idx in stems.values():
        lo = min(idx)
        run = []
        while lo + len(run) in idx:
            run.append(idx[lo + len(run)])
        if lo in (0, 1) and len(run) >= 3 and len(run) > len(best):
            best = run
    return best


def _complements(a, b):
    """True when one net is the other's complement: X<n> and X<suffix><n> (COMPLEMENT_SUFFIXES)."""
    for x, y in ((a, b), (b, a)):
        m = re.match(r"^(.*?)(\d*)$", x)
        if any((m.group(1) + s + m.group(2)).upper() == y.upper() for s in COMPLEMENT_SUFFIXES):
            return True
    return False


def _steering(fets, supply, shared):
    """(current source, switch pair) in one unit cell's FETs, or None: the source FET's source on
    a supply and its gate on a shared bias port (not a clock); its drain, through up to two
    cascodes gated by shared bias ports, the common source of two FETs on complementary gates
    that no instance shares with all the others."""
    for cs in fets:
        if cs["s"] not in supply or cs["g"] not in shared or CLOCK_NAMES.match(cs["g"]):
            continue
        node = cs["d"]
        for _ in range(3):
            on = [f for f in fets if f["s"] == node and f is not cs]
            sw = [f for f in on if f["g"] not in shared | supply]
            pair = next(((a, b) for i, a in enumerate(sw) for b in sw[i + 1:]
                         if _complements(a["g"], b["g"])), None)
            if pair:
                return cs, pair
            cascode = [f for f in on if f["g"] in shared]
            if len(cascode) != 1:
                break
            node = cascode[0]["d"]
    return None


def _current_steering(net):
    """(cell, count, current source, switch pair) of the sub-circuit, instanced >= CS_UNITS times
    under the top (however deep) and with no cross-coupled pair, that steers a current
    (_steering), the most instanced if several; None if none does.  A port is shared when every
    instance ties it to one net, a supply when that net is one of the top's or by _unit_ports."""
    from bench.circuits import topology
    subckts, top = net["subckts"], net["top"]
    best = None
    for cell in subckts:
        pins = _unit_pins(subckts, top, cell) if cell != top else []
        if len(pins) < CS_UNITS or (best and len(pins) <= best[1]):
            continue
        ports = subckts[cell]["ports"]
        supply = _unit_ports(subckts, cell)[1] | {
            p for p in ports if all(pin[p] in net["supplies"] for pin in pins)}
        shared = {p for p in ports if len({pin[p] for pin in pins}) == 1} - supply
        fets = topology._fets(_device_cards(subckts[cell]["insts"]))
        found = _steering(fets, supply, shared)
        if found and not _xc_devices(net["text"], subckts, cell, net["patterns"]):
            best = (cell, len(pins), *found)
    return best


def _dac(net):
    out = []
    steer = _current_steering(net)
    weights = _binary_weights(net)
    if steer:
        cell, count, cs, (a, b) = steer
        out.append((2.0, f"{count} instances of {cell}, each a current source {cs['name']} (gate "
                         f"{cs['g']}, source {cs['s']}) steered by switch pair "
                         f"{a['name']}/{b['name']} (gates {a['g']}/{b['g']})"))
    elif weights:
        out.append((1.5, "binary-weighted " + ", ".join(f"{n} ({w}x)" for n, w in weights)))
    ports = _indexed_ports(net)
    if ports:
        out.append((1.0, f"indexed ports {' '.join(ports)}"))
    for cell, devs in net["latch_cells"].items():
        out.append((0.5, f"latch-like sub-cell {cell} (cross-coupled {'/'.join(devs)})"))
        break
    return out


RULES = {"comparator": _comparator, "amplifier": _amplifier, "ldo": _ldo, "dac": _dac}


def _scores(sp_path, catalog=None):
    """[{"class", "score", "reasons"}] of every class with a rule that found anything, by score
    (ties keep the catalog's order); generic not included."""
    cat = catalog or load()
    net = _read_netlist(sp_path, unwrap=True)
    scored = []
    for name in cat.classes:
        if name in RULES:
            found = RULES[name](net)
            if found:
                scored.append({"class": name, "score": sum(s for s, _ in found),
                               "reasons": [r for _, r in found]})
    scored.sort(key=lambda r: -r["score"])
    return scored


def suggest(sp_path, catalog=None):
    """[{"class", "score", "reasons"}], best first: the classes that beat generic by MARGIN (ties
    keep the catalog's order), then generic last (score GENERIC_FLOOR).  Changes nothing."""
    bar = GENERIC_FLOOR + MARGIN
    generic = {"class": "generic", "score": GENERIC_FLOOR,
               "reasons": [f"the floor: a class is proposed when it scores {bar:g} or more"]}
    return [r for r in _scores(sp_path, catalog) if r["score"] >= bar] + [generic]


def _suggest_table(d):
    """The per-circuit table for a report: suggest()'s first class, and the runner-up (the best
    other class, sub-bar ones included; generic's floor when a class won alone)."""
    rows = ["| circuit | class | score | runner-up | reasons |", "|---|---|---|---|---|"]
    for f in sorted(Path(d).glob("*.sp")):
        best = suggest(f)[0]
        second = next((r for r in _scores(f) if r["class"] != best["class"]), None)
        runner = (f"{second['class']} {second['score']:g}" if second
                  else "-" if best["class"] == "generic" else f"generic {GENERIC_FLOOR:g}")
        why = best["reasons"] if best["class"] != "generic" or not second else \
            ["(runner-up) " + "; ".join(second["reasons"])]
        rows.append(f"| {f.stem} | {best['class']} | {best['score']:g} | {runner} | "
                    f"{'; '.join(why)} |")
    return "\n".join(rows)


# --- Apply class setup: the per-instance actions a class proposes ---------------------------------

def _schematic_name(name):
    """A netlist instance's schematic name: its X spiceprefix stripped (sky130 symbols carry
    spiceprefix=X, so schematic M1 is netlist XM1), as sp2sch names the instances it writes."""
    return name[1:] if name[0] in "Xx" else name


def _can_merge(net, g):
    """Whether interleave_groups.merge would take the group: its members (alike by topology's
    interleavable) share source and body, and have an even finger count."""
    by_name = {f["name"]: f for f in net["fets"]}
    members = [by_name[n] for n in g["devices"]]
    return (g["interleavable"] and len({(f["s"], f["b"]) for f in members}) == 1
            and all(f["fingers"] % 2 == 0 for f in members))


def _mirrorable(units):
    """Whether interleave_sym can draw a group of these {device: two-finger units}: an arrangement
    mirrors top to bottom (interleave_groups.resolve refuses the group otherwise)."""
    from bench.primitives.interleave import plans_sym
    return bool(plans_sym(units))


def _interleave_actions(net, kind, sym, why):
    """Interleave each group of `kind` that merges and whose every device has at least two
    two-finger units (a one-unit pair interleaved is only a bigger cell: the comparator latch's
    three nf=2 pairs placed 52% larger, docs/circuit_classes_results.md); mirrored (`sym`) where its
    units can be."""
    out = []
    by_name = {f["name"]: f for f in net["fets"]}
    for g in _groups(net, kind):
        units = {n: by_name[n]["fingers"] // 2 for n in g["devices"]}
        if not _can_merge(net, g) or min(units.values()) < 2:
            continue
        names = [_schematic_name(n) for n in g["devices"]]
        out += [{"target": "instance", "name": n, "key": "interleave", "value": g["tag"], "why": why}
                for n in names]
        if sym and _mirrorable(units):
            out += [{"target": "instance", "name": n, "key": "interleave_sym", "value": "1",
                     "why": why} for n in names]
    return out


def _setup_interleave_dp_sym(net):
    return _interleave_actions(net, "DP", True, "a differential pair: interleaved, its halves mirrored")


def _setup_interleave_xc_sym(net):
    return _interleave_actions(net, "XC", True, "a cross-coupled pair: interleaved, its halves mirrored")


def _setup_interleave_cm(net):
    return _interleave_actions(net, "CM", False, "a current mirror: interleaved")


def _setup_pass_gate_contacts(net):
    pfets = [f for f in net["fets"] if "pfet" in f["type"]]
    if not pfets:
        return []
    big = max(pfets, key=lambda f: f["width"])
    return [{"target": "instance", "name": _schematic_name(big["name"]), "key": "gate_contacts",
             "value": "4", "why": f"{big['name']} is the widest PFET (W*m {big['width']:g}): its long "
                                  "gate is contacted at several points"}]


def _setup_supply_pwr_grid(net):
    return [{"target": "label", "name": s, "key": "pwr_grid", "value": "1",
             "why": f"{s} is a supply: a power grid is drawn on it"} for s in net["supplies"]]


SETUP = {"interleave_dp_sym": _setup_interleave_dp_sym, "interleave_xc_sym": _setup_interleave_xc_sym,
         "interleave_cm": _setup_interleave_cm, "pass_gate_contacts": _setup_pass_gate_contacts,
         "supply_pwr_grid": _setup_supply_pwr_grid}


def setup_actions(sp_path, cls, catalog=None):
    """[{"target", "name", "key", "value", "why"}] the class's setup proposes for the netlist, in
    the order of its setup ids; changes nothing.  An "instance" action sets the key on a device
    (its schematic name: the netlist name's X spiceprefix stripped, as sp2sch writes it), a "label"
    action on every label and pin of the net.  `detect` has no action of its own (the applier runs
    Detect primitives first); `interleave=` carries the group tag topology.detect gives (DP1, CM1),
    and only groups interleave_groups.merge would take, of devices with two or more two-finger
    units each, get one; `interleave_sym=1` only where an arrangement of the group's units mirrors
    (_mirrorable), else the group is interleaved plain.
    gate_contacts is "unless set":
    the applier, which sees the schematic, skips an instance that already has a value."""
    ids = (catalog or load()).classes[cls]["setup"]
    if all(i in NO_ACTION_SETUP for i in ids):
        return []
    return _setup_actions(_read_netlist(sp_path), ids)


def _setup_actions(net, ids):
    return [a for i in ids if i not in NO_ACTION_SETUP for a in SETUP[i](net)]


def _interleave_problems(net, actions):
    """{tag: problem} for each interleave group of `actions` that interleave_groups.merge rejects,
    each group checked alone on the netlist's devices (schematic names mapped back to netlist
    names; no symmetry: a schematic's symm= is not in the netlist)."""
    from bench.circuits import interleave_groups
    netlist_name = {_schematic_name(i["name"]): i["name"] for i in net["instances"]}
    groups = {}
    for a in actions:
        if a["target"] == "instance" and a["key"] == "interleave" and a["value"]:
            groups.setdefault(a["value"], []).append(a["name"])
    sym = {a["name"] for a in actions if a["target"] == "instance" and a["key"] == "interleave_sym" and a["value"]}
    out = {}
    for tag, names in groups.items():
        try:
            merged, _ = interleave_groups.merge(net["instances"], {netlist_name.get(n, n): tag for n in names}, [])
        except ValueError as e:
            out[tag] = f"interleave group {tag} ({', '.join(names)}) cannot be interleaved: {e}"
            continue
        units = next(i["units"] for i in merged if i.get("group") == tag)
        if set(names) & sym and not _mirrorable(units):
            out[tag] = (f"interleave group {tag} ({', '.join(names)}) cannot be mirrored (interleave_sym): "
                        f"no arrangement of its units {units} mirrors top to bottom")
    return out


def preview_setup(sp_path, cls, actions=None, catalog=None):
    """{"changes": [setup action], "problems": [str], "detect": bool} for the class's setup on the
    netlist (`detect`: its setup lists the detect step, which Apply class setup runs even when no
    property is proposed):
    `actions` (the dialog's edited ones) or setup_actions'; changes nothing.  An interleave group
    interleave_groups.merge would reject, or one with interleave_sym whose units no arrangement
    mirrors, is a problem naming it and the reason, and its
    members' interleave and interleave_sym actions are dropped; a class that widens a pass
    device's gate (pass_gate_contacts) when none is recognised (_pass_device) has the problem
    "no pass device recognised", its action kept (the designer decides) -- with edited
    `actions`, only while they still set a gate_contacts (the designer unticked it: no problem)."""
    cat = catalog or load()
    if cls not in cat.classes:
        raise ValueError(f"unknown class '{cls}'")
    ids = cat.classes[cls]["setup"]
    net = _read_netlist(sp_path)
    widens = True
    if actions is None:
        actions = _setup_actions(net, ids)
    else:
        widens = any(a["key"] == "gate_contacts" for a in actions)
    bad = _interleave_problems(net, actions)
    members = {a["name"] for a in actions if a["key"] == "interleave" and a["value"] in bad}
    changes = [a for a in actions if not (
        a["target"] == "instance" and ((a["key"] == "interleave" and a["value"] in bad)
                                       or (a["key"] == "interleave_sym" and a["name"] in members)))]
    problems = list(bad.values())
    if "pass_gate_contacts" in ids and widens and _pass_device(net) is None:
        problems.append("no pass device recognised")
    return {"changes": changes, "problems": problems, "detect": "detect" in ids}


# --- The DAC class: its sub-cells' roles, the array's nets, and the write --------------------------
#
# Roles exist only in the Class settings dialog: dac_setup() guesses them and each role's preset
# keys (the paper DAC's, classes/dac.json) plus the array's net guesses; the dialog edits them and
# dac_write() writes the sub-cells' K {} blocks (the top is the schematic open in xschem: its keys
# are returned for Tcl to set).

ROW_MAX = 16                    # a composite of more units than this is the array, not a row
COMPLEMENT_SUFFIXES = ("B", "_B", "N", "BAR")       # X<n>'s complement: XB<n>, X_B<n>, XN<n>, XBAR<n>


def _trunk_order(nets):
    """`nets` with each bit X<n> followed by its complement (COMPLEMENT_SUFFIXES, any case), the
    pair where either first appears; nets without a partner stay in their place."""
    upper = {n.upper(): n for n in nets}
    pair = {}
    for n in nets:
        m = re.match(r"^(.*?)(\d+)$", n)
        if not m or n in pair:
            continue
        for suf in COMPLEMENT_SUFFIXES:
            c = upper.get((m.group(1) + suf + m.group(2)).upper())
            if c and c != n and c not in pair:
                pair[n] = pair[c] = (n, c)
                break
    out = []
    for n in nets:
        if n not in out:
            out.extend(pair.get(n, (n,)))
    return out


def _unit_pins(subckts, cell, unit):
    """[{unit port: net}] for every unit instance under `cell`, however deep, the nets named in
    `cell` (a net local to a sub-cell carries its instance path, e.g. XR0/n1)."""
    out = []

    def walk(c, names, path):
        for i in subckts[c]["insts"]:
            if i["ref"] not in subckts:
                continue
            here = dict(zip(subckts[i["ref"]]["ports"],
                            (names.get(n, path + n) for n in i["nodes"])))
            if i["ref"] == unit:
                out.append(here)
            else:
                walk(i["ref"], here, f"{path}{i['name']}/")
    walk(cell, {}, "")
    return out


def _unit_ports(subckts, unit):
    """(gate-like, supply-like) ports of the unit: supply-like = a supply by name (SUPPLY_NAMES) or
    reaching a FET body inside it -- not every PININFO B port: xschem writes B for any iopin, an
    output's too; gate-like = supply-like or reaching only FET gates and bodies."""
    sc = subckts[unit]
    terms = {}
    for i in sc["insts"]:
        fet = _kind(i["ref"]) in ("nfet", "pfet") and len(i["nodes"]) == 4
        for n, t in zip(i["nodes"], "dgsb" if fet else "x" * len(i["nodes"])):
            terms.setdefault(n, set()).add(t)
    supply = {p for p in sc["ports"] if SUPPLY_NAMES.match(p) or "b" in terms.get(p, ())}
    gate = supply | {p for p in sc["ports"] if terms.get(p) and terms[p] <= {"g", "b"}}
    return gate, supply


def _roles(text, subckts, top, patterns):
    """{cell: role} for the top and every sub-circuit under it (netlist order): the leaf instanced
    most often is the unit; another leaf with a cross-coupled pair and a clock-like port a latch;
    a composite of units only a row (<= ROW_MAX of them) or the array (more), a composite of rows
    the array -- with none, the composites of units are the array; anything else "other"."""
    counts = {}

    def visit(c, mult):
        for i in subckts[c]["insts"]:
            if i["ref"] in subckts:
                counts[i["ref"]] = counts.get(i["ref"], 0) + mult
                visit(i["ref"], mult)
    visit(top, 1)
    cells = [c for c in subckts if c in counts]
    kids = {c: [i["ref"] for i in subckts[c]["insts"] if i["ref"] in subckts] for c in cells}
    leaves = [c for c in cells if not kids[c]]
    unit = max(leaves, key=counts.get) if leaves else None
    roles = {top: "top"}
    for c in leaves:
        if c == unit:
            roles[c] = "unit"
        elif (any(CLOCK_NAMES.match(p) for p in subckts[c]["ports"])
              and _xc_devices(text, subckts, c, patterns)):
            roles[c] = "latch"
    composites = [c for c in cells if kids[c]]
    for c in composites:
        if all(r == unit for r in kids[c]):
            roles[c] = "row" if len(kids[c]) <= ROW_MAX else "array"
    for c in composites:
        if c not in roles and all(roles.get(r) == "row" for r in kids[c]):
            roles[c] = "array"
    if "array" not in roles.values():
        roles.update({c: "array" for c, r in roles.items() if r == "row"})
    return {c: roles.get(c, "other") for c in [top, *cells]}


def _columns(subckts, top, roles):
    """The top's columns ("latches;array": the latches by bit index, highest first, then the
    array), or (None, note) when its instances are not exactly latches and one array."""
    insts = subckts[top]["insts"]
    latches = [i["name"] for i in insts if roles.get(i["ref"]) == "latch"]
    arrays = [i["name"] for i in insts if roles.get(i["ref"]) == "array"]
    if latches and len(arrays) == 1 and len(latches) + 1 == len(insts):
        def bit(item):                  # (netlist position, name): the name's index, else position
            m = re.search(r"(\d+)$", item[1])
            return int(m.group(1)) if m else item[0]
        ordered = [n for _, n in sorted(enumerate(latches), key=bit, reverse=True)]
        return " ".join(ordered) + ";" + arrays[0], None
    other = [i["name"] for i in insts if roles.get(i["ref"]) not in ("latch", "array")]
    return None, (f"no columns for {top}: its instances are not one column of latches and one "
                  f"array (latches {' '.join(latches) or 'none'}; arrays {' '.join(arrays) or 'none'}"
                  f"; others {' '.join(other) or 'none'}), so it is tiled as a row")


def dac_setup(top_sp, sch_dir, catalog=None):
    """The DAC dialog's guesses for a hierarchical DAC netlist (top_sp, its top the DAC):
    {"cells": {cell: {"role", "keys"}}, "grid", "trunk", "shield_candidates", "notes"}.  keys =
    the role's preset (classes/dac.json) and, for the top, columns; the array's nets are
    grid (route_grid: its supplies, then every net reaching every unit only at gates, bodies or
    unit supplies), trunk (route_trunk: its ports that are latch pins in the top, each bit
    beside its complement) and shield_candidates (the grid nets that are not supplies).  Notes
    say what could not be guessed; nothing is written."""
    from bench.circuits import hier_place, topology
    from bench.circuits.sp2sch import parse_text
    presets = (catalog or load()).classes["dac"]["presets"]
    text = Path(top_sp).read_text()
    subckts = parse_text(text)
    if not subckts:
        raise ValueError(f"{top_sp}: no .subckt found")
    top = hier_place.top_subckt(subckts)
    roles = _roles(text, subckts, top, topology.load_patterns(user=False))
    cells = {c: {"role": r, "keys": dict(presets.get(r, {}))} for c, r in roles.items()}
    notes = []
    columns, note = _columns(subckts, top, roles)
    if columns:
        cells[top]["keys"]["columns"] = columns
    else:
        notes.append(note)
    grid, trunk, candidates = [], [], []
    arrays = [c for c, r in roles.items() if r == "array"]
    unit = next((c for c, r in roles.items() if r == "unit"), None)
    if arrays:
        array = arrays[0]
        if len(arrays) > 1:
            notes.append(f"several arrays ({', '.join(arrays)}): nets guessed for {array}")
        ports = subckts[array]["ports"]
        pins = _unit_pins(subckts, array, unit)
        ok, unit_supply = _unit_ports(subckts, unit)
        reach = {}
        for k, m in enumerate(pins):
            for p, n in m.items():
                reach.setdefault(n, []).append((k, p))
        # the array's supplies: its B ports (or supply names) that are supplies by name or reach a
        # unit's supply/body -- a summing output drawn as an iopin is B too, and never grid
        supplies = [n for n in _supplies(text, array, ports)
                    if SUPPLY_NAMES.match(n) or any(p in unit_supply for _, p in reach.get(n, ()))]
        nets = [n for n, hits in reach.items()
                if "/" not in n and n not in supplies and all(p in ok for _, p in hits)
                and {k for k, _ in hits} == set(range(len(pins)))]
        nets.sort(key=lambda n: ports.index(n) if n in ports else len(ports))
        grid, candidates = supplies + nets, nets
        power = set(supplies) | set(_supplies(text, top, subckts[top]["ports"]))
        latch_nets = {n for i in subckts[top]["insts"] if roles.get(i["ref"]) == "latch"
                      for n in i["nodes"]}
        inst = next((i for i in subckts[top]["insts"] if i["ref"] == array), None)
        if inst:
            trunk = _trunk_order([p for p, n in zip(ports, inst["nodes"])
                                  if n in latch_nets and p not in power and n not in power])
    else:
        notes.append(f"no array found under {top}: no net guesses")
    for c in cells:
        if not (Path(sch_dir) / f"{c}.sch").is_file():
            notes.append(f"no {c}.sch in {sch_dir}: its keys cannot be written")
    return {"cells": cells, "grid": grid, "trunk": trunk, "shield_candidates": candidates,
            "notes": notes}


def _floorplan_file(sch_dir, top):
    """The floorplan.json hier_place.load_floorplan reads: <top>.floorplan.json, else
    floorplan.json (may not exist)."""
    own = Path(sch_dir) / f"{top}.floorplan.json"
    return own if own.is_file() else Path(sch_dir) / "floorplan.json"


def _bad_value(key, value):
    """Why hier_place or the placer cannot read `value` (a K {} value's text) as the floorplan key
    `key`, or None: an empty value, a value _floorplan_value cannot parse (rows an integer; gap,
    route_merge, route_margin a number; route_shield net:quiet pairs), an aspect that is not two
    numbers (low, high), a tile that is not row or column."""
    from bench.circuits.hier_place import _floorplan_value          # heavy import (klayout), kept lazy
    if not value.strip():
        return "empty"
    try:
        v = _floorplan_value(key, value)
    except ValueError as e:
        return str(e)
    if key == "aspect" and len(v) != 2:
        return "want two numbers, low and high, e.g. 0.7,1.5"
    if key == "tile" and v not in ("row", "column"):
        return "want row or column"
    return None


def _shown(key, value):
    """key=value for a message, the value quoted when it is empty or holds whitespace."""
    return f'{key}="{value}"' if not value.strip() or re.search(r"\s", value) else f"{key}={value}"


def _dac_props(setup, shields, quiet):
    """{cell: keys} the DAC setup asks for: each cell's keys but those emptied (left unset: the DAC
    write never removes a key), and on the array cell(s) also route_grid, route_trunk (setup's grid
    and trunk) and route_shield (each of `shields` with `quiet`) unless its keys set them."""
    nets = {"route_grid": ",".join(setup.get("grid", [])),
            "route_trunk": ",".join(setup.get("trunk", [])),
            "route_shield": ",".join(f"{n}:{quiet}" for n in shields)}
    out = {}
    for cell, v in setup["cells"].items():
        props = {k: x for k, x in v["keys"].items() if x.strip()}
        if v["role"] == "array":
            props.update({k: x for k, x in nets.items() if x and k not in props})
        out[cell] = props
    return out


def _dac_top(setup):
    return next((c for c, v in setup["cells"].items() if v["role"] == "top"), None)


def _dac_plan(sch_dir, setup, shields, quiet="VSS", open_files=()):
    """dac_write's plan, nothing written: (top keys, {cell: (sch, old bytes, new text, {key:
    value} to write)}, [names of the .sch files to write that are in `open_files`], [the values
    the placer cannot read, "cell: key=value: why"]).  A key a sub-cell's own K {} holds with a
    value the placer cannot read counts as not set: a valid value is written over it, and with
    none to write (the dialog's value emptied) it is listed with the bad values.  Raises
    FileNotFoundError for a sub-cell with keys and no .sch, ValueError (naming the file) for a
    value that cannot be written."""
    sch_dir = Path(sch_dir)
    top = _dac_top(setup)
    fp = _floorplan_file(sch_dir, top)
    opened = {Path(f).resolve() for f in open_files}
    top_keys, writes, busy, bad = {}, {}, [], []
    for cell, props in _dac_props(setup, shields, quiet).items():
        sch = sch_dir / f"{cell}.sch"
        raw = sch.read_bytes() if sch.is_file() else None
        if cell == top:                 # set by the caller on its live block, which keeps a set key
            top_keys = _unset(sch, raw.decode(), props, fp) if raw is not None else props
            for k, x in top_keys.items():       # never written here, but the caller writes it: check now
                _token(k, x)
            bad += [f"{cell}: {_shown(k, x)}: {why}" for k, x in top_keys.items() if (why := _bad_value(k, x))]
            continue
        if raw is None:
            if props:
                raise FileNotFoundError(f"{sch}: no schematic for {cell}; nothing was written")
            continue
        text = raw.decode()
        own = k_props(text)             # a bad value already there, with no value to write over it
        asked = [*setup["cells"][cell]["keys"], *(ROUTE_KEYS if setup["cells"][cell]["role"] == "array" else ())]
        for k in dict.fromkeys(asked):
            if k in own and k not in props and (why := _bad_value(k, own[k])):
                bad.append(f"{cell}: {_shown(k, own[k])} on {sch.name}: {why}; give a value to write over it")
        todo = _unset(sch, text, props, fp, over_bad=True)
        if not todo:
            continue
        bad += [f"{cell}: {_shown(k, x)}: {why}" for k, x in todo.items() if (why := _bad_value(k, x))]
        if sch.resolve() in opened:
            busy.append(sch.name)
        new = _set_file_props(sch, text, todo)
        if new != text:
            writes[cell] = (sch, raw, new, todo)
    return top_keys, writes, busy, bad


def dac_write(sch_dir, setup, shields, quiet="VSS", open_files=()):
    """Write the DAC dialog's edited `setup` (dac_setup's form): each sub-cell's keys, and on the
    array cell(s) also route_grid, route_trunk (setup's grid and trunk) and route_shield (each of
    `shields` with `quiet`) unless its keys set them, into <sch_dir>/<cell>.sch -- only keys not
    already set in its K {}, the floorplan.json or its labels' shield=, with a .bak of each changed
    file.  All or nothing: every sub-cell is checked (its .sch exists, it is not in `open_files`,
    the keys can be written) before any is written.  The top (the schematic open in xschem) is
    never written: its keys, filtered the same way, are returned for the caller to set.  Returns
    {"top": {key: value}, "cells": {cell: [keys written]}} (only cells that changed).  An emptied
    key is left unset; a value the placer cannot read (_bad_value), or a sub-cell's bad value with
    none to write over it, is refused (ValueError) before anything is written."""
    top_keys, writes, busy, bad = _dac_plan(sch_dir, setup, shields, quiet, open_files)
    if bad:
        raise ValueError(f"{'; '.join(bad)} -- nothing was written")
    if busy:
        raise CellOpenError(f"{', '.join(busy)} open in an editor; close them (or save and "
                            "reload) first -- nothing was written")
    for sch, raw, new, _ in writes.values():
        sch.with_name(sch.name + ".bak").write_bytes(raw)
        sch.write_bytes(new.encode())
    return {"top": top_keys, "cells": {c: list(w[3]) for c, w in writes.items()}}


ROUTE_KEYS = ("route_grid", "route_trunk", "route_shield")


def _route_nets(value):
    """The nets of a parsed route_grid or route_trunk (a list, or {"nets": [...], ...})."""
    return value["nets"] if isinstance(value, dict) else list(value or [])


def _dac_problems(setup, props, top_sp):
    """The checks preview_dac makes on the planned `props` against the netlist `top_sp`."""
    from bench.circuits import hier_place
    from bench.circuits.sp2sch import parse_text
    subckts = parse_text(Path(top_sp).read_text())
    if not subckts:
        raise ValueError(f"{top_sp}: no .subckt found")
    problems = []
    top = _dac_top(setup)
    if top and "columns" in props[top]:
        sub = top if top in subckts else hier_place.top_subckt(subckts)
        insts = [i["name"] for i in subckts[sub]["insts"]]
        named = [n for col in hier_place._floorplan_value("columns", props[top]["columns"]) for n in col]
        missing = [n for n in insts if n not in named]
        twice = [n for n in dict.fromkeys(named) if named.count(n) > 1]
        unknown = [n for n in dict.fromkeys(named) if n not in insts]
        if missing:
            problems.append(f"{top}: columns leave out {' '.join(missing)} (every instance of {sub} once)")
        if twice:
            problems.append(f"{top}: columns name {' '.join(twice)} more than once")
        if unknown:
            problems.append(f"{top}: columns name {' '.join(unknown)}, not an instance of {sub}")
    arrays = [c for c, v in setup["cells"].items() if v["role"] == "array"]
    if not arrays and any(setup.get(k) for k in ("grid", "trunk", "shields")):
        problems.append("no array cell: the grid, trunk and shields are not written anywhere")
    for array in arrays:
        p = {k: props[array][k] for k in ROUTE_KEYS if k in props[array]}
        if not p:
            continue
        if array not in subckts:
            problems.append(f"{array}: no .subckt {array} in {Path(top_sp).name}: its nets cannot be checked")
            continue
        have = set(subckts[array]["ports"]) | {n for i in subckts[array]["insts"] for n in i["nodes"]}
        parsed = {}
        for k, text in p.items():
            try:
                parsed[k] = hier_place._floorplan_value(k, text)
            except ValueError:          # preview_dac reports the value (_bad_value)
                pass
        grid = _route_nets(parsed.get("route_grid"))
        shield = parsed.get("route_shield") or {}
        for k, nets in (("route_grid", grid), ("route_trunk", _route_nets(parsed.get("route_trunk"))),
                        ("route_shield", [n for pair in shield.items() for n in pair])):
            absent = [n for n in dict.fromkeys(nets) if n not in have]
            if absent:
                problems.append(f"{array}: {k} names {', '.join(absent)}, not a net of {array}")
        for n, q in shield.items():
            off = [x for x in (n, q) if x not in grid]
            if off:
                problems.append(f"{array}: shielding {n} by {q} needs {' and '.join(off)} on the grid "
                                "(route_grid)")
    return problems


def preview_dac(setup, top_sp, sch_dir=None):
    """{"changes": {cell: {key: value}}, "problems": [str]} for the DAC dialog's edited `setup`
    (dac-write's form: dac_setup's, plus "shields" and "quiet"); writes nothing.  The changes are
    the keys dac_write would set (the top's included); with `sch_dir` exactly those it would write
    there (keys a cell already sets left out), without it every key the setup asks for.  The
    checks see each cell's keys as they will be: with `sch_dir`, the values the cell already sets
    (which the write leaves alone) over the requested ones.  The problems: a value that cannot be
    written; a value the placer cannot read (_bad_value; an emptied value is left unset, not
    checked); with `sch_dir`, each sub-cell with keys and no .sch, and a sub-cell's own value the
    placer cannot read with no value to write over it (with one, the write replaces it: a
    change); the top's columns not naming every instance of the netlist's top exactly once; a
    route_grid, route_trunk or route_shield net of an array cell that is not a net of it in
    `top_sp`; a shielded net or its quiet net not on that cell's grid (the router shields only
    grid nets); grid, trunk or shields with no array cell to carry them."""
    shields, quiet = setup.get("shields", []), setup.get("quiet", "VSS")
    props = _dac_props(setup, shields, quiet)
    problems = []
    if sch_dir is None:
        changes = {c: p for c, p in props.items() if p}
        for c, p in changes.items():
            for k, x in p.items():
                try:
                    _token(k, x)
                except ValueError as e:
                    problems.append(f"{c}: {e}")
                    continue
                if why := _bad_value(k, x):
                    problems.append(f"{c}: {_shown(k, x)}: {why}")
    else:
        top = _dac_top(setup)
        missing = [c for c, p in props.items()
                   if c != top and p and not (Path(sch_dir) / f"{c}.sch").is_file()]
        problems += [f"{c}: no {c}.sch in {sch_dir}: its keys cannot be written" for c in missing]
        rest = {**setup, "cells": {c: v for c, v in setup["cells"].items() if c not in missing}}
        try:
            top_keys, writes, _, bad = _dac_plan(sch_dir, rest, shields, quiet)
            planned = {**({top: top_keys} if top_keys else {}), **{c: w[3] for c, w in writes.items()}}
            changes = {c: planned[c] for c in setup["cells"] if c in planned}
            problems += bad
        except (OSError, ValueError) as e:            # a value that cannot be written
            changes = {}
            problems.append(str(e))
        props = {c: _after_write(Path(sch_dir) / f"{c}.sch", p, _floorplan_file(sch_dir, top), c != top)
                 for c, p in props.items()}
    return {"changes": changes, "problems": problems + _dac_problems(setup, props, top_sp)}


def _after_write(sch, props, fp, over_bad=True):
    """The cell's floorplan keys after dac_write: those it already sets (effective(): K,
    floorplan.json, labels' shield=), which a write leaves alone, over the requested `props` --
    but, with `over_bad` (a sub-cell), a K value the placer cannot read, which a write replaces."""
    if not sch.is_file():
        return props
    try:
        eff = effective(sch, fp)
    except ValueError:                  # an unreadable label shield=: the plan reported it
        return props
    return {**props, **{k: v for k, (v, src) in eff.items()
                        if src != "default" and not (over_bad and src == "K" and _bad_value(k, v))}}


# --- The command line: the contract every front end calls -----------------------------------------
#
# python3 -m bench.circuits.circuit_classes <command> <args>; documented in docs/circuit_classes_cli.md.
# Every output line is tab-separated, a value never carries a tab or newline, and any failure is
# one `ERROR<TAB>message` line (exit 1; a bad command line exits 2) -- never a traceback.

class UsageError(ValueError):
    """The command line is wrong (exit 2)."""


def _field(v):
    return re.sub(r"[\t\r\n]+", " ", str(v))


def _props(keys):
    """`key=value ...` as a K {} block writes them (a value with spaces, ; or , is quoted)."""
    return " ".join(_token(k, v) for k, v in keys.items())


def _cmd_model():
    cat = load()
    rows = [["class", n, c["title"]] for n, c in cat.classes.items()]
    for n, c in cat.classes.items():
        ts = [cat.traits[t] for t in c["traits"]]
        fields = [(k, "cell") for t in ts for k in t["cell_keys"]] + \
                 [(k, "instance") for t in ts for k in t["instance_keys"]]
        rows += [["field", n, k, scope] for k, scope in dict.fromkeys(fields)]
    return rows


def _cmd_get(sch):
    cat = load()
    cls, extra, warn = cell_class(sch, cat)
    traits = list(dict.fromkeys(cat.classes[cls]["traits"] + extra))
    return [["class", cls, ",".join(traits)]] + ([["warning", warn]] if warn else [])


def _cmd_effective(sch, floorplan_json=None):
    return [["key", k, v, src] for k, (v, src) in effective(sch, floorplan_json).items()]


def _cmd_suggest(sp):
    return [["suggest", r["class"], f"{r['score']:g}", "; ".join(r["reasons"])] for r in suggest(sp)]


def _cmd_setup(sp, cls):
    if cls not in load().classes:
        raise ValueError(f"unknown class '{cls}'")
    return [["set", a["target"], a["name"], a["key"], a["value"], a["why"]]
            for a in setup_actions(sp, cls)]


def _cmd_dac_setup(sp, sch_dir, flag=None):
    if flag not in (None, "--json"):
        raise UsageError(f"unknown option '{flag}'")
    s = dac_setup(sp, sch_dir)
    if flag:
        return [[json.dumps(s, indent=2)]]
    return ([["cell", c, v["role"], _props(v["keys"])] for c, v in s["cells"].items()]
            + [["grid", ",".join(s["grid"])], ["trunk", ",".join(s["trunk"])]]
            + [["shield_candidate", n] for n in s["shield_candidates"]]
            + [["note", n] for n in s["notes"]])


def _read_setup(path):
    """The dialog's edited setup (dac-setup --json's form, plus "shields" and "quiet")."""
    name = Path(path).name
    s = json.loads(Path(path).read_text())
    if not isinstance(s, dict) or not isinstance(s.get("cells"), dict):
        raise ValueError(f"{name}: not a DAC setup (no 'cells' object)")
    for c, v in s["cells"].items():
        if not (isinstance(v, dict) and isinstance(v.get("role"), str) and isinstance(v.get("keys"), dict)
                and all(isinstance(x, str) for x in v["keys"].values())):
            raise ValueError(f"{name}: cell '{c}' needs a 'role' and a 'keys' object of strings")
    for key in ("grid", "trunk", "shields"):
        if not isinstance(s.get(key, []), list) or not all(isinstance(x, str) for x in s.get(key, [])):
            raise ValueError(f"{name}: '{key}' must be a list of strings")
    if not isinstance(s.get("quiet", "VSS"), str):
        raise ValueError(f"{name}: 'quiet' must be a string")
    return s


def _cmd_dac_write(setup_json, sch_dir, open_files=""):
    s = _read_setup(setup_json)
    r = dac_write(sch_dir, s, s.get("shields", []), s.get("quiet", "VSS"),
                  [f for f in open_files.split(":") if f])
    return ([["top", _props(r["top"])]]
            + [["wrote", c, ",".join(keys)] for c, keys in r["cells"].items()])


def _read_actions(path):
    """The setup dialog's ticked actions: `set` lines in setup's form (other line types skipped)."""
    out = []
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        f = line.split("\t")
        if f[0] != "set":
            continue
        if len(f) != 6 or f[1] not in ("instance", "label"):
            raise ValueError(f"{Path(path).name}:{n}: not a set line (set, target, name, key, value, why)")
        out.append(dict(zip(("target", "name", "key", "value", "why"), f[1:])))
    return out


def _cmd_preview(what, a, b, c=None):
    """preview setup <netlist.sp> <class> [<actions>] | preview dac <setup.json> <top.sp> [<sch_dir>]."""
    if what == "setup":
        p = preview_setup(a, b, actions=None if c is None else _read_actions(c))
        rows = [["detect"]] if p["detect"] else []
        rows += [["change", x["target"], x["name"], x["key"], x["value"], x["why"]] for x in p["changes"]]
    elif what == "dac":
        p = preview_dac(_read_setup(a), b, c)
        rows = [["change", c, k, v] for c, keys in p["changes"].items() for k, v in keys.items()]
    else:
        raise UsageError(f"usage: preview {COMMANDS['preview'][1]}")
    return rows + [["problem", m] for m in p["problems"]]


def _cmd_kblock(path, *edits):
    """kblock <file> [key=value ... key=]: the props of the block text in <file> (a schematic's
    property string as the editor holds it, without the file's K {} escapes); with edits, <file>
    is first rewritten with them (set_k_props' rules; `key=` removes the key)."""
    props = {}
    for e in edits:
        k, eq, v = e.partition("=")
        if not eq or not re.fullmatch(r"\w+", k):
            raise UsageError(f"kblock: '{e}' is not key=value")
        props[k] = v or None
    with open(path, encoding="utf-8", newline="") as f:
        body = f.read()
    if props:
        body = _set_body_props(body, props)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(body)
    tokens, junk = _scan_props(body)
    return [["prop", m.group(1), _cook(m.group(2))] for m in tokens] + [["junk", w] for w in junk]


def _cmd_suggest_table(d):
    if not Path(d).is_dir():
        raise FileNotFoundError(f"{d}: not a directory")
    return [[line] for line in _suggest_table(d).splitlines()]


# name -> (function, usage); the argument counts come from the function.  A new command is one more
# entry here and one more row in the doc's table.
COMMANDS = {
    "model": (_cmd_model, ""),
    "get": (_cmd_get, "<cell.sch>"),
    "effective": (_cmd_effective, "<cell.sch> [<floorplan.json>]"),
    "suggest": (_cmd_suggest, "<netlist.sp>"),
    "setup": (_cmd_setup, "<netlist.sp> <class>"),
    "dac-setup": (_cmd_dac_setup, "<top.sp> <sch_dir> [--json]"),
    "dac-write": (_cmd_dac_write, "<setup.json> <sch_dir> [<open files, colon-separated>]"),
    "suggest-table": (_cmd_suggest_table, "<dir of .sp>"),
    "kblock": (_cmd_kblock, "<file> [key=value ... key=]"),
    "preview": (_cmd_preview, "setup <netlist.sp> <class> [<actions>] | dac <setup.json> <top.sp> [<sch_dir>]"),
}


def _run(cmd, args):
    fn, usage = COMMANDS[cmd]
    params = inspect.signature(fn).parameters.values()
    varargs = any(p.kind is p.VAR_POSITIONAL for p in params)
    n_max = float("inf") if varargs else len(params)
    n_min = sum(p.default is p.empty and p.kind is not p.VAR_POSITIONAL for p in params)
    if not n_min <= len(args) <= n_max:
        raise UsageError(f"usage: {cmd} {usage}".rstrip())
    return fn(*args)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    out, code = [], 0
    try:
        if not argv or argv[0] not in COMMANDS:
            what = f"unknown command '{argv[0]}'" if argv else "no command"
            raise UsageError(f"{what}; commands: {', '.join(COMMANDS)}")
        out = _run(argv[0], argv[1:])
    except UsageError as e:
        out, code = [["ERROR", str(e)]], 2
    except Exception as e:                  # a front end reads one ERROR line, never a traceback
        msg = f"{e.args[0]!r}: missing" if isinstance(e, KeyError) and e.args else str(e)
        out, code = [["ERROR", msg or type(e).__name__]], 1
    for row in out:
        print("\t".join(_field(f) if len(row) > 1 else str(f) for f in row))
    return code


if __name__ == "__main__":
    sys.exit(main())
