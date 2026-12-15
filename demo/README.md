# Arjita demo: four circuits, in order

Each folder holds one schematic and its own `README.md` with the steps. Do them in order: the second uses what the first one saves, and the fourth what the third saves.

| Folder | Circuit | What it shows |
|---|---|---|
| `1_inverter/` | a CMOS inverter, 2 transistors, each with a multiplier of 2 | the whole flow on the smallest circuit, then **Save schematic as topology**: the inverter becomes a pattern called `INVERTER` |
| `2_strongarm_latch/` | a StrongARM latch with an inverter on each output, 15 transistors | **Detect primitives** now finds the two inverters (`INVERTER1`, `INVERTER2`) beside the built-in pairs; a symmetric placement with interleaved pairs, a power grid |
| `3_ota/` | a five-transistor OTA | a layout mirrored about an axis (`symm=`), with interleaved pairs and a power grid, then **Save schematic as topology**: the pattern `OTA` keeps the symmetry |
| `4_ldo/` | a unity-gain LDO, 8 devices with multipliers up to 40 | **Detect primitives** finds its error amplifier as `OTA1` and gives it the saved symmetry; interleaved mirrors and input pair, a power grid, a 40x pass device |

Every circuit goes the same way: xschem **Arjita > Place & Legalize...** and **Place** in its dialog, then in KLayout **Arjita > Route All Nets** and **Sky130 > Run Magic LVS (placement)**. The latch, the OTA and the LDO also get a power grid before routing.

## Before you start

In the Arjita image (`srampr/arjita-public:latest`; `../docker/README.md` has the `docker run` line) everything is set up: copy this `demo/` folder to the one the container shares with your machine (`~/arjita`) and start.

From a checkout of this repository, once:

    source env.sh       # every shell
    ./install.sh        # builds the router, links the KLayout macros and PCells, prints the xschemrc lines

and add the lines `install.sh` prints to `~/.xschem/xschemrc`. xschem then has an **Arjita** menu, and KLayout an **Arjita** menu beside its **Sky130** one.

Each README starts xschem from inside its folder (`cd 1_inverter && xschem inverter.sch`). Everything the flow writes goes beside the schematic.

## What the flow writes, and starting over

- `arjita_work/`: the netlist, the placement and the logs.
- `<schematic>.oas`: the layout, saved by the KLayout that Place & Legalize starts (plus `<schematic>.oas.arjita.json` once you save it).
- `topologies.yaml`: written by Save schematic as topology (folders 1 and 3), copied by hand into folders 2 and 4.

To run a demo again from the start, close xschem and KLayout and delete those from its folder.

## Timings

Measured on a 24-core machine, first run (nothing cached): placing takes about 2 s (inverter), 10 s (latch), 2 s (OTA) and 5 s (LDO); routing each takes about a second. All four come out with no Magic or KLayout DRC errors, and LVS says "Circuits match uniquely."
