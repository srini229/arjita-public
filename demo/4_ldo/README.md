# 4. LDO: the saved OTA is found, and brings its symmetry

`ldo.sch` is a unity-gain LDO (`VOUT` = `VREF`): a five-transistor error amplifier driving a pfet pass device. Every ratio is a multiplier:

| Devices | Role | Size |
|---|---|---|
| `MREF`, `MTAIL`, `MBLEED` | bias mirror, 1 : 4 : 10 | W=2, nf=2, L=0.5, mult 1 / 4 / 10 |
| `MN0`, `MN1` | input pair | W=4, nf=4, L=0.5, mult 2 |
| `MP0`, `MP1` | mirror load | W=4, nf=4, L=0.5, mult 2 |
| `MPASS` | pass device | W=10, nf=4, L=0.15, mult 40 |

The error amplifier (`MN0`, `MN1`, `MP0`, `MP1`, `MTAIL`) is the OTA of `../3_ota` with other names, sizes and multipliers, on the supply `VCC`. The schematic says nothing about its symmetry: no device has a `symm=` property.

Do `../3_ota` first: this demo needs the `topologies.yaml` it saves.

## Detect primitives, before and after

1. Open it from this folder:

       xschem ldo.sch

2. Tick **Arjita > Detect primitives** (Ctrl+Shift+D). With only the built-in topologies it reports:

       CM1  current mirror: MREF, MTAIL, MBLEED
       CM2  current mirror: MP1, MP0
       DP1  differential pair: MN0, MN1

3. Bring the OTA's topology here. Detect primitives reads the `topologies.yaml` beside the schematic:

       cp ../3_ota/topologies.yaml .

4. Detect again: untick **Arjita > Detect primitives**, which clears the first detection, and tick it once more (Ctrl+Shift+D twice). Two more lines:

       OTA1  ota: MP1, MP0, MN1, MN0, MTAIL
       OTA1  symmetric about V1 (symm=)

   The amplifier is found as one OTA, and the symmetry saved with the topology is written into its devices. Select `MN0` and press `q`: it now has `topo=DP1:a,OTA1:min2` and `symm=V1:min1_min2`, with `symm_auto=1` to mark the symmetry as written by the detection. `MP0` and `MP1` share `V1:mld1_mld2`, and `MTAIL` has `V1:mtail`, alone on its label, so it sits on the axis. Unticking **Arjita > Detect primitives** (Ctrl+Shift+D again) removes the tags and this symmetry.

If step 2 already lists `OTA1`, an `OTA` entry is already in `~/.config/sfp/topologies.yaml` on this machine.

## What else the schematic asks of the layout

Select a device or a pin and press `q` to see these properties:

- `interleave=cm2` on the bias mirror, `interleave=dp1` on the input pair, `interleave=cm1` on the load: the devices of a group are drawn as one common-centroid array.
- `pwr_grid=1` on the `VCC` and `VSS` pins: these two nets get a power grid.

To set them yourself on another circuit: select devices and **Arjita > Interleave selection as group...** (Ctrl+Shift+I); select a supply pin and **Arjita > Toggle power-grid** (Ctrl+Shift+G). **Arjita > Set symmetry** (Ctrl+Shift+Y) sets a `symm=` by hand, as the OTA's schematic has.

## Place, route, check

5. **Arjita > Place & Legalize...** (Ctrl+Shift+P), then **Place**: about 5 s the first time. KLayout opens with four arrays, each a live `fet_array` PCell: the bias mirror, the input pair, the load, and the pass device in 8 rows. The first three are centred on one vertical axis: the OTA's symmetry. Double-click an array to see its rows and arrangement.

6. In KLayout, **Arjita > Generate Power Grid**, and OK in its dialog: straps for `VCC` and `VSS` over the layout. Do this before routing, so the supplies route to the grid.

7. **Arjita > Route All Nets**, and OK in its dialog.

8. **Sky130 > Run Magic LVS (placement)**. Expect "Circuits match uniquely."
