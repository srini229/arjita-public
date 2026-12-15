# Copyright 2022 Mabrains LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Modified for Arjita (2026): adds label_pins.

# res Generator for skywater130

from . import klayout_geo as gf
import math

from abc import ABC, abstractmethod

from .pdk import open_component, take_component
from .layers_def import m1_layer, m1_lbl


def _snap10(v):
    """Snap a micron coordinate onto the 10 nm grid (always a legal 5 nm
    manufacturing-grid point, so take_component's scale_and_snap(5) cannot
    nudge a label off its pad)."""
    return round(v * 100.0) / 100.0


# Set from the PCell's own `label_pins` param (see res_poly_klayout_panel.py
# etc.). A caller whose own flow stamps real net-name text onto this same
# m1_lbl layer (signal_flow_placer's xschem_place.py does) needs PLUS/MINUS
# left off: a net-completion router that scans every distinct label on that
# layer as something to connect can't tell "PLUS" meaning this instance's
# own terminal from "PLUS" as a net name, and two different resistor
# instances' same-named terminal labels read as one net to short together
# -- the exact mechanism draw_fet.py's S/D/G/B labels hit for FETs.
_label_pins_enabled = True

# ##############CONSTANT############3


CONTACT_SPACE=0.19
CONTACT_S=0.18
CONTACT_N=10
############################3
class draw_res(ABC):
    """parent abstracted class for the backend of the res
    Args:
        type (str): type of the res
    """

    def __init__(self, type):
        self.type_ = type
        self.c = open_component(self.type_)
        # P3: (x0, y0, x1, y1) of every met1 terminal pad drawn by
        # draw_contact_layer_h, so your_res() can label PLUS / MINUS.
        self._m1_pads = []

    def set_l_w(self, len, wid):
        """set the length and width of the res
        Args:
            len(float):  length of the resistor
            wid(float):  width of the resistor
        """
        self.l_res = len
        self.w_res = wid

    def draw_rect_layer(self, layer_names, l_space, w_space):
        """draw the rect layers of the res
        Args:
            layer_names(list[layers]):
                list of the layer names
            l_space(list[float]):
                [0.5*length of the layers - 0.5*length of the marked layer]
            w_space(list[float]):
                [0.5*width of the layers - 0.5*width of the marked layer]

        """
        for layer_, l, w in zip(layer_names, l_space, w_space):
            self.c.add_ref(
                gf.components.rectangle(
                    size=(self.w_res + 2 * w, self.l_res + 2 * l),
                    layer=layer_,
                    centered=True,
                )
            )

    def draw_frame_layer(self, lay_nm, l_sp, w_sp, thi):
        """draw the frame layers of the res
        Args:
            lay_nm(list[layers]):
                list of the layer names
            l_sp(list[float]):
                [0.5*length of the layers - 0.5*length of the marked layer]
            w_sp(list[float]):
                [0.5*width of the layers - 0.5*width of the marked layer]
            thi(list[float]):
                list of the thickness of the frame

        """
        for layer_, l, w, thick in zip(lay_nm, l_sp, w_sp, thi):
            l_h = thick
            w_h = self.w_res + 2 * w

            l_v = self.l_res + 2 * l - 2 * thick
            w_v = thick

            res1 = self.c.add_ref(
                gf.components.rectangle(
                    size=(w_h, l_h), layer=layer_, centered=True
                )
            )
            res2 = self.c.add_ref(
                gf.components.rectangle(
                    size=(w_h, l_h), layer=layer_, centered=True
                )
            )

            res1.movey(0.5 * l_v + 0.5 * l_h)
            res2.movey(-1 * (0.5 * l_v + 0.5 * l_h))

            res1 = self.c.add_ref(
                gf.components.rectangle(
                    size=(w_v, l_v), layer=layer_, centered=True
                )
            )
            res2 = self.c.add_ref(
                gf.components.rectangle(
                    size=(w_v, l_v), layer=layer_, centered=True
                )
            )

            res1.movex(0.5 * w_h - 0.5 * w_v)
            res2.movex(-1 * (0.5 * w_h - 0.5 * w_v))

    def draw_contact_layer_h(
        self, layer_names, l_space, sizes_w, sizes_l, s_fit_in, s_btw
    ):
        """draw the horizontal contact layers of the res
        Args:
            layer_names(list[layers]):
                list of the layer names
            l_space(list[float]):
                [0.5*length of the layers - 0.5*length of the marked layer]
            sizes_w(list[float]):
                list of contacts width
            sizes_l(list[float]):
                list of contacts length
            s_fit_in(list[float]):
                list of total length to fit contacts in
            s_btw(list[float]):
                list of the spaces btw the contacts

        """
        for layer_, l, size_l, size_w, space_fit, space_btw in zip(
            layer_names, l_space, sizes_l, sizes_w, s_fit_in, s_btw
        ):

            counts = math.floor((space_fit) / (size_w + space_btw))
            if counts < 1:
                counts = 1
            res = gf.components.rectangle(
                size=(size_w, size_l), layer=layer_, centered=True
            )
            res_ar1 = self.c.add_array(
                res,
                rows=1,
                columns=counts,
                spacing=(size_w + space_btw, size_w + space_btw),
            )
            res_ar2 = self.c.add_array(
                res,
                rows=1,
                columns=counts,
                spacing=(size_w + space_btw, size_w + space_btw),
            )

            res_ar1.movey(size_l * 0.5 + l + self.l_res * 0.5)
            res_ar2.movey(-1 * (size_l * 0.5 + l + self.l_res * 0.5))

            res_ar1.movex(-(counts - 1) * (size_w + space_btw) * 0.5)
            res_ar2.movex(-(counts - 1) * (size_w + space_btw) * 0.5)

            if layer_ == m1_layer:
                for ar in (res_ar1, res_ar2):
                    self._m1_pads.append(
                        (ar.xmin, ar.ymin, ar.xmax, ar.ymax)
                    )

    def draw_contact_layer_v(
        self,
        layer_names,
        l_space,
        sizes_w,
        sizes_l,
        space_fit_in,
        spaces_btw=None,
    ):
        """draw the vertical contact layers of the res
        Args:
            layer_names(list[layers]):
                list of the layer names
            l_space(list[float]):
                [0.5*length of the layers - 0.5*length of the marked layer]
            sizes_w(list[float]):
                list of contacts width
            sizes_l(list[float]):
                list of contacts length
            space_fit_in(list[float]):
                list of total length to fit contacts in
            spaces_btw(list[float]):
                list of the spaces btw the contacts
        """
        if spaces_btw is None:
            spaces_btw = sizes_w
        for layer_, l, size_l, size_w, space_fit, space_btw in zip(
            layer_names,
            l_space,
            sizes_l,
            sizes_w,
            space_fit_in,
            spaces_btw,
        ):

            counts = math.floor((space_fit) / (size_w + space_btw))
            res = gf.components.rectangle(
                size=(size_w, size_l), layer=layer_, centered=True
            )
            res_ar1 = self.c.add_array(
                res,
                rows=counts,
                columns=1,
                spacing=(size_l + space_btw, size_l + space_btw),
            )
            res_ar2 = self.c.add_array(
                res,
                rows=counts,
                columns=1,
                spacing=(size_l + space_btw, size_l + space_btw),
            )

            res_ar1.movey(-(counts - 1) * size_l)
            res_ar2.movey(-(counts - 1) * size_l)

            res_ar1.movex(0.5 * self.w_res + l + 0.5 * size_w)
            res_ar2.movex(-(0.5 * self.w_res + l + 0.5 * size_w))

    def draw_2dArr_layer(self, layer_names, mcon_d, l_up=0, l_down=0, n=0):
        """draw the 2d contact layers of the res
        Args:
            layer_names(list[layers]):  list of the layer names
            mcon_d(list[float]):  list of contacts thickness
            l_up(list[float]):  upper contacts array space from marked layer
            l_down(list[float]):  down contacts array space from marked layer
            n(list[float]):  list of the 1 for 2d arr and 0 for 1d arr
        """
        res = gf.components.rectangle(
            size=(mcon_d, mcon_d), layer=layer_names, centered=True
        )

        counts_arr = math.floor(self.w_res / (2*CONTACT_S))
        if counts_arr <= 0:
            counts_arr = 1
        if counts_arr % 2 == 0 and counts_arr > CONTACT_N:
            counts_arr = counts_arr - 1
        res_ar1 = self.c.add_array(
            res,
            rows=6,
            columns=counts_arr + n,
            spacing=(mcon_d + CONTACT_SPACE, mcon_d + CONTACT_SPACE),
        )
        res_ar2 = self.c.add_array(
            res,
            rows=6,
            columns=counts_arr + n,
            spacing=(mcon_d + CONTACT_SPACE, mcon_d + CONTACT_SPACE),
        )

        res_ar1.movey(mcon_d * 0.5 + l_up + (self.l_res) * 0.5)
        res_ar2.movey(-1 * (mcon_d * 0.5 + l_down + (self.l_res) * 0.5))
        if (counts_arr + n) != 1:
            # res_ar1.movex(-1*(mcon_d * 0.5 + 0.5*self.w_res))
            # res_ar2.movex(-1 * (mcon_d * 0.5 +0.5*self.w_res))
            res_ar1.movex(-(counts_arr + n - 1) * CONTACT_S)
            res_ar2.movex(-(counts_arr + n - 1) * CONTACT_S)

    def get_c(self):
        """get component

        Returns:
            c(gf.component): layout creates
        """
        return self.c

    def _label_m1_terminals(self):
        """P3: drop PLUS / MINUS text on m1_lbl at the centre of the two
        met1 terminal pads. PLUS is the lower pad (smaller y); ties break on
        x (smaller x). Deterministic and independent of resistor type."""
        if not _label_pins_enabled:
            return
        pads = sorted(set(self._m1_pads), key=lambda b: (b[1], b[0]))
        if len(pads) < 2:
            return
        for name, b in (("PLUS", pads[0]), ("MINUS", pads[-1])):
            self.c.add_label(
                name,
                position=(_snap10((b[0] + b[2]) / 2.0),
                          _snap10((b[1] + b[3]) / 2.0)),
                layer=m1_lbl,
            )

    @abstractmethod
    def your_res(self, cell):
        """must override in the child class and call super().your_res(cell)"""
        self._label_m1_terminals()
        take_component(self.c, cell)
