# 3. Five-transistor OTA: a symmetric layout, saved with the topology

`ota.sch` is a five-transistor OTA with pins `VDD`, `VSS`, `INP`, `INN`, `VB` and `OUT`:

| Devices | Role | Size |
|---|---|---|
| `MIN1`, `MIN2` | input pair (`INP`, `INN`) | nfet, W=4, nf=4, L=0.5 |
| `MLD1`, `MLD2` | mirror load: `MLD1` is the diode (node `X`), `MLD2` drives `OUT` | pfet, W=4, nf=4, L=0.5 |
| `MTAIL` | tail current source, its gate on `VB` | nfet, W=4, nf=4, L=0.5 |

The schematic also says what it asks of the layout. Select a device or a pin and press `q` to see it:

- `symm=V1:in` on `MIN1` and `MIN2`, `symm=V1:load` on `MLD1` and `MLD2`: two devices with the same label are mirror images of each other about the vertical axis `V1`.
- `symm=V1:tail` on `MTAIL`: alone on its label, so it sits on the axis.
- `interleave=dp1` on `MIN1`/`MIN2`, `interleave=cm1` on `MLD1`/`MLD2`: the two devices of a group are drawn as one common-centroid array.
- `pwr_grid=1` on the `VDD` and `VSS` pins: these two nets get a power grid.

## Place, route, check

1. Open it from this folder:

       xschem ota.sch

2. **Arjita > Place & Legalize...** (Ctrl+Shift+P), then **Place**. KLayout opens with two arrays, each a live `fet_array` PCell (the load and the input pair), and the tail, all three centred on one vertical axis.

3. In KLayout, **Arjita > Generate Power Grid**, and OK in its dialog: straps for `VDD` and `VSS` over the layout. Do this before routing, so the supplies route to the grid.

4. **Arjita > Route All Nets**, and OK in its dialog.

5. **Sky130 > Run Magic LVS (placement)**. Expect "Circuits match uniquely."

## Save the OTA as a topology

6. Back in xschem, **Arjita > Save schematic as topology...**. It offers the tag `OTA`: press Return.

   xschem answers "saved OTA (5 devices) to .../3_ota/topologies.yaml".

7. Look at what it wrote:

       cat topologies.yaml

   ```yaml
   topologies:
   - tag: OTA
     name: ota
     devices:
       mld1: {type: pfet, d: $X, g: $X, s: $VDD}
       mld2: {type: pfet, d: $OUT, g: $X, s: $VDD}
       min1: {type: nfet, d: $X, g: $INP, s: $TAIL}
       min2: {type: nfet, d: $OUT, g: $INN, s: $TAIL}
       mtail: {type: nfet, d: $TAIL, g: $VB, s: $VSS}
     constraints:
       distinct:
       - [$X, $VDD, $OUT, $INP, $TAIL, $INN, $VB, $VSS]
       supply: [$VDD, $VSS]
       not_supply: [$X, $OUT, $INP, $TAIL, $INN, $VB]
       matched:
       - [mld1, mld2]
       - [min1, min2]
     symmetry:
     - axis: V
       pairs:
       - [mld1, mld2]
       - [min1, min2]
       selfsym: [mtail]
   ```

   As for the inverter, each transistor is a role and each net a variable. `interleave=` and `pwr_grid=` are not part of a topology. Two parts come from the `symm=` properties:

   - `matched`: the two devices of a symmetric pair that the schematic draws alike must be alike wherever the pattern is found (same model, L, finger width and total number of fingers). Nothing is said about the size itself, or about the tail's.
   - `symmetry`: the schematic's symmetry, by role. Every circuit in which the OTA is found gets it.

The next demo takes the file to the LDO, whose error amplifier is this OTA in other sizes.
