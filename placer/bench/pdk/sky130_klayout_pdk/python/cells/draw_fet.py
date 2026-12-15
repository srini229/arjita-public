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
# Modified for Arjita (2026): adds route_to_m1 and label_pins.

########################################################################################################################
## Mosfets Pcells Generators for Klayout of skywater130
########################################################################################################################

import sys
from math import ceil, floor
from re import L
import numpy as np

from . import klayout_geo as gf
from .layers_def import Float2, LayerSpec
from .via_generator import *
from .layers_def import *
from .pdk import open_component, take_component

# Set at the top of draw_pfet()/draw_nfet() from their `label_pins` argument.
# A caller whose own flow stamps real net-name text onto the same m1_lbl
# layer (signal_flow_placer's xschem_place.py does) needs these formal pin
# names (S, D, G, B, ...) left off: a net-completion router that scans every
# distinct label on that layer as something to connect can't tell "S" meaning
# this instance's source terminal from "S" as a net name, and two different
# instances' same-named terminal labels read as one net to short together.
_label_pins_enabled = True


def _maybe_add_label(comp, name, position, layer):
    """add_label(name, position, layer=layer), skipped when the caller asked
    for no formal pin-name labels (see `_label_pins_enabled` above)."""
    if _label_pins_enabled:
        comp.add_label(name, position=position, layer=layer)

########################################################################################################################
## P2 -- labelled met1 pins for the plain (non-interdigitated) FET path
########################################################################################################################
#
# The plain path brings the device terminals only as far as li1 and labels
# nothing, so a downstream LEF extractor -- which matches a text label to the
# metal shape enclosing it -- has no pins to work with. The helpers below draw
# one labelled met1 bar per terminal (S, D, G, B), each strapped down to the
# li1 underneath it with an mcon array. li1 -> met1 is `mcon` (67/44); the
# `interdig` branch further down uses `via1` because it connects met1 -> met2.
#
# sky130 rules that fix the numbers below (all of them enforced by the
# vendored drc/sky130B.lydrc deck, which bench/tests runs on the result):
#   m1.1  min met1 width                             0.14
#   m1.2  min met1 spacing                           0.14
#   m1.4  min met1 enclosure of mcon                 0.03
#   m1.5  min met1 enclosure of mcon, 2 opposite edges 0.06
#   m1.6  min met1 area                              0.083
#   ct.1 / ct.2 / ct.4  mcon is 0.17 square, 0.19 apart, covered by li1

_M1_MIN_AREA = 0.083
_MCON_SIZE = (0.17, 0.17)
_MCON_SPACING = (0.19, 0.19)
_M1_MCON_ENC_Y = 0.03   # m1.4, applied across the short dimension of a pin bar
_M1_MCON_ENC_X = 0.06   # m1.5, the opposite-edge pair runs along the bar
_PIN_BAR_H = _MCON_SIZE[1] + 2 * _M1_MCON_ENC_Y     # 0.23
_PIN_SPACING = 0.15     # m1.2 plus 0.01 of margin for the final 5nm snap
_WIDE_PIN_SPACING = 0.3 # m1.3ab margin (0.28um min once a merged S/D window
                        # is itself >=3um tall -- KLayout's sky130B.lydrc
                        # classifies such a bar "huge_m1" and demands 0.28um
                        # spacing, not m1.2's 0.14um) plus 0.02 for the final
                        # 5nm snap. Only kicks in for w large enough that the
                        # interleaved-branch window height reaches 3um (see
                        # _add_fet_m1_pins) -- narrow devices keep the tighter
                        # _PIN_SPACING so their S/D windows still fit the li1
                        # band (this bit a wide multi-finger opamp/LDO FET;
                        # see sub-project B slice 2 Task 7).
_PIN_MIN_AREA = 0.089   # m1.6 plus margin


def _nm(v):
    """um -> integer nanometres."""
    return int(round(v * 1000.0))


def _floor10(v):
    """Snap down onto the 10nm grid (always a legal 5nm manufacturing grid
    point, and a legal `rectangle` size, whatever rounding produced `v`)."""
    return (_nm(v) // 10) * 10 / 1000.0


def _ceil10(v):
    return (-((-_nm(v)) // 10)) * 10 / 1000.0


def _grow_to_min_area(x0, y0, x1, y1, grow="sym", area_h=None):
    """Widen a pin bar in x until it clears m1.6. `grow` picks the direction:
    "sym" spreads both ways, "left"/"right" push outwards only -- used when a
    second pin bar shares the same y band and the gap must be preserved.

    `area_h`, when given, is used in place of the real bar height (y1-y0) for
    the area check -- so a bar drawn tall to strap a whole li1 column still
    gets the same horizontal top-up a short bar would have needed. Several
    downstream consumers size their own geometry off of an S/D pad's x-extent
    (see _klayout_group.py's GEOMETRY NOTE), and covering the li1 column in y
    should not shrink that x-extent out from under them."""
    h = area_h if area_h is not None else y1 - y0
    if (x1 - x0) * h >= _PIN_MIN_AREA:
        return x0, x1
    extra = _ceil10(_PIN_MIN_AREA / h) - (x1 - x0)
    if grow == "left":
        return _floor10(x0 - extra), x1
    if grow == "right":
        return x0, _ceil10(x1 + extra)
    half = _ceil10(extra / 2.0)
    return _floor10(x0 - half), _ceil10(x1 + half)


def _pin_warn(msg):
    """A skipped pin ships a device with a missing terminal, so say so out loud.
    KLayout swallows exceptions raised inside PCell produce(), so a warning on
    stderr is the only signal a caller can actually see."""
    print(f"[route_to_m1] {msg}", file=sys.stderr)


def _m1_pin(comp, name, x0, y0, x1, y1, mcon_windows):
    """Draw one labelled met1 pin bar plus the mcon arrays strapping it to the
    li1 underneath. Every entry of `mcon_windows` is an (x0, y0, x1, y1) box
    that must sit inside a li1 shape; via_generator centres an mcon in it."""
    bar = comp.add_ref(gf.components.rectangle(size=(x1 - x0, y1 - y0), layer=m1_layer))
    bar.move((x0, y0))
    for mx0, my0, mx1, my1 in mcon_windows:
        comp.add_ref(via_generator(
            x_range=(mx0, mx1), y_range=(my0, my1), via_layer=mcon_layer,
            via_size=_MCON_SIZE, via_spacing=_MCON_SPACING,
            via_enclosure=(_M1_MCON_ENC_Y, _M1_MCON_ENC_Y)))
    _maybe_add_label(comp, name, ((x0 + x1) / 2.0, (y0 + y1) / 2.0), m1_lbl)
    return bar


def _poly_con_li_box(pc_x, pc_h):
    """The li1 rectangle that via_stack() draws over a poly contact, in the
    local frame of the `c_pc` component. The poly contact is built with
    li_enc_dir="H", so its li1 overhangs the licon by 0.08 in x and not at all
    in y."""
    g = via_generator(x_range=(0.0, pc_x), y_range=(0.0, pc_h),
                      via_size=(0.17, 0.17), via_enclosure=(0.05, 0.08),
                      via_layer=licon_layer, via_spacing=(0.19, 0.19))
    return (g.xmin - 0.08, g.ymin, g.xmax + 0.08, g.ymax)


def _add_fet_m1_pins(c_inst, device, l, w, nf, sd_l, inter_sd_l, sd_con, inter_sd_con, pc_li,
                     gate_con_pos=""):
    """Add the S, D and G met1 pins. Everything lands on `c_inst`, so this has
    to run *before* c_inst is copied into the output component (klayout_geo's
    add_ref copies shapes eagerly -- a later addition would silently vanish).

    Returns False when the S/D pins were skipped because they do not fit; see
    the comment on the interleaved branch below."""
    ex, ey = _M1_MCON_ENC_X, _M1_MCON_ENC_Y

    # The li1 straps over the diffusion columns. via_stack draws licon + one
    # li1 rectangle that is exactly the licon column in x and 0.08 taller top
    # and bottom, so the component bbox *is* the li1 strap.
    lx0, ly0, lx1, ly1 = sd_con.xmin, sd_con.ymin, sd_con.xmax, sd_con.ymax
    outer_pitch = sd_l + nf * l + (nf - 1) * inter_sd_l
    cols = [(lx0, lx1)]
    if inter_sd_con is not None:
        ix0, ix1 = inter_sd_con.xmin, inter_sd_con.xmax
        for i in range(nf - 1):
            off = i * (l + inter_sd_l)
            cols.append((ix0 + off, ix1 + off))
    cols.append((lx0 + outer_pitch, lx1 + outer_pitch))

    # Folded device: source and drain alternate across the diffusion columns.
    # With no contacts between the fingers there are only the two outer
    # columns and the device is a plain series stack -- same parity split.
    s_cols, d_cols = cols[0::2], cols[1::2]
    band = ly1 - ly0
    placed_sd = True

    if len(cols) > 2:
        # The S and D columns interleave in x, so the two bars have to be
        # stacked in y within the li1 band. That needs room for two mcon rows
        # plus their met1 enclosure plus m1.2 spacing. A narrow device (one
        # licon row, i.e. w below ~0.72) cannot do it on met1 alone -- that is
        # exactly why the interdig branch escapes to met2 -- so rather than
        # ship shorted or half-connected pins, draw none.
        if _nm(band) < _nm(2 * _PIN_BAR_H + _PIN_SPACING):
            # Too narrow for two met1 rows: strap S and D on met2 instead.
            _narrow_sd_pins(c_inst, s_cols, d_cols, ly0, ly1)
            return _add_gate_m1_pin(c_inst, device, w, l, nf, pc_li, gate_con_pos, placed_sd)
        else:
            # Grow each net's window to use all of the li1 height that isn't
            # needed for the mandatory m1.2 gap to the other net -- the pad
            # straps as much of the li1 column as it can, not just the one
            # mcon row that fits in the minimum-legal band.
            half = _floor10((band - _PIN_SPACING) / 2.0)
            # A wide-enough device (w roughly >=6.15) makes each window
            # itself >=3um tall; sky130B.lydrc's m1.3ab then classifies the
            # merged S/D bar "huge_m1" and requires 0.28um separation, not
            # m1.2's 0.14um. Recompute with the wider gap in that case --
            # narrow devices (the common case) are untouched and keep using
            # every bit of li1 height _PIN_SPACING allows.
            if half >= 3.0:
                half = _floor10((band - _WIDE_PIN_SPACING) / 2.0)
            s_win = (ly0, ly0 + half)
            d_win = (ly1 - half, ly1)
            s_grow = d_grow = "sym"
    else:
        # Two columns only: S and D are disjoint in x, so each bar can cover
        # the FULL li1 strap height -- no risk of shorting the other net, and
        # via_generator tiles as many mcon rows into it as legally fit.
        s_win = d_win = (ly0, ly1)
        s_grow, d_grow = "left", "right"

    if placed_sd:
        for name, cs, win, grow in (("S", s_cols, s_win, s_grow),
                                    ("D", d_cols, d_win, d_grow)):
            y0, y1 = win
            x0 = _floor10(min(c[0] for c in cs) - ex)
            x1 = _ceil10(max(c[1] for c in cs) + ex)
            x0, x1 = _grow_to_min_area(x0, y0, x1, y1, grow, area_h=_PIN_BAR_H)
            _m1_pin(c_inst, name, x0, y0, x1, y1,
                    [(c[0], y0, c[1], y1) for c in cs])

    return _add_gate_m1_pin(c_inst, device, w, l, nf, pc_li, gate_con_pos, placed_sd)


# via1 (68/44) and its enclosures: via 0.15 square; met1 and met2 each enclose
# it by 0.055, and by 0.085 on one opposite-edge pair (via.4a/5a, m2.4/5).
_VIA1 = 0.15
_VIA1_ENC = 0.055
_VIA1_ENC_OPP = 0.085
_M2_SPACING = 0.15      # m2.2 (0.14) plus margin for the 5nm snap
_M2_BAR_H = 0.20        # >= m2.1 width 0.14, and m2.6 area over any S/D span


def _snap5(v):
    """Nearest 5nm manufacturing-grid point (um)."""
    return round(_nm(v) / 5.0) * 5 / 1000.0


def _box(comp, layer, x0, y0, x1, y1):
    r = comp.add_ref(gf.components.rectangle(size=(x1 - x0, y1 - y0), layer=layer))
    r.move((x0, y0))
    return r


def _narrow_sd_pins(c_inst, s_cols, d_cols, ly0, ly1):
    """S and D pins for interleaved fingers too narrow for two met1 rows
    (w below ~0.72 at nf>1), keeping every finger.

    Every S/D column gets one mcon + met1 pad + via1, all in a single row at
    the middle of the li1 band. On met2, S columns hang a stub DOWN to an S
    bar below that row and D columns a stub UP to a D bar above it: the S bar
    passes under the D columns' pads but never touches their metal (they
    have no downward stub), and likewise for D. The labelled pins stay on
    met1 (the first S pad, the first D pad), so pin extraction, labels and
    routing see the same kind of terminal as the wide-device path; the met2
    bars inside the cell just tie the columns together."""
    yc = _snap5((ly0 + ly1) / 2.0)
    pad_h = max(_MCON_SIZE[1] / 2 + _M1_MCON_ENC_Y, _VIA1 / 2 + _VIA1_ENC_OPP)  # 0.16
    m2_half_w = _VIA1 / 2 + _VIA1_ENC                                           # 0.13
    bar_off = pad_h + _M2_SPACING                         # pad edge -> bar edge
    for name, cols, sign in (("S", s_cols, -1), ("D", d_cols, +1)):
        xs = [_snap5((c0 + c1) / 2.0) for c0, c1 in cols]
        for cx in xs:
            # met1 pad over mcon + via1
            _box(c_inst, m1_layer, _floor10(cx - _MCON_SIZE[0] / 2 - _M1_MCON_ENC_X), yc - pad_h,
                 _ceil10(cx + _MCON_SIZE[0] / 2 + _M1_MCON_ENC_X), yc + pad_h)
            _box(c_inst, mcon_layer, cx - _MCON_SIZE[0] / 2, yc - _MCON_SIZE[1] / 2,
                 cx + _MCON_SIZE[0] / 2, yc + _MCON_SIZE[1] / 2)
            _box(c_inst, via1_layer, cx - _VIA1 / 2, yc - _VIA1 / 2, cx + _VIA1 / 2, yc + _VIA1 / 2)
            # met2: pad + stub out to this net's bar, one rectangle
            if sign < 0:
                _box(c_inst, m2_layer, cx - m2_half_w, yc - bar_off - _M2_BAR_H, cx + m2_half_w, yc + pad_h)
            else:
                _box(c_inst, m2_layer, cx - m2_half_w, yc - pad_h, cx + m2_half_w, yc + bar_off + _M2_BAR_H)
        if sign < 0:
            by0, by1 = yc - bar_off - _M2_BAR_H, yc - bar_off
        else:
            by0, by1 = yc + bar_off, yc + bar_off + _M2_BAR_H
        _box(c_inst, m2_layer, xs[0] - m2_half_w, by0, xs[-1] + m2_half_w, by1)
        _maybe_add_label(c_inst, name, (xs[0], yc), m1_lbl)
        # The bar is part of the pin too: the met1 pad sits between the other
        # net's pads and under this net's own met2, so a router reaching the
        # pin only through the pad finds no way in.
        _maybe_add_label(c_inst, name, (_snap5((xs[0] + xs[-1]) / 2.0), _snap5((by0 + by1) / 2.0)), m2_lbl)


def _add_gate_m1_pin(c_inst, device, w, l, nf, pc_li, gate_con_pos, placed_sd):
    # Gate: one bar per row of poly contacts. Contacts that share a y merge
    # into a single bar; rows at different y (gate_con_pos "alternating",
    # "top" or "bottom" with tight finger pitch) stay separate shapes, each
    # labelled G -- connecting them would need a second metal layer.
    ex, ey = _M1_MCON_ENC_X, _M1_MCON_ENC_Y
    rows = {}
    for gx0, gy0, gx1, gy1 in pc_li:
        rows.setdefault((gy0, gy1), []).append((gx0, gx1))
    if nf > 1 and len(rows) > 1:
        _pin_warn(f"{device} nf={nf} gate_con_pos={gate_con_pos}: G split into "
                  f"{len(rows)} bars -- gate is {len(rows)} electrically-distinct "
                  f"nets, not one; all are labelled G and half the fingers float. "
                  f"Use gate_con_pos=top/bottom + inter_sd_l>=0.49 for a single "
                  f"merged G bar.")
    for (gy0, gy1), xs in sorted(rows.items()):
        y0, y1 = _floor10(gy0 - ey), _ceil10(gy1 + ey)
        x0 = _floor10(min(a for a, _b in xs) - ex)
        x1 = _ceil10(max(b for _a, b in xs) + ex)
        x0, x1 = _grow_to_min_area(x0, y0, x1, y1)
        _m1_pin(c_inst, "G", x0, y0, x1, y1, [(a, gy0, b, gy1) for a, b in xs])

    if not pc_li:
        _pin_warn(f"{device} w={w} l={l} nf={nf}: G pin SKIPPED -- gate_con_pos "
                  f"draws no poly contact, so there is no gate terminal to tap. "
                  f"Set gate_con_pos to top/bottom/alternating.")

    return placed_sd


def _add_bulk_m1_pin(c, device, grw, rect_bulk_in, rect_bulk_out):
    """B pin: a met1 pad on the bottom arm of the guard ring, strapped to the
    ring's li1 with an mcon. Goes on `c` (not `c_inst`) because the ring is
    drawn there. Uses rect_bulk_in/out explicitly: the ring li1 is a boolean
    A-B result whose bbox is the *outer* rectangle, so its centre is the hole."""
    ey = _M1_MCON_ENC_Y
    ry0, ry1 = rect_bulk_out.ymin, rect_bulk_in.ymin        # the ring's bottom arm
    # nm ints: grw == 0.17 exactly is legal, but the float subtraction of two
    # coordinates lands a hair under it.
    if _nm(ry1) - _nm(ry0) < _nm(_MCON_SIZE[1]):
        _pin_warn(f"{device} grw={grw}: B pin SKIPPED -- the guard ring arm is "
                  f"only {(_nm(ry1)-_nm(ry0))/1000.0:.3f}um wide, thinner than an "
                  f"mcon. Use grw>={_MCON_SIZE[1]}.")
        return False                                        # ring too thin to tap
    cx = (rect_bulk_out.xmin + rect_bulk_out.xmax) / 2.0
    y0, y1 = _floor10(ry0 - ey), _ceil10(ry1 + ey)
    x0, x1 = _floor10(cx - 0.2), _ceil10(cx + 0.2)
    x0, x1 = _grow_to_min_area(x0, y0, x1, y1)
    _m1_pin(c, "B", x0, y0, x1, y1, [(x0 + 0.05, ry0, x1 - 0.05, ry1)])
    return True


#@gf.cell
def draw_pfet(
    cell ,
    l : float = 0.15,
    w : float = 0.42,
    sd_con_col : int = 1,
    inter_sd_l : float = 0.5,#0.21 ,
    nf : int = 5,
    grw : float = 0.17 ,
    type = "sky130_fd_pr__pfet_01v8",
    bulk = "None",
    con_bet_fin : int = 1,
    gate_con_pos = "none",
    interdig : int = 1,
    patt = "",
    route_to_m1 = True,
    label_pins = True,
    #n = 1


)   -> gf.Component:

    '''
    Return pfet

    Args:
        cell : kdb.Cell cell to place layout into
        l : Float of gate length
        w : Float of gate width
        sd_con_col : integer of number of contacts columns contained in source and drain area
        inter_sd_l : Float of source and drain diffusion length between fingers
        nf : integer of number of fingers
        M : integer of number of multipliers
        grw : guard ring width when enabled
        type : string of the device type
        bulk : String of bulk connection type (None, Bulk Tie, Guard Ring)
        con_bet_fin : boolean of having contacts for diffusion between fingers
        gate_con_pos : string of choosing the gate contact position (bottom, top, alternating, none )
        route_to_m1 : boolean, bring S/D/G/B up to met1 and label them (P2)
        label_pins : boolean, stamp the formal pin name (S/D/G/B, ...) onto
            each met1 pin route_to_m1 draws. A caller that stamps its own
            net-name text onto the same met1 label layer (e.g. a placer that
            labels pins with the real net they belong to) should pass False,
            since a net-completion router scanning that layer can't tell a
            formal pin name from a net name and would otherwise short two
            instances' same-named terminal (e.g. two different "S" pins) into
            one net.


    '''

    global _label_pins_enabled
    _label_pins_enabled = label_pins

    # used layers and dimensions

    end_cap: float = 0.2 # may be increases to solve the met1 drc prob
    diff_tap_spacing : float = 0.32
    poly_tap_spacing : float = 0.27

    diff_psdm_enc : float = 0.125
    tap_nsdm_enc : float = 0.125
    
    nwell_enclosing : float = 0.19

    if type == "sky130_fd_pr__pfet_g5v0d10v5" :
        nwell_enclosing = 0.34

    
    gate_npc_ext = 0.11
    npc_spacing = 0.27 
    
 
    gate_lvt_enc : float = 0.18
    
    gate_hvt_enc : float = 0.18

    licon_size = (0.17,0.17)
    licon_spacing = (0.19,0.19)
    licon_dt_enc = (0.04,0.06)

    licon_t_enc = 0.12

    licon_p_enc = (0.05,0.08)


    #m1_m1lic_sp = 0.28+ mcon_enc[0] - end_cap 
 
    sd_l_con = ((sd_con_col)*licon_size[0]) + ((sd_con_col-1)*licon_spacing[0]) + 2*licon_dt_enc[0]
    sd_l = sd_l_con + 0.05
    


    # gds components to store a single instance and the generated device 
    c = open_component("sky_pfet_dev")

    c_inst = gf.Component("dev_temp")

    
    
    # generating sd diffusion 

    if interdig == 1 and nf >1 and nf != len(patt) and patt !="":
        nf = len(patt)
    
    l_d = sd_l + nf*l + (nf-1)*inter_sd_l +  sd_l #  diffution total length 
    rect_d = gf.components.rectangle(size = (l_d,w), layer= diff_layer)  
    sd_diff = c_inst.add_ref(rect_d)


    # generatin sd contacts 

    sd_con = via_stack(x_range = (0,sd_l),y_range=(0,w),base_layer=diff_layer,metal_level=0)
    c_inst.add_array(component=sd_con,columns=2,rows=1,spacing=(sd_l+ nf*l + (nf-1)*inter_sd_l,0))

    inter_sd_con = None
    if con_bet_fin == 1 and nf>1:
        inter_sd_con = via_stack(x_range = (sd_l + l,sd_l + l+ inter_sd_l),y_range=(0,w),base_layer=diff_layer,metal_level=0)
        c_inst.add_array(component=inter_sd_con,columns=nf-1,rows=1,spacing=(l+inter_sd_l,0))



    # generating poly 

    if (l <= licon_size[0] +2*licon_p_enc[0]) :
        pc_x = licon_p_enc[0] +licon_size[0] + licon_p_enc[0]
        
    else :
        pc_x = l 
    
    pc_size = (pc_x, licon_p_enc[1] +licon_size[1] + licon_p_enc[1])

    c_pc  = gf.Component("poly con")

    rect_pc = c_pc.add_ref(gf.components.rectangle(size=pc_size,layer=poly_layer))


    poly_con = via_stack(x_range=(rect_pc.xmin, rect_pc.xmax),y_range=(rect_pc.ymin, rect_pc.ymax),base_layer=poly_layer,metal_level=0,li_enc_dir="H")
    c_pc.add_ref(poly_con)

    # P2: absolute (x0, y0, x1, y1) of every poly-contact li1 rectangle, for
    # the met1 gate pin. Stays empty when no poly contact is drawn at all.
    pc_li = []

    if nf == 1 :
        poly = c_inst.add_ref(gf.components.rectangle(size=(l,w+2*end_cap),layer=poly_layer))
        poly.move((sd_l,-end_cap))

        if gate_con_pos == "bottom":
            mv = 0
            nr = 1
        elif gate_con_pos == "top" :
            mv = pc_size[1]+ w + 2*end_cap
            nr = 1
        else :
            mv = 0
            nr = 2

        if gate_con_pos != "none":
            pc = c_inst.add_array(component=c_pc,rows=nr,columns=1, spacing=(0,pc_size[1]+w+2*end_cap))
            pc.move((sd_l- ((pc_x - l)/2), -pc_size[1] - end_cap + mv))

            _px0, _py0, _px1, _py1 = _poly_con_li_box(pc_x, pc_size[1])
            _ox = sd_l - ((pc_x - l)/2)
            _oy = -pc_size[1] - end_cap + mv
            for _r in range(nr):
                _dy = _r*(pc_size[1] + w + 2*end_cap)
                pc_li.append((_px0+_ox, _py0+_oy+_dy, _px1+_ox, _py1+_oy+_dy))


    else :

        w_p1 = end_cap + w + end_cap  # poly total width

        if inter_sd_l < (npc_spacing + 2*gate_npc_ext) :

            if gate_con_pos == "alternating":
                w_p1 += 0.2
                w_p2 = w_p1
                e_c = 0.2
            elif gate_con_pos != "none":
                w_p2 = w_p1 + licon_p_enc[1] +licon_size[1] + licon_p_enc[1] + npc_spacing + 0.1 
                e_c = 0
            elif gate_con_pos == "none":
                w_p2 = w_p1
                e_c = 0

            if gate_con_pos == "bottom" :
                p_mv = -end_cap - (w_p2-w_p1)
            else : 
                p_mv = -end_cap

        else : 
            w_p2 = w_p1
            p_mv = -end_cap
            e_c = 0
    
        rect_p1 = gf.components.rectangle(size = (l,w_p1), layer= poly_layer)
        rect_p2 = gf.components.rectangle(size = (l,w_p2), layer= poly_layer)
        poly1 = c_inst.add_array(rect_p1, rows= 1 , columns= ceil(nf/2) , spacing= [2*(inter_sd_l+l), 0 ])
        poly1.move((sd_l,-end_cap - e_c))


        poly2 = c_inst.add_array(rect_p2, rows= 1 , columns= floor(nf/2) , spacing= [2*(inter_sd_l+l), 0 ])
        poly2.move((sd_l+l+inter_sd_l,p_mv))


        #generating poly contacts setups

        if gate_con_pos == "bottom":
            mv_1 = 0
            mv_2 = - (w_p2-w_p1)
        elif gate_con_pos == "top" :
            mv_1 = pc_size[1]+ w_p1
            mv_2 = pc_size[1]+ w_p2
        else :
            mv_1 = -e_c
            mv_2 = pc_size[1]+ w_p2
    
        
        if gate_con_pos != "none":
            nc1 = ceil(nf/2)
            nc2 = floor(nf/2)
    
            pc_spacing = 2*(inter_sd_l + l)

            # generating poly contacts 
    
            pc1 = c_inst.add_array(component=c_pc,rows=1,columns=nc1,spacing=(pc_spacing,0))
            pc1.move((sd_l- ((pc_x - l)/2), -pc_size[1] - end_cap + mv_1))
            
            pc2 = c_inst.add_array(component=c_pc,rows=1,columns=nc2,spacing=(pc_spacing,0))
            pc2.move((sd_l- ((pc_x - l)/2) + (inter_sd_l + l), -pc_size[1] - end_cap + mv_2))

            _px0, _py0, _px1, _py1 = _poly_con_li_box(pc_x, pc_size[1])
            _ox = sd_l - ((pc_x - l)/2)
            for _j in range(nc1):
                _dx, _oy = _j*pc_spacing, -pc_size[1] - end_cap + mv_1
                pc_li.append((_px0+_ox+_dx, _py0+_oy, _px1+_ox+_dx, _py1+_oy))
            for _j in range(nc2):
                _dx, _oy = (inter_sd_l + l) + _j*pc_spacing, -pc_size[1] - end_cap + mv_2
                pc_li.append((_px0+_ox+_dx, _py0+_oy, _px1+_ox+_dx, _py1+_oy))


        if interdig == 1 :
            if nf == len(patt) :
                pat = list(patt)
                nt = [] # list to store the symbols of transistors and thier number nt(number of transistors)
                [nt.append(x) for x in pat if x not in nt]
                nl = len(nt)

                m2_spacing = 0.14
                via1_size = (0.15,0.15)
                via1_enc = (0.085,0.055)
                via1_spacing = (0.17,0.17)
                via2_size = (0.2,0.2)
                via2_enc = (0.085,0.065)
                via2_spacing = (0.2,0.2)

                m2_y = via1_size[1]+2*via1_enc[1]
                m2 = gf.components.rectangle(size=(sd_diff.xmax - sd_diff.xmin, m2_y),layer=m2_layer)

                if gate_con_pos == "alternating":
                    pat_o = []
                    pat_e = []

                    for i in range(int(nf)):
                        if i%2 == 0 :
                            pat_e.append(pat[i])
                        else :
                            pat_o.append(pat[i])
                    
                    nt_o = []
                    [nt_o.append(x) for x in pat_o if x not in nt_o]

                    nt_e = []
                    [nt_e.append(x) for x in pat_e if x not in nt_e]

                    nl_b = len(nt_e)
                    nl_u = len(nt_o)
                    
                    m2_y = via2_size[1]+2*via2_enc[1]
                    m2 = gf.components.rectangle(size=(sd_diff.xmax - sd_diff.xmin, m2_y),layer=m2_layer)

                    m2_arrb = c_inst.add_array(component=m2, columns=1, rows=nl_b,spacing= (0, -m2_y - m2_spacing))
                    m2_arrb.movey(pc1.ymin - m2_spacing - m2_y)

                    m2_arru =  c_inst.add_array(component=m2, columns=1, rows=nl_u,spacing= (0, m2_y + m2_spacing))
                    m2_arru.movey(pc2.ymax + m2_spacing)


                    for i in range(nl_u):
                        for j in range(floor(nf/2)):
                            if pat_o[j] == nt_o[i]:
                                m1 = c_inst.add_ref(gf.components.rectangle(
                                    size=(poly_con.xmax - poly_con.xmin , ((pc2.ymax + (i+1)*(m2_spacing+ m2_y)) - pc2.ymin )),layer=m1_layer))
                                m1.move(((sd_l- ((poly_con.xmax - poly_con.xmin - l)/2) + (2*j +1)*(l+inter_sd_l))
                                , (pc2.ymin+0.06)))
                                via1_dr = via_generator(x_range=(m1.xmin,m1.xmax),y_range=(m2_arru.ymin + i*(m2_y+m2_spacing),m2_arru.ymin + i*(m2_y+m2_spacing)+m2_y)
                                , via_enclosure=via1_enc,via_layer=via1_layer,via_size=via1_size,via_spacing=via1_spacing)
                                via1 = c_inst.add_ref(via1_dr)
                                _maybe_add_label(c_inst, f'{pat_o[j]}', ((via1.xmax+via1.xmin)/2, (via1.ymax+via1.ymin)/2), m1_lbl)
                                #c_inst.add_label(f'G_{pat_o[j]}{n}',position=((via1.xmax+via1.xmin)/2, (pc2.ymin + pc2.ymax)/2),layer=m1_lbl)

                                
                    
                    for i in range(nl_b):
                        for j in range(ceil(nf/2)):
                            if pat_e[j] == nt_e[i]:
                                
                                m1 = c_inst.add_ref(gf.components.rectangle(
                                    size=(poly_con.xmax - poly_con.xmin , ((pc1.ymax + (i+1)*(m2_spacing+ m2_y)) -pc1.ymin )),layer=m1_layer))
                                m1.move(((sd_l- ((poly_con.xmax - poly_con.xmin - l)/2) + (2*j)*(l+inter_sd_l)), -(m1.ymax - m1.ymin) + (pc1.ymax-0.06)))
                                via1_dr = via_generator(x_range=(m1.xmin,m1.xmax),y_range=(m2_arrb.ymax - i*(m2_spacing+m2_y) - m2_y,m2_arrb.ymax - i*(m2_spacing+m2_y))
                                , via_enclosure=via1_enc,via_layer=via1_layer,via_size=via1_size,via_spacing=via1_spacing)
                                via1 = c_inst.add_ref(via1_dr)
                                _maybe_add_label(c_inst, f'{pat_e[j]}', ((via1.xmax+via1.xmin)/2, (via1.ymax+via1.ymin)/2), m1_lbl)
                                #c_inst.add_label(f'G_{pat_e[j]}{n}',position=((via1.xmax+via1.xmin)/2, (pc1.ymin + pc1.ymax)/2),layer=m1_lbl)
                                
                    
                    m3_x = via2_size[0] + 2*via2_enc[0]
                    m3_spacing = 0.3
                    
                    for i in range(nl_b):
                        for j in range(nl_u):
                            if nt_e[i] == nt_o[j]:
                                
                                # P4: gf Component has no .move(); build the ref, then move it.
                                m2_join_b = c_inst.add_ref(gf.components.rectangle(size=(m2_y+ (i+1)*(m3_spacing+m3_x),m2_y),layer=m2_layer))
                                m2_join_b.move((m2_arrb.xmin -(m2_y + (i+1)*(m3_spacing+m3_x)),m2_arrb.ymax - i*(m2_spacing+m2_y) - m2_y))
                                m2_join_u = c_inst.add_ref(gf.components.rectangle(size=(m2_y+ (i+1)*(m3_spacing+m3_x),m2_y),layer=m2_layer))
                                m2_join_u.move((m2_arru.xmin -( m2_y + (i+1)*(m3_spacing+m3_x) ),m2_arru.ymin + j*(m2_spacing+m2_y)))
                                m3 = c_inst.add_ref(gf.components.rectangle(size=(m3_x, m2_join_u.ymax - m2_join_b.ymin),layer=m1_layer))
                                m3.move((m2_join_b.xmin,m2_join_b.ymin))
                                via2_dr = via_generator(x_range=(m3.xmin,m3.xmax),y_range=(m2_join_b.ymin,m2_join_b.ymax),via_enclosure=via1_enc,via_size=via1_size
                                ,via_layer=via1_layer,via_spacing=via1_spacing)
                                via2 = c_inst.add_array(component=via2_dr,columns=1,rows=2,spacing=(0,m2_join_u.ymin-m2_join_b.ymin))
                                

                
                elif gate_con_pos == "top" :
                    
                    m2_arr = c_inst.add_array(component=m2, columns=1, rows=nl , spacing=(0,m2.ymax-m2.ymin + m2_spacing))
                    m2_arr.movey(pc2.ymax + m2_spacing)
                    
                    for i in range(nl):
                        for j in range(int(nf)):
                            if pat[j] == nt[i]:
                                m1 = c_inst.add_ref(gf.components.rectangle(
                                    size=(poly_con.xmax - poly_con.xmin , ((pc2.ymax + (i+1)*(m2_spacing+ m2_y)) - ((1-j%2)*pc1.ymin) - (j%2)*pc2.ymin )),layer=m1_layer))
                                m1.move(((sd_l- ((poly_con.xmax - poly_con.xmin - l)/2) + j*(l+inter_sd_l))
                                , (1-j%2)*(pc1.ymin+0.06) + (j%2)*(pc2.ymin+0.06)))
                                via1_dr = via_generator(x_range=(m1.xmin,m1.xmax),y_range=(m2_arr.ymin + i*(m2_spacing+m2_y),m2_arr.ymin + i*(m2_spacing+m2_y)+m2_y)
                                , via_enclosure=via1_enc,via_layer=via1_layer,via_size=via1_size,via_spacing=via1_spacing)
                                via1 = c_inst.add_ref(via1_dr)
                                _maybe_add_label(c_inst, f'{pat[j]}', ((via1.xmax+via1.xmin)/2, (via1.ymax+via1.ymin)/2), m1_lbl)
                                #c_inst.add_label(f'G_{pat[j]}{n}',position=((via1.xmax+via1.xmin)/2, (pc2.ymin + pc2.ymax)/2),layer=m1_lbl)


                elif gate_con_pos == "bottom" :
                    
                    m2_arr = c_inst.add_array(component=m2, columns=1, rows=nl , spacing=(0,-m2_y - m2_spacing))
                    m2_arr.movey(pc2.ymin - m2_spacing - m2_y)
                    
                    for i in range(nl):
                        for j in range(int(nf)):
                            if pat[j] == nt[i]:
                                
                                m1 = c_inst.add_ref(gf.components.rectangle(
                                    size=(poly_con.xmax - poly_con.xmin , ((pc1.ymax + (i+1)*(m2_spacing+ m2_y)) - (j%2)*pc1.ymin  - (1-j%2)*pc2.ymin)),layer=m1_layer))
                                m1.move(((sd_l- ((poly_con.xmax - poly_con.xmin - l)/2) + j*(l+inter_sd_l)), -(m1.ymax - m1.ymin) + (1-j%2)*(pc1.ymax-0.06)+ (j%2)*(pc2.ymax-0.06)))
                                via1_dr = via_generator(x_range=(m1.xmin,m1.xmax),y_range=(m2_arr.ymax - i*(m2_spacing+m2_y) -m2_y,m2_arr.ymax - i*(m2_spacing+m2_y) )
                                , via_enclosure=via1_enc,via_layer=via1_layer,via_size=via1_size,via_spacing=via1_spacing)
                                via1 = c_inst.add_ref(via1_dr)
                                _maybe_add_label(c_inst, f'{pat[j]}', ((via1.xmax+via1.xmin)/2, (via1.ymax+via1.ymin)/2), m1_lbl)
                                #c_inst.add_label(f'G_{pat[j]}{n}',position=((via1.xmax+via1.xmin)/2, (pc2.ymin + pc2.ymax)/2),layer=m1_lbl)
                    
                    
    # P2: labelled met1 pins. Only on the plain path -- the interdig branch
    # above already draws its own met1/met2 straps and labels them from `patt`.
    # Must run before c_inst is copied into `c` (eager add_ref, see NOTEs below).
    if route_to_m1 and not (interdig == 1 and nf > 1 and patt != ""):
        _add_fet_m1_pins(c_inst, device="pfet", l=l, w=w, nf=nf, sd_l=sd_l,
                         inter_sd_l=inter_sd_l, sd_con=sd_con,
                         inter_sd_con=inter_sd_con, pc_li=pc_li,
                         gate_con_pos=gate_con_pos)

    # generating bulk
    if bulk == "None":
        psdm = c_inst.add_ref(gf.components.rectangle(size=(l_d+ 2*diff_psdm_enc, w+ 2*diff_psdm_enc),layer= psdm_layer))
        psdm.move((-diff_psdm_enc,-diff_psdm_enc))


    elif bulk == "bulk tie":
        rect_bulk = c_inst.add_ref(gf.components.rectangle(size=(1.3*sd_l,w),layer=tap_layer))
        rect_bulk.connect("e1",other=sd_diff.ports["e3"],allow_layer_mismatch=True)
        psdm = c_inst.add_ref(gf.components.rectangle(size=(sd_diff.xmax - sd_diff.xmin + diff_psdm_enc,w + 2*diff_psdm_enc),layer=psdm_layer))
        psdm.move((-diff_psdm_enc,-diff_psdm_enc))
        nsdm = c_inst.add_ref(gf.components.rectangle(size=(rect_bulk.xmax - rect_bulk.xmin +tap_nsdm_enc, w+ 2*tap_nsdm_enc), layer= nsdm_layer))
        nsdm.move((rect_bulk.xmin,rect_bulk.ymin - tap_nsdm_enc))

        bulk_con = via_stack(x_range= (rect_bulk.xmin+0.1,rect_bulk.xmax-0.1),y_range=(rect_bulk.ymin,rect_bulk.ymax),base_layer=tap_layer,metal_level=0)
        c_inst.add_ref(bulk_con)

        if route_to_m1:
            _pin_warn('pfet: B pin SKIPPED -- bulk="bulk tie" is unsupported by P2 '
                      '(its tap li1 shares the S/D y band and sits too close to the '
                      'S bar for a met1 pad that clears m1.2). Use bulk="guard ring".')


    elif bulk == "guard ring":
        
        psdm = c_inst.add_ref(gf.components.rectangle(size=(l_d+ 2*diff_psdm_enc, w+ 2*diff_psdm_enc),layer= psdm_layer))
        psdm.move((-diff_psdm_enc,-diff_psdm_enc))
        c.add_ref(c_inst)
        
        c_temp = gf.Component("temp_store")
        rect_bulk_in = c_temp.add_ref(gf.components.rectangle(size=((c_inst.xmax - c_inst.xmin) + 2*diff_tap_spacing,
        (c_inst.ymax - c_inst.ymin)  +  2*poly_tap_spacing )
        , layer= tap_layer))
        rect_bulk_in.move((c_inst.xmin-diff_tap_spacing,c_inst.ymin - poly_tap_spacing))
        rect_bulk_out = c_temp.add_ref(gf.components.rectangle(size=((rect_bulk_in.xmax - rect_bulk_in.xmin) + 2*grw,(rect_bulk_in.ymax - rect_bulk_in.ymin) + 2*grw )
        , layer= tap_layer))
        rect_bulk_out.move((rect_bulk_in.xmin - grw , rect_bulk_in.ymin -grw ))
        B = c.add_ref(gf.boolean(A= rect_bulk_out , B = rect_bulk_in , operation= "A-B", layer= tap_layer) )
        
        nsdm_in = c_temp.add_ref(gf.components.rectangle(size=((rect_bulk_in.xmax - rect_bulk_in.xmin) - 2*tap_nsdm_enc, (rect_bulk_in.ymax - rect_bulk_in.ymin) - 2*tap_nsdm_enc )
        , layer= nsdm_layer))
        nsdm_in.move((rect_bulk_in.xmin + tap_nsdm_enc, rect_bulk_in.ymin + tap_nsdm_enc))
        nsdm_out = c_temp.add_ref(gf.components.rectangle(size=((rect_bulk_out.xmax - rect_bulk_out.xmin) + 2*tap_nsdm_enc, (rect_bulk_out.ymax - rect_bulk_out.ymin) + 2*tap_nsdm_enc )
        , layer= nsdm_layer))
        nsdm_out.move((rect_bulk_out.xmin - tap_nsdm_enc, rect_bulk_out.ymin - tap_nsdm_enc))
        nsdm = c.add_ref(gf.boolean(A= nsdm_out , B = nsdm_in , operation= "A-B", layer= nsdm_layer) )

        # generating contacts 

        if grw < licon_size[0] + 2*licon_t_enc : 
            g_con_range = (B.ymin , B.ymax )
        else : 
            g_con_range = (B.ymin , B.ymax )

        ring_con_bot = c.add_ref(via_generator(x_range=(rect_bulk_in.xmin+0.17,rect_bulk_in.xmax-0.17),y_range=(rect_bulk_out.ymin,rect_bulk_in.ymin)
            , via_enclosure=licon_dt_enc, via_layer=licon_layer,via_size=licon_size,via_spacing=licon_spacing))

        ring_con_up = c.add_ref(via_generator(x_range=(rect_bulk_in.xmin+0.17,rect_bulk_in.xmax-0.17),y_range=(rect_bulk_in.ymax,rect_bulk_out.ymax)
            , via_enclosure=licon_dt_enc, via_layer=licon_layer,via_size=licon_size,via_spacing=licon_spacing))

        ring_con_r = c.add_ref(via_generator(x_range=(rect_bulk_out.xmin,rect_bulk_in.xmin),y_range=(rect_bulk_in.ymin+0.17,rect_bulk_in.ymax-0.17)
            , via_enclosure=licon_dt_enc, via_layer=licon_layer,via_size=licon_size,via_spacing=licon_spacing))

        ring_con_l = c.add_ref(via_generator(x_range=(rect_bulk_in.xmax,rect_bulk_out.xmax),y_range=(rect_bulk_in.ymin+0.17,rect_bulk_in.ymax-0.17)
            , via_enclosure=licon_dt_enc, via_layer=licon_layer,via_size=licon_size,via_spacing=licon_spacing))

        tap_li_in = c_temp.add_ref(gf.components.rectangle(size=((c_inst.xmax - c_inst.xmin) + 2*diff_tap_spacing,
        (c_inst.ymax - c_inst.ymin)  +  2*poly_tap_spacing )
        , layer= li_layer))
        tap_li_in.move((c_inst.xmin - diff_tap_spacing, c_inst.ymin - poly_tap_spacing))
        tap_li_out = c_temp.add_ref(gf.components.rectangle(size=((rect_bulk_in.xmax - rect_bulk_in.xmin) + 2*grw,(rect_bulk_in.ymax - rect_bulk_in.ymin) + 2*grw )
        , layer= li_layer))
        tap_li_out.move((rect_bulk_in.xmin - grw , rect_bulk_in.ymin -grw ))
        li = c.add_ref(gf.boolean(A= tap_li_out , B = tap_li_in , operation= "A-B", layer= li_layer) )

        # P2: bulk pin on the guard ring (goes on `c`, where the ring lives)
        if route_to_m1:
            _add_bulk_m1_pin(c, "pfet", grw, rect_bulk_in, rect_bulk_out)


        # generating nwell
        nwell = c.add_ref(gf.components.rectangle(size=(nsdm_out.xmax-nsdm_out.xmin + 2*nwell_enclosing, nsdm_out.ymax-nsdm_out.ymin + 2*nwell_enclosing)
        , layer=nwell_layer))
        nwell.move((nsdm_out.xmin - nwell_enclosing, nsdm_out.ymin - nwell_enclosing ))





    if bulk != "guard ring":
        c.add_ref(c_inst)

        # nwell generation 
        nwell = c.add_ref(gf.components.rectangle(size=(c_inst.xmax - c_inst.xmin + 2*nwell_enclosing
        , (c_inst.ymax-c_inst.ymin)  + 2*nwell_enclosing),layer=nwell_layer))
        nwell.move((c_inst.xmin-nwell_enclosing,c_inst.ymin-nwell_enclosing))
        

    if type == "sky130_fd_pr__pfet_01v8_lvt":
        # NOTE (migration deviation from the literal 2-line brief): added
        # directly to `c` rather than `c_inst`. c_inst was already copied
        # into `c` above (either at `c.add_ref(c_inst)` on line 455, or
        # earlier at line 396 inside the "guard ring" branch) -- this
        # klayout_geo shim's add_ref() copies shapes eagerly (unlike the
        # original backend's live cell reference), so a later `c_inst.add_ref(...)`
        # here would silently vanish from the final output. Since c_inst is
        # always placed into `c` at identity offset (no `.move()` follows
        # either `c.add_ref(c_inst)` call in this file) and lvt's own size/
        # position math depends only on sd_l/nf/l/inter_sd_l/w/gate_lvt_enc
        # (never on c_inst's aggregate bbox), redirecting the target to `c`
        # reproduces the exact same final geometry without disturbing any
        # other bbox-dependent computation (see task-10-report.md).
        lvt = c.add_ref(gf.components.rectangle(size= (nf*l + (nf-1)*inter_sd_l + 2*gate_lvt_enc, w + 2*gate_lvt_enc)
        , layer= lvtn_layer))
        lvt.move((sd_l - gate_lvt_enc,-gate_lvt_enc))


    if type == "sky130_fd_pr__pfet_01v8_hvt":
        # NOTE (migration deviation): same reasoning as the lvt block above.
        hvt = c.add_ref(gf.components.rectangle(size= (nf*l + (nf-1)*inter_sd_l + 2*gate_hvt_enc, w + 2*gate_hvt_enc)
        , layer= hvtp_layer))
        hvt.move((sd_l - gate_hvt_enc,-gate_hvt_enc))

    if type == "sky130_fd_pr__pfet_g5v0d10v5" :
        hvi = c.add_ref(gf.components.rectangle(size=(nwell.xmax-nwell.xmin,nwell.ymax-nwell.ymin),layer=hvi_layer))
        hvi.move((nwell.xmin,nwell.ymin))

    
    # creating layout and cell in klayout
    take_component(c, cell)

#@gf.cell
def draw_nfet(
    cell ,
    l : float = 0.15,
    w : float = 0.42,
    sd_con_col : int = 1,
    inter_sd_l : float = 0.3,#0.21 ,
    nf : int = 1, 
    grw : float = 0.17 ,
    type = "sky130_fd_pr__nfet_01v8",
    bulk = "None",
    con_bet_fin : int = 1,
    gate_con_pos = "none",
    interdig : int = 0,
    patt = "",
    route_to_m1 = True,
    label_pins = True,
    #n = 1


)  : #-> gf.Component:

    '''
    Return nfet

    Args:
        cell : kdb.Cell cell to place layout into
        l : Float of gate length
        w : Float of gate width
        sd_l : Float of source and drain diffusion length
        inter_sd_l : Float of source and drain diffusion length between fingers
        nf : integer of number of fingers
        M : integer of number of multipliers
        grw : guard ring width when enabled
        type : string of the device type
        bulk : String of bulk connection type (None, Bulk Tie, Guard Ring)
        con_bet_fin : boolean of having contacts for diffusion between fingers
        gate_con_pos : string of choosing the gate contact position (bottom, top, alternating )
        route_to_m1 : boolean, bring S/D/G/B up to met1 and label them (P2)
        label_pins : boolean, stamp the formal pin name (S/D/G/B, ...) onto
            each met1 pin route_to_m1 draws -- see draw_pfet's docstring for
            why a net-aware caller should pass False.

    '''
    global _label_pins_enabled
    _label_pins_enabled = label_pins

    # used layers and dimensions
    
    end_cap: float = 0.2
    diff_tap_spacing : float = 0.32
    poly_tap_spacing : float = 0.27
    
    diff_nsdm_enc : float = 0.125
    tap_psdm_enc : float = 0.125
    
    
    gate_npc_ext = 0.11
    npc_spacing = 0.27 
   
    
    gate_lvt_enc : float = 0.18
    
    
    hv_enclosing : float = 0.185
    
    
    areaid_lvn_enc : float = 0.1

    #m1_m1lic_sp = 0.28+ mcon_enc[0] - end_cap
 
    licon_size = (0.17,0.17)
    licon_spacing = (0.19,0.19)
    licon_dt_enc = (0.04,0.06)

    licon_p_enc = (0.05,0.08)


    sd_l_con = ((sd_con_col)*licon_size[0]) + ((sd_con_col-1)*licon_spacing[0]) + 2*licon_dt_enc[0]
    sd_l = sd_l_con + 0.05
    
    # gds components to store a single instance and the generated device 
    c = open_component("sky_nfet_dev")

    c_inst = gf.Component("dev_temp")

    # generating sd diffusion 
   
    
    if interdig == 1 and nf >1 and nf != len(patt) and patt !="":
        nf = len(patt)

    l_d = sd_l + nf*l + (nf-1)*inter_sd_l +  sd_l #  diffution total length 
    rect_d = gf.components.rectangle(size = (l_d,w), layer= diff_layer)  
    sd_diff = c_inst.add_ref(rect_d)

    # generatin sd contacts 

    sd_con = via_stack(x_range = (0,sd_l),y_range=(0,w),base_layer=diff_layer,metal_level=0)
    c_inst.add_array(component=sd_con,columns=2,rows=1,spacing=(sd_l+ nf*l + (nf-1)*inter_sd_l,0))


    inter_sd_con = None
    if con_bet_fin == 1 and nf>1:
        inter_sd_con = via_stack(x_range = (sd_l + l,sd_l + l+ inter_sd_l),y_range=(0,w),base_layer=diff_layer,metal_level=0)
        c_inst.add_array(component=inter_sd_con,columns=nf-1,rows=1,spacing=(l+inter_sd_l,0))



    # generating poly 

    if (l <= licon_size[0]+ 2*licon_p_enc[0]) :
        pc_x = licon_p_enc[0] +licon_size[0] + licon_p_enc[0]
        
    else :
        pc_x = l 
    
    pc_size = (pc_x, licon_p_enc[1] +licon_size[1] + licon_p_enc[1])

    c_pc  = gf.Component("poly con")

    rect_pc = c_pc.add_ref(gf.components.rectangle(size=pc_size,layer=poly_layer))


    poly_con = via_stack(x_range=(rect_pc.xmin, rect_pc.xmax),y_range=(rect_pc.ymin, rect_pc.ymax),base_layer=poly_layer,metal_level=0,li_enc_dir="H")
    c_pc.add_ref(poly_con)

    # P2: absolute (x0, y0, x1, y1) of every poly-contact li1 rectangle, for
    # the met1 gate pin. Stays empty when no poly contact is drawn at all.
    pc_li = []

    if nf == 1 :
        poly = c_inst.add_ref(gf.components.rectangle(size=(l,w+2*end_cap),layer=poly_layer))
        poly.move((sd_l,-end_cap))

        nr = 0
        mv = 0
        if gate_con_pos == "bottom":
            mv = 0
            nr = 1
        elif gate_con_pos == "top" :
            mv = pc_size[1]+ w + 2*end_cap
            nr = 1
        elif gate_con_pos == "alternating" :
            mv = 0
            nr = 2

        if nr != 0:
            pc = c_inst.add_array(component=c_pc,rows=nr,columns=1, spacing=(0,pc_size[1]+w+2*end_cap))
            pc.move((sd_l- ((pc_x - l)/2), -pc_size[1] - end_cap + mv))

            _px0, _py0, _px1, _py1 = _poly_con_li_box(pc_x, pc_size[1])
            _ox = sd_l - ((pc_x - l)/2)
            _oy = -pc_size[1] - end_cap + mv
            for _r in range(nr):
                _dy = _r*(pc_size[1] + w + 2*end_cap)
                pc_li.append((_px0+_ox, _py0+_oy+_dy, _px1+_ox, _py1+_oy+_dy))


    else :

        w_p1 = end_cap + w + end_cap  # poly total width

        if inter_sd_l < (npc_spacing + 2*gate_npc_ext) :

            if gate_con_pos == "alternating":
                w_p1 += 0.2
                w_p2 = w_p1
                e_c = 0.2
            elif gate_con_pos != "none" : 
                w_p2 = w_p1 + licon_p_enc[1] +licon_size[1] + licon_p_enc[1] + npc_spacing + 0.1 
                e_c = 0
            elif gate_con_pos == "none":
                w_p2 = w_p1
                e_c = 0

            if gate_con_pos == "bottom" :
                p_mv = -end_cap - (w_p2-w_p1)
            else : 
                p_mv = -end_cap

        else : 
            w_p2 = w_p1
            p_mv = -end_cap
            e_c = 0
    
        rect_p1 = gf.components.rectangle(size = (l,w_p1), layer= poly_layer)
        rect_p2 = gf.components.rectangle(size = (l,w_p2), layer= poly_layer)
        poly1 = c_inst.add_array(rect_p1, rows= 1 , columns= ceil(nf/2) , spacing= [2*(inter_sd_l+l), 0 ])
        poly1.move((sd_l,-end_cap - e_c))


        poly2 = c_inst.add_array(rect_p2, rows= 1 , columns= floor(nf/2) , spacing= [2*(inter_sd_l+l), 0 ])
        poly2.move((sd_l+l+inter_sd_l,p_mv))


        #generating poly contacts setups

        if gate_con_pos == "bottom":
            mv_1 = 0
            mv_2 = - (w_p2-w_p1)
        elif gate_con_pos == "top" :
            mv_1 = pc_size[1]+ w_p1
            mv_2 = pc_size[1]+ w_p2
        elif gate_con_pos == "alternating" :
            mv_1 = -e_c
            mv_2 = pc_size[1]+ w_p2
        else :  # gate_con_pos left at its default ("") or any unexpected value:
                # keep the downstream poly-contact arithmetic well-defined
            mv_1 = 0.0
            mv_2 = 0.0

        if gate_con_pos != "none":
            nc1 = ceil(nf/2)
            nc2 = floor(nf/2)
    
            pc_spacing = 2*(inter_sd_l + l)

            # generating poly contacts 
    
            pc1 = c_inst.add_array(component=c_pc,rows=1,columns=nc1,spacing=(pc_spacing,0))
            pc1.move((sd_l- ((pc_x - l)/2), -pc_size[1] - end_cap + mv_1))
            
            pc2 = c_inst.add_array(component=c_pc,rows=1,columns=nc2,spacing=(pc_spacing,0))
            pc2.move((sd_l- ((pc_x - l)/2) + (inter_sd_l + l), -pc_size[1] - end_cap + mv_2))

            _px0, _py0, _px1, _py1 = _poly_con_li_box(pc_x, pc_size[1])
            _ox = sd_l - ((pc_x - l)/2)
            for _j in range(nc1):
                _dx, _oy = _j*pc_spacing, -pc_size[1] - end_cap + mv_1
                pc_li.append((_px0+_ox+_dx, _py0+_oy, _px1+_ox+_dx, _py1+_oy))
            for _j in range(nc2):
                _dx, _oy = (inter_sd_l + l) + _j*pc_spacing, -pc_size[1] - end_cap + mv_2
                pc_li.append((_px0+_ox+_dx, _py0+_oy, _px1+_ox+_dx, _py1+_oy))


        if interdig == 1 :
            if nf == len(patt):
                pat = list(patt)
                nt = [] # list to store the symbols of transistors and thier number nt(number of transistors)
                [nt.append(x) for x in pat if x not in nt]
                nl = int(len(nt))

                m2_spacing = 0.14
                via1_size = (0.15,0.15)
                via1_enc = (0.085,0.055)
                via1_spacing = (0.17,0.17)
                via2_size = (0.2,0.2)
                via2_enc = (0.085,0.065)
                via2_spacing = (0.2,0.2)

                m2_y = via1_size[1]+2*via1_enc[1]
                m2 = gf.components.rectangle(size=(sd_diff.xmax - sd_diff.xmin, m2_y),layer=m2_layer)

                if gate_con_pos == "alternating":
                    pat_o = []
                    pat_e = []

                    for i in range(int(nf)):
                        if i%2 == 0 :
                            pat_e.append(pat[i])
                        else :
                            pat_o.append(pat[i])
                    
                    nt_o = []
                    [nt_o.append(x) for x in pat_o if x not in nt_o]

                    nt_e = []
                    [nt_e.append(x) for x in pat_e if x not in nt_e]

                    nl_b = len(nt_e)
                    nl_u = len(nt_o)
                    
                    m2_y = via2_size[1]+2*via2_enc[1]
                    m2 = gf.components.rectangle(size=(sd_diff.xmax - sd_diff.xmin, m2_y),layer=m2_layer)

                    m2_arrb = c_inst.add_array(component=m2, columns=1, rows=nl_b,spacing= (0, -m2_y - m2_spacing))
                    m2_arrb.movey(pc1.ymin - m2_spacing - m2_y)

                    m2_arru =  c_inst.add_array(component=m2, columns=1, rows=nl_u,spacing= (0, m2_y + m2_spacing))
                    m2_arru.movey(pc2.ymax + m2_spacing)


                    for i in range(nl_u):
                        for j in range(floor(nf/2)):
                            if pat_o[j] == nt_o[i]:
                                m1 = c_inst.add_ref(gf.components.rectangle(
                                    size=(poly_con.xmax - poly_con.xmin , ((pc2.ymax + (i+1)*(m2_spacing+ m2_y)) - pc2.ymin )),layer=m1_layer))
                                m1.move(((sd_l- ((poly_con.xmax - poly_con.xmin - l)/2) + (2*j +1)*(l+inter_sd_l))
                                , (pc2.ymin+0.06)))
                                via1_dr = via_generator(x_range=(m1.xmin,m1.xmax),y_range=(m2_arru.ymin + i*(m2_y+m2_spacing),m2_arru.ymin + i*(m2_y+m2_spacing)+m2_y)
                                , via_enclosure=via1_enc,via_layer=via1_layer,via_size=via1_size,via_spacing=via1_spacing)
                                via1 = c_inst.add_ref(via1_dr)
                                _maybe_add_label(c_inst, f"{pat_o[j]}", ((via1.xmax+via1.xmin)/2, (via1.ymax+via1.ymin)/2), m1_lbl)
                                
                                
                    
                    for i in range(nl_b):
                        for j in range(ceil(nf/2)):
                            if pat_e[j] == nt_e[i]:
                                
                                m1 = c_inst.add_ref(gf.components.rectangle(
                                    size=(poly_con.xmax - poly_con.xmin , ((pc1.ymax + (i+1)*(m2_spacing+ m2_y)) -pc1.ymin )),layer=m1_layer))
                                m1.move(((sd_l- ((poly_con.xmax - poly_con.xmin - l)/2) + (2*j)*(l+inter_sd_l)), -(m1.ymax - m1.ymin) + (pc1.ymax-0.06)))
                                via1_dr = via_generator(x_range=(m1.xmin,m1.xmax),y_range=(m2_arrb.ymax - i*(m2_spacing+m2_y) - m2_y,m2_arrb.ymax - i*(m2_spacing+m2_y))
                                , via_enclosure=via1_enc,via_layer=via1_layer,via_size=via1_size,via_spacing=via1_spacing)
                                via1 = c_inst.add_ref(via1_dr)
                                _maybe_add_label(c_inst, f"{pat_e[j]}", ((via1.xmax+via1.xmin)/2, (via1.ymax+via1.ymin)/2), m1_lbl)
                                
                                
                    
                    m3_x = via2_size[0] + 2*via2_enc[0]
                    m3_spacing = 0.3
                    
                    for i in range(nl_b):
                        for j in range(nl_u):
                            if nt_e[i] == nt_o[j]:
                                
                                # P4: gf Component has no .move(); build the ref, then move it.
                                m2_join_b = c_inst.add_ref(gf.components.rectangle(size=(m2_y+ (i+1)*(m3_spacing+m3_x),m2_y),layer=m2_layer))
                                m2_join_b.move((m2_arrb.xmin -(m2_y + (i+1)*(m3_spacing+m3_x)),m2_arrb.ymax - i*(m2_spacing+m2_y) - m2_y))
                                m2_join_u = c_inst.add_ref(gf.components.rectangle(size=(m2_y+ (i+1)*(m3_spacing+m3_x),m2_y),layer=m2_layer))
                                m2_join_u.move((m2_arru.xmin -( m2_y + (i+1)*(m3_spacing+m3_x) ),m2_arru.ymin + j*(m2_spacing+m2_y)))
                                m3 = c_inst.add_ref(gf.components.rectangle(size=(m3_x, m2_join_u.ymax - m2_join_b.ymin),layer=m1_layer))
                                m3.move((m2_join_b.xmin,m2_join_b.ymin))
                                via2_dr = via_generator(x_range=(m3.xmin,m3.xmax),y_range=(m2_join_b.ymin,m2_join_b.ymax),via_enclosure=via1_enc,via_size=via1_size
                                ,via_layer=via1_layer,via_spacing=via1_spacing)
                                via2 = c_inst.add_array(component=via2_dr,columns=1,rows=2,spacing=(0,m2_join_u.ymin-m2_join_b.ymin))
                                

                
                elif gate_con_pos == "top" :
                    
                    m2_arr = c_inst.add_array(component=m2, columns=1, rows=nl , spacing=(0,m2.ymax-m2.ymin + m2_spacing))
                    m2_arr.movey(pc2.ymax + m2_spacing)
                    
                    for i in range(nl):
                        for j in range(int(nf)):
                            if pat[j] == nt[i]:
                                m1 = c_inst.add_ref(gf.components.rectangle(
                                    size=(poly_con.xmax - poly_con.xmin , ((pc2.ymax + (i+1)*(m2_spacing+ m2_y)) - ((1-j%2)*pc1.ymin) - (j%2)*pc2.ymin )),layer=m1_layer))
                                m1.move(((sd_l- ((poly_con.xmax - poly_con.xmin - l)/2) + j*(l+inter_sd_l))
                                , (1-j%2)*(pc1.ymin+0.06) + (j%2)*(pc2.ymin+0.06)))
                                via1_dr = via_generator(x_range=(m1.xmin,m1.xmax),y_range=(m2_arr.ymin + i*(m2_spacing+m2_y),m2_arr.ymin + i*(m2_spacing+m2_y)+m2_y)
                                , via_enclosure=via1_enc,via_layer=via1_layer,via_size=via1_size,via_spacing=via1_spacing)
                                via1 = c_inst.add_ref(via1_dr)
                                _maybe_add_label(c_inst, f"{pat[j]}", ((via1.xmax+via1.xmin)/2, (via1.ymax+via1.ymin)/2), m1_lbl)
                                


                elif gate_con_pos == "bottom" :
                    
                    m2_arr = c_inst.add_array(component=m2, columns=1, rows=nl , spacing=(0,-m2_y - m2_spacing))
                    m2_arr.movey(pc2.ymin - m2_spacing - m2_y)
                    
                    for i in range(nl):
                        for j in range(int(nf)):
                            if pat[j] == nt[i]:
                                
                                m1 = c_inst.add_ref(gf.components.rectangle(
                                    size=(poly_con.xmax - poly_con.xmin , ((pc1.ymax + (i+1)*(m2_spacing+ m2_y)) - (j%2)*pc1.ymin  - (1-j%2)*pc2.ymin)),layer=m1_layer))
                                m1.move(((sd_l- ((poly_con.xmax - poly_con.xmin - l)/2) + j*(l+inter_sd_l)), -(m1.ymax - m1.ymin) + (1-j%2)*(pc1.ymax-0.06)+ (j%2)*(pc2.ymax-0.06)))
                                via1_dr = via_generator(x_range=(m1.xmin,m1.xmax),y_range=(m2_arr.ymax - i*(m2_spacing+m2_y) -m2_y,m2_arr.ymax - i*(m2_spacing+m2_y) )
                                , via_enclosure=via1_enc,via_layer=via1_layer,via_size=via1_size,via_spacing=via1_spacing)
                                via1 = c_inst.add_ref(via1_dr)
                                _maybe_add_label(c_inst, f"{pat[j]}", ((via1.xmax+via1.xmin)/2, (via1.ymax+via1.ymin)/2), m1_lbl)
                                
                    
   

    
    
    # P2: labelled met1 pins. Only on the plain path -- the interdig branch
    # above already draws its own met1/met2 straps and labels them from `patt`.
    # Must run before c_inst is copied into `c` (eager add_ref, see NOTEs below).
    if route_to_m1 and not (interdig == 1 and nf > 1 and patt != ""):
        _add_fet_m1_pins(c_inst, device="nfet", l=l, w=w, nf=nf, sd_l=sd_l,
                         inter_sd_l=inter_sd_l, sd_con=sd_con,
                         inter_sd_con=inter_sd_con, pc_li=pc_li,
                         gate_con_pos=gate_con_pos)

    # generating bulk
    if bulk == "None":
        nsdm = c_inst.add_ref(gf.components.rectangle(size=(l_d+ 2*diff_nsdm_enc, w+ 2*diff_nsdm_enc),layer= nsdm_layer))
        nsdm.move((-diff_nsdm_enc,-diff_nsdm_enc))

        if type=="sky130_fd_pr__nfet_g5v0d10v5" or type== "sky130_fd_pr__nfet_05v0_nvt" or type == "sky130_fd_pr__nfet_03v3_nvt":
            hvntm = c_inst.add_ref(gf.components.rectangle(size=(l_d+2*hv_enclosing,w+2*hv_enclosing),layer=hvntm_layer))
            hvntm.move((sd_diff.xmin - hv_enclosing, sd_diff.ymin- hv_enclosing))

    
    elif bulk == "bulk tie":
        rect_bulk = c_inst.add_ref(gf.components.rectangle(size=(sd_l*1.5,w),layer=tap_layer))
        rect_bulk.connect("e1",other=sd_diff.ports["e3"],allow_layer_mismatch=True)
        nsdm = c_inst.add_ref(gf.components.rectangle(size=(sd_diff.xmax - sd_diff.xmin +diff_nsdm_enc,w + 2*diff_nsdm_enc),layer=nsdm_layer))
        nsdm.move((-diff_nsdm_enc,-diff_nsdm_enc))
        psdm = c_inst.add_ref(gf.components.rectangle(size=(rect_bulk.xmax - rect_bulk.xmin +tap_psdm_enc, w+ 2*tap_psdm_enc), layer= psdm_layer))
        psdm.connect("e1",other = nsdm.ports["e3"],allow_layer_mismatch=True)

        bulk_con = via_stack(x_range= (rect_bulk.xmin+0.1,rect_bulk.xmax-0.1),y_range=(rect_bulk.ymin,rect_bulk.ymax),base_layer=tap_layer,metal_level=0)
        c_inst.add_ref(bulk_con)

        if route_to_m1:
            _pin_warn('nfet: B pin SKIPPED -- bulk="bulk tie" is unsupported by P2 '
                      '(its tap li1 shares the S/D y band and sits too close to the '
                      'S bar for a met1 pad that clears m1.2). Use bulk="guard ring".')


        if type=="sky130_fd_pr__nfet_g5v0d10v5" or type== "sky130_fd_pr__nfet_05v0_nvt" or type == "sky130_fd_pr__nfet_03v3_nvt":
            hvntm = c_inst.add_ref(gf.components.rectangle(size=(l_d+hv_enclosing,w+2*hv_enclosing),layer=hvntm_layer))
            hvntm.move((sd_diff.xmin - hv_enclosing, sd_diff.ymin- hv_enclosing))
        
        



    elif bulk == "guard ring":
        
        nsdm = c_inst.add_ref(gf.components.rectangle(size=(l_d+ 2*diff_nsdm_enc, w+ 2*diff_nsdm_enc),layer= nsdm_layer))
        nsdm.move((-diff_nsdm_enc,-diff_nsdm_enc))
        c.add_ref(c_inst)

        c_temp = gf.Component("temp_store")
        rect_bulk_in = c_temp.add_ref(gf.components.rectangle(size=((c_inst.xmax - c_inst.xmin) + 2*diff_tap_spacing,
        (c_inst.ymax - c_inst.ymin)  +  2*poly_tap_spacing )
        , layer= tap_layer))
        rect_bulk_in.move((c_inst.xmin -diff_tap_spacing,c_inst.ymin - poly_tap_spacing))
        rect_bulk_out = c_temp.add_ref(gf.components.rectangle(size=((rect_bulk_in.xmax - rect_bulk_in.xmin) + 2*grw,(rect_bulk_in.ymax - rect_bulk_in.ymin) + 2*grw )
        , layer= tap_layer))
        rect_bulk_out.move((rect_bulk_in.xmin - grw , rect_bulk_in.ymin -grw ))
        B = c.add_ref(gf.boolean(A= rect_bulk_out , B = rect_bulk_in , operation= "A-B", layer= tap_layer) )
        
        psdm_in = c_temp.add_ref(gf.components.rectangle(size=((rect_bulk_in.xmax - rect_bulk_in.xmin) - 2*tap_psdm_enc, (rect_bulk_in.ymax - rect_bulk_in.ymin) - 2*tap_psdm_enc )
        , layer= psdm_layer))
        psdm_in.move((rect_bulk_in.xmin + tap_psdm_enc, rect_bulk_in.ymin + tap_psdm_enc))
        psdm_out = c_temp.add_ref(gf.components.rectangle(size=((rect_bulk_out.xmax - rect_bulk_out.xmin) + 2*tap_psdm_enc, (rect_bulk_out.ymax - rect_bulk_out.ymin) + 2*tap_psdm_enc )
        , layer= psdm_layer))
        psdm_out.move((rect_bulk_out.xmin - tap_psdm_enc, rect_bulk_out.ymin - tap_psdm_enc))
        psdm = c.add_ref(gf.boolean(A= psdm_out , B = psdm_in , operation= "A-B", layer= psdm_layer) )



        # generating contacts


        ring_con_bot = c.add_ref(via_generator(x_range=(rect_bulk_in.xmin + 0.17,rect_bulk_in.xmax-0.17),y_range=(rect_bulk_out.ymin,rect_bulk_in.ymin)
            , via_enclosure=licon_dt_enc, via_layer=licon_layer,via_size=licon_size,via_spacing=licon_spacing))

        ring_con_up = c.add_ref(via_generator(x_range=(rect_bulk_in.xmin+0.17,rect_bulk_in.xmax-0.17),y_range=(rect_bulk_in.ymax,rect_bulk_out.ymax)
            , via_enclosure=licon_dt_enc, via_layer=licon_layer,via_size=licon_size,via_spacing=licon_spacing))

        ring_con_r = c.add_ref(via_generator(x_range=(rect_bulk_out.xmin,rect_bulk_in.xmin),y_range=(rect_bulk_in.ymin+0.17,rect_bulk_in.ymax-0.17)
            , via_enclosure=licon_dt_enc, via_layer=licon_layer,via_size=licon_size,via_spacing=licon_spacing))

        ring_con_l = c.add_ref(via_generator(x_range=(rect_bulk_in.xmax,rect_bulk_out.xmax),y_range=(rect_bulk_in.ymin+0.17,rect_bulk_in.ymax-0.17)
            , via_enclosure=licon_dt_enc, via_layer=licon_layer,via_size=licon_size,via_spacing=licon_spacing))

        tap_li_in = c_temp.add_ref(gf.components.rectangle(size=(
            (c_inst.xmax - c_inst.xmin) + 2*diff_tap_spacing,
            (c_inst.ymax - c_inst.ymin) +  2*poly_tap_spacing ),
            layer= li_layer
            )
        )
        tap_li_in.move((c_inst.xmin - diff_tap_spacing, c_inst.ymin - poly_tap_spacing))
        tap_li_out = c_temp.add_ref(gf.components.rectangle(size=((rect_bulk_in.xmax - rect_bulk_in.xmin) + 2*grw,(rect_bulk_in.ymax - rect_bulk_in.ymin) + 2*grw )
        , layer= li_layer))
        tap_li_out.move((rect_bulk_in.xmin - grw , rect_bulk_in.ymin -grw ))
        li = c.add_ref(gf.boolean(A= tap_li_out , B = tap_li_in , operation= "A-B", layer= li_layer) )

        # P2: bulk pin on the guard ring (goes on `c`, where the ring lives)
        if route_to_m1:
            _add_bulk_m1_pin(c, "nfet", grw, rect_bulk_in, rect_bulk_out)


        # generating hvi for high voltage
        if type=="sky130_fd_pr__nfet_g5v0d10v5" or type== "sky130_fd_pr__nfet_05v0_nvt" or type == "sky130_fd_pr__nfet_03v3_nvt":
            hvi = c.add_ref(gf.components.rectangle(size=(rect_bulk_out.xmax-rect_bulk_out.xmin + 2*hv_enclosing
            , rect_bulk_out.ymax - rect_bulk_out.ymin + 2*hv_enclosing),layer=hvi_layer))
            hvi.move((rect_bulk_out.xmin-hv_enclosing, rect_bulk_out.ymin-hv_enclosing))


            # NOTE (migration deviation from the literal 2-line brief): added
            # directly to `c` rather than `c_inst`. In this "guard ring"
            # branch, c_inst was already copied into `c` above (c.add_ref
            # (c_inst) a few dozen lines up, right after nsdm was added).
            # This klayout_geo shim's add_ref() copies shapes eagerly (unlike
            # the original backend's live cell reference), so a later
            # `c_inst.add_ref(...)` here would silently vanish from the
            # final output. c_inst is always placed into `c` at identity
            # offset (no `.move()` follows that `c.add_ref(c_inst)` call),
            # and hvntm's size/position math depends only on l_d/w/
            # hv_enclosing/sd_diff (sd_diff itself is a fixed, never-again-
            # mutated ref) -- never on c_inst's aggregate bbox -- so
            # redirecting the target to `c` reproduces the exact same final
            # geometry. (Reordering this addition to *before* the
            # `c.add_ref(c_inst)` call instead was rejected: hvntm's
            # hv_enclosing=0.185 halo is wider than sd_diff's own bbox, so it
            # would have enlarged c_inst's aggregate bbox and, in turn,
            # changed rect_bulk_in's computed size a few lines above --
            # a real behavior change. Redirecting the target leaves every
            # other computation in this branch untouched. See
            # task-10-report.md.)
            hvntm = c.add_ref(gf.components.rectangle(size=(l_d+2*hv_enclosing,w+2*hv_enclosing),layer=hvntm_layer))
            hvntm.move((sd_diff.xmin - hv_enclosing, sd_diff.ymin- hv_enclosing))



    if bulk != "guard ring":
        c.add_ref(c_inst)


        # generating hvi and hvntm for high voltage 
        if type=="sky130_fd_pr__nfet_g5v0d10v5" or type== "sky130_fd_pr__nfet_05v0_nvt" or type == "sky130_fd_pr__nfet_03v3_nvt" :
            hvi = c.add_ref(gf.components.rectangle(size=(c_inst.xmax-c_inst.xmin + 2*hv_enclosing
            , (c_inst.ymax - c_inst.ymin )+ 2*hv_enclosing),layer=hvi_layer))
            hvi.move((c_inst.xmin-hv_enclosing, c_inst.ymin-hv_enclosing))



    
    # NOTE (migration deviation from the literal 2-line brief): the three
    # blocks below (lvt / nvt / areaid_lvn) all target `c` instead of
    # `c_inst`. c_inst was already copied into `c` above -- either at
    # `c.add_ref(c_inst)` on line 956 (bulk != "guard ring") or earlier,
    # inside the "guard ring" branch -- and this klayout_geo shim's
    # add_ref()/add_array() copy shapes eagerly (unlike the original
    # backend's live cell reference), so a later `c_inst.add_ref(...)`/`add_array(...)`
    # here would silently vanish from the final output (this is exactly
    # what the golden diff caught for the "nvt_large" case: the nvt shape on
    # lvtn_layer was missing). Each of these three blocks' size/position
    # math depends only on nf/l/inter_sd_l/w/sd_l/gate_lvt_enc/
    # areaid_lvn_enc/sd_diff (sd_diff itself is a fixed, never-again-mutated
    # ref) -- never on c_inst's aggregate bbox -- and c_inst is always
    # placed into `c` at identity offset (no `.move()` follows either
    # `c.add_ref(c_inst)` call in this file), so redirecting the target to
    # `c` reproduces the exact same final geometry without disturbing any
    # other bbox-dependent computation (see task-10-report.md).
    if type == "sky130_fd_pr__nfet_01v8_lvt":
        lvt = c.add_ref(gf.components.rectangle(size= (nf*l + (nf-1)*inter_sd_l + 2*gate_lvt_enc, w + 2*gate_lvt_enc)
        , layer= lvtn_layer))
        lvt.move((sd_l - gate_lvt_enc,-gate_lvt_enc))

    if type ==  "sky130_fd_pr__nfet_03v3_nvt" or type == "sky130_fd_pr__nfet_05v0_nvt":

        nvt = c.add_ref(gf.components.rectangle(size= (nf*l + (nf-1)*inter_sd_l + 2*gate_lvt_enc, w + 2*gate_lvt_enc)
        , layer= lvtn_layer))
        nvt.move((sd_l - gate_lvt_enc,-gate_lvt_enc))

        if type == "sky130_fd_pr__nfet_03v3_nvt" :
            areaid_lvn = gf.components.rectangle(size=(l+2*areaid_lvn_enc,w+2*areaid_lvn_enc),layer=areaid_lvn_layer)
            areaid_lvn_arr = c.add_array(component=areaid_lvn,columns=nf,rows=1,spacing=[l+inter_sd_l,0])
            areaid_lvn_arr.move((sd_l-areaid_lvn_enc , sd_diff.ymin - areaid_lvn_enc))

 
    # creating layout and cell in klayout
    take_component(c, cell)

if __name__ == "__main__":
    c = draw_pfet()
    c.show()
    
