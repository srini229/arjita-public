# 1. Inverter: the whole flow, then save it as a topology

`inverter.sch` is a CMOS inverter: `MP` (pfet, W=2, nf=4, mult=2) and `MN` (nfet, W=1, nf=2, mult=2), L=0.15, with pins `VDD`, `VSS`, `IN` and `OUT`. Every finger is 0.5 um wide, and `mult=2` makes each transistor two such devices in parallel: eight fingers of pfet and four of nfet in all. The supplies are drawn as `iopin`s: that is how the flow knows which nets are supplies.

`MP` carries `symm=V1:inv1` and `MN` `symm=V1:inv2` (select one and press `q` to see it). A device alone on its label sits on the vertical axis `V1`, so the two transistors are centred on one axis. (Two devices with the same label would be a pair, mirror images of each other about the axis.)

## Place, route, check

1. Open it from this folder:

       xschem inverter.sch

2. **Arjita > Place & Legalize...** (Ctrl+Shift+P), then **Place** in its dialog (or Return). The dialog's other settings (Auto place on save, the effort, From scratch) can stay as they are. After a few seconds xschem says "sfp: placed" and KLayout opens with the two transistors as live PCells, one above the other and centred on the same vertical axis, each in its own ring. The placer chooses how a multiplier's copies are drawn: `MP`'s two are two rows of four fingers (a `fet_array` PCell), `MN`'s two share one row of four.

3. In KLayout, **Arjita > Route All Nets**, and OK in its dialog. Four nets are routed: `IN`, `OUT`, `VDD`, `VSS`.

4. **Sky130 > Run Magic LVS (placement)**. Expect "Circuits match uniquely." Magic extracts every finger as a transistor of its own, twelve here; the parallel ones are merged before they are compared with the schematic's two.

## Save the inverter as a topology

5. Back in xschem, **Arjita > Save schematic as topology...**. It asks for a tag and offers `INVERTER`: press Return.

   xschem answers "saved INVERTER (2 devices) to .../1_inverter/topologies.yaml".

6. Look at what it wrote:

       cat topologies.yaml

   ```yaml
   topologies:
   - tag: INVERTER
     name: inverter
     devices:
       mp: {type: pfet, d: $OUT, g: $IN, s: $VDD}
       mn: {type: nfet, d: $OUT, g: $IN, s: $VSS}
     constraints:
       distinct:
       - [$OUT, $IN, $VDD, $VSS]
       supply: [$VDD, $VSS]
       not_supply: [$OUT, $IN]
     symmetry:
     - axis: V
       pairs: []
       selfsym: [mp, mn]
   ```

   The schematic has become a pattern. Each transistor is a role, named after the instance (`mp`, `mn`). Each net is a variable: wherever `$OUT` appears it must be the same net. `$VDD` and `$VSS` must be supplies, `$IN` and `$OUT` must not be. Nothing is said about sizes, so an inverter of any size fits.

   `symmetry` is the schematic's `symm=`, by role: wherever the inverter is found, its two devices are put on one axis like this, unless they already have a `symm=` of their own.

From now on **Arjita > Detect primitives** finds `INVERTER` in every schematic of this folder. The next demo takes the file to another folder.
