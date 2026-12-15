"""A placement (bench/circuits/xschem_place.py's .sfp_pcells.json) built in a
KLayout view as live PCell instances -- moved out of sfp_build_pcells.py so
the link (arjita_link_app.py) rebuilds a linked layout the same way, in full
(build) or as an ECO update of just the changed devices (apply_eco, the plan
from eco_apply.eco_plan). Runs inside KLayout (pya)."""
import collections
import json
import os
import sys

import pya

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eco_apply  # noqa: E402

INST_KEY = eco_apply.INST_KEY
BLOCK_KEY = "arjita_block"      # meta on a hierarchical placement's block cells


_inst_meta = eco_apply.wrapper_meta


class PlacementBuilder:
    def __init__(self, view, cv, lib):
        self.view, self.cv, self.lib = view, cv, lib
        self.gen = 0
        self.prev_cells = []
        self.built_mtime = None
        self.unmarked_kept = 0       # the last ECO's unmarked decorations left alone

    def adopt_existing(self):
        """A layout opened from a file: the builder's cells under its top
        (wrappers, rings, arrays) are the previous build, replaced by the
        next one -- a user's own cells are not."""
        top, ly = self.cv.cell, self.cv.layout()
        self.prev_cells = [i for i in top.called_cells() if self._builders(ly.cell(i))]

    def _clear(self, ly, top, data=None):
        """Empty the top cell's shapes and delete the previous build: the
        cells the builder made (prev_cells) and the top's builder-marked
        children (device wrappers, rings, finger arrays), each once nothing
        else uses it. The marked children count, not just prev_cells: an
        Edit > Undo of an ECO deletes cells the builder made and brings back
        the wrappers it replaced, so prev_cells may name cells that are gone
        and miss ones that are back. A layout built before the marks loses
        its top's children named as `data`'s devices or rings, RING_* or
        _sfp_array_*. A user's own cells stay, and so do their instances."""
        doomed = {i for i in top.called_cells() if self._builders(ly.cell(i))}
        doomed |= {i for i in self.prev_cells if ly.is_valid_cell_index(i)}
        if data is not None:
            doomed |= self._legacy_cells(ly, top, data)
        for li in ly.layer_indexes():
            top.shapes(li).clear()
        for inst in [i for i in top.each_inst() if i.cell_index in doomed]:
            top.erase(inst)
        for idx in doomed:
            # pruning a cell takes its unused children: they may be gone by now
            if ly.is_valid_cell_index(idx) and ly.cell(idx).is_top():
                ly.prune_cell(idx, -1)
        self.prev_cells = []

    @staticmethod
    def _legacy_cells(ly, top, data):
        """In a layout without the builder's marks (no marked label, fill or
        ring): the top's children that the builder named -- `data`'s device
        display names and ring names (a hierarchical placement: its cells),
        RING_*, _sfp_array_*."""
        have = eco_apply.existing_decorations(ly, top)
        if have["texts"] or have["boxes"] or have["rings"]:
            return set()
        names = {i.get("display_name", i["name"]) for i in data.get("instances", [])}
        names |= {r["name"] for r in data.get("rings", [])} | set(data.get("cells") or {})
        out = set()
        for inst in top.each_inst():
            n = ly.cell(inst.cell_index).name
            if n in names or n.startswith(eco_apply.RING_PREFIX) or n.startswith("_sfp_array_"):
                out.add(inst.cell_index)
        return out

    @staticmethod
    def _builders(cell):
        """Whether `cell` is one the builder makes: a wrapper, a ring, an array,
        a block of a hierarchical placement."""
        try:
            block = cell.meta_info_value(BLOCK_KEY) is not None
        except Exception:
            block = False
        return (_inst_meta(cell) is not None or eco_apply.ring_meta(cell) is not None
                or cell.name.startswith("_sfp_array_") or block)

    def build(self, data):
        ly, top, view = self.cv.layout(), self.cv.cell, self.view
        self.gen += 1
        gen = self.gen
        # Named after the schematic's .subckt (like xschem_place.py's flat
        # GDS), not a fixed "sfp_top": the course's Magic LVS script
        # (run_magic_lvs.sh) compares "<netlist> <top>" with "<layout> <top>",
        # so a saved layout only passes LVS when the names agree.
        top.name = data.get("top") or "sfp_top"
        note = ""
        if data.get("hierarchy"):
            files, missing = self._leaf_files(data)
            if files is not None:
                view.transaction("sfp: build hierarchical placement")
                try:
                    self._clear(ly, top, data)
                    self._route_gap(ly, data)
                    self._build_hierarchy(ly, top, data, files)
                finally:
                    view.commit()
                view.max_hier()
                view.zoom_fit()
                return f"sfp: built the hierarchical placement of '{top.name}' from live PCells"
            note = f"; a block's placement file is missing ({missing}): loaded the frozen layout"
        if data.get("static_gds"):
            # a hierarchical schematic (bench/circuits/hier_place.py): its
            # leaves placed, the rest tiled -- shown as the finished GDS,
            # hierarchy kept (each sub-circuit a cell), not as live PCells
            view.transaction("sfp: load hierarchical placement")
            try:
                self._clear(ly, top, data)
                before = {c.cell_index() for c in ly.each_cell()}
                src = pya.Layout()
                src.read(data["static_gds"])
                top.copy_tree(src.cell(top.name) or src.top_cell())
                self.prev_cells = [c.cell_index() for c in ly.each_cell()
                                   if c.cell_index() not in before]
            finally:
                view.commit()
            view.max_hier()
            view.zoom_fit()
            return f"sfp: loaded the hierarchical placement of '{top.name}'" + note
        view.transaction("sfp: rebuild placement")
        try:
            self._clear(ly, top, data)
            self._route_gap(ly, data)
            cell_cache = {}
            for inst in data["instances"]:
                inst_cell, trans = self.build_instance(inst, cell_cache, gen)
                top.insert(pya.CellInstArray(inst_cell, trans))
            self.decorations(data)
        finally:
            view.commit()
        view.zoom_fit()
        return (f"sfp: rebuilt {len(data['instances'])} live PCell instance(s) for "
                f"'{data['top']}' (generation {gen}) -- right-click a device to edit "
                f"its PCell parameters.")

    @staticmethod
    def _leaf_files(data):
        """({block: its placement JSON path}, None), or (None, the first missing path)."""
        base = data.get("_json_dir") or ""
        out = {}
        for name, c in data["hierarchy"]["cells"].items():
            if "placement" in c:
                p = c["placement"] if os.path.isabs(c["placement"]) else os.path.join(base, c["placement"])
                if not os.path.isfile(p):
                    return None, p
                out[name] = p
        return out, None

    def _build_hierarchy(self, ly, top, data, files):
        """Every block bottom-up into its own cell (meta BLOCK_KEY); the top
        block's children into `top` itself. A block used several times is
        built once."""
        cells = data["hierarchy"]["cells"]
        built, cache = {}, {}

        def block(name):
            if name in built:
                return built[name]
            cell = top if name == data["hierarchy"]["top"] else ly.create_cell(name)
            if cell is not top:
                cell.add_meta_info(pya.LayoutMetaInfo(BLOCK_KEY, name, None, True))
                self.prev_cells.append(cell.cell_index())
            if name in files:
                with open(files[name], encoding="utf-8") as f:
                    leaf = json.load(f)
                for inst in leaf["instances"]:
                    ci, trans = self.build_instance(inst, cache, self.gen)
                    cell.insert(pya.CellInstArray(ci, trans))
                self.decorations(leaf, target=cell)
            else:
                for i in cells[name]["insts"]:
                    cell.insert(pya.CellInstArray(block(i["cell"]).cell_index(), pya.Trans(i["x"], i["y"])))
            built[name] = cell
            return cell

        block(data["hierarchy"]["top"])

    @staticmethod
    def _route_gap(ly, data):
        ly.remove_meta_info("arjita_route_gap")
        if data.get("route_gap") is not None:
            ly.add_meta_info(pya.LayoutMetaInfo("arjita_route_gap", data["route_gap"], None, True))

    @staticmethod
    def _trans(inst):
        """Where build() puts a device's wrapper: its WORLD bbox is exactly
        [x,y]-[x+w,y+h] regardless of flip. pya.Trans(code, tx, ty) mirrors
        about the ORIGIN first and translates second, so a naive
        pya.Trans(M0, x, y) on a re-homed (local bbox [0,0]-[w,h]) cell does
        NOT keep the world bbox at [y, y+h]; it shifts it to [y-h, y].
        Confirmed empirically (a real overlapping placement) the first time
        flip_y=True was ever exercised. Must match xschem_place.py's
        _instance_trans exactly."""
        fx, fy = inst["flip_x"], inst["flip_y"]
        if fx and fy:
            code = pya.Trans.R180
        elif fx:
            code = pya.Trans.M90
        elif fy:
            code = pya.Trans.M0
        else:
            code = pya.Trans.R0
        bare = pya.Trans(code, 0, 0)
        mirrored_bbox = bare * pya.Box(0, 0, inst["w"], inst["h"])
        return pya.Trans(code, inst["x"] - mirrored_bbox.left,
                         inst["y"] - mirrored_bbox.bottom)

    def build_instance(self, inst, cell_cache, gen):
        """One placement instance's wrapper cell, as build() makes it:
        (its cell index, the Trans that places it in the top cell).
        `cell_cache` shares templates (PCell variants, finger arrays) between
        the instances of one build or ECO; `gen` names its array cells."""
        ly, lib = self.cv.layout(), self.lib
        # a hashable key: fet_array's `devices` is a list (a list parameter is
        # [] on every plain array too), so the items alone cannot be hashed
        key = (inst["pcell"], json.dumps(inst["params"], sort_keys=True))
        if "array" in inst:
            # a FET finger array (m > 1, bench/primitives/gen_array.py):
            # its rows as live PCells + the drawn tie stripes, already
            # in the cell's own homed frame -- same as the flat GDS
            key += (json.dumps(inst["array"], sort_keys=True),)
        if key not in cell_cache and "array" in inst:
            decl = lib.layout().pcell_declaration(inst["pcell"])
            arr = ly.create_cell(f"_sfp_array_{gen}_{len(cell_cache)}")
            self.prev_cells.append(arr.cell_index())
            for row in inst["array"]["rows"]:
                rp = dict(inst["params"])
                rp.update(nf=row["nf"], gate_con_pos=row.get("gate_con_pos", "top"),
                          label_pins=False,
                          route_to_m1=not row.get("dummy", False))
                # a row's own overrides: an interleaved group's rows
                # (gen_interleave) draw no met1 of their own
                rp.update(row.get("params", {}))
                rp.setdefault("inter_sd_l", 0.49)
                rv = ly.add_pcell_variant(lib, decl.id(), rp)
                # mirrored rows (poly-tie arrays) flip about x, then move
                code = pya.Trans.M0 if row.get("mirror") else pya.Trans.R0
                arr.insert(pya.CellInstArray(rv, pya.Trans(code, *row["trans"])))
            for L, D, x0, y0, x1, y1 in inst["array"]["shapes"]:
                arr.shapes(ly.layer(L, D)).insert(pya.Box(x0, y0, x1, y1))
            cell_cache[key] = (arr.cell_index(), 0, 0)
        if key not in cell_cache:
            decl = lib.layout().pcell_declaration(inst["pcell"])
            variant = ly.add_pcell_variant(lib, decl.id(), inst["params"])
            probe = ly.create_cell(f"_sfp_probe_{gen}_{len(cell_cache)}")
            probe_inst = probe.insert(pya.CellInstArray(variant, pya.Trans()))
            bb = probe_inst.bbox()
            ly.delete_cell(probe.cell_index())
            # re-home so this device's own bbox starts at local (0, 0)
            # -- xschem_place.py's placement (x, y) assumes that
            # zero-based frame per instance. Just the offset is
            # cached (not a wrapping cell for it) -- it's a plain
            # translation, so it composes directly into the per-
            # instance wrapper's own transform below instead of
            # costing its own hierarchy level.
            cell_cache[key] = (variant, -bb.left, -bb.bottom)
        variant, home_dx, home_dy = cell_cache[key]

        # Per-instance wrapper cell named after the schematic
        # instance (not the shared template), so the canvas shows
        # e.g. "M2" instead of a generic template name -- lets
        # each instance be told apart even when several share the
        # same cached template (same device size). Tracked in
        # prev_cells for cleanup too, or a stale same-named cell
        # from the previous generation would collide with this one.
        # Named from the SCHEMATIC's own instname (display_name),
        # not inst["name"] (the netlist name) itself -- xschem's
        # spiceprefix=X convention means those differ ("M2" vs
        # "XM2"), and inst["name"] is kept for the net-name labels,
        # which do need the netlist-derived names.
        inst_cell = ly.create_cell(inst.get("display_name", inst["name"]))
        inst_cell.insert(pya.CellInstArray(variant, pya.Trans(home_dx, home_dy)))
        if inst.get("bridge"):
            # a diode-connected device: the placer's cell shorts drain to gate
            # with this met1 bridge (bench/primitives/_diode_short.py); the
            # PCell does not, so its drain would float. Same homed frame.
            inst_cell.shapes(ly.layer(68, 20)).insert(pya.Box(*inst["bridge"]))
        self.prev_cells.append(inst_cell.cell_index())
        # what the link writes to layout_state-<stem>.json
        # (layout_state.py): the placement frame's size, not the PCell's bbox
        inst_cell.add_meta_info(pya.LayoutMetaInfo(INST_KEY, json.dumps(self._meta(inst)), None, True))
        return inst_cell.cell_index(), self._trans(inst)

    @staticmethod
    def _meta(inst):
        return eco_apply.inst_meta(inst)

    def decorations(self, data, texts=None, boxes=None, rings=None, target=None):
        """The placement's labels, implant fills and island rings, into the
        top cell, each marked as the builder's (texts and boxes: property 102
        = eco_apply.DECOR_ORIGIN; ring cells: meta eco_apply.RING_KEY) so an
        ECO replaces exactly them. `texts`/`boxes` (Counters of
        eco_apply.wanted_decorations keys) and `rings` (names) limit it to
        those (an ECO's missing ones); None: all. `target`: the cell they go
        into (default the view's top)."""
        ly = self.cv.layout()
        top = target if target is not None else self.cv.cell
        texts = None if texts is None else collections.Counter(texts)
        boxes = None if boxes is None else collections.Counter(boxes)

        def wanted(counter, key):
            if counter is None:
                return True
            if counter[key] > 0:
                counter[key] -= 1
                return True
            return False

        def text(L, D, net, x, y):
            if wanted(texts, (L, D, net, x, y)):
                top.shapes(ly.layer(L, D)).insert(pya.Text(net, x, y)).set_property(
                    eco_apply.PROP_ORIGIN, eco_apply.DECOR_ORIGIN)

        for label in data["labels"]:
            # per-label layer: pins on met1.label, internal nets on
            # met1.net (see xschem_place._label_layer_for)
            L, D = (label.get("layer") or data["label_layer"])[:2]
            text(L, D, label["net"], label["x"], label["y"])
        # implant bridges: nwell between PMOS < 1.27 um apart, psdm between
        # tap rings < 0.38 um apart (xschem_place._nwell_fill/_psdm_fill)
        for fill in data.get("fills", []):
            if wanted(boxes, tuple(fill["layer"][:2]) + tuple(fill["box"])):
                top.shapes(ly.layer(*fill["layer"])).insert(pya.Box(*fill["box"])).set_property(
                    eco_apply.PROP_ORIGIN, eco_apply.DECOR_ORIGIN)
        # island body-contact rings (xschem_place._ring_cells): one cell
        # per (well kind, body net) -- its rings plus, for PMOS, their
        # nwell -- instantiated at the origin, body-net labels on top
        for ring in data.get("rings", []):
            if rings is None or ring["name"] in rings:
                rc = ly.create_cell(ring["name"])
                rc.add_meta_info(pya.LayoutMetaInfo(eco_apply.RING_KEY, ring["name"], None, True))
                for L, D, x0, y0, x1, y1 in ring["shapes"]:
                    rc.shapes(ly.layer(L, D)).insert(pya.Box(x0, y0, x1, y1))
                top.insert(pya.CellInstArray(rc.cell_index(), pya.Trans()))
                self.prev_cells.append(rc.cell_index())
            for lb in ring.get("labels", []):
                text(lb["layer"][0], lb["layer"][1], lb["net"], lb["x"], lb["y"])

    # -- ECO update -----------------------------------------------------------
    @staticmethod
    def _wrappers(ly, top):
        """{netlist name: its wrapper's instance in the top cell}."""
        out = {}
        for inst in top.each_inst():
            meta = _inst_meta(ly.cell(inst.cell_index))
            if meta is not None and "w" in meta:
                out[meta.get("name") or meta.get("display_name")] = inst
        return out

    def _prune(self, ly, cell_index):
        """A cell, its instances, and its children no other cell uses (a
        finger-array template, a PCell variant) -- no orphan top cells."""
        if ly.is_valid_cell_index(cell_index):
            ly.prune_cell(cell_index, -1)
        self.prev_cells = [i for i in self.prev_cells if ly.is_valid_cell_index(i)]

    def _sync_decorations(self, ly, top, data):
        """Bring the builder's decorations to `data`'s: delete the marked ones
        it no longer has, insert the ones missing -- the rest stay untouched.
        Unmarked ones (a layout built before the marks) go only where they
        match `data` exactly (then drawn again, marked) or, for rings, by
        name; the others stay and are counted in self.unmarked_kept. A user's
        own labels, texts and boxes are never touched."""
        want = eco_apply.wanted_decorations(data)
        have = eco_apply.existing_decorations(ly, top)
        legacy_layout = not (have["texts"] or have["boxes"] or have["rings"])
        doomed = []
        need = {}
        for kind in ("texts", "boxes"):
            need[kind] = collections.Counter(want[kind])
            for key, refs in have[kind].items():
                keep = min(len(refs), need[kind][key])
                need[kind][key] -= keep
                doomed += refs[keep:]
            for key, refs in have["legacy_" + kind].items():
                if want[kind][key]:
                    doomed += refs             # drawn again below, marked
        need_rings, kept_rings, prune = set(want["rings"]), set(), []
        for name, ci, shapes in have["rings"]:
            if name in want["rings"] and name not in kept_rings and shapes == want["rings"][name]:
                kept_rings.add(name)
                need_rings.discard(name)
            else:
                prune.append(ci)
        prune += [ci for name, ci, _sh in have["legacy_rings"] if name in want["rings"]]
        for li, sh in doomed:
            top.shapes(li).erase(sh)
        for ci in prune:
            self._prune(ly, ci)
        self.decorations(data, texts=+need["texts"], boxes=+need["boxes"], rings=need_rings)
        self.unmarked_kept = 0
        if legacy_layout:
            left = eco_apply.existing_decorations(ly, top)
            self.unmarked_kept = (sum(len(v) for v in left["legacy_texts"].values())
                                  + sum(len(v) for v in left["legacy_boxes"].values())
                                  + len(left["legacy_rings"]))

    def apply_eco(self, data, plan, transaction=True):
        """Update the layout to `data` by `plan` (eco_apply.eco_plan): only the
        removed, added, rebuilt and moved devices change, and only the labels,
        fills and rings that differ. One Undo step (`transaction=False`: the
        caller's); none at all when nothing would change. Returns the status
        text."""
        ly, top, view = self.cv.layout(), self.cv.cell, self.view
        self.unmarked_kept = 0
        if eco_apply.up_to_date(ly, top, data, plan, [], ()):
            return f"sfp: '{top.name}' is already up to date"
        self.gen += 1
        gen = self.gen
        if transaction:
            view.transaction("sfp: ECO update")
        try:
            # 1. removed and rebuilt devices: their instances and wrapper cells
            #    go first, so a rebuilt device's new wrapper gets its name back
            #    (cell indexes first: deleting instances invalidates Instance refs)
            gone = set(plan["remove"]) | set(plan["rebuild"])
            for ci in [inst.cell_index for name, inst in self._wrappers(ly, top).items() if name in gone]:
                self._prune(ly, ci)
            # 2.+3. added and rebuilt devices: new wrappers, placed as build() does
            fresh = set(plan["add"]) | set(plan["rebuild"])
            cell_cache = {}
            for inst in data["instances"]:
                if inst["name"] in fresh:
                    inst_cell, trans = self.build_instance(inst, cell_cache, gen)
                    top.insert(pya.CellInstArray(inst_cell, trans))
            # 4. moved devices: build()'s transformation for their new place
            #    (looked up afresh each time, as an edit may invalidate Instance refs)
            for inst in data["instances"]:
                if inst["name"] in plan["move"]:
                    target = self._wrappers(ly, top).get(inst["name"])
                    if target is not None:
                        target.trans = self._trans(inst)
            # kept and moved devices whose nets changed (sig leaves nodes out):
            # their meta takes the new nets, or the layout state would keep the
            # old ones and the next incremental Place would rip them again
            ws = eco_apply.wrappers(ly, top)
            by_name = {i["name"]: i for i in data["instances"]}
            for name in eco_apply.stale_meta(ly, top, data):
                ws[name].add_meta_info(pya.LayoutMetaInfo(INST_KEY, json.dumps(self._meta(by_name[name])),
                                                          None, True))
            # 5. labels, fills, rings: only those that differ from the new placement
            if eco_apply.route_gap_of(ly) != data.get("route_gap"):
                self._route_gap(ly, data)
            self._sync_decorations(ly, top, data)
        finally:
            if transaction:
                view.commit()
        return (f"sfp: ECO update of '{top.name}' -- {len(plan['remove'])} removed, "
                f"{len(plan['add'])} added, {len(plan['rebuild'])} rebuilt, "
                f"{len(plan['move'])} moved, {len(plan['keep'])} kept")
