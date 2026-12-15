"""The launcher's document logic, without Qt: one open .arjita = a lock beside
it and a private working folder; Save re-packs into the same tree.

What Save packs (the launcher must know this):
  * The layout is the one KLayout last SAVED.  Unsaved KLayout edits are not
    packed; the launcher asks first (see `tool_modified()`).
  * The working folder is private, so the KLayout heartbeat that `pack` consults
    comes from the KLayout the launcher started on <work>/<cell>.oas, and `pack`
    reads only the top schematic's heartbeat.  Edits made in a KLayout linked to
    a child cell's schematic are not saved.
  * `save()` lets `pack`'s warnings (in the result) and its ValueError (refusing
    to drop an existing level's layout) reach the caller unchanged.

Lock: `<bundle>.lock`, created only exclusively (a fully written temp file is
os.link'ed into place), never overwritten.  A lock of this host whose pid is
dead is stale and is removed; a lock of another host is treated as held (it
cannot be checked).  Removing a stale or corrupt lock happens under an
fcntl.flock on the persistent file `<bundle>.lock.takeover` (never deleted; the
kernel frees it if its holder dies), re-checking the lock's bytes inside it, so
a fresh lock is never removed.  `release()` removes only our own lock;
`remove_lock(raw)` removes a lock the user judged stale (another host's, e.g.
a container that has gone), only while it still has the bytes they were shown
and only when it is not live (`lock_in_use`): a lock of this host whose
integer pid runs is never removed, nor one whose working folder
`<work>/arjita_work/link/` has a fresh heartbeat (Mailbox.peer: fresh and, on
this host, a live pid).  `discard()` refuses such a folder too (FolderInUse).

Changed on disk: the sha256 of every bundle file of the tree is recorded in
`<work>/.arjita-session.json` at open() and after each save(); save() raises
ChangedOnDisk if any differs (save(force=True) overrides).  A save that fails
partway records the files it did write.  open(recover=True)
loads the recorded baseline, so a save by another session after a crash is seen.

Working folder: `<work_root>/<cell>-<12 hex of sha256(bundle path)>` (work_root:
given, else work_root_default()); `discard()`
deletes only a folder strictly inside the work root (checked on real paths)."""
import datetime
import fcntl
import hashlib
import json
import os
import shutil
import socket
import time
import uuid

from bench.circuits import arjita_link as al
from . import format as fmt
from . import settings
from .pack import pack
from .unpack import UnpackResult, unpack


class ChangedOnDisk(Exception):
    """A bundle of the tree changed on disk since this session opened or last saved."""
    def __init__(self, paths):
        super().__init__("changed on disk since opened: " + ", ".join(paths))
        self.paths = paths


class LockInUse(Exception):
    """remove_lock refused: the lock is live (the message says why)."""


class FolderInUse(Exception):
    """discard refused: a program still beats in the working folder."""


class Locked(Exception):
    """.info: the lock's JSON; .raw: its bytes (for remove_lock)."""
    def __init__(self, info, raw=None):
        super().__init__(f"open in another launcher (pid {info.get('pid')} on {info.get('host')})"
                         if info else "the lock file is unreadable")
        self.info = info
        self.raw = raw


def work_root_default():
    """$ARJITA_WORK_ROOT, else the launcher's setting (settings.json), else ~/.cache/arjita/work."""
    return settings.resolve("work_root")[0]


class Session:
    def __init__(self, bundle_path, work_root=None, host=None, pid=None, pid_alive=None):
        self.bundle = os.path.realpath(os.fspath(bundle_path))   # Save must never replace a symlink
        self.cell = fmt.read_bundle(self.bundle).manifest["cell"]
        self.work_root = os.path.abspath(os.fspath(work_root or work_root_default()))
        tag = hashlib.sha256(self.bundle.encode()).hexdigest()[:12]
        self.work_dir = os.path.join(self.work_root, f"{self.cell}-{tag}")
        self.lock_path = self.bundle + ".lock"
        self.host = host or socket.gethostname()
        self.pid = os.getpid() if pid is None else pid
        self.pid_alive = pid_alive or al._pid_alive
        self._seen = {}

    # -- lock -------------------------------------------------------------
    def _read_lock(self):
        try:
            with open(self.lock_path, encoding="utf-8") as f:
                info = json.load(f)
            return info if isinstance(info, dict) else None
        except (OSError, ValueError):
            return None

    def _mine(self, info):
        return info.get("host") == self.host and info.get("pid") == self.pid

    def _create_lock(self):
        """Exclusive create of a fully written lock (os.link fails if one exists)."""
        data = json.dumps({
            "pid": self.pid, "host": self.host,
            "time": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}).encode()
        tmp = f"{self.lock_path}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, self.lock_path)
            return True
        except FileExistsError:
            return False
        finally:
            try:
                os.remove(tmp)
            except FileNotFoundError:
                pass

    def _stale(self, info):
        return info.get("host") == self.host and not self.pid_alive(info.get("pid"))

    def _take_over(self, raw):
        """Remove the lock whose bytes are `raw` (judged stale or corrupt).  Takers
        are serialised by flock on the persistent `.takeover` file and re-check the
        bytes inside it; creation is exclusive, so an existing lock cannot change
        and a fresh one (different bytes) is never removed.  True when it removed it."""
        fd = os.open(self.lock_path + ".takeover", os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                with open(self.lock_path, "rb") as f:
                    same = f.read() == raw
                if same:
                    os.remove(self.lock_path)
                return same
            except FileNotFoundError:
                return False
        finally:
            os.close(fd)                      # also releases the flock

    def acquire(self):
        """Creates the lock exclusively; never overwrites one.  A stale or corrupt
        lock is removed by _take_over first.  Raises Locked, or OSError for real
        filesystem errors."""
        info, bad, raw = {}, 0, None
        for _ in range(100):
            if self._create_lock():
                return
            try:
                with open(self.lock_path, "rb") as f:
                    raw = f.read()
            except FileNotFoundError:
                continue                          # released meanwhile: create it
            except OSError:
                time.sleep(0.02)
                continue
            try:
                info = json.loads(raw.decode("utf-8"))
                if not isinstance(info, dict):
                    raise ValueError
            except ValueError:
                bad += 1                          # may be mid-write by a foreign writer
                if bad < 4:
                    time.sleep(0.02)
                    continue
                self._take_over(raw)              # still unreadable: corrupt, stale
                continue
            bad = 0
            if self._mine(info):
                return
            if not self._stale(info):
                raise Locked(info, raw)
            self._take_over(raw)
        raise Locked(info, raw)

    def live_heartbeat(self):
        """A fresh heartbeat in the working folder's mailbox
        (<work>/arjita_work/link/: xschem.json, klayout-*.json) with
        Mailbox.peer's meaning -- fresh and, on this host, its pid alive -- or None."""
        mb = al.Mailbox(os.path.join(self.work_dir, "arjita_work"), host=self.host, pid_alive=self.pid_alive)
        try:
            names = sorted(os.listdir(mb.dir))
        except OSError:
            return None
        for n in names:
            role = n[:-len(".json")] if n.endswith(".json") else None
            if role and (role == "xschem" or role.startswith("klayout-")):
                hb = mb.peer(role)
                if isinstance(hb, dict):
                    return hb
        return None

    def folder_in_use(self):
        """Why the working folder is in use (a live heartbeat), or None."""
        hb = self.live_heartbeat()
        if hb is None:
            return None
        return (f"its working folder {self.work_dir} is in use: {hb.get('role')} "
                f"(pid {hb.get('pid')} on {hb.get('host')}) is running on it")

    def lock_in_use(self, info):
        """Why the lock `info` (its JSON; None when unreadable) must not be
        removed, or None: a lock of this host whose integer pid runs, or a
        working folder with a live heartbeat."""
        if isinstance(info, dict) and info.get("host") == self.host:
            pid = info.get("pid")
            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 and self.pid_alive(pid):
                return f"the launcher holding it (pid {pid}) is running on this host"
        return self.folder_in_use()

    def remove_lock(self, raw):
        """Remove the lock the user was shown (its bytes `raw`, from Locked.raw)
        and judged stale -- e.g. one left by a container that has gone, whose
        host cannot be checked.  Raises LockInUse when it is live (lock_in_use,
        checked again here).  A lock that changed since is kept (False).  Only
        the lock file is removed.  True when it was removed."""
        if raw is None:
            return False
        try:
            info = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            info = None
        why = self.lock_in_use(info)
        if why:
            raise LockInUse(f"{self.lock_path} was not removed: {why}")
        return self._take_over(raw)

    def release(self):
        info = self._read_lock()
        if info is not None and self._mine(info):
            try:
                os.remove(self.lock_path)
            except OSError:
                pass

    # -- the working folder -------------------------------------------------
    @property
    def schematic(self):
        return os.path.join(self.work_dir, self.cell + ".sch")

    def has_recovery(self):
        if not os.path.isfile(self.schematic):
            return False
        try:
            return self.modified()
        except Exception:
            return True       # unreadable state: offer it rather than lose it silently

    def _snapshot(self):
        """sha256 of every bundle file of the tree (None for a missing child)."""
        out, todo = {}, [self.bundle]
        while todo:
            path = todo.pop()
            if path in out:
                continue
            try:
                out[path] = fmt.sha256_file(path)
                kids = fmt.read_bundle(path).manifest.get("children") or []
            except (OSError, fmt.FormatError):
                out.setdefault(path, None)
                continue
            for c in kids:
                rel = c.get("ref") or c.get("path") if isinstance(c, dict) else None
                if isinstance(rel, str):
                    todo.append(os.path.realpath(os.path.join(os.path.dirname(path), *rel.split("/"))))
        return out

    def tree_files(self):
        """Real paths of every bundle file of the open tree (missing children too)."""
        return sorted(self._snapshot())

    @property
    def _baseline_path(self):
        return os.path.join(self.work_dir, ".arjita-session.json")

    def _store_baseline(self):
        fmt.write_atomic(self._baseline_path, json.dumps(
            {"bundle": self.bundle, "seen": self._seen}).encode())

    def _load_baseline(self):
        try:
            with open(self._baseline_path, encoding="utf-8") as f:
                d = json.load(f)
            if d["bundle"] == self.bundle and isinstance(d["seen"], dict):
                return d["seen"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    def open(self, recover=False):
        """recover=True keeps the existing working folder.  recover=False DELETES
        it (unsaved edits included) and unpacks fresh: callers acquire() first,
        check has_recovery() and ask the user before open(recover=False)."""
        if recover and os.path.isfile(self.schematic):
            self._seen = self._load_baseline() or self._snapshot()
            layout = os.path.join(self.work_dir, self.cell + ".oas")
            return UnpackResult(self.schematic, layout if os.path.isfile(layout) else None, [])
        self.discard()
        self._seen = self._snapshot()
        try:
            res = unpack(self.bundle, self.work_dir)
            self._store_baseline()
            return res
        except BaseException as e:
            try:
                self.discard()    # never leave a half-open folder to be "recovered" later
            except Exception as d:
                raise e from d
            raise

    def modified(self):
        return bool(pack(self.schematic, self.bundle, update=True, dry_run=True).written)

    def changed_on_disk(self):
        now = self._snapshot()
        return sorted(p for p in set(now) | set(self._seen) if now.get(p) != self._seen.get(p))

    def save(self, force=False, drop_layout=False):
        """Raises ChangedOnDisk (with .paths) when a bundle of the tree changed
        since open/last save, unless force=True.  pack's ValueError (it refuses
        to drop a level's existing layout) passes through unless drop_layout."""
        if not force:
            changed = self.changed_on_disk()
            if changed:
                raise ChangedOnDisk(changed)
        wrote = []
        try:
            res = pack(self.schematic, self.bundle, update=True, force=drop_layout, on_write=wrote.append)
        except BaseException:
            # a save that failed partway: the files it did write are ours, so
            # the next save must not report them as changed by another program
            for p in wrote:
                try:
                    self._seen[os.path.realpath(p)] = fmt.sha256_file(p)
                except OSError:
                    pass
            if wrote:
                self._store_baseline()
            raise
        self._seen = self._snapshot()
        self._store_baseline()
        return res

    def discard(self):
        """Delete the working folder; FolderInUse when a program still beats in it."""
        wd = os.path.abspath(self.work_dir)
        if os.path.islink(wd):
            os.unlink(wd)     # only the link; its target is never touched
            return
        if not os.path.isdir(wd):
            return
        why = self.folder_in_use()
        if why:
            raise FolderInUse(f"kept {wd}: {why}")
        real, root = os.path.realpath(wd), os.path.realpath(self.work_root)
        if real == root or not real.startswith(root + os.sep):
            raise ValueError(f"refusing to delete {wd}: not inside {root}")
        shutil.rmtree(real)

    def tool_modified(self):
        """{"klayout": True / False, or None: no live heartbeat, or one whose
        "modified" is null (KLayout could not tell)}."""
        hb = al.Mailbox(os.path.join(self.work_dir, "arjita_work")).peer(al.klayout_role(self.schematic))
        if hb is None or hb.get("modified") is None:
            return {"klayout": None}
        return {"klayout": bool(hb.get("modified"))}
