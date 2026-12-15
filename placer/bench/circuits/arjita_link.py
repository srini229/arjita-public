"""The xschem <-> KLayout link: the record tying a layout to its schematic,
and the mailbox the two tools talk through (docs/superpowers/specs/
2026-10-07-xschem-klayout-link-eco-design.md, Piece 2). Pure Python; the
KLayout side (klayout_macros/arjita_link_app.py) and xschem
(xschem_macros/arjita_link.tcl, the same mailbox in Tcl) build on it.

Mailbox: <work_dir>/link/
    klayout-<stem>.json          a KLayout's heartbeat for schematic <stem>.sch
    xschem.json                  xschem's heartbeat {role, pid, host, ts, ...}
    to_klayout/, to_xschem/      one JSON file per message
    bad/                         messages that could not be read
A message is written to a .tmp-* name and renamed, so a reader never sees
half a file; names sort by time: <s>.<us>-<pid>-<seq>-<type>.json.

Several schematics can share one work dir (and so one mailbox): a
placement_ready names its schematic, and only that schematic's links take
it. Messages expire: KLayout drops a placement_ready sent more than
KLAYOUT_MSG_GRACE_S before it started, xschem a message older than
XSCHEM_MSG_MAX_AGE_S."""
import itertools
import json
import os
import re
import socket
import time

META_KEY = "arjita_link"
VERSION = 1
HEARTBEAT_EVERY_S = 2.0
STALE_AFTER_S = 10.0
MSG_PLACEMENT_READY = "placement_ready"
MSG_OPEN_SCHEMATIC = "open_schematic"
MSG_LAYOUT_LINKED = "layout_linked"
MSG_ECO_DONE = "eco_done"         # KLayout applied an incremental placement (counts, nets to route)
KLAYOUT_MSG_GRACE_S = 60.0       # a placement sent while KLayout was starting still counts
XSCHEM_MSG_MAX_AGE_S = 600.0
_INBOX = {"klayout": "to_klayout", "xschem": "to_xschem"}
_MSG_NAME = re.compile(r"(\d{10})\.(\d{6})-")


def klayout_role(schematic):
    """The heartbeat role of a KLayout linked to `schematic`: one file per
    schematic, as several can share a work dir."""
    return "klayout-" + os.path.splitext(os.path.basename(schematic))[0]


def message_time(path):
    """When a message was sent, from its file name; None if the name has no time."""
    m = _MSG_NAME.match(os.path.basename(path))
    return int(m.group(1)) + int(m.group(2)) / 1e6 if m else None


def work_dir_for(schematic, name="arjita_work"):
    """sfp_place.tcl's sfp_work_dir: `name` beside the schematic."""
    return os.path.join(os.path.dirname(os.path.abspath(schematic)), name)


def make_record(schematic, top, placement_json=None, work_dir=None):
    """work_dir: given, else the placement JSON's folder (xschem writes it
    there; an absolute $sfp_work_dir puts it away from the schematic), else
    arjita_work beside the schematic."""
    sch = os.path.abspath(schematic)
    if work_dir is None and placement_json:
        work_dir = os.path.dirname(os.path.abspath(placement_json))
    wd = os.path.abspath(work_dir or work_dir_for(sch))
    stem = os.path.splitext(os.path.basename(sch))[0]
    pj = placement_json or os.path.join(wd, f"{stem}_placed.sfp_pcells.json")
    return {"version": VERSION, "schematic": sch, "work_dir": wd,
            "placement_json": os.path.abspath(pj), "top": top}


def write_record(layout, record):
    """Into `layout` as persisted meta info: saved with it in GDS and OASIS."""
    import klayout.db as db
    layout.add_meta_info(db.LayoutMetaInfo(META_KEY, dict(record), "Arjita: the schematic this layout comes from", True))


def read_record(layout):
    value = layout.meta_info_value(META_KEY)
    return dict(value) if isinstance(value, dict) and value.get("schematic") else None


def sidecar_path(layout_file):
    return layout_file + ".arjita.json"


def _write_atomic(path, text):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".tmp-{os.getpid()}-{next(_TMP_SEQ)}")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


_TMP_SEQ = itertools.count()
_MSG_SEQ = itertools.count(1)


def write_sidecar(layout_file, record):
    _write_atomic(sidecar_path(layout_file), json.dumps(record, indent=1) + "\n")


def read_sidecar(layout_file):
    try:
        with open(sidecar_path(layout_file), encoding="utf-8") as f:
            value = json.load(f)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and value.get("schematic") else None


def record_for(layout, layout_file=None):
    """The layout's own record, else its sidecar's."""
    return read_record(layout) or (read_sidecar(layout_file) if layout_file else None)


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, ValueError, TypeError):
        return True
    return True


class Mailbox:
    def __init__(self, work_dir, clock=time.time, host=None, pid=None, pid_alive=None):
        self.dir = os.path.join(os.path.abspath(work_dir), "link")
        self.clock = clock
        self.host = host or socket.gethostname()
        self.pid = os.getpid() if pid is None else pid
        self.pid_alive = pid_alive or _pid_alive

    def beat(self, role, **info):
        """role: "xschem", or klayout_role(<schematic>)."""
        _write_atomic(os.path.join(self.dir, f"{role}.json"), json.dumps(
            dict(info, role=role, pid=self.pid, host=self.host, ts=self.clock())))

    def peer(self, role):
        """The other tool's heartbeat if it is alive, else None."""
        try:
            with open(os.path.join(self.dir, f"{role}.json"), encoding="utf-8") as f:
                hb = json.load(f)
            ts = float(hb["ts"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if self.clock() - ts > STALE_AFTER_S:
            return None
        if hb.get("host") == self.host and not self.pid_alive(hb.get("pid")):
            return None
        return hb

    def send(self, to_role, msg_type, **body):
        t = self.clock()
        sec = int(t)
        usec = int(round((t - sec) * 1e6)) % 1000000
        name = f"{sec:010d}.{usec:06d}-{self.pid}-{next(_MSG_SEQ) % 10000:04d}-{msg_type}.json"
        path = os.path.join(self.dir, _INBOX[to_role], name)
        _write_atomic(path, json.dumps(dict(body, type=msg_type)))
        return path

    def receive(self, role):
        """[(path, message)] waiting for `role`, oldest first. A file that is
        not a JSON object goes to link/bad/."""
        inbox = os.path.join(self.dir, _INBOX[role])
        try:
            names = sorted(n for n in os.listdir(inbox) if not n.startswith(".tmp-"))
        except OSError:
            return []
        out = []
        for n in names:
            path = os.path.join(inbox, n)
            try:
                with open(path, encoding="utf-8") as f:
                    msg = json.load(f)
                if not isinstance(msg, dict) or "type" not in msg:
                    raise ValueError("not a message")
            except (OSError, ValueError):
                bad = os.path.join(self.dir, "bad")
                os.makedirs(bad, exist_ok=True)
                try:
                    os.replace(path, os.path.join(bad, n))
                except OSError:
                    pass
                continue
            out.append((path, msg))
        return out

    def done(self, path):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def xschem_command(schematic, env):
    """How KLayout starts xschem on `schematic`: with $ARJITA_XSCHEMRC if set;
    else plain when the user has ~/.xschem/xschemrc (xschem reads it itself);
    else with the PDK's xschemrc, if $PDK_ROOT has one (the Arjita image)."""
    rc = env.get("ARJITA_XSCHEMRC")
    if rc and os.path.isfile(rc):
        return ["xschem", "--rcfile", rc, schematic]
    home = env.get("HOME")
    if home and os.path.isfile(os.path.join(home, ".xschem", "xschemrc")):
        return ["xschem", schematic]
    pdk = env.get("PDK_ROOT")
    if pdk:
        rc = os.path.join(pdk, env.get("PDK", "sky130B"), "libs.tech", "xschem", "xschemrc")
        if os.path.isfile(rc):
            return ["xschem", "--rcfile", rc, schematic]
    return ["xschem", schematic]
