"""arjita-gui: the launcher window.  It opens a .arjita like a document: the
design is unpacked into a private working folder (session.Session), xschem and
KLayout run on it as child processes with their output in tabs (xschem's tab
has a Tcl console line wired to its stdin), and Save re-packs into the same
tree.  See docs/superpowers/specs/2026-10-09-arjita-bundle-design.md.

Safety rules the window keeps (it writes into users' design files):
  * acquire() comes before has_recovery()/open().  A design locked by another
    launcher opens read-only into a temporary working folder of its own; the
    other launcher's folder and lock are never touched.
  * A working folder left by an earlier session is only deleted on an explicit
    "Discard them".
  * Save asks first when KLayout (heartbeat; a running KLayout with no
    heartbeat, or one whose "modified" is null = unknown = ask) or xschem
    (`xschem get modified` through the console pipe; no answer = unknown =
    ask) has unsaved edits, and
    asks before overwriting bundles that changed on disk or dropping a layout.
  * The lock is released on every exit path: close, Quit, a failure while
    closing, and (from main()) atexit and SIGTERM/SIGINT.
  * The working folder is only discarded after both tools have stopped.
Every dialog goes through the module-level `ask` (and `tell`, which uses it),
file choosers through QFileDialog, the export options through
`export_options` and the settings through `settings_dialog`, so tests can
script them."""
import atexit
import concurrent.futures
import contextlib
import itertools
import os
import re
import shutil
import signal
import sys
import tempfile
import traceback

try:
    from PyQt5 import QtCore, QtGui, QtWidgets
except ImportError:                                     # pragma: no cover - PyQt6 hosts
    from PyQt6 import QtCore, QtGui, QtWidgets

from bench.circuits import arjita_link as al
from . import format as fmt
from . import pack as pk
from . import session as ss
from . import settings as st
from . import unpack as up

FILTER = "Arjita design (*.arjita)"
_QSEQ = itertools.count(1)
_ANSWER = re.compile(r"ARJITA_Q (\d+) ([^\s\[\]]*)\s*$")
# 1 while a placement xschem started (sfp_place.tcl) runs; sfp_stop_placement ends it
# (a placement runs, or a queued one is about to start)
PLACING_Q = ("expr {([info exists ::sfp_placing] && $::sfp_placing) || "
             "([info exists ::sfp_place_after] && [string length $::sfp_place_after] > 0)}")
STOP_PLACEMENT = "catch sfp_stop_placement"


# --- Qt5/Qt6 shims ----------------------------------------------------------------

def _enum(cls, name):
    """`name` is the PyQt6 scoped spelling ("ProcessState.NotRunning"); PyQt5
    keeps the member on the class itself."""
    obj = cls
    try:
        for part in name.split("."):
            obj = getattr(obj, part)
        return obj
    except AttributeError:
        return getattr(cls, name.rsplit(".", 1)[-1])


def _exec(obj):
    return obj.exec() if hasattr(obj, "exec") else obj.exec_()


def match_recursive():
    return _enum(QtCore.Qt, "MatchFlag.MatchRecursive") | _enum(QtCore.Qt, "MatchFlag.MatchExactly")


# --- dialogs (module level, so tests can script them) ------------------------------

LABELS = {"yes": "Yes", "no": "No", "cancel": "Cancel", "save": "Save", "discard": "Discard",
          "retry": "Retry", "readonly": "Open &read-only", "recover": "Recover unsaved changes",
          "ok": "OK"}


def ask(parent, text, buttons, default=None):
    """A modal question.  `buttons` are keys of LABELS or (key, label) pairs;
    `default` is the key of the button Return presses.  Returns the key of the
    button pressed ("cancel" when the box is closed)."""
    box = QtWidgets.QMessageBox(parent)
    box.setWindowTitle("Arjita")
    box.setText(text)
    box.setIcon(_enum(QtWidgets.QMessageBox, "Icon.Question"))
    keys = []
    for b in buttons:
        key, label = b if isinstance(b, tuple) else (b, LABELS.get(b, b.title()))
        role = _enum(QtWidgets.QMessageBox, "ButtonRole.RejectRole" if key == "cancel" else "ButtonRole.AcceptRole")
        btn = box.addButton(label, role)
        keys.append((btn, key))
        if key == "cancel":
            box.setEscapeButton(btn)
        if key == default:
            box.setDefaultButton(btn)
    _exec(box)
    clicked = box.clickedButton()
    return next((k for b, k in keys if b is clicked), "cancel")


def tell(parent, text):
    ask(parent, text, ["ok"])


def export_options(parent, folder):
    """(folder, with_cache, single, extras) or None: the Export… dialog."""
    d = QtWidgets.QDialog(parent)
    d.setWindowTitle("Export design")
    form = QtWidgets.QFormLayout(d)
    edit = QtWidgets.QLineEdit(folder or "")
    browse = QtWidgets.QPushButton("Browse…")
    row = QtWidgets.QHBoxLayout()
    row.addWidget(edit)
    row.addWidget(browse)
    browse.clicked.connect(lambda *_: edit.setText(
        QtWidgets.QFileDialog.getExistingDirectory(d, "Export into folder", edit.text()) or edit.text()))
    cache = QtWidgets.QCheckBox("include cache")
    single = QtWidgets.QCheckBox("this level only")
    extras = QtWidgets.QCheckBox("Include the other files in the design folder")
    extras.setChecked(True)
    form.addRow("Folder", row)
    form.addRow(cache)
    form.addRow(single)
    form.addRow(extras)
    bb = QtWidgets.QDialogButtonBox(_enum(QtWidgets.QDialogButtonBox, "StandardButton.Ok")
                                    | _enum(QtWidgets.QDialogButtonBox, "StandardButton.Cancel"))
    bb.accepted.connect(d.accept)
    bb.rejected.connect(d.reject)
    form.addRow(bb)
    _exec(d)
    if d.result() != 1 or not edit.text().strip():           # 1 = Accepted in PyQt5 and PyQt6
        return None
    return edit.text().strip(), cache.isChecked(), single.isChecked(), extras.isChecked()


SETTINGS_HELP = {
    "work_root": "where opened designs are unpacked; used from the next Open",
    "primitive_cache": "where the placer keeps the device cells it generates; xschem and KLayout "
                       "get it as $ARJITA_PRIMITIVE_CACHE at their next (re)start",
}


class SettingsDialog(QtWidgets.QDialog):
    """The Settings… dialog: one folder field (+ Browse…) per entry of `info`
    (Launcher._settings_info); a field set by an environment variable is
    read-only and says so.  `note`: shown under the fields."""

    def __init__(self, parent, info, note=None):
        super().__init__(parent)
        self.setWindowTitle("Arjita settings")
        self.fields, self.browse, self._locked = {}, {}, set()
        lay = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()
        lay.addLayout(form)
        for i in info:
            key = i["key"]
            edit = QtWidgets.QLineEdit(i["value"] or "")
            edit.setPlaceholderText(f"default: {i['default']}")
            edit.setMinimumWidth(420)
            btn = QtWidgets.QPushButton("Browse…")
            btn.clicked.connect(lambda *_, e=edit, t=i["label"]: e.setText(
                QtWidgets.QFileDialog.getExistingDirectory(self, t, e.text()) or e.text()))
            row = QtWidgets.QHBoxLayout()
            row.addWidget(edit)
            row.addWidget(btn)
            col = QtWidgets.QVBoxLayout()
            col.addLayout(row)
            if i["source"] == "env":
                edit.setReadOnly(True)
                btn.setEnabled(False)
                self._locked.add(key)
                hint = f"set by ${i['env']} (unset it to change this here)"
            else:
                hint = SETTINGS_HELP.get(key, "") + "; empty = the default"
            label = QtWidgets.QLabel(hint)
            label.setWordWrap(True)
            col.addWidget(label)
            form.addRow(i["label"], col)
            self.fields[key], self.browse[key] = edit, btn
        if note:
            label = QtWidgets.QLabel(note)
            label.setWordWrap(True)
            lay.addWidget(label)
        bb = QtWidgets.QDialogButtonBox(_enum(QtWidgets.QDialogButtonBox, "StandardButton.Save")
                                        | _enum(QtWidgets.QDialogButtonBox, "StandardButton.Cancel"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self):
        """{key: text} of the fields the user may change."""
        return {k: e.text() for k, e in self.fields.items() if k not in self._locked}


def settings_dialog(parent, info, note=None):
    """{key: text} of the editable fields, or None (cancelled): the Settings… dialog."""
    d = SettingsDialog(parent, info, note)
    _exec(d)
    values = d.values() if d.result() == 1 else None      # 1 = Accepted in PyQt5 and PyQt6
    d.deleteLater()
    return values


# --- a tool's tab -------------------------------------------------------------------

class ToolTab(QtWidgets.QWidget):
    """One child process: its merged output, status, Restart and (console=True)
    a line whose text goes to the process's stdin.  `env`: the whole
    environment (default: the launcher's), or a function returning it, called
    at each start; PYTHONUNBUFFERED=1 is always added,
    so a Python inside the tool streams its output into the tab line by line.
    The log keeps the last LOG_MAX_BLOCKS lines (a real route printed 28k
    "hanan_router:" lines); output is shown in batches, at most every
    APPEND_INTERVAL_MS and at most APPEND_CHUNK characters a batch, so a tool
    printing fast cannot freeze the window."""

    LOG_MAX_BLOCKS = 200000
    APPEND_INTERVAL_MS = 100
    APPEND_CHUNK = 256 * 1024

    def __init__(self, title, command, cwd, console=False, env=None, parent=None):
        super().__init__(parent)
        self.title, self.command, self.cwd, self.console, self.env = title, command, cwd, console, env
        self.proc = None
        self.note = None                     # status when there is nothing to start
        self.confirm_restart = None          # () -> bool, asked before the Restart button restarts
        self.external = None                 # status of a process on this tab's file that we did not start
        self._buf = ""
        self._answers = {}
        self._wait = None                    # (n, QEventLoop) while query() waits
        self._pending = []                   # output not shown yet (append -> _flush)
        self._flush_timer = QtCore.QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(self.APPEND_INTERVAL_MS)
        self._flush_timer.timeout.connect(lambda: self._flush())
        lay = QtWidgets.QVBoxLayout(self)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(self.LOG_MAX_BLOCKS)
        self.log.setFont(QtGui.QFontDatabase.systemFont(_enum(QtGui.QFontDatabase, "SystemFont.FixedFont")))
        lay.addWidget(self.log)
        if console:
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel(f"{title}%"))
            self.line = QtWidgets.QLineEdit()
            self.line.setPlaceholderText("Tcl command")
            self.send_button = QtWidgets.QPushButton("Send")
            row.addWidget(self.line)
            row.addWidget(self.send_button)
            lay.addLayout(row)
            self.line.returnPressed.connect(self._send_line)
            self.send_button.clicked.connect(lambda *_: self._send_line())
        row = QtWidgets.QHBoxLayout()
        self.status_label = QtWidgets.QLabel("not started")
        self.restart_button = QtWidgets.QPushButton("Restart")
        self.restart_button.clicked.connect(lambda *_: self._restart_clicked())
        row.addWidget(self.status_label, 1)
        row.addWidget(self.restart_button)
        lay.addLayout(row)
        self._update_status()

    # -- queries
    def text(self):
        """Everything shown so far, output still waiting for its batch included."""
        self._flush(everything=True)
        return self.log.toPlainText()

    def status(self):
        return self.status_label.text()

    def pid(self):
        return int(self.proc.processId()) if self.proc is not None else 0

    def running(self):
        return self.proc is not None and self.proc.state() != _enum(QtCore.QProcess, "ProcessState.NotRunning")

    # -- output
    def append(self, text):
        """Queue `text` for the log: shown by the next batch (_flush)."""
        if not text:
            return
        self._pending.append(text)
        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush(self, everything=False):
        """Show queued output: all of it with `everything`, else up to
        APPEND_CHUNK characters (cut after a newline), the rest by the next
        batch.  Only the lines the log keeps are inserted."""
        if not self._pending:
            return
        data = "".join(self._pending)
        self._pending = []
        if not everything and len(data) > self.APPEND_CHUNK:
            cut = data.rfind("\n", 0, self.APPEND_CHUNK) + 1 or self.APPEND_CHUNK
            data, rest = data[:cut], data[cut:]
            self._pending.append(rest)
            self._flush_timer.start()
        if data.count("\n") > self.LOG_MAX_BLOCKS:      # the log would drop the rest at once
            data = "\n".join(data.split("\n")[-(self.LOG_MAX_BLOCKS + 1):])
        end = _enum(QtGui.QTextCursor, "MoveOperation.End")
        self.log.moveCursor(end)
        self.log.insertPlainText(data)
        self.log.moveCursor(end)

    def _read(self, p):
        data = bytes(p.readAllStandardOutput()).decode("utf-8", "replace")
        if not data:
            return
        self.append(data)
        if p is not self.proc:
            return
        self._buf += data
        *lines, self._buf = self._buf.split("\n")
        for line in lines:
            m = _ANSWER.search(line.rstrip("\r"))
            if m:
                self._answers[int(m.group(1))] = m.group(2)
                if self._wait and self._wait[0] == int(m.group(1)):
                    self._wait[1].quit()

    def _update_status(self, *_):
        if self.running():
            self.status_label.setText(f"running (pid {self.pid()})")
        elif self.external:
            self.status_label.setText(self.external)
        elif self.proc is not None and self.proc.property("arjita_exit") is not None:
            self.status_label.setText(str(self.proc.property("arjita_exit")))
        else:
            self.status_label.setText(self.note or "not started")
        self.restart_button.setEnabled(bool(self.command))
        if self.console:
            self.line.setEnabled(self.running())
            self.send_button.setEnabled(self.running())

    def _finished(self, p, code, status):
        self._read(p)                        # what it printed last, if not read yet
        crashed = status == _enum(QtCore.QProcess, "ExitStatus.CrashExit")
        p.setProperty("arjita_exit", f"exited (code {code})" + (", killed" if crashed else ""))
        if p is self.proc:
            if self._wait:
                self._wait[1].quit()
            self._update_status()

    def _error(self, p, err):
        if err == _enum(QtCore.QProcess, "ProcessError.FailedToStart"):
            p.setProperty("arjita_exit", f"failed to start: {p.errorString()}")
            self.append(f"[{self.title} failed to start: {p.errorString()}]\n")
            if p is self.proc:
                self._update_status()

    # -- control
    def set_command(self, command, cwd, note=None):
        """A new command (a design switch): the previous process's exit state and
        any external status are forgotten (a running process is kept)."""
        self.command, self.cwd, self.note, self.external = command, cwd, note, None
        if self.proc is not None and not self.running():
            self.proc.deleteLater()
            self.proc = None
        self._update_status()

    def start(self):
        if not self.command or self.running():
            self._update_status()
            return self.running()
        p = QtCore.QProcess(self)
        p.setProcessChannelMode(_enum(QtCore.QProcess, "ProcessChannelMode.MergedChannels"))
        if self.cwd:
            p.setWorkingDirectory(self.cwd)
        env = self.env() if callable(self.env) else self.env
        if env is not None:
            pe = QtCore.QProcessEnvironment()
            for k, v in env.items():
                pe.insert(k, v)
        else:
            pe = QtCore.QProcessEnvironment.systemEnvironment()
        # KLayout's embedded Python (and xschem's Python children, the placer)
        # block-buffer a piped stdout: without this the tab gets it all at exit
        pe.insert("PYTHONUNBUFFERED", "1")
        p.setProcessEnvironment(pe)
        p.readyReadStandardOutput.connect(lambda p=p: self._read(p))
        p.started.connect(self._update_status)
        p.finished.connect(lambda code, st, p=p: self._finished(p, code, st))
        p.errorOccurred.connect(lambda err, p=p: self._error(p, err))
        self.proc, self._buf, self._answers = p, "", {}
        self.append(f"$ {' '.join(self.command)}\n")
        p.start(self.command[0], list(self.command[1:]))
        p.waitForStarted(5000)
        self._update_status()
        return self.running()

    def send(self, line):
        if not self.running():
            self.append(f"[{self.title} is not running]\n")
            return False
        self.append(f"% {line}\n")
        self.proc.write((line + "\n").encode())
        return True

    def _send_line(self):
        text = self.line.text()
        if text.strip():
            self.send(text)
        self.line.clear()

    def query(self, tcl_expr, timeout_ms=2000):
        """The value Tcl prints for `[tcl_expr]`, or None (not running, busy, or
        no answer in time)."""
        if not self.running() or self._wait is not None:
            return None
        n = next(_QSEQ)
        loop = QtCore.QEventLoop()
        timer = QtCore.QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        self._wait = (n, loop)
        try:
            self.proc.write(f'puts "ARJITA_Q {n} [{tcl_expr}]"\n'.encode())
            if n not in self._answers:
                timer.start(timeout_ms)
                _exec(loop)
        finally:
            timer.stop()
            self._wait = None
        return self._answers.pop(n, None)

    def stop(self, grace_ms=3000):
        """On a console: stop xschem's placement (its placer writes into the
        working folder and would outlive xschem), then `exit`.  Then SIGTERM, and
        SIGKILL after `grace_ms` (KLayout ignores SIGTERM).  Only this tab's own
        child, by its PID.  True when it is no longer running."""
        p = self.proc
        if p is None or not self.running():
            return True
        if self.console:
            try:
                p.write((STOP_PLACEMENT + "\nexit\n").encode())
            except RuntimeError:
                pass
            p.waitForFinished(min(1000, grace_ms))
        if self.running():
            p.terminate()
            p.waitForFinished(grace_ms)
        if self.running():
            p.kill()
            p.waitForFinished(5000)
        self._update_status()
        return not self.running()

    def restart(self):
        self.stop()
        return self.start()

    def _restart_clicked(self):
        try:
            if self.confirm_restart is not None and not self.confirm_restart():
                return False
            return self.restart()
        except Exception:                    # a Qt slot never raises (PyQt5 would abort)
            self.append("[restart failed]\n" + traceback.format_exc())
            return False


# --- the window -----------------------------------------------------------------

class Launcher(QtWidgets.QMainWindow):
    CHECK_MS = 3000
    STOP_TIMEOUT_MS = 10000                  # Stop it: how long to wait for xschem to confirm
    POLL_MS = 200                            # placement polls (Stop it), never a busy loop

    def __init__(self, bundle=None, work_root=None):
        super().__init__()
        self.work_root = os.fspath(work_root) if work_root else None
        self.session = None
        self.readonly = False
        self._ro_root = None                 # the read-only copy's temporary work root
        self._modified = None                # last background check: True / False / None (unknown)
        self._env_notes = set()              # repo_env lines already said in the Arjita tab
        self._gen = 0                        # bumps on save/switch: older check results are dropped
        self._busy = False
        self._pool = None
        self._future = None
        self._future_for = None

        tb = self.addToolBar("File")
        self.open_action = tb.addAction("Open…")
        self.save_action = tb.addAction("Save")
        self.save_as_action = tb.addAction("Save As…")
        self.new_action = tb.addAction("New from schematic…")
        self.export_action = tb.addAction("Export…")
        self.settings_action = tb.addAction("Settings…")
        self.quit_action = QtWidgets.QAction("Quit", self) if hasattr(QtWidgets, "QAction") else QtGui.QAction("Quit", self)
        self.addAction(self.quit_action)
        self.save_action.setShortcut(QtGui.QKeySequence("Ctrl+S"))
        self.open_action.setShortcut(QtGui.QKeySequence("Ctrl+O"))
        self.quit_action.setShortcut(QtGui.QKeySequence("Ctrl+Q"))
        self.open_action.triggered.connect(self._slot(self.open_dialog))
        self.save_action.triggered.connect(self._slot(self.save))
        self.save_as_action.triggered.connect(self._slot(self.save_as))
        self.new_action.triggered.connect(self._slot(self.new_design))
        self.export_action.triggered.connect(self._slot(self.export))
        self.settings_action.triggered.connect(self._slot(self.settings))
        self.quit_action.triggered.connect(self._slot(self.close))

        self.tree = QtWidgets.QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(["no design", ""])
        self.tabs = QtWidgets.QTabWidget()
        self.arjita_log = QtWidgets.QPlainTextEdit()
        self.arjita_log.setReadOnly(True)
        self.arjita_log.setMaximumBlockCount(20000)
        # their environment is built at each (re)start: the primitive-cache setting
        self.xschem_tab = ToolTab("xschem", None, None, console=True, env=self._tool_env)
        self.klayout_tab = ToolTab("KLayout", None, None, env=self._tool_env)
        self.xschem_tab.confirm_restart = lambda: self._confirm_restart(self.xschem_tab)
        self.klayout_tab.confirm_restart = lambda: self._confirm_restart(self.klayout_tab)
        self._wait_dialog = None             # the "waiting for the placement" dialog, while it shows
        self.tabs.addTab(self.arjita_log, "Arjita")
        self.tabs.addTab(self.xschem_tab, "xschem")
        self.tabs.addTab(self.klayout_tab, "KLayout")
        split = QtWidgets.QSplitter()
        split.addWidget(self.tree)
        split.addWidget(self.tabs)
        split.setStretchFactor(1, 3)
        split.setSizes([280, 720])
        self.setCentralWidget(split)
        self.resize(1000, 600)

        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._slot(self.check_modified))
        self._poll = QtCore.QTimer(self)
        self._poll.setInterval(100)
        self._poll.timeout.connect(self._slot(self._collect))
        self._update_actions()
        self._update_title()
        if bundle:
            self.open_bundle(bundle)

    # -- plumbing
    def _slot(self, fn):
        """Qt slots never raise (PyQt5 would abort the process, orphaning the tools
        and leaving the lock): errors go to the Arjita tab."""
        def run(*_):
            try:
                fn()
            except Exception:
                self.log("error:\n" + traceback.format_exc())
                try:
                    tell(self, "Something went wrong; see the Arjita tab.\n\n" + str(sys.exc_info()[1]))
                except Exception:
                    pass
        return run

    @contextlib.contextmanager
    def _busy_guard(self):
        if self._busy:
            self.log("busy: try again in a moment")
            yield False
            return
        self._busy = True
        try:
            yield True
        finally:
            self._busy = False

    def log(self, msg):
        self.arjita_log.appendPlainText(msg)

    def _update_actions(self):
        has = self.session is not None
        self.save_action.setEnabled(has and not self.readonly)
        self.save_as_action.setEnabled(has)
        self.export_action.setEnabled(has)

    def _update_title(self):
        if self.session is None:
            self.setWindowTitle("Arjita")
            self.tree.setHeaderLabels(["no design", ""])
            return
        name = os.path.basename(self.session.bundle)
        if self.readonly:
            self.setWindowTitle(f"{name} — Arjita (read-only)")
            state = "read-only"
        else:
            self.setWindowTitle(f"{name} — Arjita" + (" *" if self._modified else ""))
            state = {True: "modified", False: "saved", None: "…"}[self._modified]
        self.tree.setHeaderLabels([f"{name} ({state})", ""])

    def refresh_tree(self):
        self.tree.clear()
        if self.session is None:
            return
        try:
            bundles, warnings, missing = up.load_tree(self.session.bundle)
        except Exception as e:
            self.log(f"cell tree: {e}")
            return

        def add(parent, cell, count, ref, path):
            item = QtWidgets.QTreeWidgetItem(parent, [cell + (" (ref)" if ref else ""),
                                                      f"x{count}" if count else ""])
            b = bundles.get(cell)
            if ref:
                item.setToolTip(0, f"a reference to {ref}")
            elif b is None:
                item.setText(0, cell + " (missing)")
            elif cell not in path:
                for c in b.manifest.get("children") or []:
                    add(item, c.get("cell"), c.get("instances"), c.get("ref"), path | {cell})
            return item

        top = add(self.tree, self.session.cell, None, None, frozenset())
        self.tree.expandAll()
        self.tree.resizeColumnToContents(0)
        return top

    # -- open
    def open_dialog(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open design", "", FILTER)
        if path:
            self.open_bundle(path)

    def _lock_text(self, name, e, lock_path, live=None):
        info = e.info or {}
        if info.get("pid") is not None:
            where = f"pid {info.get('pid')} on {info.get('host')}"
            if info.get("time"):
                where += f", since {info.get('time')}"
            head = f"{name} is open in another launcher ({where})."
        else:
            head = f"{name} is locked: {e}."
        text = (head + f"\nLock file: {lock_path}\n\nOpen a read-only copy? Its changes cannot be saved "
                "to this file (Save As… can save them elsewhere).")
        if live:
            return text + f"\n\nThe lock is in use ({live}), so it cannot be removed here."
        return text + ("\n\nIf no launcher has it open (for example, the container that held it has "
                       "gone), remove the stale lock.")

    def _acquire_or_ask(self, s):
        """Lock `s`: True, "readonly" (the user chose a read-only copy) or False
        (cancelled).  A lock the user calls stale is removed only after a
        confirmation, only if it is still the lock they were shown, and never
        when it is live (Session.lock_in_use: offered only when it is not, and
        checked again by remove_lock)."""
        while True:
            try:
                s.acquire()
                return True
            except ss.Locked as e:
                live = s.lock_in_use(e.info)
                buttons = ["readonly", "cancel"] if live else ["readonly", ("remove", "Remove stale lock…"), "cancel"]
                a = ask(self, self._lock_text(os.path.basename(s.bundle), e, s.lock_path, live), buttons)
                if a == "readonly":
                    return "readonly"
                if a != "remove" or live:
                    return False
                if ask(self, f"Remove the lock file\n{s.lock_path}?\n\nOnly do this when no launcher has "
                             f"{os.path.basename(s.bundle)} open: two launchers saving the same design "
                             "overwrite each other's work. Only the lock file is deleted now. If unsaved "
                             f"changes are left in\n{s.work_dir}\nyou are asked next whether to recover or "
                             "discard them.", [("yes", "Remove the lock"), "cancel"]) != "yes":
                    continue
                try:
                    removed = s.remove_lock(e.raw)
                except ss.LockInUse as x:
                    self.log(str(x))
                    tell(self, f"{x}\n\nClose that session first.")
                    continue
                if removed:
                    self.log(f"removed the stale lock {s.lock_path}")
                else:
                    self.log(f"{s.lock_path} changed meanwhile: not removed")

    def open_bundle(self, path):
        with self._busy_guard() as ok:
            if not ok:
                return False
            if self.session is not None and not self._close_design(ask_user=True):
                return False
            return self._open(path)

    def _open(self, path):
        try:
            s = ss.Session(path, work_root=self.work_root)
        except (OSError, fmt.FormatError) as e:
            tell(self, f"Cannot open {path}:\n{e}")
            return False
        readonly, ro_root = False, None
        try:
            got = self._acquire_or_ask(s)                     # before has_recovery()/open()
        except OSError as e:
            tell(self, f"Cannot lock {path}:\n{e}")
            return False
        if not got:
            return False
        if got == "readonly":
            ro_root = tempfile.mkdtemp(prefix="arjita-readonly-")
            s = ss.Session(path, work_root=ro_root)          # never the other launcher's folder
            readonly = True
        try:
            recover = False
            if not readonly and s.has_recovery():
                a = ask(self, f"{os.path.basename(s.bundle)} has unsaved changes from an earlier session "
                              f"in\n{s.work_dir}\n\nRecover them, or discard them and open the saved design?",
                        ["recover", ("discard", "Discard them"), "cancel"])
                if a not in ("recover", "discard"):
                    s.release()
                    return False
                recover = a == "recover"
            if not readonly and not recover and os.path.isdir(s.work_dir) \
                    and self._keep_for_foreign_klayout(s, s.work_dir):
                s.release()                               # open(recover=False) would delete it
                return False
            live = None if readonly else s.folder_in_use()
            if live:                                      # another session runs on it: never ours
                s.release()
                self.log(f"open {path} refused: {live}")
                tell(self, f"{os.path.basename(s.bundle)}: {live}.\n\nThe folder was left as it is. "
                           "Close that session first.")
                return False
            res = s.open(recover=recover)
        except BaseException as e:
            if readonly:
                shutil.rmtree(ro_root, ignore_errors=True)
            else:
                s.release()
            if not isinstance(e, Exception):
                raise
            self.log(f"open {path} failed:\n{traceback.format_exc()}")
            tell(self, f"Cannot open {path}:\n{e}")
            return False
        self.session, self.readonly, self._ro_root = s, readonly, ro_root
        self._gen += 1
        self._modified = None
        self.log(f"opened {s.bundle}" + (" (read-only copy)" if readonly else "")
                 + (" (recovered unsaved changes)" if recover else "") + f"\nworking folder: {s.work_dir}")
        for w in res.warnings:
            self.log(f"warning: {w}")
        self._start_tools(res)
        self.refresh_tree()
        self._update_actions()
        self._update_title()
        self._timer.start(self.CHECK_MS)
        self.check_modified()
        return True

    NO_LAYOUT = ("not started: the design has no layout yet "
                 "(Place & Legalize in xschem starts KLayout itself, not as a child of the launcher)")

    def _start_tools(self, res):
        xs, kl = up.tool_commands(res)
        self.xschem_tab.set_command(xs, os.path.dirname(res.schematic))
        self.xschem_tab.start()
        self.klayout_tab.set_command(kl, os.path.dirname(res.schematic), note=None if kl else self.NO_LAYOUT)
        if kl:
            self.klayout_tab.start()

    def _foreign_klayout(self, s):
        """The live heartbeat of a KLayout on `s`'s schematic that is not the
        launcher's child (xschem's Place & Legalize starts one), or None."""
        if s is None:
            return None
        try:
            hb = al.Mailbox(os.path.join(s.work_dir, "arjita_work")).peer(al.klayout_role(s.schematic))
        except Exception:
            return None
        if hb is None or (self.klayout_tab.running() and hb.get("pid") == self.klayout_tab.pid()):
            return None
        return hb

    def refresh_klayout_status(self):
        tab = self.klayout_tab
        hb = None if tab.running() else self._foreign_klayout(self.session)
        external = f"started by xschem (pid {hb.get('pid')})" if hb else None
        if external != tab.external:
            tab.external = external
            tab._update_status()

    def _keep_for_foreign_klayout(self, s, folder):
        """True (and the user is told) when a KLayout the launcher did not start
        still runs on `folder`: it must not be deleted under it."""
        hb = self._foreign_klayout(s)
        if hb is None:
            return False
        self.log(f"KLayout (pid {hb.get('pid')}, started by xschem) still runs: kept {folder}")
        tell(self, f"KLayout (pid {hb.get('pid')}, started by xschem, not by the launcher) is still "
                   f"editing files in\n{folder}\n\nThe folder was kept. Close that KLayout first; "
                   "the next Open offers to recover the folder.")
        return True

    def _klayout_unknown(self):
        """Whether a KLayout runs on the design whose unsaved state cannot be
        told (call when tool_modified() said None): the launcher's own KLayout
        (no heartbeat, or "modified" null) or one xschem started (null)."""
        return self.klayout_tab.running() or self._foreign_klayout(self.session) is not None

    def stop_tools(self, grace_ms=3000):
        """Both tools stopped (True), or one is still running (False)."""
        a = self.xschem_tab.stop(grace_ms)
        b = self.klayout_tab.stop(grace_ms)
        return a and b

    # -- the background modified check
    def check_modified(self):
        if not self._busy:
            self.refresh_klayout_status()
        if self.session is None or self.readonly or self._busy:
            return
        if self._future is not None and not self._future.done():
            return                                            # never overlaps itself
        if self._pool is None:
            self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="arjita-check")
        s = self.session
        self._future_for = (s, self._gen)
        self._future = self._pool.submit(_modified_job, s)
        self._poll.start()

    def _collect(self):
        f = self._future
        if f is None or not f.done():
            return
        self._poll.stop()
        self._future = None
        s, gen = self._future_for
        if s is not self.session or gen != self._gen:
            return                                            # a save or switch happened since
        value = f.result()
        if isinstance(value, Exception):
            if self._modified is not None:
                self.log(f"cannot tell whether the design is modified: {value}")
            self._modified = None
        else:
            self._modified = value
        self._update_title()

    def _wait_check(self):
        f = self._future
        if f is not None:
            try:
                f.result(timeout=60)
            except Exception:
                pass
        self._future = None
        self._poll.stop()

    # -- a placement xschem runs
    def _placement_settled(self):
        """True when no placement xschem started runs (any more), or the user
        says go on.  The placer writes into the working folder, so while one
        runs: Wait / Stop it / Cancel (Return = Wait).  No answer from a running
        xschem is unknown: asked, never taken as "not placing"."""
        tab = self.xschem_tab
        while True:
            if not tab.running():
                return True                  # xschem's own exit stops its placement
            q = tab.query(PLACING_Q)
            if q == "0":
                return True
            if q is None:
                a = ask(self, "xschem did not answer whether a placement is running (a placement "
                              "writes into the working folder).", ["retry", ("yes", "Go on anyway"), "cancel"],
                        default="retry")
                if a == "retry":
                    continue
                if a != "yes":
                    self.log("cancelled: the placement state is unknown")
                return a == "yes"
            a = ask(self, "xschem is still placing (Place & Legalize, or the automatic placement after a "
                          "save). The placer writes into the working folder.\n\n"
                          "Wait for it to finish, or stop it?",
                    [("wait", "&Wait"), ("stop", "&Stop it"), "cancel"], default="wait")
            if a == "stop":
                return self._stop_placement()
            if a == "wait":
                return self._wait_placement()
            self.log("cancelled: a placement is running")
            return False

    def _pause(self, ms):
        """Lets the event loop run for `ms` (the window stays live)."""
        loop = QtCore.QEventLoop()
        timer = QtCore.QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(ms)
        _exec(loop)
        timer.stop()

    def _xschem_gone_while(self, what):
        """xschem exited while `what`: its exit stops its placement, but the
        launcher cannot see whether a placer still runs.  True = go on."""
        return ask(self, f"xschem exited while {what}. Whether its placement still runs is unknown "
                         "(xschem stops it when it exits normally).\n\nGo on anyway?",
                   [("yes", "Go on anyway"), "cancel"], default="cancel") == "yes"

    def _stop_placement(self):
        tab, s, gen = self.xschem_tab, self.session, self._gen
        tab.send(STOP_PLACEMENT)
        t = QtCore.QElapsedTimer()
        t.start()
        while t.elapsed() < self.STOP_TIMEOUT_MS:
            if self.session is not s or self._gen != gen:
                return False                 # closed or switched meanwhile
            if not tab.running():
                return self._xschem_gone_while("the placement was being stopped")
            if tab.query(PLACING_Q) == "0":
                self.log("stopped the placement")
                return True
            self._pause(self.POLL_MS)
        tell(self, "xschem did not confirm that the placement stopped. Try again, or stop it in xschem.")
        return False

    def _wait_placement(self):
        """Polls xschem until its placement ends, with the window live.  False
        when the user cancels the wait or the design closes meanwhile."""
        tab, s, gen = self.xschem_tab, self.session, self._gen
        dlg = QtWidgets.QProgressDialog("Waiting for xschem's placement to finish…", "Cancel", 0, 0, self)
        dlg.setWindowTitle("Arjita")
        dlg.setWindowModality(_enum(QtCore.Qt, "WindowModality.WindowModal"))
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        loop = QtCore.QEventLoop()
        timer = QtCore.QTimer()
        timer.timeout.connect(loop.quit)
        dlg.canceled.connect(loop.quit)
        self._wait_dialog = dlg
        self.log("waiting for the placement to finish")
        dlg.show()
        timer.start(500)
        gone = False
        try:
            while True:
                _exec(loop)
                if dlg.wasCanceled():
                    self.log("cancelled: stopped waiting for the placement")
                    return False
                if self.session is not s or self._gen != gen:
                    return False             # closed (e.g. SIGTERM) or switched meanwhile
                if not tab.running():
                    gone = True
                    break
                if tab.query(PLACING_Q) == "0":
                    self.log("the placement finished")
                    return True
        finally:
            timer.stop()
            self._wait_dialog = None
            dlg.close()
            dlg.deleteLater()
        return gone and self._xschem_gone_while("the launcher waited for its placement")

    def _confirm_restart(self, tab):
        """Before the Restart button: True when restarting loses nothing (or
        the user says go on)."""
        if not tab.running():
            return True
        why = []
        if tab is self.xschem_tab:
            q = tab.query("xschem get modified")
            if q == "1":
                why.append("xschem has unsaved schematic edits")
            elif q != "0":
                why.append("xschem did not say whether it has unsaved edits")
            if tab.query(PLACING_Q) == "1":
                why.append("a placement is running (it is stopped)")
        else:
            try:
                kl = self.session.tool_modified().get("klayout") if self.session is not None else None
            except Exception:
                kl = None
            if kl:
                why.append("KLayout has unsaved layout edits")
        if not why:
            return True
        return ask(self, "Restart " + tab.title + "?\n  " + "\n  ".join(why)
                   + "\n\nRestarting loses unsaved edits.",
                   [("yes", "Restart anyway"), "cancel"]) == "yes"

    # -- save
    def _tools_saved(self):
        """True when no placement runs and neither tool holds unsaved edits (or
        the user says go on)."""
        while True:                          # on every Retry: saving in xschem starts a placement
            if not self._placement_settled():
                return False
            try:
                kl = self.session.tool_modified().get("klayout")
            except Exception as e:
                self.log(f"KLayout state unknown: {e}")
                kl = None
            if kl:
                if ask(self, "The layout has unsaved changes in KLayout.\n"
                             "Save the layout in KLayout first, then Retry.", ["retry", "cancel"]) == "retry":
                    continue
                return False
            if kl is None and self._klayout_unknown():
                a = ask(self, "KLayout did not say whether the layout has unsaved changes (it sends no "
                              "link heartbeat, or could not tell).\nIf you changed the layout, save it in "
                              "KLayout first, then Retry.", ["retry", ("yes", "Save anyway"), "cancel"])
                if a == "retry":
                    continue
                if a != "yes":
                    return False
                self.log("KLayout's unsaved state is unknown: the last saved layout is packed")
            if self.xschem_tab.running():
                q = self.xschem_tab.query("xschem get modified")
                if q == "1":
                    if ask(self, "The schematic has unsaved changes in xschem.\n"
                                 "Save the schematic in xschem first, then Retry.", ["retry", "cancel"]) == "retry":
                        continue
                    return False
                if q != "0":
                    a = ask(self, "xschem did not answer whether the schematic has unsaved changes.\n"
                                  "If you changed it, save it in xschem first, then Retry.",
                            ["retry", ("yes", "Save anyway"), "cancel"])
                    if a == "retry":
                        continue
                    return a == "yes"
            return True

    def save(self):
        with self._busy_guard() as ok:
            return ok and self._save()

    def _save(self):
        if self.session is None or self.readonly:
            return False
        if not self._tools_saved():
            self.log("save cancelled")
            return False
        force = drop = False
        while True:
            try:
                res = self.session.save(force=force, drop_layout=drop)
                break
            except ss.ChangedOnDisk as e:
                files = "\n".join("  " + p for p in e.paths)
                if ask(self, "These files changed on disk since the design was opened or last saved "
                             f"(another program or launcher wrote them):\n{files}\n\n"
                             "Overwrite them with your version?",
                             [("yes", "Overwrite them"), "cancel"]) != "yes":
                    self.log("save cancelled: files changed on disk")
                    return False
                force = True
            except pk.TooManyExtras as e:
                self.log(f"save refused: {e}")
                tell(self, f"Save refused: {e}\n\nNothing was written.")
                return False
            except ValueError as e:
                if not str(e).startswith("refusing to drop"):
                    return self._save_failed(e)
                msg = str(e).replace("; use --force", "")
                if ask(self, f"Save is {msg}.\n\nSave anyway, dropping that layout from the bundle?",
                       [("yes", "Save without the layout"), "cancel"]) != "yes":
                    self.log(f"save cancelled: {msg}")
                    return False
                drop = True
            except Exception as e:
                return self._save_failed(e)
        self._gen += 1
        self._modified = False
        self.log(f"saved {self.session.bundle}: {res.extras_note}")
        for p in res.written:
            self.log(f"  written: {p}")
        for p in res.unchanged:
            self.log(f"  unchanged: {p}")
        for w in res.warnings:
            self.log(f"warning: {w}")
        if res.warnings:
            tell(self, "Saved, with warnings:\n" + "\n".join(res.warnings))
        self.refresh_tree()
        self._update_title()
        return True

    def _save_failed(self, e):
        self.log(f"save failed:\n{traceback.format_exc()}")
        tell(self, f"Save failed: {e}\n\nThe save did not finish; some levels may already be written "
                   "(each replaced file has a .bak). Your working folder is unchanged:\n"
                   f"{self.session.work_dir}")
        return False

    # -- save as / new / export
    def _claim(self, path):
        """A locked Session for the existing file `path` (None when the user
        cancels or it is locked elsewhere)."""
        try:
            s = ss.Session(path, work_root=self.work_root)
            s.acquire()
        except ss.Locked as e:
            tell(self, f"{path} is open in another launcher ({e}): choose another file.")
            return None
        except (OSError, fmt.FormatError) as e:
            tell(self, f"Cannot replace {path}:\n{e}\nChoose another file.")
            return None
        s.replace_discards = False
        if s.has_recovery():
            if ask(self, f"{path} has unsaved changes from an earlier session in\n{s.work_dir}\n\n"
                         "Replacing the file discards them. Replace it?",
                   [("yes", "Replace it"), "cancel"]) != "yes":
                s.release()
                return None
            s.replace_discards = True
        return s

    def _safe_targets(self, sch, dest, confirmed=(), **kw):
        """Whether packing `sch` into `dest` may go ahead.  It never writes into
        the open design's tree (refused: e.g. Save As beside the open top would
        replace its child bundles), and replacing other existing bundle files is
        asked first; `confirmed` holds real paths the user already agreed to."""
        try:
            plan = pk.pack(sch, dest, dry_run=True, **kw)
        except Exception as e:
            self.log(f"cannot pack {sch}:\n{traceback.format_exc()}")
            tell(self, f"Cannot pack {sch}:\n{e}")
            return False
        paths = [os.path.realpath(p) for p in plan.written + plan.unchanged]
        if self.session is not None:
            mine = set(self.session.tree_files())
            clash = [p for p in paths if p in mine]
            if clash:
                tell(self, "That would overwrite files of the open design:\n  " + "\n  ".join(clash)
                     + "\n\nChoose another place.")
                return False
        existing = [p for p in paths if os.path.exists(p) and p not in confirmed]
        if existing and ask(self, "These files exist and will be replaced (no backup is kept):\n  "
                                  + "\n  ".join(existing) + "\n\nReplace them?",
                            [("yes", "Replace them"), "cancel"]) != "yes":
            return False
        return True

    def save_as(self):
        with self._busy_guard() as ok:
            return ok and self._save_as()

    def _save_as(self):
        if self.session is None:
            return False
        chosen, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save design as", os.path.dirname(self.session.bundle), FILTER)
        if not chosen:
            return False
        path = os.path.realpath(chosen if chosen.endswith(".arjita") else chosen + ".arjita")
        # the dialog confirmed replacing `chosen`; a name we extended is asked again
        confirmed = {path} if os.path.realpath(chosen) == path else set()
        if path == self.session.bundle:
            if self.readonly:
                tell(self, f"{path} is open in another launcher: choose another name.")
                return False
            return self._save()
        if not self._tools_saved():
            return False
        new = None
        if os.path.exists(path):
            new = self._claim(path)                       # locked before anything is overwritten
            if new is None:
                return False
        if not self._safe_targets(self.session.schematic, path, confirmed=confirmed):
            if new is not None:
                new.release()
            return False
        try:
            res = pk.pack(self.session.schematic, path, force=True)
        except Exception as e:
            if new is not None:
                new.release()
            self.log(f"save as {path} failed:\n{traceback.format_exc()}")
            tell(self, f"Save As failed:\n{e}")
            return False
        for w in res.warnings:
            self.log(f"warning: {w}")
        self.log(f"saved a copy as {path}: {res.extras_note}")
        # a fresh Session: the claim read the cell of the file it replaced, which
        # may differ (its work folder and schematic would be the wrong ones)
        claim = new
        asked_folder = new.work_dir if new is not None else None
        try:
            fresh = ss.Session(path, work_root=self.work_root)
            fresh.acquire()                               # the claim's lock is ours already: kept
        except Exception as e:
            if new is not None:
                new.release()
            tell(self, f"Saved {path}, but cannot open it here: {e}\nStill editing {self.session.bundle}.")
            return False
        new = fresh
        if new.work_dir != asked_folder and new.has_recovery():
            if ask(self, f"{path} has unsaved changes from an earlier session in\n{new.work_dir}\n\n"
                         "Discard them and continue with the file just saved?",
                   [("discard", "Discard them"), "cancel"]) != "discard":
                new.release()
                tell(self, f"Saved {path}; its earlier working folder was kept.\n"
                           f"Still editing {self.session.bundle}.")
                return False
        if os.path.isdir(new.work_dir) and self._keep_for_foreign_klayout(new, new.work_dir):
            new.release()                                 # open(recover=False) would delete it
            self.log(f"saved {path}; still editing {self.session.bundle}")
            return False
        # switch: the tools run on the old folder, so stop them, open the new tree
        # fresh (its link record names the new folder) and carry the placer cache.
        self._timer.stop()
        self._wait_check()
        old, old_ro = self.session, self._ro_root
        if not self.stop_tools():
            new.release()
            tell(self, f"Saved {path}, but a tool did not stop: still editing {old.bundle}.")
            self._timer.start(self.CHECK_MS)
            return False
        try:
            r = new.open(recover=False)
        except Exception as e:
            new.release()
            self.log(f"open {path} failed:\n{traceback.format_exc()}")
            tell(self, f"Saved {path}, but cannot open it: {e}\nStill editing {old.bundle}.")
            self._start_tools(_result_for(old))
            self._timer.start(self.CHECK_MS)
            return False
        _carry_cache(old.schematic, r.schematic)
        if old_ro:
            if not self._keep_for_foreign_klayout(old, old_ro):
                shutil.rmtree(old_ro, ignore_errors=True)
        else:
            try:
                if not self._keep_for_foreign_klayout(old, old.work_dir):
                    old.discard()                          # its edits are in the new file now
            except Exception as e:
                self.log(f"could not remove {old.work_dir}: {e}")
            old.release()
        if (claim is not None and claim.replace_discards and claim.work_dir != new.work_dir
                and os.path.isdir(claim.work_dir)):
            try:                                          # the user agreed: "Replacing the file discards them"
                if not self._keep_for_foreign_klayout(claim, claim.work_dir):
                    claim.discard()
            except Exception as e:
                self.log(f"could not remove {claim.work_dir}: {e}")
        self.session, self.readonly, self._ro_root = new, False, None
        self._gen += 1
        self._modified = False
        for w in r.warnings:
            self.log(f"warning: {w}")
        self._start_tools(r)
        self.refresh_tree()
        self._update_actions()
        self._update_title()
        self._timer.start(self.CHECK_MS)
        return True

    def new_design(self):
        sch, _ = QtWidgets.QFileDialog.getOpenFileName(self, "New design from schematic", "", "xschem schematic (*.sch)")
        if not sch:
            return False
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "Folder for the new design")
        if not folder:
            return False
        cell = os.path.splitext(os.path.basename(sch))[0]
        dest = os.path.join(folder, cell, cell + ".arjita")
        if os.path.exists(dest):
            tell(self, f"{dest} already exists: open it, or choose another folder.")
            return False
        if not self._safe_targets(sch, dest):
            return False
        try:
            res = pk.pack(sch, dest, force=True)
        except Exception as e:
            self.log(f"pack {sch} failed:\n{traceback.format_exc()}")
            tell(self, f"Cannot make a design from {sch}:\n{e}")
            return False
        self.log(f"packed {sch} into {dest}: {res.extras_note}")
        for w in res.warnings:
            self.log(f"warning: {w}")
        return self.open_bundle(dest)

    def export(self):
        with self._busy_guard() as ok:
            return ok and self._export()

    def _export(self):
        if self.session is None:
            return False
        opts = export_options(self, os.path.dirname(os.path.dirname(self.session.bundle)))
        if not opts:
            return False
        folder, with_cache, single, *rest = opts
        no_extras = not (rest[0] if rest else True)
        dest = os.path.realpath(os.path.join(folder, self.session.cell, self.session.cell + ".arjita"))
        if dest == self.session.bundle:
            tell(self, "That is the open design itself: use Save, or choose another folder.")
            return False
        if not self._tools_saved():
            return False
        claim = None
        if os.path.exists(dest):
            claim = self._claim(dest)
            if claim is None:
                return False
        if not self._safe_targets(self.session.schematic, dest, with_cache=with_cache, single=single,
                                  no_extras=no_extras):
            if claim is not None:
                claim.release()
            return False
        try:
            res = pk.pack(self.session.schematic, dest, with_cache=with_cache, single=single, force=True,
                          no_extras=no_extras)
            if claim is not None and claim.replace_discards and os.path.isdir(claim.work_dir):
                if not self._keep_for_foreign_klayout(claim, claim.work_dir):
                    try:
                        claim.discard()                   # the user agreed: "Replacing the file discards them"
                    except ss.FolderInUse as e:           # the export stands; the folder stays
                        self.log(str(e))
        except Exception as e:
            self.log(f"export failed:\n{traceback.format_exc()}")
            tell(self, f"Export failed:\n{e}")
            return False
        finally:
            if claim is not None:
                claim.release()
        self.log(f"exported {dest}" + (" (with cache)" if with_cache else "") + (" (this level only)" if single else "")
                 + f": {res.extras_note}")
        for p in res.written:
            self.log(f"  written: {p}")
        for w in res.warnings:
            self.log(f"warning: {w}")
        tell(self, f"Exported to {dest}\n{res.extras_note}"
             + ("\n\nWarnings:\n" + "\n".join(res.warnings) if res.warnings else ""))
        return True

    # -- settings
    def _tool_env(self):
        """The environment xschem and KLayout start with: the launcher's, plus
        the primitive-cache setting as $ARJITA_PRIMITIVE_CACHE and this
        repository's paths (settings.repo_env); an inherited path it replaces
        is said in the Arjita tab once per launcher."""
        def note(msg):
            if msg not in self._env_notes:
                self._env_notes.add(msg)
                self.log(msg)
        return st.child_env(warn=self.log, note=note)

    def _settings_info(self, stored=None, typed=None):
        """One dict per setting for the dialog: key, label, value (`typed`, the
        user's last entry, else the effective value), source ("env", "file",
        "default"), env (the variable's name) and default."""
        stored = st.load(warn=self.log) if stored is None else stored
        out = []
        for key in st.KEYS:
            value, source = st.resolve(key, stored=stored)
            if typed and key in typed and source != "env":
                value = typed[key]
            out.append({"key": key, "label": st.LABELS[key], "value": value, "source": source,
                        "env": st.ENV[key], "default": st.default(key)})
        return out

    def _settings_note(self):
        note = ("Working folders: a new location is used from the next Open. Primitive cache: "
                "xschem and KLayout get it when the launcher next starts or restarts them (their "
                "tab's Restart, or the next Open); a placement already running keeps the old one.")
        if self.session is not None:
            note += (f"\n\nA design is open: {os.path.basename(self.session.bundle)} keeps its working "
                     f"folder\n{self.session.work_dir}\nuntil it is closed. Unsaved changes left in the "
                     "old location (for example after a crash) are offered for recovery only from the "
                     "old location: set it back to recover them.")
        return note

    def _check_settings(self, got, info):
        """(changes for st.update, None) or (None, why it is refused).  Folders
        are made absolute; the default (or an empty field) is stored as no
        entry.  The working-folder location must not be, be inside or contain
        a folder of the open design; each folder must be creatable and
        writable (it is created here)."""
        changes, targets = {}, {}
        for i in info:
            key = i["key"]
            if i["source"] == "env" or key not in got:
                continue
            text = (got[key] or "").strip()
            path = os.path.abspath(os.path.expanduser(text)) if text else None
            if path == st.default(key):
                path = None
            changes[key] = path
            targets[key] = (path or st.default(key), i["value"])
        if "work_root" in targets and self.session is not None:
            new, _old = targets["work_root"]
            if os.path.realpath(new) != os.path.realpath(self.session.work_root):
                folders = sorted({os.path.dirname(p) for p in self.session.tree_files()})
                for folder in folders:
                    if st.overlaps(new, folder):
                        return None, (f"The working-folder location\n{new}\nmust not be, be inside or "
                                      f"contain a folder of the open design:\n{folder}\n\n"
                                      "Choose another folder.")
        for key, (target, _old) in targets.items():
            why = st.check_folder(target)
            if why:
                return None, f"{st.LABELS[key]}: {why}\n\nChoose another folder."
        return changes, None

    def settings(self):
        with self._busy_guard() as ok:
            return ok and self._settings()

    def _settings(self):
        stored = st.load(warn=self.log)
        before = st.resolve("work_root", stored=stored)[0]
        typed = None
        while True:
            info = self._settings_info(stored, typed)
            got = settings_dialog(self, info, self._settings_note())
            if got is None:
                return False
            typed = dict(got)
            changes, why = self._check_settings(got, info)
            if why is None:
                break
            self.log(f"settings refused: {why}")
            tell(self, why)
        try:
            st.update(changes, warn=self.log)
        except OSError as e:
            self.log(f"settings not saved: {e}")
            tell(self, f"Cannot save the settings to {st.config_path()}:\n{e}")
            return False
        if "work_root" in changes and (changes["work_root"] or st.default("work_root")) != before:
            self.work_root = None             # from now on the setting decides (Session's default)
        now = {k: st.resolve(k, warn=self.log) for k in st.KEYS}
        self.log(f"settings saved to {st.config_path()}: "
                 + "; ".join(f"{st.LABELS[k].lower()} {v} ({src})" for k, (v, src) in now.items()))
        return True

    # -- close / quit
    def _dirty(self):
        """Reasons the open design has unsaved changes ([] = none)."""
        why = []
        try:
            if self.session.modified():
                why.append("the working folder differs from the saved design")
        except Exception as e:
            why.append(f"cannot compare with the saved design ({e})")
        try:
            kl = self.session.tool_modified().get("klayout")
        except Exception:
            kl = None
        if kl:
            why.append("KLayout has unsaved layout edits")
        elif kl is None and self._klayout_unknown():
            why.append("KLayout did not say whether it has unsaved layout edits")
        if self.xschem_tab.running():
            q = self.xschem_tab.query("xschem get modified")
            if q == "1":
                why.append("xschem has unsaved schematic edits")
            elif q != "0":
                why.append("xschem did not say whether it has unsaved edits")
        return why

    def _close_design(self, ask_user=True):
        """The Quit flow for the open design: Save / Discard / Cancel when it has
        changes, stop both tools, discard the folder only after they stopped,
        release the lock.  False = cancelled (nothing changed)."""
        s = self.session
        if s is None:
            return True
        discard = False
        if ask_user and not self._placement_settled():
            return False
        if ask_user and self.readonly:
            why = self._dirty()
            if why:
                a = ask(self, f"The read-only copy of {os.path.basename(s.bundle)} has unsaved changes:\n  "
                              + "\n  ".join(why) + "\n\nThey cannot be saved to that file (it is open in "
                              "another launcher). Save them elsewhere, or discard them?",
                        [("saveas", "Save As…"), "discard", "cancel"])
                if a == "saveas":
                    if not self._save_as():
                        return False
                    return self._close_design(ask_user=False)
                if a != "discard":
                    return False
        elif ask_user:
            why = self._dirty()
            if why:
                a = ask(self, f"{os.path.basename(s.bundle)} has unsaved changes:\n  "
                              + "\n  ".join(why) + "\n\nSave them before closing?", ["save", "discard", "cancel"])
                if a == "save":
                    if not self._save():
                        return False
                elif a == "discard":
                    discard = True
                else:
                    return False
        self._timer.stop()
        self._wait_check()
        try:
            stopped = self.stop_tools()
            if self.readonly:
                if not stopped:
                    self.log(f"a tool is still running: kept {self._ro_root}")
                elif not self._keep_for_foreign_klayout(s, self._ro_root):
                    shutil.rmtree(self._ro_root, ignore_errors=True)
            elif discard:
                if stopped and self._keep_for_foreign_klayout(s, s.work_dir):
                    pass
                elif stopped:
                    try:
                        s.discard()
                        self.log(f"discarded the working folder {s.work_dir}")
                    except ss.FolderInUse as e:           # another session beats in it: kept
                        self.log(str(e))
                        tell(self, f"{e}\n\nThe next Open offers to recover it once that session has ended.")
                else:
                    self.log(f"a tool is still running: kept the working folder {s.work_dir}")
                    tell(self, f"A tool did not stop, so the working folder was kept:\n{s.work_dir}")
        finally:
            if not self.readonly:
                s.release()
            self.session, self.readonly, self._ro_root = None, False, None
            self._modified = None
            self._gen += 1
            self.tree.clear()
            self._update_actions()
            self._update_title()
        return True

    def closeEvent(self, ev):
        if self._busy:
            ev.ignore()
            return
        try:
            self._busy = True
            ok = self._close_design(ask_user=True)
        except Exception as e:
            self.log("error while closing:\n" + traceback.format_exc())
            self._busy = False
            try:
                tell(self, f"Error while closing: {e}\n\nThe launcher now stops the tools and closes; "
                           "the working folder is kept (the next Open offers to recover it).")
            finally:
                self.force_close()
            ok = True
        finally:
            self._busy = False
        if ok:
            self._shutdown_pool()
            ev.accept()
        else:
            ev.ignore()

    def force_close(self, grace_ms=300):
        """No dialogs: stop the tools, release the lock, keep the working folder
        (the next Open offers to recover it).  The test and teardown path, and
        what atexit / SIGTERM run."""
        self._timer.stop()
        self._wait_check()
        try:
            self.xschem_tab.stop(grace_ms)
            self.klayout_tab.stop(grace_ms)
        finally:
            s = self.session
            if s is not None:
                if self.readonly:
                    if (not self.xschem_tab.running() and not self.klayout_tab.running()
                            and self._foreign_klayout(s) is None):
                        shutil.rmtree(self._ro_root, ignore_errors=True)
                else:
                    s.release()
            self.session, self.readonly, self._ro_root = None, False, None
            self._shutdown_pool()
            self._update_actions()
            self._update_title()

    def _shutdown_pool(self):
        if self._pool is not None:
            self._pool.shutdown(wait=True)
            self._pool = None
        self._future = None


def _modified_job(s):
    try:
        return s.modified()
    except Exception as e:                                  # reported by _collect
        return e


def _result_for(s):
    layout = os.path.join(s.work_dir, s.cell + ".oas")
    return up.UnpackResult(s.schematic, layout if os.path.isfile(layout) else None, [])


def _carry_cache(old_sch, new_sch):
    """Copy the placer's cache (the arjita_work folder minus the link mailbox,
    whose records name the old folder) to the new working folder."""
    src, dst = al.work_dir_for(old_sch), al.work_dir_for(new_sch)
    if not os.path.isdir(src):
        return
    for name in os.listdir(src):
        if name == "link" or name.endswith(".log"):
            continue
        a, b = os.path.join(src, name), os.path.join(dst, name)
        if os.path.exists(b):
            continue
        if os.path.isdir(a):
            shutil.copytree(a, b)
        else:
            os.makedirs(dst, exist_ok=True)
            shutil.copy2(a, b)


# --- entry point --------------------------------------------------------------

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-h", "--help"):
        print("usage: arjita-gui [design.arjita]")
        return 0
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    w = Launcher()
    done = []

    def finish():
        if not done:
            done.append(1)
            try:
                w.force_close()
            except Exception:
                traceback.print_exc()

    def hook(etype, value, tb):                         # uncaught in a slot: log it, keep the window and lock
        text = "".join(traceback.format_exception(etype, value, tb))
        sys.stderr.write(text)
        try:
            w.log("uncaught error:\n" + text)
        except Exception:
            pass

    sys.excepthook = hook
    atexit.register(finish)

    def on_signal(*_):
        QtCore.QTimer.singleShot(0, lambda: (finish(), app.quit()))

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    tick = QtCore.QTimer()                              # lets Python run its signal handlers
    tick.timeout.connect(lambda: None)
    tick.start(250)
    w.show()
    if argv:
        w.open_bundle(argv[0])
    try:
        return _exec(app)
    finally:
        finish()
