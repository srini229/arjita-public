"""Run Python inside headless KLayout against the vendored sky130 PDK."""
import concurrent.futures
import json
import os
import pathlib
import subprocess
import tempfile

VENDORED_PDK = pathlib.Path(__file__).resolve().parent / "sky130_klayout_pdk"
_PYCELLS = VENDORED_PDK / "python"

_PREAMBLE = f"""
import json
import sys
sys.path.insert(0, {str(_PYCELLS)!r})
from cells import sky130
sky130()
import pya
_LIB = pya.Library.library_by_name("skywater130")
assert _LIB is not None, "skywater130 library did not register"
"""


def run_klayout(script_path, argv=None):
    """Execute `script_path` in `klayout -b`. The script may read `argv`
    (a list) and `LIB` (the pya.Library) from globals. Returns the
    CompletedProcess; stdout carries whatever the script prints."""
    argv = argv or []
    wrapper = pathlib.Path(script_path).resolve()
    prelude = _PREAMBLE + f"\nargv = {json.dumps(argv)}\nLIB = _LIB\n"
    # In a temp dir, not beside the wrapper: the checkout may be a read-only
    # install (/opt/arjita in the Docker image). Wrapped scripts get `cells`
    # from the prelude's sys.path, not from their own directory.
    with tempfile.TemporaryDirectory(prefix="klrun.") as tmp:
        combined = pathlib.Path(tmp) / f"{wrapper.stem}.combined.py"
        combined.write_text(prelude + wrapper.read_text())
        return subprocess.run(
            ["klayout", "-b", "-r", str(combined)],
            capture_output=True, text=True, timeout=300)


def draw_jobs():
    """How many KLayout runs draw_cells starts at once: $ARJITA_DRAW_JOBS (1:
    one after another), else one per CPU."""
    try:
        n = int(os.environ.get("ARJITA_DRAW_JOBS") or 0)
    except ValueError:
        n = 0
    return n if n > 0 else (os.cpu_count() or 1)


def draw_cells(cells):
    """Draw `cells`, [(name, draw, finish)], a name once. Every `draw` -- one
    run_klayout, which writes that cell's own files and nothing else -- runs
    side by side, draw_jobs() at a time: a KLayout run is about a second of
    start-up whatever it draws, so a circuit's new cells drawn one after
    another are most of its first placement. Then every drawn cell's `finish`
    (the GDS read back: abstract JSON, LEF) runs here, in the caller's thread,
    in order.

    A failed draw is raised (the first, in order) only after the others are
    finished: a drawn cell left without its abstract would pass for a cached
    one the next time."""
    todo = list({name: (draw, finish) for name, draw, finish in cells}.items())
    if not todo:
        return

    def run(draw):
        try:
            draw()
        except Exception as exc:        # raised below, in order
            return exc
        return None

    n = min(len(todo), draw_jobs())
    if n <= 1:
        errors = [run(draw) for _name, (draw, _finish) in todo]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=n) as pool:
            errors = list(pool.map(run, [draw for _name, (draw, _finish) in todo]))
    for (_name, (_draw, finish)), err in zip(todo, errors):
        if err is None:
            finish()
    for err in errors:
        if err is not None:
            raise err
