"""Export: a design (its top .sch and folder) -> a nested tree of .arjita files.

With `update`, a level whose content equals the existing bundle's is left
alone: its members by sha256, except the layout, which is compared by
`layout_split.layout_digest` (stored in the manifest), so a layout that was
unpacked, reassembled and saved again does not count as modified."""
import datetime
import fnmatch
import json
import os
import posixpath
import shutil
import subprocess
from dataclasses import dataclass, field

import klayout.db as db

from bench.circuits import arjita_link as al
from . import format as fmt
from . import hierarchy as hy
from . import layout_split as ls

# the tools' commits recorded in a bundle: the placer is where arjita_link
# (bench/circuits/arjita_link.py) was imported from; the launcher is this
# package's checkout (in the unified Arjita repository all three share one)
_REPOS = {"arjita": os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
          "signal_flow_placer": os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(al.__file__)))),
          "hanan_router": os.environ.get("HANAN_ROUTER_DIR", "")}
_NEVER = ("link/",)                                   # mailbox: heartbeats, messages, state (state goes in state/)
_NEVER_DIRS = {"route_logs"}                          # cache: folders never packed, any case, any depth
EXTRA_MAX_BYTES = 50 * 1024 * 1024                    # a bigger file in the design folder is not carried
EXTRAS_MAX_FILES = 500                                # more extras than this: pack refuses (TooManyExtras)
EXTRAS_MAX_TOTAL_BYTES = 200 * 1024 * 1024            # extras bigger than this in total: refused too
_NOT_EXTRA = (".arjita", fmt.REF_SUFFIX, ".bak")
_MB = 1024 * 1024


class TooManyExtras(ValueError):
    """The design folder's other files exceed EXTRAS_MAX_FILES or
    EXTRAS_MAX_TOTAL_BYTES: nothing was written."""


@dataclass
class PackResult:
    root: str
    written: list = field(default_factory=list)
    unchanged: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    extras: int = 0                                   # extra files the top bundle carries
    extras_bytes: int = 0

    @property
    def extras_note(self):
        return (f"carried {self.extras} extra file{'' if self.extras == 1 else 's'} "
                f"({self.extras_bytes / _MB:.1f} MB)")


def _rev(path):
    if not path:
        return None
    try:
        return subprocess.run(["git", "-C", path, "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True, timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _heartbeat(top_sch):
    """The linked KLayout's heartbeat for `top_sch` (read even if stale), or {}.
    A heartbeat naming another schematic (one with the same stem sharing the
    work dir) is not ours: {}."""
    p = os.path.join(al.work_dir_for(top_sch), "link", al.klayout_role(top_sch) + ".json")
    try:
        with open(p, encoding="utf-8") as f:
            value = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    if "schematic" in value:
        sch = value["schematic"]
        if not isinstance(sch, str) or os.path.realpath(sch) != os.path.realpath(top_sch):
            return {}
    return value


def _live_heartbeat(top_sch):
    """The linked KLayout's heartbeat for `top_sch` when it is fresh and its
    process lives (Mailbox.peer), else {}."""
    hb = al.Mailbox(al.work_dir_for(top_sch)).peer(al.klayout_role(top_sch))
    if not isinstance(hb, dict):
        return {}
    sch = hb.get("schematic", top_sch)
    if not isinstance(sch, str) or os.path.realpath(sch) != os.path.realpath(top_sch):
        return {}
    return hb


def find_layout(top_sch):
    """The layout to pack: the linked KLayout's file, else <stem>.oas beside the
    schematic, else the placer's <work>/<stem>_placed.gds, else None."""
    top_sch = os.path.abspath(os.fspath(top_sch))
    stem = os.path.splitext(os.path.basename(top_sch))[0]
    lf = _heartbeat(top_sch).get("layout_file")
    if isinstance(lf, str) and lf and os.path.isfile(lf):
        return lf
    for p in (os.path.join(os.path.dirname(top_sch), stem + ".oas"),
              os.path.join(al.work_dir_for(top_sch), stem + "_placed.gds")):
        if os.path.isfile(p):
            return p
    return None


def _floorplan(sch_dir, top):
    for name in (f"{top}.floorplan.json", "floorplan.json"):
        p = os.path.join(sch_dir, name)
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                return json.load(f)
    return {}


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def _canonical_static_gds(data, wd):
    """A placement JSON whose "static_gds" lies in arjita_work/ stores it
    relative to that folder (unpack makes it absolute again), so the same
    cache packs to the same bytes wherever it was unpacked."""
    try:
        value = json.loads(data)
    except ValueError:
        return data
    if not isinstance(value, dict) or not isinstance(value.get("static_gds"), str) \
            or not os.path.isabs(value["static_gds"]):
        return data
    rel = os.path.relpath(os.path.realpath(value["static_gds"]), os.path.realpath(wd))
    if rel == os.curdir or rel.split(os.sep)[0] == os.pardir:
        return data
    value["static_gds"] = rel.replace(os.sep, "/")
    return json.dumps(value, indent=1).encode()


def _extras(sch_dir, cells, carried, skip, warnings):
    """extras/<path> -> bytes: the design folder's other regular files
    (subfolders too).  Never: hidden files and folders, arjita_work/, symbolic
    links, `carried` (paths already in the bundle), `skip` (top-level names
    the folder's own tools write), bundles, refs, .bak, any *.lock* name,
    <cell>.oas and sidecars.  Skipped with a warning: files over
    EXTRA_MAX_BYTES, names unpack would refuse (fmt.extra_problem), a file
    whose path differs only in case from another's (the first in sorted order
    is kept) and one below a folder that differs only in case from a file.
    More than EXTRAS_MAX_FILES files or EXTRAS_MAX_TOTAL_BYTES in total:
    TooManyExtras, checked before any file is read."""
    found = {}                                        # rel -> (path, size)
    oas = {c.lower() + ".oas" for c in cells}
    for base, dirs, files in os.walk(sch_dir):
        rel_dir = os.path.relpath(base, sch_dir).replace(os.sep, "/")
        rel_dir = "" if rel_dir == "." else rel_dir + "/"
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "arjita_work"
                         and not os.path.islink(os.path.join(base, d)))
        for n in sorted(files):
            rel, path = rel_dir + n, os.path.join(base, n)
            low = n.lower()
            if (n.startswith(".") or rel in carried or rel in skip or os.path.islink(path)
                    or not os.path.isfile(path) or low.endswith(_NOT_EXTRA) or fnmatch.fnmatchcase(low, "*.lock*")
                    or low in oas or low.endswith(".arjita.json")):
                continue
            shown = rel.encode("utf-8", "backslashreplace").decode("utf-8")
            why = fmt.extra_problem(rel, cells, carried)
            if why:
                warnings.append(f"{shown}: not carried (its name {why})")
                continue
            size = os.path.getsize(path)
            if size > EXTRA_MAX_BYTES:
                warnings.append(f"{shown}: not carried (larger than {EXTRA_MAX_BYTES // _MB} MB)")
                continue
            found[rel] = (path, size)
    # two files whose paths differ only in case (Notes.txt, notes.txt): unpack
    # refuses the pair, so only the first in sorted order is carried
    first = {}
    for rel in sorted(found):
        kept = first.setdefault(rel.lower(), rel)
        if kept != rel:
            del found[rel]
            warnings.append(f"{rel}: not carried (its name differs only in case from {kept}, which is)")
    # a file whose path is, ignoring case, a folder on another's path (Sim and
    # sim/run.sp): unpack refuses that pair, so the one below is not carried
    files_low = {k.lower() for k in found}
    for k in sorted(found):
        parts = k.lower().split("/")
        if any("/".join(parts[:i]) in files_low for i in range(1, len(parts))):
            del found[k]
            warnings.append(f"{k}: not carried (a folder on its path differs only in case "
                            "from a file that is)")
    total = sum(size for _p, size in found.values())
    if len(found) > EXTRAS_MAX_FILES or total > EXTRAS_MAX_TOTAL_BYTES:
        raise TooManyExtras(
            f"{sch_dir}: its other files are too many or too big to carry: {len(found)} files, {total / _MB:.1f} MB "
            f"(the limits are {EXTRAS_MAX_FILES} files and {EXTRAS_MAX_TOTAL_BYTES / _MB:.0f} MB in total). "
            "Pack without them (arjita pack --no-extras; in the launcher's Export, untick "
            "\"Include the other files in the design folder\"), or move the design into its own folder.")
    return {"extras/" + rel: _read(path) for rel, (path, _size) in sorted(found.items())}


def _cache_members(wd):
    out = {}
    for base, dirs, files in os.walk(wd):
        rel = os.path.relpath(base, wd).replace(os.sep, "/")
        rel = "" if rel == "." else rel + "/"
        if rel.startswith(_NEVER):
            continue
        # the router's kept logs (router/bin/klayout_autocomplete.py route_log_dir)
        dirs[:] = [d for d in dirs if d.lower() not in _NEVER_DIRS]
        for n in files:
            if n.endswith(".log") or n.startswith(".tmp-"):
                continue
            data = _read(os.path.join(base, n))
            out["cache/" + rel + n] = _canonical_static_gds(data, wd) if n.endswith(".json") else data
    return out


def _sources_sha(members):
    keys = sorted(k for k in members if not k.startswith(("cache/", "state/")))
    return fmt.sha256_bytes("".join(f"{k}:{fmt.sha256_bytes(members[k])}\n" for k in keys).encode())


_STATE = "state/layout_state.json"


def _state_key(data):
    """What a layout state says, for comparing: KLayout's link rewrites the file
    with a new "ts" whenever it opens the layout, and writes one with no
    instances for a top without device cells -- which the placer treats like
    no state (it places from scratch). None for absent or empty; the bytes of
    a state that is not a JSON object."""
    if data is None:
        return None
    try:
        state = json.loads(data)
    except ValueError:
        return data
    if not isinstance(state, dict):
        return data
    if not state.get("instances"):
        return None
    return json.dumps({k: v for k, v in state.items() if k != "ts"}, sort_keys=True)


def _same(existing, manifest, members):
    """Whether the intact bundle `existing` holds this level: the same member
    names, every member but the layout with the same sha256, the layout with
    the same digest, the same layout state (_state_key) and the same
    children. `created` does not count."""
    if existing is None or existing.check():
        return False
    old = existing.manifest
    files = old.get("files")
    if not isinstance(files, dict) or set(files) - {_STATE} != set(members) - {_STATE}:
        return False
    if _state_key(existing.read(_STATE) if _STATE in files else None) != _state_key(members.get(_STATE)):
        return False
    for n, data in members.items():
        if n != _STATE and not n.startswith("layout/") and files[n] != fmt.sha256_bytes(data):
            return False
    if (old.get("layout") or None) != manifest["layout"]:   # top, abstracts and digest
        return False
    return old.get("children") == manifest["children"]


def _existing(path):
    try:
        return fmt.read_bundle(path) if os.path.isfile(path) else None
    except fmt.FormatError:
        return None


def _tree_cells(root):
    out, todo = set(), [root]
    while todo:
        n = todo.pop()
        out.add(n.cell)
        todo.extend(n.children)
    return out


def pack(top_sch, dest, with_cache=False, single=False, force=False, update=False, dry_run=False,
         on_write=None, no_extras=False):
    """With `update`, a level whose existing bundle has a layout but whose new
    pack would have none is refused (ValueError) unless `force`; with
    `dry_run` it is a warning. A top bundle packed with its cache keeps it.
    The top bundle carries the design folder's other files as extras/
    (`_extras`; none with `no_extras`), collected before any bundle is
    written, so TooManyExtras writes nothing.  `on_write(path)` is called after each bundle file is
    written (a caller learns what a pack that fails partway did write)."""
    top_sch = os.path.abspath(os.fspath(top_sch))
    dest = os.path.abspath(os.fspath(dest))
    sch_dir = os.path.dirname(top_sch)
    root = hy.build_tree(top_sch)
    base = os.path.dirname(dest)                      # the top cell's folder
    if os.path.exists(dest) and not (update or force or dry_run):
        raise FileExistsError(f"{dest} exists (use --force, or update)")
    res = PackResult(dest)
    floorplan = _floorplan(sch_dir, root.cell)
    layout_file = find_layout(top_sch)
    if _live_heartbeat(top_sch).get("modified"):
        res.warnings.append("the linked layout has unsaved changes in KLayout: packing the last saved file")
    full = None
    if layout_file:
        full = db.Layout()
        full.read(layout_file)
    design = {n.cell for n in hy.real_nodes_postorder(root)}
    cells = _tree_cells(root)
    locals_ = {s for n in hy.real_nodes_postorder(root) for s in n.local_symbols}
    carried = {c + ext for c in cells for ext in (".sch", ".sym")} | locals_
    skip = {"floorplan.json", f"{root.cell}.floorplan.json", ".arjita-session.json"}
    if layout_file and os.path.dirname(os.path.realpath(layout_file)) == os.path.realpath(sch_dir):
        skip.add(os.path.basename(os.path.realpath(layout_file)))
    extras = {} if no_extras else _extras(sch_dir, cells, carried, skip, res.warnings)
    res.extras, res.extras_bytes = len(extras), sum(len(v) for v in extras.values())
    wd = al.work_dir_for(top_sch)
    tools = {k: _rev(v) for k, v in _REPOS.items()}
    shas = {}                                         # cell -> sha256 of its bundle file
    nodes = [root] if single else hy.real_nodes_postorder(root)
    if full is not None:
        for node in nodes:
            if full.cell(node.cell) is None:
                res.warnings.append(f"{layout_file} has no cell {node.cell}: packed without a layout"
                                    if node is root else
                                    f"{layout_file} has no cell {node.cell}: {node.cell} packed without a layout")

    def bundle_path(node):
        if node is root:
            return dest
        below = posixpath.relpath(node.folder, root.folder)
        return os.path.join(base, *below.split("/"), node.cell + ".arjita")

    if update or dry_run:
        old_top = _existing(dest)
        if old_top is not None and "cache" in old_top.manifest:
            with_cache = True                         # the bundle carries its cache: keep it
        dropped = []
        for node in nodes:
            old = _existing(bundle_path(node))
            if (old is not None and f"layout/{node.cell}.oas" in old.names()
                    and (full is None or full.cell(node.cell) is None)):
                dropped.append(node.cell)
        if dropped:
            msg = (f"drop the layout of {', '.join(dropped)} "
                   f"(layout file: {layout_file or 'none found'})")
            if dry_run:
                res.warnings.append("an update would " + msg)
            elif update and not force:
                raise ValueError(f"refusing to {msg}; use --force")

    for node in nodes:
        members = {f"schematic/{node.cell}.sch": _read(os.path.join(sch_dir, node.cell + ".sch"))}
        sym = os.path.join(sch_dir, node.cell + ".sym")
        if os.path.isfile(sym):
            members[f"symbol/{node.cell}.sym"] = _read(sym)
        if node.cell in floorplan:
            members["floorplan.json"] = (json.dumps({node.cell: floorplan[node.cell]}, indent=1) + "\n").encode()
        for s in node.local_symbols:
            members["symbols/" + s] = _read(os.path.join(sch_dir, s))
        layout_info = None
        if full is not None and full.cell(node.cell) is not None:
            data, layout_info = ls.split_level(full, node.cell, design)
            layout_info["digest"] = ls.layout_digest(data)
            members[f"layout/{node.cell}.oas"] = data
        if node is root:
            state = os.path.join(wd, "link", f"layout_state-{root.cell}.json")
            if os.path.isfile(state):
                members["state/layout_state.json"] = _read(state)
            members["state/link.json"] = (json.dumps({"version": al.VERSION, "top": root.cell,
                                                      "schematic": f"{root.cell}.sch"}, indent=1) + "\n").encode()
            if with_cache and os.path.isdir(wd):
                members.update(_cache_members(wd))
            members.update(extras)
        children = []
        for c in node.children:
            if c.ref is None:
                rel = posixpath.relpath(posixpath.join(c.folder, c.cell + ".arjita"), node.folder)
                children.append({"cell": c.cell, "instances": c.instances, "path": rel,
                                 "sha256": shas.get(c.cell)})
            else:
                children.append({"cell": c.cell, "instances": c.instances,
                                 "path": c.cell + fmt.REF_SUFFIX, "ref": c.ref})
        manifest = {"cell": node.cell, "kind": "composite" if node.children else "leaf",
                    "created": {"time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                                "tools": tools},
                    "pdk": {"name": os.environ.get("PDK"), "root_hint": os.environ.get("PDK_ROOT")},
                    "layout": layout_info, "children": children,
                    "external_symbols": node.external_symbols}
        if node is root:
            manifest["extras"] = sorted(k[len("extras/"):] for k in members if k.startswith("extras/"))
        if any(k.startswith("cache/") for k in members):
            manifest["cache"] = {"sources_sha256": _sources_sha(members)}
        path = bundle_path(node)
        # a damaged bundle reads as None: rewritten, the old file kept as .bak
        existing = _existing(path) if (update or dry_run) else None
        if _same(existing, manifest, members):
            res.unchanged.append(path)
            shas[node.cell] = fmt.sha256_file(path)
            continue
        res.written.append(path)
        if dry_run:
            shas[node.cell] = "dry-run"
            continue
        if update and os.path.isfile(path):
            shutil.copy2(path, path + ".bak")         # one generation; the old file stays until the rename
        shas[node.cell] = fmt.write_bundle(path, manifest, members)
        if on_write is not None:
            on_write(path)
        for c in node.children:
            if c.ref is not None:
                fmt.write_ref(os.path.join(os.path.dirname(path), c.cell + fmt.REF_SUFFIX), c.cell, c.ref)
    return res
