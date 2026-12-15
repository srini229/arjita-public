"""Import: a tree of .arjita files -> today's working folder (all .sch/.sym side
by side, floorplan.json, <top>.oas linked to the schematic, arjita_work/, and
the top bundle's extras/ at their paths).

Nothing is written outside the target folder: every member name, cell name
and child path in the tree is checked before the first write, and child
bundles must lie inside the folder holding the top bundle.  No member is
written onto a reserved name (fmt.reserved: xschemrc, arjita_work, the
sidecars, a cell's .oas, ...) or through a symbolically linked folder."""
import itertools
import json
import os
import posixpath
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field

import klayout.db as db

from bench.circuits import arjita_link as al
from . import format as fmt
from . import layout_split as ls
from . import settings as st

_STANDARD = {"lab_pin.sym", "ipin.sym", "opin.sym", "iopin.sym", "gnd.sym", "vdd.sym",
             "title.sym", "lab_wire.sym", "noconn.sym"}
_SIDE_BY_SIDE = ("schematic/", "symbol/", "symbols/")   # written to the folder by basename
_DRIVE = fmt._DRIVE
_TMP = itertools.count()
MAX_DEPTH = 256                                         # levels of nesting a tree may have


@dataclass
class UnpackResult:
    schematic: str
    layout: str = None
    warnings: list = field(default_factory=list)


# --- checks -------------------------------------------------------------------

_unsafe_path = fmt.unsafe_path


def _check_member(bundle, name):
    why = _unsafe_path(name)
    if why is None and ".." in name.split("/"):
        why = "contains '..'"
    if why is None and name.startswith(_SIDE_BY_SIDE):
        base = posixpath.basename(name)
        if base in ("", ".", ".."):
            why = "names no file"
    if why is None and name.startswith(("cache/", "extras/")):
        if any(c in ("", ".") for c in name.split("/", 1)[1].split("/")):
            why = "has an empty component"
    if why:
        raise fmt.FormatError(f"{bundle.path}: unsafe member {name!r} ({why})")


def _check_cell(where, cell):
    if (not isinstance(cell, str) or cell in ("", ".", "..") or "/" in cell or "\\" in cell
            or "\0" in cell or _DRIVE.match(cell)):
        raise fmt.FormatError(f"{where}: unsafe cell name {cell!r}")


def _inside(path, root):
    return os.path.commonpath([os.path.abspath(path), os.path.abspath(root)]) == os.path.abspath(root)


# --- the tree -----------------------------------------------------------------

def load_tree(root_bundle):
    """cell -> its real Bundle, warnings, missing (child bundle paths relative to
    the top bundle's folder). Every member, cell name and child path is checked
    (FormatError naming the bundle). A child's file whose checksum differs from
    its parent's record is a warning; a parent packed with --single records
    none. A tree nested more than MAX_DEPTH levels deep is a FormatError."""
    root_bundle = os.path.abspath(os.fspath(root_bundle))
    root_dir = os.path.dirname(root_bundle)
    bundles, warnings, missing, seen = {}, [], [], set()

    def visit(path, expected=None, depth=0):
        if depth > MAX_DEPTH:
            raise fmt.FormatError(f"{root_bundle}: the tree is nested more than {MAX_DEPTH} levels deep")
        seen.add(os.path.realpath(path))
        b = fmt.read_bundle(path)
        warnings.extend(b.check())
        _check_cell(path, b.manifest.get("cell"))
        if expected is not None and b.manifest["cell"] != expected:
            raise fmt.FormatError(f"{path}: holds cell {b.manifest['cell']!r}, "
                                  f"but its parent lists it as {expected!r}")
        for n in b.names():
            _check_member(b, n)
        bundles[b.manifest["cell"]] = b
        here = os.path.dirname(path)
        children = b.manifest.get("children") or []
        if not isinstance(children, list):
            raise fmt.FormatError(f"{path}: children is not a list")
        for c in children:
            if not isinstance(c, dict):
                raise fmt.FormatError(f"{path}: child entry {c!r} is not an object")
            _check_cell(f"{path}: child entry", c.get("cell"))
            rel = c.get("ref") or c.get("path")            # a ref: its own field, not the .arjita-ref file
            why = _unsafe_path(rel)
            if why:
                raise fmt.FormatError(f"{path}: child {c['cell']} path {rel!r} {why}")
            target = os.path.normpath(os.path.join(here, *rel.split("/")))
            if not _inside(target, root_dir):
                raise fmt.FormatError(f"{path}: child {c['cell']} path {rel!r} leads outside {root_dir}")
            if not os.path.isfile(target):
                if c["cell"] not in bundles:
                    m = os.path.relpath(target, root_dir).replace(os.sep, "/")
                    if m not in missing:
                        missing.append(m)
                continue
            if not _inside(os.path.realpath(target), os.path.realpath(root_dir)):
                raise fmt.FormatError(f"{path}: child {c['cell']} path {rel!r} leads outside {root_dir}")
            if c.get("sha256") and fmt.sha256_file(target) != c["sha256"]:
                warnings.append(f"{c['cell']}: changed after {b.manifest['cell']} was packed")
            if c["cell"] in bundles or os.path.realpath(target) in seen:
                continue
            visit(target, c["cell"], depth + 1)

    visit(root_bundle)
    return bundles, warnings, missing


def _through_link(out_dir, rel):
    """Why writing `rel` under `out_dir` would leave it, or None: a folder on
    its path that is a symbolic link, or that is not a folder."""
    parts = rel.split("/")
    for i in range(1, len(parts)):
        p = os.path.join(out_dir, *parts[:i])
        if os.path.islink(p):
            return f"{'/'.join(parts[:i])} is a symbolic link"
        if os.path.exists(p) and not os.path.isdir(p):
            return f"{'/'.join(parts[:i])} is not a folder"
    return None


def _check_targets(out_dir, targets):
    """FileExistsError, before any write, when a file to be written under
    `out_dir` would land on a folder, or a folder on its path is a file or a
    symbolic link."""
    for t in targets:
        rel = os.path.relpath(t, out_dir).replace(os.sep, "/")
        why = _through_link(out_dir, rel)
        if why is None and os.path.isdir(t) and not os.path.islink(t):
            why = f"{rel} is a folder"
        if why:
            raise FileExistsError(f"{out_dir}: cannot write {rel} ({why}): nothing was written")


def _check_extras(root_bundle, top, out_dir, cells, carried):
    """[(member, path relative to the folder)] of the top bundle's extras/,
    each checked: safe, not hidden or a reserved name (fmt.extra_problem), not
    differing only in case from another, not a folder of another extra, and
    not reached through a symbolic link."""
    out = [(n, n[len("extras/"):]) for n in sorted(top.names()) if n.startswith("extras/")]
    lows = {rel.lower() for _n, rel in out}
    first = {}
    for n, rel in out:
        why = fmt.extra_problem(rel, cells, carried)
        if why is None and first.setdefault(rel.lower(), rel) != rel:
            why = f"its name differs only in case from {first[rel.lower()]!r}"
        if why is None:
            parts = rel.lower().split("/")
            if any("/".join(parts[:i]) in lows for i in range(1, len(parts))):
                why = "a folder on its path is another member"
        why = why or _through_link(out_dir, rel)
        if why:
            raise fmt.FormatError(f"{root_bundle}: member {n!r} cannot be restored ({why})")
    return out


def _rebase_static_gds(data, wd):
    """A placement JSON's "static_gds", which pack stores relative to
    arjita_work/, made absolute in the working folder `wd`; other bytes as
    they are."""
    try:
        value = json.loads(data)
    except ValueError:
        return data
    if not isinstance(value, dict) or not isinstance(value.get("static_gds"), str) \
            or os.path.isabs(value["static_gds"]) or not value["static_gds"]:
        return data
    value["static_gds"] = os.path.join(wd, *value["static_gds"].split("/"))
    return json.dumps(value, indent=1).encode()


def _external_ok(s):
    return s.startswith("sky130_fd_pr/") or s in _STANDARD or (
        s.startswith("devices/") and s[len("devices/"):] in _STANDARD)


def _ext_warnings(bundles):
    out = []
    for cell, b in sorted(bundles.items()):
        for s in b.manifest.get("external_symbols") or []:
            if not _external_ok(s):
                out.append(f"{cell}: uses {s}, which this bundle does not carry")
    return out


def _write_layout(ly, path):
    opts = db.SaveLayoutOptions()
    opts.format = "OASIS"
    opts.write_context_info = True
    tmp = os.path.join(os.path.dirname(path), f".tmp-{os.getpid()}-{next(_TMP)}.oas")
    try:
        ly.write(tmp, opts)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


# --- unpack -------------------------------------------------------------------

def unpack(root_bundle, out_dir, allow_missing=False, force=False):
    root_bundle = os.path.abspath(os.fspath(root_bundle))
    out_dir = os.path.abspath(os.fspath(out_dir))
    if os.path.isdir(out_dir) and os.listdir(out_dir) and not force:
        raise FileExistsError(f"{out_dir} is not empty (use --force)")
    bundles, warnings, missing = load_tree(root_bundle)     # every check before any write
    if missing and not allow_missing:
        raise FileNotFoundError("missing child bundles: " + ", ".join(missing))
    warnings += [f"missing child bundle {m}: kept as an outline" for m in missing]
    warnings += _ext_warnings(bundles)
    top = fmt.read_bundle(root_bundle)
    cell = top.manifest["cell"]                          # checked by load_tree
    cells = set(bundles) | {c["cell"] for b in bundles.values() for c in b.manifest.get("children") or []}

    files, floorplan = {}, {}                            # basename -> (bytes, cell)
    for name, b in bundles.items():
        for member in b.names():
            if member.startswith(_SIDE_BY_SIDE):
                base = posixpath.basename(member)
                why = fmt.reserved(base, cells)
                if why:
                    raise fmt.FormatError(f"{b.path}: member {member!r} cannot be restored ({why})")
                data = b.read(member)
                if base in files and files[base][0] != data:
                    warnings.append(f"{base}: differs between {files[base][1]} and {name}; "
                                    f"kept {files[base][1]}'s")
                    continue
                files.setdefault(base, (data, name))
            elif member == "floorplan.json":
                try:
                    value = json.loads(b.read(member))
                except ValueError as e:
                    raise fmt.FormatError(f"{b.path}: floorplan.json is not JSON ({e})") from None
                if not isinstance(value, dict):
                    raise fmt.FormatError(f"{b.path}: floorplan.json is not an object")
                floorplan.update(value)
    extras = _check_extras(root_bundle, top, out_dir, cells, set(files))

    sch = os.path.join(out_dir, cell + ".sch")
    res = UnpackResult(sch, warnings=warnings)
    wd = al.work_dir_for(sch)

    ly = None                                            # reassembled in memory: nothing is written yet
    if f"layout/{cell}.oas" in top.names():
        no_layout = []

        def child(name):
            b = bundles.get(name)
            if b is not None and f"layout/{name}.oas" in b.names():
                return b.read(f"layout/{name}.oas")
            if b is not None:
                no_layout.append(name)
            return None

        try:
            ly, lw, lmissing = ls.reassemble(top.read(f"layout/{cell}.oas"), child, allow_missing=True)
        except RuntimeError as e:                        # klayout cannot read a layout member
            raise fmt.FormatError(f"{root_bundle}: a layout in the tree is malformed ({e})") from None
        res.warnings += lw
        if no_layout and not allow_missing:
            raise FileNotFoundError("child bundles without a layout, placed as outlines: "
                                    + ", ".join(sorted(no_layout)))
        res.warnings += [f"{n}: its bundle has no layout: kept as an outline" for n in sorted(no_layout)]
        absent = {c.get("cell") for b in bundles.values() for c in b.manifest.get("children") or []
                  if c.get("cell") not in bundles}       # already reported by path above
        unreported = [n for n in lmissing if n not in no_layout and n not in absent]
        if unreported and not allow_missing:
            raise FileNotFoundError("the layout places cells no bundle in the tree provides: "
                                    + ", ".join(unreported))
        res.warnings += [f"{n}: no bundle in the tree provides it: kept as an outline" for n in unreported]
        rec = al.make_record(sch, cell, work_dir=wd)
        al.write_record(ly, rec)

    state = "state/layout_state.json" in top.names()
    cache = []
    if any(n.startswith("cache/") for n in top.names()):
        from .pack import _sources_sha
        members = {n: top.read(n) for n in top.names()}
        if _sources_sha(members) == (top.manifest.get("cache") or {}).get("sources_sha256"):
            cache = [n for n in top.names() if n.startswith("cache/")
                     and not n[len("cache/"):].lower().startswith("link/")]   # the mailbox is never restored
        else:
            res.warnings.append("the cache does not match the sources: dropped (the next Place rebuilds it)")

    # every target, before the first write (--force over an existing folder)
    targets = [os.path.join(out_dir, base) for base in files]
    targets += [os.path.join(out_dir, *rel.split("/")) for _m, rel in extras]
    if floorplan:
        targets.append(os.path.join(out_dir, "floorplan.json"))
    if ly is not None:
        targets += [os.path.join(out_dir, cell + ".oas"), al.sidecar_path(os.path.join(out_dir, cell + ".oas"))]
    if state:
        targets.append(os.path.join(wd, "link", f"layout_state-{cell}.json"))
    targets += [os.path.join(wd, *n[len("cache/"):].split("/")) for n in cache]
    _check_targets(out_dir, targets)

    os.makedirs(out_dir, exist_ok=True)
    for base, (data, _cell) in files.items():
        fmt.write_atomic(os.path.join(out_dir, base), data)
    for member, rel in extras:
        why = _through_link(out_dir, rel)                # again, just before the write
        if why:
            raise fmt.FormatError(f"{root_bundle}: member {member!r} cannot be restored ({why})")
        fmt.write_atomic(os.path.join(out_dir, *rel.split("/")), top.read(member))
    if floorplan:
        fmt.write_atomic(os.path.join(out_dir, "floorplan.json"),
                         (json.dumps(floorplan, indent=1) + "\n").encode())
    if ly is not None:
        res.layout = os.path.join(out_dir, cell + ".oas")
        _write_layout(ly, res.layout)
        al.write_sidecar(res.layout, rec)

    if state:
        fmt.write_atomic(os.path.join(wd, "link", f"layout_state-{cell}.json"), top.read("state/layout_state.json"))
    for n in cache:
        rel = n[len("cache/"):]
        data = top.read(n)
        if rel.endswith(".json"):
            data = _rebase_static_gds(data, wd)
        fmt.write_atomic(os.path.join(wd, *rel.split("/")), data)
    return res


def info(root_bundle):
    bundles, warnings, missing = load_tree(root_bundle)
    top = fmt.read_bundle(root_bundle)
    lines = [f"{top.manifest['cell']}  (format {top.manifest['format']}, "
             f"PDK {(top.manifest.get('pdk') or {}).get('name')})"]

    def walk(cell, depth, path):
        b = bundles.get(cell)
        if b is None or cell in path:
            return
        for c in b.manifest.get("children") or []:
            tag = " (ref)" if c.get("ref") else ""
            lines.append("  " * (depth + 1) + f"{c['cell']} x{c.get('instances')}{tag}")
            if not c.get("ref"):
                walk(c["cell"], depth + 1, path | {cell})

    walk(top.manifest["cell"], 0, frozenset())
    ext = sorted({s for b in bundles.values() for s in b.manifest.get("external_symbols") or []})
    if ext:
        lines.append("external symbols: " + ", ".join(ext))
    extras = sorted(n[len("extras/"):] for n in top.names() if n.startswith("extras/"))
    if extras:
        lines.append("extras: " + ", ".join(extras))
    lines += [f"missing: {m}" for m in missing] + [f"warning: {w}" for w in warnings]
    return "\n".join(lines)


def tool_commands(result, env=None):
    """(xschem argv, KLayout argv or None) for an unpacked design: the KLayout
    one only when there is a layout. $ARJITA_XSCHEM_CMD / $ARJITA_KLAYOUT_CMD
    (shell-split prefixes; the file is appended) replace the defaults: xschem as
    KLayout starts it (`arjita_link.xschem_command`) and `klayout -e <layout>`.
    $ARJITA_KLAYOUT_ARGS (shell-split, e.g. "-d 10" for KLayout's own log) goes
    into KLayout's argv just before the layout."""
    env = os.environ if env is None else env
    if env.get("ARJITA_XSCHEM_CMD"):
        xs = shlex.split(env["ARJITA_XSCHEM_CMD"]) + [result.schematic]
    else:
        xs = al.xschem_command(result.schematic, env)
    kl = None
    if result.layout:
        if env.get("ARJITA_KLAYOUT_CMD"):
            kl = shlex.split(env["ARJITA_KLAYOUT_CMD"])
        else:
            kl = [shutil.which("klayout") or "klayout", "-e"]
        kl += shlex.split(env.get("ARJITA_KLAYOUT_ARGS", "")) + [result.layout]
    return xs, kl


def open_tools(result, env=None):
    """xschem on the schematic and, when there is a layout, `klayout -e` on it.
    Both are detached (own session) and never inherit the caller's terminal or
    pipes, so a caller that captures our output is not held until they exit:
    xschem gets stdin from /dev/null, each tool's stdout+stderr are appended to
    <folder>/arjita_work/{xschem,klayout}_launch.log. $ARJITA_XSCHEM_CMD and
    $ARJITA_KLAYOUT_CMD (shell-split prefixes; the file is appended) replace the
    default commands. Both run with PYTHONUNBUFFERED=1 (their Python -- KLayout's
    macros, the placer -- writes each line as it comes), and with this
    repository's paths (settings.repo_env: an inherited $HANAN_ROUTER_DIR etc.
    naming an older checkout is replaced, said once on stderr). If KLayout
    cannot start, xschem is terminated and the OSError propagates."""
    env = dict(st.repo_env(dict(env or os.environ), warn=st._stderr), PYTHONUNBUFFERED="1")
    folder = os.path.dirname(result.schematic)
    logs = al.work_dir_for(result.schematic)
    os.makedirs(logs, exist_ok=True)

    def start(argv, log, **kw):
        with open(os.path.join(logs, log), "ab") as out:
            return subprocess.Popen(argv, cwd=folder, env=env, stdout=out, stderr=subprocess.STDOUT,
                                    start_new_session=True, **kw)

    xs, kl = tool_commands(result, env)
    procs = [start(xs, "xschem_launch.log", stdin=subprocess.DEVNULL)]
    if kl:
        try:
            procs.append(start(kl, "klayout_launch.log", stdin=subprocess.DEVNULL))
        except OSError:
            for p in procs:
                p.terminate()
            raise
    return procs
