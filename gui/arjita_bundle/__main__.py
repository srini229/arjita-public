"""arjita pack | unpack | info  -- see docs/superpowers/specs/2026-10-09-arjita-bundle-design.md"""
import argparse
import json
import os
import sys

from . import format as fmt
from . import hierarchy as hy


def _emit(out, as_json):
    if as_json:
        print(json.dumps(out))
    else:
        for w in out["warnings"]:
            print(f"warning: {w}", file=sys.stderr)
        if out.get("extras_note"):
            print(out["extras_note"], file=sys.stderr)
        print(out.get("root") or out.get("schematic"))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="arjita")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pack")
    p.add_argument("schematic")
    p.add_argument("-o", "--out", default=".")
    p.add_argument("--with-cache", action="store_true")
    p.add_argument("--single", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--no-extras", action="store_true",
                   help="do not carry the design folder's other files (extras)")
    p.add_argument("--json", action="store_true")
    u = sub.add_parser("unpack")
    u.add_argument("bundle")
    u.add_argument("-o", "--out")
    u.add_argument("--open", action="store_true")
    u.add_argument("--allow-missing", action="store_true")
    u.add_argument("--force", action="store_true")
    u.add_argument("--json", action="store_true")
    i = sub.add_parser("info")
    i.add_argument("bundle")
    a = ap.parse_args(argv)
    open_error = None
    try:
        if a.cmd == "pack":
            from .pack import pack
            top = os.path.splitext(os.path.basename(a.schematic))[0]
            res = pack(a.schematic, os.path.join(os.path.abspath(a.out), top, top + ".arjita"),
                       with_cache=a.with_cache, single=a.single, force=a.force, no_extras=a.no_extras)
            out = {"root": res.root, "written": res.written, "warnings": res.warnings,
                   "extras": res.extras, "extras_bytes": res.extras_bytes, "extras_note": res.extras_note}
        elif a.cmd == "unpack":
            from .unpack import open_tools, unpack
            cell = fmt.read_bundle(a.bundle).manifest["cell"]
            res = unpack(a.bundle, a.out or os.path.join(os.getcwd(), cell),
                         allow_missing=a.allow_missing, force=a.force)
            out = {"schematic": res.schematic, "layout": res.layout, "warnings": res.warnings}
            if a.open:
                try:
                    open_tools(res)
                except OSError as e:                 # the unpack itself succeeded: still report it
                    open_error = e
        else:
            from .unpack import info
            print(info(a.bundle))
            return 0
    except (fmt.FormatError, hy.HierarchyError, OSError, ValueError, RuntimeError) as e:
        print(f"arjita: {e}", file=sys.stderr)
        return 1
    _emit(out, a.json)
    if open_error is not None:
        print(f"arjita: unpacked, but the tools did not start: {open_error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
