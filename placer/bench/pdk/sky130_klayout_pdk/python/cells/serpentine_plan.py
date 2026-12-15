"""Serpentine (meander) poly resistor arithmetic, shared by the res_serpentine
PCell and the placer's generator (bench/primitives/gen_serpentine.py loads it
by file path). Plain Python, no KLayout.

Resistance: the body keeps the straight resistor's square count,
    legs * leg / w + sum(gaps) / w + (legs - 1) * 2 * CORNER_SQ = L / w,
each U-turn being its gap of straight poly between two 90-degree corners
(CORNER_SQ squares each). leg_length() solves that for `leg`.

poly.9 (Magic's mrp1 rules): the resistor body -- poly under the 66/13
marker -- keeps 0.48 um from any other poly and from diffusion. The two
end legs' contact heads are such other poly, level with the neighbouring
leg's body (2 legs) or U-turn (3 or more): the first and last gaps are at
least HEAD_GAP_NM wide. The guard ring's tap keeps RES_TAP_NM from the
body.
"""
# squares in a 90-degree bend of a uniform-width line: 0.5, Magic's extraction
# (its centre-line length; the field solution is ~0.56) -- with 0.56 Magic
# read 7 legs of a 55.75 um resistor as l=55.47 and 18 legs as 55.02, a
# netgen property error; 0.5 is what LVS checks against
CORNER_SQ = 0.5
SPACE_NM = 250            # leg to leg (poly.2: 0.21)
SPACE_MIN_NM = 210
# The res_poly PCell coerces a res_generic_po's len up to 1.65 um
# (res_poly_klayout_panel.L_MIN), and each leg is cut from a PCell of the
# leg's length: a shorter leg would silently come out 1.65 long (30 legs of
# a 55.75 um resistor drew 30 x 1.65 instead of 30 x 1.28)
LEG_MIN_UM = 1.65
RING_CLEAR_NM = 300       # content (heads' npc) to the ring's inner edge
HEAD_GAP_NM = 480         # poly.9: resistor body to other poly (an end leg's head)
RES_TAP_NM = 480          # poly.9: resistor body to diffusion (the ring's tap)
REV = 2                   # the drawing's revision, in the generator's sidecar: 2 = poly.9 gaps


def gaps(legs, space_nm=SPACE_NM):
    """The legs' gaps (nm), first to last: `space_nm`, the first and last at
    least HEAD_GAP_NM."""
    out = [space_nm] * (legs - 1)
    if out:
        out[0] = out[-1] = max(space_nm, HEAD_GAP_NM)
    return out


def leg_length(l_um, w_um, legs, space_nm=SPACE_NM):
    """Each leg's straight body length (um) so `legs` legs keep L / w squares."""
    leg = (l_um - sum(gaps(legs, space_nm)) / 1000.0 - (legs - 1) * 2 * CORNER_SQ * w_um) / legs
    if leg < max(LEG_MIN_UM, 2 * w_um):
        raise ValueError(f"L={l_um} um is too short for {legs} legs")
    return leg


def max_legs(l_um, w_um, space_nm=SPACE_NM, limit=256):
    """The most legs an L x w resistor folds into (0: too short for even one)."""
    best = 0
    for legs in range(1, limit + 1):
        try:
            leg_length(l_um, w_um, legs, space_nm)
        except ValueError:
            break
        best = legs
    return best
