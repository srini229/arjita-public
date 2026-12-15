# 2. StrongARM latch: the saved inverter is found as a primitive

`strongarm_latch.sch` is a StrongARM latch with an inverter on each output, 15 transistors:

| Devices | Role |
|---|---|
| `MTAIL` | clocked tail switch |
| `MIN1`, `MIN2` | input pair (`INP`, `INN`) |
| `MNL1`, `MNL2` and `MPL1`, `MPL2` | cross-coupled nfets and pfets; the latch nodes are `X` and `Y` |
| `MPR1`..`MPR4` | precharge switches on `X`, `Y` and the internal nodes `P`, `Q` |
| `MPB1`/`MNB1` and `MPB2`/`MNB2` | the two output inverters: `X` to `OUTP`, `Y` to `OUTN` |

Every transistor is W=4, nf=4, L=0.15, except the output inverters: pfet W=4, nfet W=2, both nf=2.

Do `../1_inverter` first: this demo needs the `topologies.yaml` it saves.

## Detect primitives, before and after

1. Open it from this folder:

       xschem strongarm_latch.sch

2. Tick **Arjita > Detect primitives** (Ctrl+Shift+D). With only the built-in topologies it reports:

       XC1  cross-coupled pair: MPL1, MPL2
       DP1  differential pair: MIN1, MIN2
       MP1  matched pair (common gate/source): MPR1, MPR3, MPR2, MPR4

   The four inverter transistors are not in any group.

3. Bring the inverter's topology here. Detect primitives reads the `topologies.yaml` beside the schematic:

       cp ../1_inverter/topologies.yaml .

   (To have `INVERTER` in every folder instead, copy its entry into `~/.config/sfp/topologies.yaml`.)

4. Detect again: untick **Arjita > Detect primitives**, which clears the first detection, and tick it once more (Ctrl+Shift+D twice). Four more lines:

       INVERTER1  inverter: MPB1, MNB1
       INVERTER2  inverter: MPB2, MNB2
       INVERTER1  symmetry not applied: MPB1, MNB1 already has your own symm=
       INVERTER2  symmetry not applied: MPB2, MNB2 already has your own symm=

   Each group is highlighted in its own colour, and each device carries its group and role in its `topo` property: select `MPB1` and press `q` to see `topo=INVERTER1:mp`. Unticking **Arjita > Detect primitives** (Ctrl+Shift+D again) removes the highlights and the tags.

   The last two lines: the saved inverter would put its pfet and its nfet on an axis of their own, but this schematic already pairs the two inverters with each other (`MPB1` with `MPB2`, `MNB1` with `MNB2`), and a `symm=` of your own is never written over.

If step 2 already lists `INVERTER1` and `INVERTER2`, an `INVERTER` entry is already in `~/.config/sfp/topologies.yaml` on this machine.

Why only the output inverters: the saved pattern asks for the nfet's source on a supply. `MNL1` and `MPL1` also share a gate and a drain, but `MNL1`'s source is the internal node `P`, so they are not an inverter to the pattern (`MPL1`, `MPL2` are the cross-coupled pair `XC1`).

## What the schematic asks of the layout

Select a device or a pin and press `q` to see these properties:

- `symm=` on every transistor. Two devices with the same label are mirror images of each other about the vertical axis `V1`: `V1:in`, `V1:nl`, `V1:pl`, `V1:pre_out`, `V1:pre_int`, `V1:inv_n`, `V1:inv_p`. `MTAIL` is alone on its label (`V1:tail`), so it sits on the axis.
- `interleave=xc1` on `MPL1`/`MPL2`, `interleave=mp1` on `MPR1`/`MPR2`, `interleave=mp2` on `MPR3`/`MPR4`: the two devices of a group are drawn as one common-centroid array.
- `pwr_grid=1` on the `VDD` and `VSS` pins: these two nets get a power grid.

## Place, route, check

5. **Arjita > Place & Legalize...** (Ctrl+Shift+P), then **Place**: about 10 s the first time. KLayout opens with three arrays, each a live `fet_array` PCell (the cross-coupled pfets and the two precharge pairs), centred on one vertical axis. The other transistors are mirrored about that axis in pairs, with `MTAIL` on it.

6. In KLayout, **Arjita > Generate Power Grid**, and OK in its dialog: straps for `VDD` and `VSS` over the layout. Do this before routing, so the supplies route to the grid.

7. **Arjita > Route All Nets**, and OK in its dialog. The router is told which nets mirror each other. `OUTP`/`OUTN` come out as exact mirror images, and `CLK` and `TAIL` symmetric about the axis. `P`/`Q` and `X`/`Y` are mirrored only in part: they also run through the interleaved arrays, where the fingers of the two nets alternate.

8. **Sky130 > Run Magic LVS (placement)**. Expect "Circuits match uniquely."
