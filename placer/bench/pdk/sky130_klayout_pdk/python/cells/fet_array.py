"""fet_array: a FET multiplier array as one PCell -- the cell the placement
flow places for m > 1 and interleaved groups (fet_array_layout.build;
interleave_layout.build), and a cell for hand layouts: R rows of
the nfet/pfet PCell wired into one device (S stripe left, D stripe right, G
on the top row's met1 bar), with

  gate_tie "poly"   mirrored rows sharing their S/D bars, straight poly from
                    row to row; gate contacts only on contact rows
  gate_every N      gate contacts on every N-th row from the top (0: top row
                    only), the contact rows tied by an li1 stripe -- when a
                    long poly column's resistance matters
  gate_bottom       the bottom row gets gate contacts too, on its lower edge
  sym_sd            Cgs = Cgd from the wiring: alternate rows swap S/D roles,
                    the bottom strip faces S and the top one D, gate stripes
                    on both sides -- 180-degree symmetric (even rows exact)
  gate_tie "metal"  gate contacts on every row (taller)
  arrangement       "array" (above), or "interleave" / "interleave_sym":
                    several devices sharing a source as one array of two-
                    finger units (S D S), common-centroid (cells/
                    interleave_plan.py), drawn by cells/interleave_layout.py
                    -- the placer's interleaved groups; "interleave_sym"
                    mirrors the top half (matched devices). `source` and
                    `devices` ("<name> <units> <drain> <gate>" per line)
                    describe them; `rows` picks the plan, dummies follow it.

Ring-less by default, like the flow's arrays (the placer draws one ring
round each island): `gr` adds the same ring round the array alone
(cells/ring_geom.island_ring) -- a p-tap ring for an nfet, an n-tap ring
in its nwell for a pfet, met1 landing pads labelled `bulk` with label_pins
-- and the cell re-homed so it still starts at (0, 0).
"""
import pya

from .fet_array_layout import build
from .interleave_layout import build as build_interleave
from .interleave_plan import plan as plan_interleave, plans, plans_sym
from .ring_geom import CUT, MET1, island_ring

N_TYPES = ["sky130_fd_pr__nfet_01v8", "sky130_fd_pr__nfet_01v8_lvt", "sky130_fd_pr__nfet_03v3_nvt",
           "sky130_fd_pr__nfet_g5v0d10v5", "sky130_fd_pr__nfet_05v0_nvt"]
P_TYPES = ["sky130_fd_pr__pfet_01v8", "sky130_fd_pr__pfet_01v8_lvt", "sky130_fd_pr__pfet_01v8_hvt",
           "sky130_fd_pr__pfet_g5v0d10v5"]
MIN_ROW_FINGERS = 2
ARRANGEMENTS = ("array", "interleave", "interleave_sym")
_PLAIN_ONLY = frozenset({"fingers", "gate_tie", "gate_every", "gate_bottom", "sym_sd", "diode", "gap"})
_GROUP_ONLY = frozenset({"source", "devices"})


def parse_devices(lines):
    """[(name, units, drain net, gate net)] from the `devices` lines."""
    out, seen = [], set()
    for k, line in enumerate(lines, start=1):
        f = str(line).split()
        if len(f) != 4:
            raise ValueError(f"devices line {k}: needs 4 fields <name> <units> <drain> <gate>: {line!r}")
        try:
            units = int(f[1])
        except ValueError:
            raise ValueError(f"devices line {k}: units must be a whole number: {line!r}") from None
        if units < 1:
            raise ValueError(f"devices line {k}: units must be at least 1: {line!r}")
        if f[0] in seen:
            raise ValueError(f"devices line {k}: {f[0]} is listed twice: {line!r}")
        seen.add(f[0])
        out.append((f[0], units, f[2], f[3]))
    if not out:
        raise ValueError("no devices: an interleaved arrangement needs one line per device")
    return out


def field_states(arrangement):
    """(hidden, read-only) parameter names in the dialog for `arrangement`."""
    if arrangement == "array":
        return _GROUP_ONLY, frozenset()
    return _PLAIN_ONLY, _GROUP_ONLY


def valid_rows(arrangement, counts):
    """The row counts the placer offers for `counts` ({device: units})."""
    return sorted((plans_sym if arrangement == "interleave_sym" else plans)(counts))


def nearest_rows(rows, valid):
    return min(valid, key=lambda r: (abs(r - rows), r))


def row_split(fingers, rows):
    """`fingers` in `rows` near-equal rows, bottom first, the longer ones at
    the bottom (as bench/primitives/gen_array.row_split)."""
    q, r = divmod(fingers, rows)
    return [q + 1] * r + [q] * (rows - r)


def add_ring(ly, top, kind, net):
    """The island ring round everything in `top` (dbu 1 nm), its contact
    lattice anchored on the cell's centre so a symmetric array gets a
    symmetric ring; `net` on every met1 landing pad (met1 label layer)."""
    bb = top.bbox()
    ox = (bb.left + bb.right) // 10 * 5 - CUT // 2
    oy = (bb.bottom + bb.top) // 10 * 5 - CUT // 2
    ring = island_ring(pya.Region(bb), kind, ox, oy)
    for (layer, datatype), reg in ring.items():
        top.shapes(ly.layer(layer, datatype)).insert(reg)
    lbl = ly.layer(MET1[0], 5)
    for pad in ring.get(MET1, pya.Region()).each():
        c = pad.bbox().center()
        top.shapes(lbl).insert(pya.Text(net, pya.Trans(c.x, c.y)))


def ring_cell(ly, top, side, kind, net):
    """A generated array or group cell (fet_array_layout / interleave_layout
    .build's `top` and its sidecar) with add_ring's ring, then re-homed to
    (0, 0) -- the placer's cell for a fet_array a designer gave its own ring;
    the sidecar's row origins, shapes and labels move with it."""
    add_ring(ly, top, kind, net)
    bb = top.bbox()
    dx, dy = -bb.left, -bb.bottom
    top.transform(pya.Trans(dx, dy))
    for r in side.get("rows", []):
        r["trans"] = [r["trans"][0] + dx, r["trans"][1] + dy]
    side["shapes"] = [[L, D, x0 + dx, y0 + dy, x1 + dx, y1 + dy] for L, D, x0, y0, x1, y1 in side.get("shapes", [])]
    side["labels"] = [[t, L, D, x + dx, y + dy] for t, L, D, x, y in side.get("labels", [])]
    side.update(w=bb.width(), h=bb.height(), gr=True)


class fet_array(pya.PCellDeclarationHelper):
    def __init__(self):
        super().__init__()
        h = self.param("device", self.TypeString, "Device", default="nfet")
        h.add_choice("nfet", "nfet")
        h.add_choice("pfet", "pfet")
        h = self.param("type", self.TypeString, "Device Type", default=N_TYPES[0])
        for t in N_TYPES + P_TYPES:
            h.add_choice(t, t)
        self.param("w", self.TypeDouble, "Finger Width", default=1.0, unit="um")
        self.param("l", self.TypeDouble, "Length", default=0.15, unit="um")
        self.param("fingers", self.TypeInt, "Total Fingers (m x nf)", default=8)
        self.param("rows", self.TypeInt, "Rows", default=2)
        h = self.param("gate_tie", self.TypeString, "Gate Tie", default="poly")
        h.add_choice("poly: mirrored rows, straight poly", "poly")
        h.add_choice("metal: contacts on every row", "metal")
        self.param("gate_every", self.TypeInt, "Gate Contacts Every N Rows (0: top row only)", default=0)
        self.param("gate_bottom", self.TypeBoolean, "Gate Contacts on the Bottom Row too", default=False)
        self.param("sym_sd", self.TypeBoolean, "Symmetric Cgs/Cgd (contacts at both ends; even rows exact)",
                   default=False)
        self.param("diode", self.TypeBoolean, "Diode (gate tied to drain)", default=False)
        self.param("gap", self.TypeInt, "Row Gap for Metal Tie", default=380, unit="nm")
        self.param("label_pins", self.TypeBoolean, "Label S/G/D on met1", default=False)
        h = self.param("arrangement", self.TypeString, "Arrangement", default="array")
        h.add_choice("plain array", "array")
        h.add_choice("interleaved", "interleave")
        h.add_choice("interleaved, matched (mirrored)", "interleave_sym")
        self.param("source", self.TypeString, "Shared Source Net", default="")
        self.param("devices", self.TypeList, "Devices: <name> <units> <drain> <gate>", default=[])
        self.param("gr", self.TypeBoolean, "Guard Ring (body tap ring, as the placer's island ring)", default=False)
        self.param("bulk", self.TypeString, "Body Net (labels the ring's pads)", default="B")

    def display_text_impl(self):
        if self.arrangement != "array":
            try:
                devs = " ".join(f"{n}:{u}" for n, u, _d, _g in parse_devices(self.devices))
            except ValueError:
                devs = "?"
            sym = " matched" if self.arrangement == "interleave_sym" else ""
            return f"fet_array({self.type} W={self.w} L={self.l} R={self.rows} {devs}{sym})"
        return (f"fet_array({self.type} W={self.w} L={self.l} F={self.fingers} R={self.rows} "
                f"{self.gate_tie}{' G/' + str(self.gate_every) if self.gate_every else ''}"
                f"{' +Gbot' if self.gate_bottom and self.gate_tie == 'poly' else ''}"
                f"{' sym' if self.sym_sd and self.gate_tie == 'poly' else ''})")

    def callback_impl(self, name):
        # inside a callback the descriptors return ParameterState objects, not
        # values (PCellDeclarationHelper._param_states; _param_values is None)
        states = self._param_states
        if name not in ("", "arrangement") or states is None:
            return
        hidden, readonly = field_states(states.parameter("arrangement").value)
        for p in self.get_parameters():
            st = states.parameter(p.name)
            st.visible = p.name not in hidden
            st.readonly = p.name in readonly

    def coerce_parameters_impl(self):
        # the model must match the device; rows keep >= 2 fingers each
        if self.device == "pfet" and self.type not in P_TYPES:
            self.type = P_TYPES[0]
        if self.device == "nfet" and self.type not in N_TYPES:
            self.type = N_TYPES[0]
        if self.arrangement not in ARRANGEMENTS:
            self.arrangement = "array"
        if self.arrangement == "array":
            self.fingers = max(MIN_ROW_FINGERS, self.fingers)
            self.rows = max(1, min(self.rows, self.fingers // MIN_ROW_FINGERS))
        self.gate_every = max(0, self.gate_every)
        if self.sym_sd:                 # contacts at both ends; no periodic ones
            self.gate_bottom = True
            self.gate_every = 0
        if self.arrangement != "array":
            try:
                devs = parse_devices(self.devices)
            except ValueError:
                return                      # produce_impl reports it
            valid = valid_rows(self.arrangement, {n: u for n, u, _d, _g in devs})
            if valid:
                self.rows = nearest_rows(self.rows, valid)

    def produce_impl(self):
        lib = pya.Library.library_by_name("skywater130")
        if self.arrangement == "array":
            base = {"type": self.type, "w": self.w, "l": self.l, "bulk": "None",
                    "gate_con_pos": "top", "inter_sd_l": 0.49}
            ly, top, _side = build(lib, self.device, base, row_split(self.fingers, self.rows),
                                   gap=self.gap, diode=self.diode, gate_tie=self.gate_tie,
                                   gate_every=self.gate_every, gate_bottom=self.gate_bottom,
                                   sym_sd=self.sym_sd)
        else:
            devs = parse_devices(self.devices)            # ValueError: KLayout shows it on the instance
            counts = {n: u for n, u, _d, _g in devs}
            valid = valid_rows(self.arrangement, counts)
            if not valid:
                raise ValueError(f"no arrangement of {counts} mirrors top to bottom; use 'interleaved'")
            if self.rows not in valid:
                raise ValueError(f"rows {self.rows}: choose one of {valid}")
            names = list(counts)
            grid = [[names.index(d) if d is not None else None for d in row]
                    for row in plan_interleave(counts, self.rows)]
            labels = {"s": self.source, "devices": [{"d": d, "g": g} for _n, _u, d, g in devs]}
            base = {"type": self.type, "w": self.w, "l": self.l, "bulk": "None"}
            ly, top, _side = build_interleave(lib, self.device, base, grid, labels,
                                              sym=self.arrangement == "interleave_sym")
        if self.gr:      # homed like the ring-less cell: the link reads its frame from (0, 0)
            ring_cell(ly, top, {}, "p" if self.device == "pfet" else "n", self.bulk or "B")
        scale = ly.dbu / self.layout.dbu
        for li in ly.layer_indexes():
            target = self.layout.layer(ly.get_info(li))
            for sh in top.shapes(li).each():
                if sh.is_text() and not self.label_pins:
                    continue
                self.cell.shapes(target).insert(sh, pya.ICplxTrans(scale))
