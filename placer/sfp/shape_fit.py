"""A block's cell candidates as one curve, (W - w0) * (H - h0) = K, for the
continuous cell choice (sfp.nlp._ShapeSearch). A finger array of nf fingers
in R rows is W = a + b nf / R, H = c + d R -- exactly this curve with
w0 = a, h0 = c, K = b d nf; a capacitor's or a resistor bank's fixed
overhead (contacts, guard ring, halo) is the same pair of offsets. With the
offsets 0 it is the plain W * H = A the continuous choice first used, which
put a serpentine's 15 and 21 um2 cells on one area."""
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class ShapeCurve:
    w0: float
    h0: float
    K: float
    lo: float          # ln((W - w0) / (H - h0)) bounds: the candidates' range
    hi: float

    def size(self, r):
        """(W, H) at core log aspect r."""
        return self.w0 + np.sqrt(self.K * np.exp(r)), self.h0 + np.sqrt(self.K * np.exp(-r))

    def aspect(self, W, H):
        """Core log aspect of (W, H), clipped into [lo, hi]."""
        return float(np.clip(np.log((W - self.w0) / (H - self.h0)), self.lo, self.hi))


def _residual(W, H, w0, h0):
    a = np.log((W - w0) * (H - h0))
    return float(np.sum((a - a.mean()) ** 2)), float(np.exp(a.mean()))


def fit(dims, grid=41, frac=0.9, offsets=True):
    """ShapeCurve through `dims` [(W, H), ...] (one block's candidates):
    least squares of ln((W - w0)(H - h0)) against its mean over
    0 <= w0 < frac * min W, 0 <= h0 < frac * min H (a coarse grid, then a
    finer one about the best point). Fewer than three distinct sizes leave
    the offsets underdetermined: w0 = h0 = 0, K their geometric mean area --
    as `offsets` False does for any count (the plain W * H = A)."""
    W = np.array([d[0] for d in dims], dtype=float)
    H = np.array([d[1] for d in dims], dtype=float)
    best = (_residual(W, H, 0.0, 0.0)[0], 0.0, 0.0)
    if offsets and len(set(zip(W, H))) >= 3:
        wmax, hmax = frac * W.min(), frac * H.min()
        cw, ch, sw, sh = wmax / 2, hmax / 2, wmax / 2, hmax / 2
        for _ in range(3):
            for w0 in np.linspace(max(cw - sw, 0.0), min(cw + sw, wmax), grid):
                for h0 in np.linspace(max(ch - sh, 0.0), min(ch + sh, hmax), grid):
                    res = _residual(W, H, w0, h0)[0]
                    if res < best[0] - 1e-15:
                        best = (res, float(w0), float(h0))
            cw, ch = best[1], best[2]
            sw, sh = 2 * sw / (grid - 1), 2 * sh / (grid - 1)
    _res, w0, h0 = best
    K = _residual(W, H, w0, h0)[1]
    r = np.log((W - w0) / (H - h0))
    return ShapeCurve(w0, h0, K, float(r.min()), float(r.max()))


def nearest(dims, W, H):
    """Index of the candidate nearest (W, H) in (ln W, ln H)."""
    return min(range(len(dims)), key=lambda k: (np.log(dims[k][0] / W)) ** 2 + (np.log(dims[k][1] / H)) ** 2)


def neighbours(dims, curve, k):
    """Candidate `k` and the ones next to it along `curve` (by core log
    aspect): the cells a snapped continuous shape is legalized among."""
    order = sorted(range(len(dims)), key=lambda i: curve.aspect(*dims[i]))
    at = order.index(k)
    return sorted(order[max(at - 1, 0):at + 2])
