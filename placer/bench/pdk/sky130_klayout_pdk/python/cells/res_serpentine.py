"""res_serpentine: a serpentine (meander) res_generic_po -- the placer's
folded resistor (bench/primitives/gen_serpentine.py) as a PCell. `legs`
vertical legs `space` apart joined by poly U-turns into one body, contact
heads (cut from the res_poly PCell) only at its two ends, PLUS and MINUS,
and a p-tap guard ring round the lot. Each leg's length keeps the total
square count of a straight `len` x `w` resistor (serpentine_plan.leg_length,
corners at 0.5 square as Magic extracts them), so it is the same device.
"""
import pya

from .draw_res_serpentine import draw
from .res_poly_klayout_panel import RES_GEN, W_MIN
from .serpentine_plan import RING_CLEAR_NM, SPACE_MIN_NM, SPACE_NM, leg_length, max_legs

TYPES = ["sky130_fd_pr__res_generic_po"]


class res_serpentine(pya.PCellDeclarationHelper):
    def __init__(self):
        super().__init__()
        h = self.param("type", self.TypeString, "Type", default=TYPES[0])
        for t in TYPES:
            h.add_choice(t, t)
        self.param("w", self.TypeDouble, "Width", default=0.35, unit="um")
        self.param("len", self.TypeDouble, "Total Length (as one straight resistor)", default=20.0, unit="um")
        self.param("legs", self.TypeInt, "Legs", default=4)
        self.param("space", self.TypeInt, "Leg Spacing", default=SPACE_NM, unit="nm")
        self.param("gr", self.TypeBoolean, "Guard Ring", default=True)
        self.param("label_pins", self.TypeBoolean, "Stamp PLUS/MINUS pin-name text on the met1 terminal pads",
                   default=True)
        self.param("leg", self.TypeDouble, "Leg Length", default=0.0, unit="um", readonly=True)
        self.param("res_value", self.TypeDouble, "Resistance", default=0.0, unit="ohm", readonly=True)

    def display_text_impl(self):
        return f"res_serpentine(L={self.len} W={self.w} legs={self.legs})"

    def coerce_parameters_impl(self):
        if self.type not in TYPES:
            self.type = TYPES[0]
        self.w = max(self.w, W_MIN)
        self.space = max(self.space, SPACE_MIN_NM)
        # no more legs than the length allows: each leg keeps the res_poly PCell's minimum length
        self.legs = max(1, min(self.legs, max_legs(self.len, self.w, self.space) or 1))
        try:
            self.leg = round(leg_length(self.len, self.w, self.legs, self.space), 3)
        except ValueError:
            self.leg = 0.0
        self.res_value = RES_GEN * self.len / self.w

    def produce_impl(self):
        leg = round(leg_length(self.len, self.w, self.legs, self.space), 3)   # ValueError: shown on the instance
        lib = pya.Library.library_by_name("skywater130")
        ly, top, _info = draw(lib, self.type, self.w, leg, self.legs, self.space, RING_CLEAR_NM, gr=self.gr)
        t = pya.ICplxTrans(ly.dbu / self.layout.dbu)
        for li in ly.layer_indexes():
            target = self.layout.layer(ly.get_info(li))
            for sh in top.shapes(li).each():
                if sh.is_text() and not self.label_pins:
                    continue
                self.cell.shapes(target).insert(sh, t)
