# syntax=docker/dockerfile:1
# EE5311 image + the Arjita analog layout tools, from the Arjita repository
# (one repository, installed as /opt/arjita/{placer,router,gui}):
#   placer  analytical placer, xschem "Arjita" menu (Place & Legalize, Set
#           symmetry, Toggle power-grid net), live-PCell KLayout macro, the
#           xschem <-> KLayout link macros
#   router  router binary + KLayout macros (Route Net, Route All Nets, Create
#           Corridor, Generate Power Grid, Nets Panel)
#   gui     the .arjita bundle CLI (arjita) and launcher (arjita-gui)
#
# Build with ./build.sh: it stages src/{placer,router,gui}.tar from the
# repository's COMMITTED tree (git archive), so nothing untracked in the
# working copy can reach the image.

ARG BASE=srampr/ee5311_iitm:jul_nov_2026

# ---- hanan_router (C++; the base image has no compiler) ----
FROM debian:13 AS router
# libboost-dev: Boost.Polygon headers (header-only; the binary links only -lm)
RUN apt-get update && apt-get install -y --no-install-recommends g++ make libboost-dev \
    && rm -rf /var/lib/apt/lists/*
ADD src/router.tar /build/router
# MARCH replaces the Makefile's "-march=native -fopenmp": a native build would
# only run on CPUs like the build host's; keep OpenMP.
RUN make -C /build/router -j"$(nproc)" MARCH=-fopenmp hanan_router \
    && test -x /build/router/hanan_router


# ---- wheels PyPI has no binary of for the target: gdstk on arm64 (built
#      from source here; the base image has no compiler). Empty on amd64. ----
FROM debian:13 AS wheels
ARG TARGETARCH
RUN mkdir /wheels && if [ "$TARGETARCH" = arm64 ]; then \
       apt-get update && apt-get install -y --no-install-recommends python3-pip python3-dev \
         g++ cmake make zlib1g-dev libqhull-dev \
       && pip3 wheel --no-deps -w /wheels gdstk \
       && rm -rf /var/lib/apt/lists/*; fi


FROM ${BASE}
ARG TARGETARCH

# Python deps of the flow, and nothing else. KLayout's own Python module
# (klayout.db/pya, exactly the 0.30.9 the GUI runs) comes from the klayout
# deb's pymod via a .pth file; gdstk isn't packaged for Debian. numpy, scipy
# (the analytical placer; legalization with HiGHS -- no gurobipy), yaml and
# ruamel.yaml (topologies, the primitive manifest), PyQt5 (the launcher);
# ortools (CP-SAT) and z3 (its sequence pairs): the pythonic placer
# (pythonic_placer_wrapper.py), which places the small circuits -- pinned to
# the versions the placers were developed against. arm64: gdstk from the
# wheels stage (+ its qhull runtime); z3-solver 4.13.0.0, the nearest release
# with an arm64 wheel.
# Not installed, because nothing the menus run imports them (README.md,
# "Requirements", says what each is for): matplotlib, plotly, python-mip.
COPY --from=wheels /wheels /tmp/wheels
RUN Z3=4.13.3.0; EXTRA=; if [ "$TARGETARCH" = arm64 ]; then Z3=4.13.0.0; EXTRA=libqhull-r8.0; fi \
    && apt-get update && apt-get install -y --no-install-recommends \
       python3-numpy python3-scipy python3-yaml \
       python3-ruamel.yaml python3-pip python3-pyqt5 $EXTRA \
    && pip3 install --no-cache-dir --break-system-packages --find-links /tmp/wheels gdstk ortools==9.15.6755 \
         "z3-solver==$Z3" \
    && rm -rf /tmp/wheels \
    && echo /usr/lib/klayout/pymod > /usr/lib/python3/dist-packages/klayout_pymod.pth \
    && rm -rf /var/lib/apt/lists/* /usr/share/doc/* /usr/share/man/*

ADD src/placer.tar /opt/arjita/placer
ADD src/router.tar /opt/arjita/router
ADD src/gui.tar /opt/arjita/gui
COPY --from=router /build/router/hanan_router /opt/arjita/router/hanan_router
COPY src/VERSIONS /opt/arjita/VERSIONS
COPY arjita-env.sh /etc/profile.d/arjita.sh

# klayout_custom is what the entrypoint copies into a fresh ~/.klayout:
#  - our sky130 PCells replace the course's (route_to_m1 + label_pins; their
#    defaults are ours, so hand-placed FET/cap/res PCells get met1 terminals);
#  - the router's macros join its pymacros (the Arjita and Sky130 menus).
# A home restored from a saved container keeps its old ~/.klayout; see README.
RUN KC=/cad/share/pdk/sky130B/libs.tech/klayout_custom \
    # homes saved with the earlier two-repository image: their copied macros
    # and settings may name the old install paths
    && ln -s placer /opt/arjita/signal_flow_placer && ln -s router /opt/arjita/hanan_router \
    && cp -r /opt/arjita/placer/bench/pdk/sky130_klayout_pdk/python/cells/. $KC/python/cells/ \
    && cp /opt/arjita/router/klayout/pymacros/*.lym $KC/pymacros/ \
    # the xschem <-> KLayout link (Link to schematic, Open schematic, Export
    # design (.arjita)); they find the placer through $SFP_ROOT (copies: their
    # own location is no help) and the CLI through $ARJITA_ROOT
    && cp /opt/arjita/placer/bench/circuits/klayout_macros/arjita_*.lym $KC/pymacros/ \
    # the course's LVS/extract/import dialogs list only *.spice; the flow's
    # LVS netlist is <top>.lvs.sp -- offer *.sp too
    && sed -i 's/"SPICE (\*\.spice)"/"SPICE (*.spice *.sp);;All files (*)"/' \
       $KC/pymacros/run_lvs.lym $KC/pymacros/run_magic_lvs.lym $KC/pymacros/run_magic_extract.lym \
       $KC/python/import_netlist/import_netlist.py \
    # every home's xschemrc sources this PDK xschemrc: add the Arjita menu
    && printf '%s\n' '' '# Arjita: placer + router menu (added by the arjita image)' \
       'append XSCHEM_LIBRARY_PATH :/opt/arjita/placer/bench/circuits/xschem_symbols' \
       'append user_startup_commands {' \
       '  source /opt/arjita/placer/bench/circuits/xschem_macros/symm_shortcut.tcl' \
       '  source /opt/arjita/placer/bench/circuits/xschem_macros/sfp_place.tcl' \
       '}' >> /cad/share/pdk/sky130B/libs.tech/xschem/xschemrc \
    # no tclreadline prompt in the terminal: closing xschem from its window
    # leaves that terminal raw, with no echo, until `reset`
    && for v in sky130A sky130B; do \
         printf '%s\n' '' '# Arjita image: tclreadline leaves the terminal with no echo after xschem closes' \
           'set use_tclreadline 0' >> /cad/share/pdk/$v/libs.tech/xschem/xschemrc; done \
    # the Arjita launcher (gui/bin/arjita-gui) in the desktop's application menu
    && mkdir -p /usr/share/applications \
    && printf '%s\n' '[Desktop Entry]' 'Type=Application' 'Name=Arjita launcher' \
       'Comment=Open an .arjita design in xschem + KLayout' \
       'Exec=/opt/arjita/gui/bin/arjita-gui %f' 'Terminal=false' \
       'Categories=Development;Electronics;' > /usr/share/applications/arjita.desktop \
    # the folder a container shares with its host is ~/arjita here (the base
    # image's is ~/ee5311): its entrypoint makes the folder and opens the
    # desktop's terminal in it. The build stops if the entrypoint no longer
    # reads as expected.
    && grep -q '"${HOME_DIR}/ee5311"' /entrypoint.sh \
    && grep -q -- '--working-directory=${HOME_DIR}/ee5311' /entrypoint.sh \
    && sed -i -e 's|"${HOME_DIR}/ee5311"|"${HOME_DIR}/arjita"|' \
              -e 's|--working-directory=${HOME_DIR}/ee5311|--working-directory=${HOME_DIR}/arjita|' /entrypoint.sh \
    && ! grep -q '${HOME_DIR}/ee5311' /entrypoint.sh

# The course's "Sky130 > Run Magic LVS" does not show netgen's verdict: it
# shows KLayout's own comparison of Magic's netlist with the schematic in the
# LVS browser, built by /cad/share/pdk/scripts/magic_lvs_to_lvsdb.py. That
# script compared every finger (nf) and every copy (m) of a transistor as a
# device of its own and read the schematic's device without its m, so every
# layout with a multi-finger or m > 1 transistor showed as a mismatch while
# netgen (comp.out) said "Circuits match uniquely". The patch merges parallel
# devices on both sides and applies m, as netgen does. A base image that
# already has the change is left alone; one where the patch no longer applies
# stops the build.
COPY patches/magic_lvs_to_lvsdb.patch /tmp/magic_lvs_to_lvsdb.patch
RUN cd /cad/share/pdk/scripts \
    && if git apply --reverse --check /tmp/magic_lvs_to_lvsdb.patch 2>/dev/null; then \
         echo "magic_lvs_to_lvsdb.py: the base image already has this change"; \
       else git apply /tmp/magic_lvs_to_lvsdb.patch; fi \
    && rm /tmp/magic_lvs_to_lvsdb.patch

# Same as /etc/profile.d/arjita.sh, for non-login shells (docker exec).
ENV ARJITA_ROOT=/opt/arjita \
    SFP_ROOT=/opt/arjita/placer \
    HANAN_ROUTER_DIR=/opt/arjita/router \
    HANAN_LAYERS_JSON=/opt/arjita/placer/bench/primitives/lib/sky130.layers.json \
    MAGIC_LVS_SCRIPT=/opt/arjita/placer/bench/circuits/run_magic_lvs_ind.sh \
    PATH=/opt/arjita/gui/bin:/opt/arjita/router:$PATH
