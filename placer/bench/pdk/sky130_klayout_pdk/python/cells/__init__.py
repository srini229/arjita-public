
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

#============================================================================
# ---------------- Pcells Generators for Klayout of sky ----------------
#============================================================================

import pya
from cells.vias import vias_gen

from .fet     import *
from .fet_array import fet_array
from .diode   import *
from .bjt     import *
from .vpp     import *
from .rf      import *
from .cap import * 
from .gr import *
from .res_poly_klayout_panel import res_poly
from .res_diff_klayout_panel import res_diff
from .res_metal_klayout_panel import res_metal
from .ind_spiral import ind_spiral
from .res_serpentine import res_serpentine
from . import globals as _fixed




# It's a Python class that inherits from the pya.Library class
class sky130(pya.Library):
    """
    The library where we will put the PCell into
    """

    def __init__(self):
        # Set the description
        self.description = "sky130 Pcells"

    # Create the PCell declarations
        # MOS DEVICES
        self.layout().register_pcell("pfet", pfet())
        self.layout().register_pcell("nfet", nfet())
        self.layout().register_pcell("fet_array", fet_array())   # multiplier arrays (fet_array_layout)

        # The fixed-layout devices (BJT, VPP capacitor, photodiode, RF) are read from the PDK's
        # GDS files in fixed_devices/ beside this file. This repository does not carry them: such a
        # PCell is registered only where its files are (a PDK's own cells directory has them, and
        # so the Arjita image's KLayout; the placer draws none of these devices).

        # BJT
        if _fixed.BJT_NPN_DEV:
            self.layout().register_pcell("npn_bjt", npn_bjt())  # npn_05v5_1p00x1p00, npn_05v5_1p00x2p00 , npn_11v0_1p00x1p00  
        if _fixed.BJT_PNP_DEV:
            self.layout().register_pcell("pnp_bjt", pnp_bjt())  # pnp_05v5_0p68x0p68 , pnp_05v5_3p40x3p40


        # CAP Devices 
        if _fixed.VPP_CAP_DEV:
            self.layout().register_pcell("cap_vpp", cap_vpp()) # VPP devices
        self.layout().register_pcell("cap_var", cap_var()) # varactor devices 
        self.layout().register_pcell("mim_cap", mim_cap()) # mim cap devices
    

        # DIODE DEVICES

        if _fixed.PHOTO_D_DEV:
            self.layout().register_pcell("photodiode", photo_diode())
        self.layout().register_pcell("n_diode", n_diode())
        self.layout().register_pcell("p_diode", p_diode())
        

        # RF Devices 
        if _fixed.RF_MOSFET_DEV:
            self.layout().register_pcell("rf_mosfet", rf_mosfet())   # rf mosfets 
        if _fixed.RF_BJT_DEV:
            self.layout().register_pcell("rf_bjt", rf_bjt())   # rf bjt 
        if _fixed.RF_COILS_DEV:
            self.layout().register_pcell("rf_coils", rf_coils())   # rf coils 
        self.layout().register_pcell("ind_spiral", ind_spiral())   # centre-tapped spiral inductor

        
        # vias 
        self.layout().register_pcell("vias_gen", vias_gen())   # vias generator 
        self.layout().register_pcell("guard_ring_gen", guard_ring_gen())   # vias generator 

        # Resistor 
        self.layout().register_pcell("res_diff", res_diff())   # Res diff generator 
        self.layout().register_pcell("res_poly", res_poly())   # Res poly generator 
        self.layout().register_pcell("res_metal", res_metal())   # Res metal generator 
        self.layout().register_pcell("res_serpentine", res_serpentine())   # folded res_generic_po (the placer's meanders)

        # Register us with the name "skywater130".
        self.register("skywater130")
