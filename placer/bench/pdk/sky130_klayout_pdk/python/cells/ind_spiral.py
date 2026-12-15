"""ind_spiral: centre-tapped octagonal spiral inductor (sky130 ships its
inductors as SPICE models only). Geometry in draw_ind_spiral.py, shared with
bench/primitives/gen_inductor.py, which also writes its FastHenry-based
SPICE model."""
import math

import pya

from .draw_ind_spiral import draw


class ind_spiral(pya.PCellDeclarationHelper):
    """Centre-tapped spiral inductor: met5 turns, met4 crossings, met3 centre
    tap; pins a, b (bottom) and ct on met4."""

    def __init__(self):
        super(ind_spiral, self).__init__()
        self.param("turns", self.TypeInt, "Turns", default=3)
        self.param("outer", self.TypeDouble, "Outer size across flats", default=90.0, unit="um")
        self.param("width", self.TypeDouble, "Trace width", default=5.0, unit="um")
        self.param("space", self.TypeDouble, "Trace spacing", default=3.0, unit="um")
        self.param("lead", self.TypeDouble, "Lead length (0: auto)", default=0.0, unit="um")
        self.param("label_pins", self.TypeBoolean, "Label the pins (a, b, ct)", default=True)
        self.param("model", self.TypeString, "SPICE model name", default="", readonly=True)
        self.param("l_est", self.TypeString, "L estimate (Wheeler)", default="", readonly=True)

    def _model(self):
        num = lambda v: f"{v:g}".replace(".", "p")
        return f"ind_t{self.turns}_d{num(self.outer)}_w{num(self.width)}_s{num(self.space)}"

    def coerce_parameters_impl(self):
        self.model = self._model()
        # modified Wheeler (octagonal) for a quick look; FastHenry for the model
        n, d = self.turns, self.outer
        d_in = d - 2 * (n * self.width + (n - 1) * self.space)
        if n >= 1 and d_in > 0:
            d_avg, rho = (d + d_in) / 2, (d - d_in) / (d + d_in)
            l_nh = 2.25 * 4e-7 * math.pi * n * n * d_avg * 1e-6 / (1 + 3.55 * rho) * 1e9
            self.l_est = f"{l_nh:.2f} nH a-b"
        else:
            self.l_est = "doesn't fit"

    def display_text_impl(self):
        return f"ind_spiral({self._model()})"

    def produce_impl(self):
        draw(self.layout, self.cell, self.turns, self.outer, self.width, self.space,
             self.lead if self.lead > 0 else None, self.label_pins)
