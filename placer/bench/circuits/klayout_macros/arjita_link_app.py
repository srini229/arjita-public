"""KLayout's side of the xschem link (docs/superpowers/specs/
2026-10-07-xschem-klayout-link-eco-design.md, Piece 2): one LinkManager per
KLayout session, on the application object, created by the autorun macro
arjita_link.lym or by sfp_build_pcells.py, whichever runs first.

Every second it adopts any open layout that carries a link record (meta
info, or the <file>.arjita.json sidecar), beats into its schematic's
mailbox, handles the messages there and refreshes the sidecar after a save.
A placement_ready updates the layouts linked to the schematic it names:
an incremental placement (an `eco` block, mode "eco" -- the file's, else the
message's -- a layout built from placements) as an ECO update -- only the
changed devices, only the nets that must go, never asked (Piece 3) --
anything else as a full rebuild, asked first when the layout has wiring
(Piece 2). One Undo step either way.
Several schematics may share a work dir: a message none of this session's
links holds is left for another KLayout.

Every status message, note and ECO or placement summary also goes to stdout
as one line starting "arjita-link: " (`say`): a GUI KLayout's stdout is what
the launcher's KLayout tab shows."""
import json
import os
import subprocess
import sys
import time

import pya

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import arjita_link as al  # noqa: E402  (bench/circuits/arjita_link.py)
import eco  # noqa: E402  (bench/circuits/eco.py)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import layout_state  # noqa: E402
import eco_apply as ea  # noqa: E402

ROUTE_NET_PROP = 101          # hanan_router's tag on routed shapes (klayout_autocomplete.py)
# sky130 routing GDS layer numbers, any datatype: li1/mcon 67, met1/via 68,
# met2/via2 69, met3/via3 70, met4/via4 71, met5 72
WIRING_LAYERS = range(67, 73)
TITLE = "Arjita link"
PREFIX = "arjita-link: "


def say(text):
    """`text` as one line on stdout ("arjita-link: " first, a multi-line text
    joined by " | "), flushed.  Never raises: a message must not stop a build."""
    try:
        line = " | ".join(l.strip() for l in str(text).splitlines() if l.strip())
        print(PREFIX + line, flush=True)
    except Exception:
        pass


def status(text, ms):
    """A status-bar message, also on stdout (say)."""
    say(text)
    pya.MainWindow.instance().message(text, ms)


def warn(text):
    """A warning box, its text also on stdout (say)."""
    say(text)
    pya.MessageBox.warning(TITLE, text, pya.MessageBox.Ok)


def inform(text):
    """An information box, its text also on stdout (say)."""
    say(text)
    pya.MessageBox.info(TITLE, text, pya.MessageBox.Ok)


def ask_yes_no(text):
    """A Yes/No question box; the question and the answer also on stdout."""
    say(text)
    answer = pya.MessageBox.question(TITLE, text, pya.MessageBox.Yes | pya.MessageBox.No)
    say("answer: " + ("Yes" if answer == pya.MessageBox.Yes else "No"))
    return answer


def has_wiring(layout, cell):
    """Whether `cell` itself holds wiring a rebuild would wipe: any non-text
    shape on a routing metal or via (router-made, a power grid, drawn by
    hand), or any shape with the router's tag. The builder puts only labels
    (text), implant fills and ring instances into the top cell."""
    for li in layout.layer_indexes():
        metal = layout.get_info(li).layer in WIRING_LAYERS
        for s in cell.shapes(li).each():
            if (metal and not s.is_text()) or s.property(ROUTE_NET_PROP) is not None:
                return True
    return False


def placement_decision(record, data, json_mtime, built_mtime, wired):
    if data.get("top") and data.get("top") != record.get("top"):
        return "refuse"
    if built_mtime is not None and json_mtime == built_mtime:
        return "skip"
    return "ask" if wired else "build"


class Link:
    def __init__(self, view, cv, record, builder):
        # the CellView object, not its index: the index shifts when an earlier
        # cellview of the same view is closed
        self.view, self.cv, self.record, self.builder = view, cv, record, builder
        self.mailbox = al.Mailbox(record["work_dir"])
        # the layout file as adopted: the sidecar is written after a save
        # changes it, never just for being linked
        self.sidecar_mtime = self.file_stamp()
        self.last_state = None           # the layout state last written (content, no ts)
        self.named = False               # name_new_layout has had its one go

    def state_path(self):
        """<work_dir>/link/layout_state-<schematic stem>.json: what this layout shows."""
        stem = al.klayout_role(self.record["schematic"])[len("klayout-"):]
        return os.path.join(self.mailbox.dir, f"layout_state-{stem}.json")

    def file_stamp(self):
        """(layout file, its mtime), or None while it has no file."""
        f = self.layout_file()
        return (f, os.path.getmtime(f)) if f and os.path.isfile(f) else None

    @property
    def cv_index(self):
        return self.cv.index()

    def cellview(self):
        return self.cv

    def alive(self):
        try:
            return not self.view.destroyed() and self.cv.is_valid()
        except Exception:
            return False

    def layout_file(self):
        f = self.cellview().filename()
        return f or ""


def same_file(a, b):
    return os.path.realpath(a) == os.path.realpath(b)


class LinkManager:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.started = clock()       # placements sent long before this are orphans
        self.links = []
        self.beat_due = 0
        self.busy = False            # a question dialog is open: handle no messages
        self.reported = set()        # (where, error) already printed / shown
        # () -> (klayout_autocomplete, layers.json, None) or (None, None, why)
        self.router_loader = ea.load_router
        self.timer = pya.QTimer()
        self.timer.setInterval(1000)
        self.timer.timeout += self.tick
        self.timer.start()

    def report(self, where, exc=None):
        """Print the traceback of a failure once per distinct (where, error)."""
        import traceback
        key = (where, type(exc).__name__, str(exc))
        if key not in self.reported:
            self.reported.add(key)
            traceback.print_exc()

    def note(self, key, text, ms=10000):
        """A status message, once per `key`."""
        k = ("note", key, text)
        if k not in self.reported:
            self.reported.add(k)
            status(text, ms)

    # -- linking ---------------------------------------------------------
    def find(self, view, cv_index):
        for l in self.links:
            if l.view is view and l.cv.is_valid() and l.cv.index() == cv_index:
                return l
        return None

    def adopt(self, view, cv_index, record, builder=None):
        """Link one cellview to `record`'s schematic: the record goes into the
        layout (so it is saved with it), a heartbeat and layout_linked go to
        xschem."""
        link = self.find(view, cv_index)
        if link is None:
            cv = view.cellview(cv_index)
            if builder is None:
                import sfp_layout_builder
                lib = pya.Library.library_by_name("skywater130")
                builder = sfp_layout_builder.PlacementBuilder(view, cv, lib)
                builder.adopt_existing()
            link = Link(view, cv, record, builder)
            self.links.append(link)
        else:
            link.record = record
            link.mailbox = al.Mailbox(record["work_dir"])
        al.write_record(link.cellview().layout(), record)
        pya.Application.instance()._sfp_placement_json = record["placement_json"]
        self.beat(link)
        self.write_state(link)
        link.mailbox.send("xschem", al.MSG_LAYOUT_LINKED, layout_file=link.layout_file(),
                          schematic=record["schematic"])
        return link

    def link_current_to(self, sch):
        view = pya.LayoutView.current()
        cv = view.active_cellview() if view is not None else None
        if cv is None or not cv.is_valid():
            warn("No layout is open.")
            return None
        try:
            link = self.adopt(view, cv.index(), al.make_record(sch, cv.cell.name))
        except Exception as e:
            self.report("link_current_to", e)
            warn(f"Could not link to {sch}:\n{e}")
            return None
        status(f"Linked to {sch}", 6000)
        return link

    def current_link(self):
        view = pya.LayoutView.current()
        cv = view.active_cellview() if view is not None else None
        return self.find(view, cv.index()) if cv is not None and cv.is_valid() else None

    def open_schematic(self):
        link = self.current_link()
        if link is None:
            warn("This layout is not linked to a schematic: use Link to Schematic... first.")
            return
        sch = link.record["schematic"]
        if not os.path.isfile(sch):
            warn(f"The linked schematic is gone:\n{sch}\n\nLink to Schematic... picks another.")
            return
        if link.mailbox.peer("xschem") is not None:
            link.mailbox.send("xschem", al.MSG_OPEN_SCHEMATIC, schematic=sch)
            status(f"Asked xschem to open {os.path.basename(sch)}", 5000)
            return
        log = os.path.join(link.mailbox.dir, "xschem_launch.log")
        os.makedirs(link.mailbox.dir, exist_ok=True)
        cmd = al.xschem_command(sch, os.environ)
        # stdin from /dev/null: the new xschem never reads KLayout's terminal
        # and outlives KLayout (xschem then sends its stdout nowhere, so the
        # log may stay empty)
        with open(log, "a") as out:
            try:
                subprocess.Popen(cmd, cwd=os.path.dirname(sch), stdin=subprocess.DEVNULL,
                                 stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
            except OSError as e:
                warn(f"xschem not found on PATH ({cmd[0]}: {e})")
                return
        status(f"Started xschem on {os.path.basename(sch)}", 5000)

    # -- the 1 s tick ----------------------------------------------------
    def beat(self, link):
        try:
            modified = bool(link.cellview().is_dirty())
        except Exception:
            modified = None                    # JSON null: unknown (the launcher asks)
        link.mailbox.beat(al.klayout_role(link.record["schematic"]), layout_file=link.layout_file(),
                          schematic=link.record["schematic"], top=link.record["top"], modified=modified)

    def write_state(self, link):
        """Write the layout's state for incremental placement when it changed
        (or its file is gone). Never raises: a failure is reported once."""
        try:
            cell = link.cellview().cell
            if cell is None:
                return
            state = layout_state.read(link.cellview().layout(), cell, ts=self.clock(),
                                      log=lambda m: self.note(("state", m), m))
            path = link.state_path()
            if not state["instances"] and link.last_state is None and os.path.isfile(path):
                # a window that has not built yet (the link comes before the
                # first build) must not wipe the previous session's state
                return
            if layout_state.same_content(state, link.last_state) and os.path.isfile(path):
                return
            layout_state.write(path, state)
            link.last_state = state
        except Exception as e:
            self.report(("state", link.record.get("schematic")), e)

    def scan(self):
        mw = pya.Application.instance().main_window()
        for i in range(mw.views()):
            view = mw.view(i)
            for c in range(view.cellviews()):
                try:
                    cv = view.cellview(c)
                    if not cv.is_valid() or self.find(view, c) is not None:
                        continue
                    record = al.record_for(cv.layout(), cv.filename() or None)
                    if record is None:
                        continue
                    if not os.path.isfile(record["schematic"]):
                        self.note((cv.filename(), record["schematic"]),
                                  f"{TITLE}: this layout's schematic is gone ({record['schematic']}); "
                                  "not linked. Use Link to Schematic... to pick another.")
                        continue
                    self.adopt(view, c, record)
                    say(f"Linked to {record['schematic']}")
                except Exception as e:
                    self.report(("scan", i, c), e)
                    self.note(("scan", i, c, str(e)), f"{TITLE}: could not link a layout: {e}")

    def tick(self):
        try:
            self.links = [l for l in self.links if l.alive()]
            self.scan()
        except Exception as e:
            self.report("tick", e)        # the timer must keep running
        self.beat_due -= 1
        beat_now = self.beat_due <= 0
        if beat_now:
            self.beat_due = int(al.HEARTBEAT_EVERY_S)
        for link in list(self.links):     # one failing link never stalls the others
            try:
                if beat_now:
                    self.beat(link)
                    self.write_state(link)
                self.name_new_layout(link)
                self.sidecar(link)
            except Exception as e:
                self.report(("link", link.record.get("schematic")), e)
        if self.busy:
            return
        for links in self.by_mailbox().values():     # each inbox read once per tick
            try:
                self.handle_messages(links)
            except Exception as e:
                self.report(("mailbox", links[0].mailbox.dir), e)

    def by_mailbox(self):
        groups = {}
        for link in self.links:
            groups.setdefault(os.path.realpath(link.mailbox.dir), []).append(link)
        return groups

    def recipients(self, links, msg):
        """The links a placement_ready is for: those of the schematic it names;
        an old message without one only when the work dir has a single link."""
        sch = msg.get("schematic")
        if not sch:
            return list(links) if len(links) == 1 else []
        return [l for l in links if same_file(l.record["schematic"], sch)]

    def handle_messages(self, links):
        """The messages in one mailbox, shared by `links` (one or more schematics)."""
        mailbox = links[0].mailbox
        for path, msg in mailbox.receive("klayout"):
            if self.busy:
                break
            if msg.get("type") != al.MSG_PLACEMENT_READY:
                mailbox.done(path)
                continue
            sent = al.message_time(path)
            if sent is not None and sent < self.started - al.KLAYOUT_MSG_GRACE_S:
                mailbox.done(path)           # an orphan from before this session
                continue
            targets = self.recipients(links, msg)
            if not targets:
                continue                     # another KLayout's schematic: left for it
            try:
                for link in targets:
                    if not link.alive():
                        continue
                    try:
                        self.on_placement(link, msg)
                    except Exception as e:
                        self.report(("message", link.record.get("schematic")), e)
            finally:
                mailbox.done(path)           # handled (or deliberately ignored), once

    def name_new_layout(self, link):
        """A layout with no file yet (xschem's launch makes a new view), once it
        has been built: saved as <schematic stem>.oas beside the schematic --
        the layout the launcher packs into the .arjita and Place & Legalize
        opens next time -- so File > Save writes there, not to a Save As
        dialog in KLayout's working folder. One go per link; an existing file
        is never overwritten (a note says so: File > Save As picks another)."""
        if link.named or link.layout_file() or link.builder is None or link.builder.built_mtime is None:
            return
        link.named = True
        sch = link.record["schematic"]
        path = os.path.join(os.path.dirname(sch), os.path.splitext(os.path.basename(sch))[0] + ".oas")
        if os.path.exists(path):
            self.note(("named", path), f"{TITLE}: {path} already exists, so this new layout is not "
                      "saved over it; use File > Save As to save it.")
            return
        try:
            opts = pya.SaveLayoutOptions()
            opts.set_format_from_filename(path)          # OASIS (the default is GDS2)
            link.view.save_as(link.cv_index, path, opts)
            say(f"saved the new layout as {path}")
        except Exception as e:
            self.report(("name", path), e)
            self.note(("name", path), f"{TITLE}: could not save the new layout as {path}: {e}; "
                      "use File > Save As.")

    def sidecar(self, link):
        stamp = link.file_stamp()
        if stamp is not None and stamp != link.sidecar_mtime:
            link.sidecar_mtime = stamp       # even on failure: retry after the next save
            al.write_sidecar(stamp[0], link.record)

    def read_placement(self, link, msg):
        pj = msg.get("placement_json") or link.record["placement_json"]
        if not os.path.isabs(pj):
            pj = os.path.join(link.record["work_dir"], pj)
        try:
            mtime = os.path.getmtime(pj)
            with open(pj, encoding="utf-8") as f:
                data = json.loads(f.read())
        except (OSError, ValueError):
            return None, None
        if isinstance(data, dict):
            data["_json_dir"] = os.path.dirname(os.path.abspath(pj))   # a hierarchy's block files
        return data, mtime

    def refusal(self, link, data):
        return (f"{TITLE}: a placement of '{data.get('top')}' does not belong to this "
                f"layout ('{link.record['top']}'); left as it is.")

    def on_placement(self, link, msg):
        mw = pya.MainWindow.instance()
        if not os.path.isfile(link.record["schematic"]):
            status(f"{TITLE}: the linked schematic is gone ({link.record['schematic']}); "
                       "layout left as it is.", 10000)
            return
        cv = link.cellview()
        cell = cv.cell
        if cell is None or cell.name != link.record["top"]:
            status(f"{TITLE}: the layout shows '{cell.name if cell is not None else None}', not its "
                       f"top cell '{link.record['top']}'; show the top cell, then save the schematic "
                       "again. Left as it is.", 10000)
            return
        data, mtime = self.read_placement(link, msg)
        if data is None:
            return
        # nothing built or drawn yet: the record's top was only a guess (the
        # schematic stem); this schematic's placement knows the real .subckt name
        adopt_top = bool(data.get("top") and data.get("top") != link.record["top"]
                         and msg.get("schematic") and same_file(msg["schematic"], link.record["schematic"])
                         and link.builder.built_mtime is None and cell.is_empty())
        record = dict(link.record, top=data["top"]) if adopt_top else link.record
        decision = placement_decision(record, data, mtime, link.builder.built_mtime,
                                      has_wiring(cv.layout(), cell))
        if decision == "skip":
            return
        if decision == "refuse":
            status(self.refusal(link, data), 10000)
            return
        if not pya.Application.instance().is_editable():
            # the rebuild (live PCells, an Undo step) needs editor mode: nothing changes
            self.busy = True                 # a modal box re-enters tick too
            try:
                warn("Switch to editor mode -- placement not applied.")
            finally:
                self.busy = False
            return
        state = self.eco_state(link, msg, data)
        if state is not None:
            # ECO never asks: it keeps the wiring that does not have to go
            self.apply_eco(link, data, mtime, state, self.mode_notes(msg, data))
            return
        if adopt_top:
            cell.name = data["top"]
            link.record["top"] = data["top"]
            al.write_record(cv.layout(), link.record)
        if decision == "ask":
            self.busy = True                 # the dialog's event loop re-enters tick
            try:
                answer = ask_yes_no(
                    "The schematic changed. Rebuild the layout from the new placement?\n\n"
                    "This removes its wiring (Edit > Undo brings the layout back).")
            finally:
                self.busy = False
            if answer != pya.MessageBox.Yes:
                status(f"{TITLE}: new placement not applied.", 8000)
                return
            # the file may have changed while the dialog was open: build the newest
            if not link.alive():
                return
            data, mtime = self.read_placement(link, msg)
            if data is None:
                return
            decision = placement_decision(link.record, data, mtime, link.builder.built_mtime, False)
            if decision == "refuse":
                status(self.refusal(link, data), 10000)
            if decision != "build":
                return
            state = self.eco_state(link, msg, data)
            if state is not None:
                # auto place on save wrote a newer incremental placement while the
                # question was open: its positions are relative to this layout
                self.apply_eco(link, data, mtime, state, self.mode_notes(msg, data))
                return
        prev = link.builder.built_mtime
        try:
            link.builder.built_mtime = mtime
            status("; ".join([link.builder.build(data)] + self.mode_notes(msg, data)), 6000)
            self.write_state(link)
        except Exception as e:
            link.builder.built_mtime = prev
            self.report(("build", link.record.get("schematic")), e)
            status(f"rebuild FAILED: {e} -- fix the cause and save again", 15000)

    # -- the ECO update (Piece 3) ---------------------------------------------
    @staticmethod
    def mode(msg, data):
        """The placement's mode: the file's own (xschem_place.py writes it) when
        it has one -- a newer placement may have replaced the one the message
        announced -- else the message's."""
        return data.get("mode") or msg.get("mode")

    def mode_notes(self, msg, data):
        """[a note] when the file's mode is not the message's, else []."""
        if data.get("mode") and msg.get("mode") and data["mode"] != msg["mode"]:
            return [f"the placement file is in mode '{data['mode']}', the request was "
                    f"'{msg['mode']}' (a newer placement replaced it): applied as '{data['mode']}'"]
        return []

    def eco_state(self, link, msg, data):
        """The layout's state when this placement applies as an ECO update --
        it has an eco block (not a from-scratch fallback), it is in eco mode
        (the file's, else the message's) and the layout holds built devices --
        else None (a full rebuild, asked first when wired)."""
        if data.get("eco") is None or self.mode(msg, data) != "eco" or data.get("static_gds"):
            return None
        if data["eco"].get("fallback") == "scratch":
            return None                      # everything was placed anew: a full rebuild
        cv = link.cellview()
        state = layout_state.read(cv.layout(), cv.cell)
        return state if state["instances"] else None

    def apply_eco(self, link, data, mtime, state, notes=()):
        """Tag hand wiring, update the changed devices, rip up the nets that
        must go -- one Undo step -- then write the state, tell xschem
        (eco_done), select the ripped nets in the Nets panel and show a
        summary. Never routes: the summary lists the nets to route."""
        mw = pya.MainWindow.instance()
        cv = link.cellview()
        ly, cell = cv.layout(), cv.cell
        block = data["eco"]
        supplies = set(block.get("supplies") or [])
        counts = {k: str(len(block.get(k) or [])) for k in ("kept", "resized", "added", "removed", "moved")}
        plan = ea.eco_plan(state, data)
        # a fet_array whose electrical parameters were edited on the canvas is
        # rebuilt from the schematic's; the placer's own notes ride along
        notes = list(notes) + ea.canvas_reverts(state, data) + list(block.get("notes") or [])
        # the placer's nets_changed was computed against the layout_state file,
        # which may be stale (an Undo within its write cadence, two layouts on
        # one schematic, an older saved layout): the live layout's count too
        nets_changed = sorted(set(block.get("nets_changed") or []) | set(eco.nets_changed(
            state["instances"], {i["name"]: i for i in data["instances"]})))
        if ea.up_to_date(ly, cell, data, plan, nets_changed, supplies):
            # a re-save of an unchanged schematic: no Undo step, no tagging, no write
            link.builder.built_mtime = mtime
            self.send_eco_done(link, counts, [], {"hand": 0, "pwr_grid": False},
                               "; ".join(["already up to date"] + list(notes)))
            status(f"{TITLE}: layout already up to date ({counts['kept']} devices kept)"
                       + "".join(f"; {n}" for n in notes), 8000)
            return
        # a device turned by hand (layout_state's "odd") goes back to the placement's transformation
        notes = list(notes) + [f"{state['instances'][n].get('display_name', n)}: its hand rotation was undone "
                 "(back to the placement's orientation)"
                 for n in sorted(set(plan["move"]) | set(plan["rebuild"])) if state["instances"][n].get("odd")]
        ka, layers_json, why = self.router_loader()
        if why:
            notes.append(why)
        tags = {"tagged": 0, "shorts": [], "floating": 0}
        ripped = {"removed": 0, "hand": 0, "pwr_grid": False, "labels": 0, "buses": []}
        prev = link.builder.built_mtime
        link.view.transaction("arjita: ECO update")
        try:
            if ka is not None:
                try:
                    tags = ka.tag_hand_wiring(ly, cell, layers_json)
                except Exception as e:      # untagged wiring stays, as without the router
                    self.report(("tag", link.record.get("schematic")), e)
                    notes.append(f"hand-drawn wiring could not be tagged ({e}); only tagged wiring was ripped up")
            # the devices that change, and the ring shapes that differ (read
            # before the builder redraws the rings)
            region = (ea.changed_region(state, data, plan, ea.RING_GROW) + ea.ring_region(ly, cell, data, ea.RING_GROW)).merged()
            nets = ea.nets_to_rip(ly, cell, region, nets_changed, supplies)
            untagged = ea.untagged_in_region(ly, cell, region)
            link.builder.built_mtime = mtime
            applied = link.builder.apply_eco(data, plan, transaction=False)
            for net in nets:
                # a supply loses only its wiring in the changed region
                r = ea.rip(ly, cell, net, region if net in supplies else None)
                for k in ("removed", "hand", "labels"):
                    ripped[k] += r[k]
                ripped["pwr_grid"] |= r["pwr_grid"]
                ripped["buses"] = sorted(set(ripped["buses"]) | set(r["buses"]))
        except Exception as e:
            link.builder.built_mtime = prev
            self.report(("eco", link.record.get("schematic")), e)
            status(f"ECO update FAILED: {e} -- Edit > Undo takes back what it changed; "
                       "fix the cause and save again", 15000)
            return
        finally:
            link.view.commit()
        self.write_state(link)
        if getattr(link.builder, "unmarked_kept", 0):
            notes.append(f"{link.builder.unmarked_kept} label(s)/fill(s)/ring(s) from before this version "
                         "were left as drawn (not marked as the placer's) -- delete them if stale")
        self.send_eco_done(link, counts, nets, ripped, "; ".join(notes))
        self.select_nets(nets)
        local = [n for n in nets if n in supplies]
        lines = eco_summary(counts, nets, ripped, tags, untagged, notes, local)
        if ripped["removed"] or tags["shorts"] or tags["floating"] or untagged:
            self.busy = True                 # the dialog's event loop re-enters tick
            try:
                inform("\n".join(lines))
            finally:
                self.busy = False
        else:
            status(f"{TITLE}: layout updated -- {lines[1]} ({applied})"
                       + "".join(f"; {n}" for n in notes), 10000)

    def send_eco_done(self, link, counts, nets, ripped, note):
        try:
            link.mailbox.send("xschem", al.MSG_ECO_DONE, schematic=link.record["schematic"], **counts,
                              ripped=",".join(nets), hand_removed=str(ripped["hand"]),
                              pwr_grid="1" if ripped["pwr_grid"] else "0", note=note)
        except Exception as e:
            self.report(("eco_done", link.record.get("schematic")), e)

    def select_nets(self, nets):
        """Select `nets` in the router's Nets panel, if it is open."""
        app = pya.Application.instance()
        panel = getattr(app, "_arjita_net_panel", None)
        dock = getattr(app, "_arjita_net_dock", None)
        if panel is None or not nets:
            return
        try:
            if dock is not None and not dock.isVisible():
                return
            panel.refresh()                  # the layout changed under it
            panel.list.clearSelection()
            for i, name in enumerate(panel.names):
                if name in nets:
                    panel.list.item(i).setSelected(True)
        except Exception as e:
            self.report("net panel", e)


def eco_summary(counts, nets, ripped, tags, untagged, notes, local=()):
    """The ECO summary's lines (the second: the device counts); `local`: the
    supplies ripped only in the changed area."""
    lines = ["The layout follows the schematic (Edit > Undo takes the update back).",
             "kept {kept}, resized {resized}, added {added}, removed {removed}, moved {moved}".format(**counts)]
    if nets:
        lines.append(f"Route these nets again (nothing is routed automatically): {', '.join(nets)}")
    for n in local:
        lines.append(f"{n}: ripped only in the changed area; its other wiring stays")
    for b in ripped.get("buses", ()):
        lines.append(f"bus {b}: ripped as a whole, shield lines included; route it again as one bus")
    if ripped.get("labels"):
        lines.append(f"Labels removed with the ripped supply wiring: {ripped['labels']}")
    if ripped["hand"]:
        lines.append(f"Hand-drawn wiring shapes removed: {ripped['hand']}")
    if ripped["pwr_grid"]:
        lines.append("Power-grid straps were ripped up: run Generate Power Grid again.")
    if tags["shorts"]:
        shorted = sorted({n for _l, _b, ns in tags["shorts"] for n in ns})
        lines.append(f"Shorts: {len(tags['shorts'])} hand-drawn shape(s) touch two or more nets "
                     f"(left as drawn, not removed): {', '.join(shorted)}")
    if tags["floating"]:
        lines.append(f"Floating: {tags['floating']} hand-drawn shape(s) reach no net (left as drawn)")
    if untagged:
        lines.append(f"Untagged wiring overlapping the changed area: {untagged} shape(s), left as drawn -- "
                     "check them")
    lines += notes
    return lines


def manager():
    app = pya.Application.instance()
    m = getattr(app, "_arjita_link_manager", None)
    if m is None:
        m = LinkManager()
        app._arjita_link_manager = m
    return m
