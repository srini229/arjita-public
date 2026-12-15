"""KLayout: Export design (.arjita)... for the layout in the current view.
The work is done by the arjita CLI (pack --json; see arjita_cli()), run with the
Python found on PATH -- KLayout's embedded interpreter may lack the repo's deps."""
import json
import os
import shutil
import subprocess
import sys

try:
    import pya
except ImportError:                     # tests inject a fake
    pya = None

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import arjita_link as al  # noqa: E402  (bench/circuits/arjita_link.py)

TITLE = "Export design (.arjita)"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))


def arjita_cli():
    """The arjita CLI of this checkout: <repo>/gui/bin/arjita beside this placer
    (the unified layout), else <placer>/bin/arjita (the placer on its own);
    else $ARJITA_ROOT/gui/bin/arjita (a shell's may name another checkout, so
    it comes last).  The first that exists."""
    cands = [os.path.normpath(os.path.join(ROOT, os.pardir, "gui", "bin", "arjita")),
             os.path.join(ROOT, "bin", "arjita")]
    if os.environ.get("ARJITA_ROOT"):
        cands.append(os.path.join(os.environ["ARJITA_ROOT"], "gui", "bin", "arjita"))
    for c in cands:
        if os.path.isfile(c):
            return c
    return cands[1]


def say(text):
    """`text` as one stdout line ("arjita-export: ", lines joined by " | "),
    flushed, for the launcher's KLayout tab.  Never raises."""
    try:
        print("arjita-export: " + " | ".join(l.strip() for l in str(text).splitlines() if l.strip()),
              flush=True)
    except Exception:
        pass


def _box(p, kind, text, buttons=None):
    """MessageBox.<kind> (warning/info/question) with its text, and a
    question's answer, also on stdout (say)."""
    say(text)
    ans = getattr(p.MessageBox, kind)(TITLE, text, p.MessageBox.Ok if buttons is None else buttons)
    if kind == "question":
        say("answer: " + next((n for n in ("Yes", "No", "Cancel", "Ok")
                               if hasattr(p.MessageBox, n) and ans == getattr(p.MessageBox, n)), str(ans)))
    return ans


def _save(cv, p):
    """Write the layout to its own file (via the view, else the layout)."""
    fname = cv.filename()
    if not fname:
        raise RuntimeError("the layout has no file name yet: save it first")
    view = cv.view() if callable(getattr(cv, "view", None)) else getattr(cv, "view", None)
    if view is not None and hasattr(view, "save_as"):
        opts = p.SaveLayoutOptions()
        opts.set_format_from_filename(fname)     # an .oas stays OASIS (the default is GDS2)
        view.save_as(cv.index(), fname, opts)
    else:
        cv.layout().write(fname)


def export_current(pya_module=None):
    p = pya_module or pya
    mw = p.Application.instance().main_window()
    view = mw.current_view()
    cv = view.active_cellview() if view else None
    if cv is None or not cv.is_valid():
        _box(p, "warning", "Open a linked layout first.")
        return None
    rec = al.record_for(cv.layout(), cv.filename() or None)
    if not rec:
        _box(p, "warning", "This layout is not linked to a schematic.")
        return None
    if cv.is_dirty():
        ans = _box(p, "question", "The layout has unsaved changes. Save the layout first?",
                   p.MessageBox.Yes | p.MessageBox.No | p.MessageBox.Cancel)
        if ans == p.MessageBox.Cancel:
            return None
        if ans == p.MessageBox.Yes:
            try:
                _save(cv, p)
            except Exception as e:
                _box(p, "warning", f"Could not save the layout:\n{e}")
                return None
    out = p.FileDialog.ask_existing_dir(TITLE, os.path.dirname(rec["schematic"]))
    if not out:
        return None
    py = shutil.which("python3") or "python3"
    try:
        r = subprocess.run([py, arjita_cli(), "pack",
                            rec["schematic"], "-o", out, "--json"],
                           capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as e:
        _box(p, "warning", f"Export failed:\n{e}")
        return None
    if r.returncode != 0:
        _box(p, "warning", "Export failed:\n" + (r.stderr.strip() or r.stdout.strip()))
        return None
    try:
        res = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        _box(p, "warning", "Export failed: unreadable output:\n" + r.stdout.strip())
        return None
    msg = "Written: " + res["root"]
    if res.get("extras_note"):
        msg += "\n" + res["extras_note"]           # "carried N extra files (X MB)"
    if res.get("warnings"):
        msg += "\n\nWarnings:\n" + "\n".join("- " + w for w in res["warnings"])
    _box(p, "info", msg)
    return res["root"]
