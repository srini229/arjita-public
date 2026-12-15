# Arjita

Analog layout tools for sky130: a placer driven from xschem, a router driven from KLayout, and the `.arjita` design bundle with its launcher.

This repository holds only what the tools need to run, and the Docker image that carries them (`srampr/arjita-public` on Docker Hub). It is cut from a larger development repository, called the full repository below, which is not public: the tests, benchmarks, experiments, design notes and larger examples stay there (`VERSIONS` says which commit this was taken from). Comments in the code that cite `docs/...`, `tests/...` or `test/...` refer to files there.

| Directory | What |
|---|---|
| `placer/` | the placer (`place.py`, `sfp/`), the xschem flow (`bench/circuits/xschem_place.py`, `hier_place.py`), xschem's **Arjita** menu (`bench/circuits/xschem_macros/*.tcl`), the xschem <-> KLayout link and its KLayout macros (`bench/circuits/arjita_link.py`, `bench/circuits/klayout_macros/`), the device-cell generators (`bench/primitives/`), the sky130 PCells (`bench/pdk/sky130_klayout_pdk/python/cells`) and the sky130 layer table (`bench/primitives/lib/sky130.layers.json`) |
| `router/` | `hanan_router` (C++, `make`), its KLayout-side Python (`bin/`) and KLayout macros (`klayout/pymacros/*.lym`: Generate Power Grid, Create Corridor, Route Net, Route All Nets, Route Hierarchy, Nets Panel, Route as Bus..., Run Magic LVS (placement), the net right-click; `klayout/README.md`) |
| `gui/` | the `.arjita` bundle: the `arjita_bundle` package, `bin/arjita` (pack / unpack / info) and `bin/arjita-gui` (the launcher) |
| `docker/` | the EE5311 + Arjita image, built from this repository (`/opt/arjita/{placer,router,gui}`) and published as `srampr/arjita-public`, and `check-image.sh`, which runs the four demos in it |
| `demo/` | four circuits to do in order: inverter, StrongARM latch, five-transistor OTA, LDO |
| `env.sh` | the environment: `ARJITA_ROOT`, `SFP_ROOT`, `HANAN_ROUTER_DIR`, `HANAN_LAYERS_JSON`, `MAGIC_LVS_SCRIPT`, `PATH` (+ `gui/bin`, `router`), `PYTHONPATH` (+ `gui`, `placer`); computed from its own location |
| `install.sh` | builds the router, links the KLayout macros and PCells into `~/.klayout`, prints the xschemrc lines |

## Quick start

In the Arjita image everything is installed (`docker/README.md`). From a checkout:

    source env.sh          # every shell (add it to ~/.bashrc)
    ./install.sh           # build the router; link the KLayout macros into
                           # ${KLAYOUT_HOME:-~/.klayout}/pymacros and the sky130
                           # PCells into .../python/cells; print the xschemrc lines

Add the lines `install.sh` prints to `~/.xschem/xschemrc` (after the PDK's xschemrc is sourced):

    append XSCHEM_LIBRARY_PATH :<repo>/placer/bench/circuits/xschem_symbols
    append user_startup_commands {
      source <repo>/placer/bench/circuits/xschem_macros/symm_shortcut.tcl
      source <repo>/placer/bench/circuits/xschem_macros/sfp_place.tcl
    }

Then:

    cd demo/1_inverter && xschem inverter.sch    # Arjita > Place & Legalize... (demo/README.md)
    arjita-gui [design.arjita]                   # open a design like a document
    arjita pack <top>.sch -o designs             # bundle a design (every level)

`install.sh` replaces what it finds: a macro symlink of the same name is repointed (the old target is reported), a regular file is left alone and reported; a `python/cells` directory is moved aside, never deleted. `--no-cells` skips the PCells, `--no-build` the router.

## Requirements

- Python 3 with numpy, scipy, pyyaml, ruamel.yaml, gdstk, the `klayout` module, ortools and z3-solver; PyQt5 for the launcher.
- g++ with OpenMP and the Boost headers, for the router.
- xschem, KLayout 0.30, Tcl; Magic and netgen for LVS; the sky130 PDK (`$PDK_ROOT`).

Nothing else is needed by what the menus run. A few options of the placer's own command line (`placer/place.py`) want more, and say so when asked for without it:

| Module | For |
|---|---|
| matplotlib | `analytical_placer.py --plot`, `--seed-from-box-packer` |
| plotly | `pythonic_placer_wrapper.py --draw` |
| python-mip with Gurobi | the placers `pythonic-ilp` and `pythonic-enum` |
| gurobipy | legalization with Gurobi (it uses HiGHS from scipy otherwise) |
| kahypar | `pythonic_placer_wrapper.py --enable-partitioning`. KaHyPar's preset `config/cut_kKaHyPar_sea20.ini` is not bundled, since KaHyPar is GPL-3.0: set `KAHYPAR_INI` to it, or copy it into `placer/scripts/` |

## How the parts find each other

By this layout, their own checkout first: a shell may still set `$HANAN_ROUTER_DIR`, `$SFP_ROOT` or `$ARJITA_ROOT` to another copy.

- The launcher's `bin/` puts `../placer` on `sys.path`.
- xschem's and KLayout's Export run `<placer>/../gui/bin/arjita`, else `$ARJITA_ROOT/gui/bin/arjita`.
- The KLayout macros find the placer through their own file (an installed symlink is followed), else `$SFP_ROOT`.
- The router's macros take `hanan_router` and their Python modules from `<repo>/router` beside them, else `$PATH` / `$HANAN_ROUTER_DIR` (`router/klayout/README.md`), and the layers from `$HANAN_LAYERS_JSON`, else `placer/bench/primitives/lib/sky130.layers.json`.

The variables serve a copied macro (the Docker image copies them). Tools started without `env.sh` get this repository's paths anyway: the launcher and xschem's KLayout launches set them as `env.sh` would, and say so in one line when they replace an inherited value that names an incomplete checkout.

The flow is described in `placer/bench/circuits/README.md` (the link, incremental placement, bundles, the launcher) and `router/klayout/README.md` (the routing macros); `router/README.md` has the router's own command line, rules and log.

## Docker image

    docker pull srampr/arjita-public:latest    # the image of main's newest commit, amd64 and arm64

Its desktop is reached with a VNC client or, in a browser, through noVNC (port 6080); `docker/README.md` has the `docker run` line and the folder it shares. To build and check it here:

    cd docker && ./build.sh       # builds srampr/ee5311_iitm:jul_nov_2026-arjita from the committed tree
    ./check-image.sh [image]      # places, routes and runs LVS on the four demos in it

`.github/workflows/docker-image.yml` does both for amd64 and arm64 on every push to `main` and pushes the result to Docker Hub as `srampr/arjita-public:latest`.

## What differs from the full repository

Every other file is a copy. These were changed so that nothing here points at something that is not:

| File | Change |
|---|---|
| `placer/pythonic_placer_wrapper.py` | python-mip and plotly are imported when first used, not at the top: the CP-SAT placer and the analytical placer need neither |
| `placer/place.py`, `placer/bench/circuits/xschem_place.py` | the placers `portfolio` and `sk-analytical` are gone (their code, the benchmark harness and `sk_placer`, is not here) |
| `placer/bench/pdk/sky130_klayout_pdk/python/cells/__init__.py` | a fixed-layout PCell (BJT, VPP, photodiode, RF) is registered only where the PDK's GDS files for it are (`fixed_devices/`, not carried: 10 MB the flow never draws) |
| `placer/bench/pdk/link_klayout_cells.sh`, `install.sh` | `install.sh` also links the PCells; the link script carries an existing `fixed_devices/` over |
| `router/Makefile` | builds and cleans only (the test, coverage and profile-guided targets ran files that are not here) |
| `docker/Dockerfile`, `docker/build.sh` | matplotlib, shapely, plotly and python-mip are not installed; each part's whole directory is staged. Since then, here: the folder a container shares with its host is `~/arjita` (there, the base image's `~/ee5311`) |
| `demo/*/*.sch` | the committed schematics (the full repository's working copy had edits from trying them). Since then, here and there: `1_inverter/inverter.sch` has `mult=2` on both transistors with W and nf halved, the same inverter, so the first demo also takes a multiplier through placement and LVS |
| the READMEs, `VERSIONS`, `.gitignore` | rewritten or trimmed to what is here |

New here: `.github/workflows/docker-image.yml`, `docker/check-image.sh` and `docker/check/`, and `docker/patches/` (a fix to the base image's converter behind the course's Sky130 > Run Magic LVS, applied when the image is built; `docker/README.md`).

## Licence

Arjita is Copyright (c) 2026 Indian Institute of Technology Madras and distributed under the Boost Software License 1.0: `LICENSE`. (`placer/LICENSE` and `router/LICENSE.md` are the same text.)

What others wrote keeps its own licence:

| Part | Licence |
|---|---|
| `router/include/nlohmann/` (JSON for Modern C++, Niels Lohmann) | MIT: `LICENSE.MIT` there. The pieces by other authors inside it carry their own notices |
| `router/src/polygon/` (Boost.Polygon) | Boost Software License 1.0, the same licence text; its files name their own copyright holders |
| `router/src/RTree.h` | from superliminal.com: its header names the source |
| the sky130 PCells in `placer/bench/pdk/sky130_klayout_pdk/python/cells/` with Mabrains' notice at the top | Apache 2.0: `placer/bench/pdk/sky130_klayout_pdk/LICENSE`. The six changed here say so under that notice. The files in that folder without Mabrains' notice are Arjita's, under the Boost licence |
