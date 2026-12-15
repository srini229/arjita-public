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

########################################################################################################################
# Guard Ring Generator for skywater130
########################################################################################################################

import pya
from .draw_guard_ring import *
from .ring_geom import NSDM, PSDM, TAP_W, outline_ring

min_s = 0.27
min_w = 0.17
min_w_m1 = 0.23
min_s_m1 = 0.38
# polygon mode: the default opening, an L (um), and the ring's width with contacts (ring_geom.TAP_W)
L_OUTLINE = pya.DPolygon([pya.DPoint(0, 0), pya.DPoint(4, 0), pya.DPoint(4, 2), pya.DPoint(2, 2),
                          pya.DPoint(2, 4), pya.DPoint(0, 4)])
min_w_con = TAP_W / 1000.0

class guard_ring_gen(pya.PCellDeclarationHelper):
    """
    Guard Ring Generator for Skywater130
    """

    def __init__(self):
        # Initialize super class.
        super(guard_ring_gen, self).__init__()

        #===================== PARAMETERS DECLARATIONS =====================

        self.param("in_w", self.TypeDouble, "Inner Width", default=min_s, unit="um")
        self.param("in_l", self.TypeDouble, "Inner Length", default=min_s, unit="um")
        self.param("grw", self.TypeDouble, "Guard Ring Width", default=min_w, unit="um")

        
        self.Type_handle  = self.param("con_lev", self.TypeString, "Connection Level")
        self.Type_handle.add_choice("None", "None")
        self.Type_handle.add_choice("li", "li")
        self.Type_handle.add_choice("metal1", "metal1")
        self.Type_handle.default = self.Type_handle.choice_values()[0]
        
        self.Type_handle  = self.param("implant_type", self.TypeString, "Implant Type")
        self.Type_handle.add_choice("None", "None")
        self.Type_handle.add_choice("psdm", "psdm")
        self.Type_handle.add_choice("nsdm", "nsdm")
        self.Type_handle.default = self.Type_handle.choice_values()[0]

        # Polygon mode: the opening is `outline`, a guiding shape edited on the canvas, any
        # rectilinear polygon. In rectangle mode the outline follows in_w x in_l, and dragging it
        # sets them (last_size: the in_w, in_l the outline was last made from).
        h = self.param("ring_shape", self.TypeString, "Shape", default="rectangle")
        h.add_choice("rectangle (Inner Width x Inner Length)", "rectangle")
        h.add_choice("polygon (edit the outline on the canvas)", "polygon")
        self.param("outline", self.TypeShape, "Outline (the ring's opening)", default=L_OUTLINE)
        self.param("last_size", self.TypeString, "", default="", hidden=True)

    def display_text_impl(self):
        # Provide a descriptive text for the cell
        if self.ring_shape == "polygon":
            return f"Guard Ring(polygon, Ring Width = {self.grw})"
        return f"Guard Ring(Ring Width = {self.grw})"

    def callback_impl(self, name):
        states = self._param_states
        if name not in ("", "ring_shape") or states is None:
            return
        rect = states.parameter("ring_shape").value != "polygon"
        for p in ("in_w", "in_l"):
            states.parameter(p).visible = rect
    
    def coerce_parameters_impl(self):
        # We employ coerce_parameters_impl to decide whether the handle or the
        # numeric parameter has changed (by comparing against the effective
        # radius ru) and set ru to the effective radius. We also update the
        # numerical value or the shape, depending on which on has not changed.        
        # w,l must be larger or equal than min. values.
        

        if self.con_lev == "metal1":
            if self.grw < min_w_m1 :
                self.grw = min_w_m1

            if self.in_l < min_s_m1 :
                self.in_l = min_s_m1
        
            if self.in_w < min_s_m1 :
                self.in_w  = min_s_m1
        else : 
            if self.grw < min_w :
                self.grw = min_w

            if self.in_l < min_s :
                self.in_l = min_s
        
            if self.in_w < min_s :
                self.in_w  = min_s
    
        if self.ring_shape == "polygon":
            if self.con_lev != "None" and self.grw < min_w_con:
                self.grw = min_w_con
        else:
            size = f"{self.in_w:.4f},{self.in_l:.4f}"
            box = self.outline.bbox() if self.outline is not None else None
            if size == self.last_size and box is not None and not box.empty():
                # the dialog left the size alone: the outline may have been dragged
                self.in_w, self.in_l = round(box.width(), 3), round(box.height(), 3)
                size = f"{self.in_w:.4f},{self.in_l:.4f}"
            self.outline = pya.DPolygon(pya.DBox(0, 0, self.in_w, self.in_l))
            self.last_size = size

    def can_create_from_shape_impl(self):
        # Implement the "Create PCell from shape" protocol: we can use any shape which
        # has a finite bounding box
        return self.shape.is_box() or self.shape.is_polygon() or self.shape.is_path()

    def parameters_from_shape_impl(self):
        # "Create PCell from shape": the shape is the ring's opening -- a box
        # in rectangle mode, any other shape as the polygon outline
        bb = self.shape.dbbox()
        if self.shape.is_box():
            self.ring_shape = "rectangle"
            self.in_w, self.in_l = bb.width(), bb.height()
            self.outline = pya.DPolygon(pya.DBox(0, 0, bb.width(), bb.height()))
        else:
            poly = self.shape.dpath.polygon() if self.shape.is_path() else self.shape.dpolygon
            self.ring_shape = "polygon"
            self.outline = poly.moved(-bb.left, -bb.bottom)

    def transformation_from_shape_impl(self):
        # the opening's lower left: both modes draw it from (0, 0)
        return pya.Trans(self.shape.bbox().p1)

    def produce_impl(self):
        if self.ring_shape == "polygon":
            return self.produce_polygon()
        draw_gr(cell=self.cell, in_l=self.in_l, in_w=self.in_w , grw= self.grw , con_lev=self.con_lev, implant_type=self.implant_type)

    def produce_polygon(self):
        o = self.outline
        poly = pya.DPolygon(o) if isinstance(o, pya.DBox) else o.polygon() if isinstance(o, pya.DPath) else o
        # to nm on the 5 nm grid (ring_geom works in nm)
        pts = [pya.Point(int(round(p.x * 200)) * 5, int(round(p.y * 200)) * 5) for p in poly.each_point_hull()]
        inner = pya.Polygon(pts)
        if inner.area() == 0 or not inner.is_rectilinear():
            raise ValueError("guard ring outline: needs a rectilinear (Manhattan) polygon")
        implant = {"psdm": PSDM, "nsdm": NSDM}.get(self.implant_type)
        shapes = outline_ring(pya.Region(inner), int(round(self.grw * 1000)), self.con_lev, implant)
        t = pya.ICplxTrans(0.001 / self.layout.dbu)
        for (layer, datatype), reg in shapes.items():
            self.cell.shapes(self.layout.layer(layer, datatype)).insert(reg, t)

