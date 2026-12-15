"""Cost terms of Eq. 4 with hand-derived gradients.

Every term exposes:
    value(x, y, xsym) -> float
    grad(x, y, xsym)  -> (gx, gy, gsym)
This protocol is the seam for a future autodiff backend.
"""
import numpy as np


def lse2(a, b, gamma):
    """gamma*log(exp(a/gamma) + exp(b/gamma)); negative gamma gives smooth min.

    Max-shifted for numerical stability. The paper (Eq. 11/12) prints
    `exp(x/g) + exp(x/g)`; the second term is `b`.
    """
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    u, v = a / gamma, b / gamma
    m = np.maximum(u, v)
    return gamma * (m + np.log(np.exp(u - m) + np.exp(v - m)))


def d_lse2(a, b, gamma):
    """Partials of lse2 w.r.t. a and b: a softmax pair, summing to 1."""
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    u, v = a / gamma, b / gamma
    m = np.maximum(u, v)
    ea, eb = np.exp(u - m), np.exp(v - m)
    s = ea + eb
    return ea / s, eb / s


def lse_max0(a, gamma):
    """Smooth max(a, 0)."""
    return lse2(a, np.zeros_like(np.asarray(a, dtype=float)), gamma)


def d_lse_max0(a, gamma):
    """Partial of lse_max0 w.r.t. a."""
    return d_lse2(a, np.zeros_like(np.asarray(a, dtype=float)), gamma)[0]


def smooth_hinge(t, delta):
    """C1 one-sided hinge: 0 for t<=0, a quadratic bridge on (0, delta), then
    max(t, 0) shifted by delta/2 for t>=delta.

        t <= 0        -> 0
        0 < t < delta -> t**2 / (2*delta)
        t >= delta    -> t - delta/2

    Unlike lse_max0, this is EXACTLY zero (value and gradient) for every
    t <= 0, so it never pushes on a pair that is already separated -- the
    smoothing has compact support [0, delta] instead of an exponential tail
    that leaks into the separated region.
    """
    t = np.asarray(t, dtype=float)
    d = float(delta)
    quad = t * t / (2.0 * d)
    lin = t - d / 2.0
    return np.where(t <= 0.0, 0.0, np.where(t < d, quad, lin))


def d_smooth_hinge(t, delta):
    """Partial of smooth_hinge w.r.t. t: 0, then t/delta, then 1."""
    t = np.asarray(t, dtype=float)
    d = float(delta)
    return np.where(t <= 0.0, 0.0, np.where(t < d, t / d, 1.0))


def check_grad(term, x, y, xsym, h=1e-6):
    """Max relative error between analytic and central-difference gradients."""
    gx, gy, gs = term.grad(x, y, xsym)
    worst = 0.0
    for vec, ana in ((x, gx), (y, gy), (xsym, gs)):
        if vec is None or len(vec) == 0:
            continue
        for i in range(len(vec)):
            saved = vec[i]
            vec[i] = saved + h
            fp = term.value(x, y, xsym)
            vec[i] = saved - h
            fm = term.value(x, y, xsym)
            vec[i] = saved
            fd = (fp - fm) / (2 * h)
            denom = max(abs(fd), abs(ana[i]), 1e-6)
            worst = max(worst, abs(fd - ana[i]) / denom)
    return worst


class SignalWirelength:
    """LSE-approximated HPWL over non-PG nets (Eq. 8).

    The paper prints `sum_{m_j in n_i} exp(x_i)` and omits gamma; read as the
    standard LSE-HPWL over x_j with an explicit gamma_wl (spec section 4.3).
    Pin offsets are carried, per spec section 4.3 item 4.
    """

    def __init__(self, problem, gamma_wl=1.0, weights=None):
        self.p = problem
        self.g = float(gamma_wl)
        self.net_names = [n for n in problem.nets if n not in problem.pg_nets]
        self.weights = weights or {}
        self._idx, self._ox, self._oy = {}, {}, {}
        for net in self.net_names:
            pins = problem.nets[net]
            self._idx[net] = np.array([k for k, _ in pins], dtype=int)
            self._ox[net] = np.array(
                [problem.pin_offsets[(k, f)][0] for k, f in pins])
            self._oy[net] = np.array(
                [problem.pin_offsets[(k, f)][1] for k, f in pins])
        # flat (all-nets) pin arrays for the vectorised value/grad: one
        # segmented LSE instead of a python loop over nets
        nets = self._flat_nets = [n for n in self.net_names if len(self._idx[n])]
        self._pin = np.concatenate([self._idx[n] for n in nets]) if nets else np.zeros(0, int)
        self.refresh_offsets()
        lens = np.array([len(self._idx[n]) for n in nets], dtype=int)
        self._start = np.concatenate([[0], np.cumsum(lens)[:-1]]).astype(int) if nets else np.zeros(0, int)
        self._seg = np.repeat(np.arange(len(nets)), lens)
        self._w = np.array([self.weights.get(n, 1.0) for n in nets], dtype=float)

    def refresh_offsets(self):
        """Rebuild the flat pin offsets from the per-net _ox/_oy -- after
        those change (nlp._ShapeSearch rescales them as modules change
        shape; without this the vectorised value/grad kept the first shapes'
        pins)."""
        nets = self._flat_nets
        self._pox = np.concatenate([self._ox[n] for n in nets]) if nets else np.zeros(0)
        self._poy = np.concatenate([self._oy[n] for n in nets]) if nets else np.zeros(0)

    def _lse(self, pos, off):
        """(per-net value, per-pin d value / d pin position) for one axis, all nets."""
        s = (pos[self._pin] + off) / self.g
        seg, st = self._seg, self._start
        mp = np.maximum.reduceat(s, st)
        ep = np.exp(s - mp[seg])
        sp = np.add.reduceat(ep, st)
        mm = np.maximum.reduceat(-s, st)
        em = np.exp(-s - mm[seg])
        sm = np.add.reduceat(em, st)
        val = self.g * (mp + np.log(sp)) + self.g * (mm + np.log(sm))
        return val, ep / sp[seg] - em / sm[seg]

    def value(self, x, y, xsym):
        if not self._pin.size:
            return 0.0
        vx, _ = self._lse(x, self._pox)
        vy, _ = self._lse(y, self._poy)
        return float(np.dot(self._w, vx + vy))

    def grad(self, x, y, xsym):
        if not self._pin.size:
            return np.zeros_like(x), np.zeros_like(y), np.zeros_like(xsym)
        _, dx = self._lse(x, self._pox)
        _, dy = self._lse(y, self._poy)
        wp = self._w[self._seg]
        n = len(x)
        gx = np.bincount(self._pin, weights=wp * dx, minlength=n)
        gy = np.bincount(self._pin, weights=wp * dy, minlength=n)
        return gx, gy, np.zeros_like(xsym)

    def _axis(self, pos, idx, off):
        """LSE max-plus-min bracket for one axis of one net, and its softmaxes."""
        p = pos[idx] + off
        mp = np.max(p / self.g)
        ep = np.exp(p / self.g - mp)
        mm = np.max(-p / self.g)
        em = np.exp(-p / self.g - mm)
        val = self.g * (mp + np.log(ep.sum())) + self.g * (mm + np.log(em.sum()))
        return val, ep / ep.sum() - em / em.sum()

    def value_ref(self, x, y, xsym):
        total = 0.0
        for net in self.net_names:
            w = self.weights.get(net, 1.0)
            idx = self._idx[net]
            vx, _ = self._axis(x, idx, self._ox[net])
            vy, _ = self._axis(y, idx, self._oy[net])
            total += w * (vx + vy)
        return float(total)

    def grad_ref(self, x, y, xsym):
        gx = np.zeros_like(x)
        gy = np.zeros_like(y)
        for net in self.net_names:
            w = self.weights.get(net, 1.0)
            idx = self._idx[net]
            _, dx = self._axis(x, idx, self._ox[net])
            _, dy = self._axis(y, idx, self._oy[net])
            np.add.at(gx, idx, w * dx)
            np.add.at(gy, idx, w * dy)
        return gx, gy, np.zeros_like(xsym)


def power_ground_nets(constraints):
    """Split PG net names into (power, ground) using the port constraints."""
    power, ground = set(), set()
    for c in constraints or []:
        if c.get("constraint") == "PowerPorts":
            power.update(c.get("ports", []))
        elif c.get("constraint") == "GroundPorts":
            ground.update(c.get("ports", []))
    return power, ground


class PowerWirelength:
    """Squared vertical distance from each PG pin to its rail (Eq. 9).

    PG pins are modelled individually, not as a hyper-edge: in analog layout
    each connects to a supply rail wide enough to span the placement.
    """

    def __init__(self, problem, power_nets=None, ground_nets=None, weights=None):
        self.p = problem
        if power_nets is None or ground_nets is None:
            dp, dg = power_ground_nets(problem.constraints)
            power_nets = dp if power_nets is None else power_nets
            ground_nets = dg if ground_nets is None else ground_nets
        self.weights = weights or {}
        self.y_power, self.y_ground = 1.0, -1.0
        self._groups = []  # (is_power, indices, offsets, weight)
        for net, pins in problem.nets.items():
            if net in power_nets:
                is_power = True
            elif net in ground_nets or net in problem.pg_nets:
                is_power = False
            else:
                continue
            idx = np.array([k for k, _ in pins], dtype=int)
            off = np.array([problem.pin_offsets[(k, f)][1] for k, f in pins])
            self._groups.append((is_power, idx, off, self.weights.get(net, 1.0)))

    def set_rails(self, y_power, y_ground):
        self.y_power, self.y_ground = float(y_power), float(y_ground)

    def value(self, x, y, xsym):
        total = 0.0
        for is_power, idx, off, w in self._groups:
            rail = self.y_power if is_power else self.y_ground
            total += w * float(np.sum((y[idx] + off - rail) ** 2))
        return total

    def grad(self, x, y, xsym):
        gy = np.zeros_like(y)
        for is_power, idx, off, w in self._groups:
            rail = self.y_power if is_power else self.y_ground
            np.add.at(gy, idx, 2.0 * w * (y[idx] + off - rail))
        return np.zeros_like(x), gy, np.zeros_like(xsym)


class CurrentFlow:
    """Penalty on non-monotonic (upward) current flow along PG paths (Eq. 10-11).

    Paths are ordered supply -> sink, so a positive y-step is a violation.
    """

    def __init__(self, problem, paths, w_crf=0.5, gamma=2.0):
        self.p = problem
        self.w_crf = float(w_crf)
        self.gamma = float(gamma)
        self._segments = []  # (weight, k_from, k_to, off_from, off_to)
        for weight, pins in paths:
            for (ka, fa), (kb, fb) in zip(pins[:-1], pins[1:]):
                self._segments.append((
                    weight * self.w_crf, ka, kb,
                    problem.pin_offsets[(ka, fa)][1],
                    problem.pin_offsets[(kb, fb)][1],
                ))

    def set_gamma(self, g):
        self.gamma = float(g)

    def _diffs(self, y):
        if not self._segments:
            return np.zeros(0), np.zeros(0, dtype=int), np.zeros(0, dtype=int), np.zeros(0)
        w = np.array([s[0] for s in self._segments])
        ka = np.array([s[1] for s in self._segments], dtype=int)
        kb = np.array([s[2] for s in self._segments], dtype=int)
        oa = np.array([s[3] for s in self._segments])
        ob = np.array([s[4] for s in self._segments])
        return (y[kb] + ob) - (y[ka] + oa), ka, kb, w

    def value(self, x, y, xsym):
        d, _, _, w = self._diffs(y)
        if d.size == 0:
            return 0.0
        return float(np.sum(w * lse_max0(d, self.gamma)))

    def grad(self, x, y, xsym):
        gy = np.zeros_like(y)
        d, ka, kb, w = self._diffs(y)
        if d.size:
            g = w * d_lse_max0(d, self.gamma)
            np.add.at(gy, kb, g)
            np.add.at(gy, ka, -g)
        return np.zeros_like(x), gy, np.zeros_like(xsym)

    def overflow(self, x, y):
        """Exact O_CRF (Eq. 10), hard max, ignoring w_crf."""
        d, _, _, _ = self._diffs(y)
        if d.size == 0:
            return 0.0
        return float(np.sum(np.maximum(d, 0.0)))


class Overlap:
    """Smoothed pairwise overlap area (Eq. 12).

    Eq. 12 as printed gives only the x half; Eq. 1 is a product of the x and y
    overflows, so the smoothed penalty is the product of both smoothed halves
    (spec section 4.3 item 2). The x-only form would not penalize overlap.
    """

    def __init__(self, problem, gamma=2.0, area_total=100.0, hinge=0.05,
                tie_break=1e-3, use_gaps=False):
        self.p = problem
        self.gamma = float(gamma)
        self.area_total = float(area_total)
        self.hinge = float(hinge)
        n = problem.n
        iu = np.triu_indices(n, k=1)
        self.i, self.j = iu[0], iu[1]
        # Gap-aware mode: the penalty on a pair starts when its separation drops
        # below that pair's required gap (problem.pair_gaps, the legalizer's own
        # numbers), not when the boxes touch. A pair is legal once separated by
        # at least its gap on EITHER axis (Chebyshev, as in the legalizer), so
        # both axes' overlaps are measured on boxes grown by the gap.
        gaps = getattr(problem, "pair_gaps", None) or {}
        self.gap = (np.array([float(gaps.get(frozenset((int(a), int(b))), 0.0))
                              for a, b in zip(self.i, self.j)])
                    if use_gaps else np.zeros(len(self.i)))
        # tie_break is scoped to declared symmetric PAIRS only (never
        # selfsym, never an ordinary pair) -- see _half's docstring for why
        # only a symmetric pair can get permanently stuck at this
        # degeneracy, and why applying the bias to every pair regressed a
        # real (unrelated) test: it nudges ordinary NLP trajectories enough
        # to expose a latent legalize() bug on geometry the unbiased run
        # never reached.
        sym_pairs = {frozenset(pr) for g in problem.sym_groups for pr in g.pairs}
        is_sym = np.array([frozenset((a, b)) in sym_pairs
                           for a, b in zip(self.i, self.j)])
        self.tie_break = np.where(is_sym, float(tie_break), 0.0)

    def set_gamma(self, g):
        self.gamma = float(g)

    def _half(self, pos, size):
        """Smoothed overlap along one axis, plus d(out)/d(pos_i).

        `inner` is a smooth min of the two edge distances (gamma-scheduled,
        coarse early, sharp late) and never exceeds the true min, so a pair
        genuinely separated on this axis has `inner <= 0`. smooth_hinge then
        returns exactly 0 there -- value and gradient -- instead of
        lse_max0's exponential tail that pushed apart already-legal pairs.

        The hinge band `self.hinge` is a SMALL fixed constant, NOT gamma: a
        gamma-wide band (gamma_h = 2 in scaled units) would only quadratically
        soften every realistic overlap, halving the restoring force, and the
        term would fail to resolve real overlap. A narrow band rounds only the
        kink at zero; past it the force is the exact max(inner, 0).

        `tie_break` breaks an EXACT algebraic degeneracy: for an equal-sized
        pair sitting exactly coincident, a == b identically, so the softmin's
        split (sa, sb) is exactly (0.5, 0.5) and the separating force (which
        depends only on sa - sb) is exactly zero -- a genuine stationary
        point, not a slow-converging one, confirmed on a real capture
        (HIGH_SPEED_COMPARATOR's symmetric pair X_MN13_MP11/X_MN14_MP12
        collapsed to within 1e-5 of coincident and sat there for the rest of
        the run, gx/gy from this term both exactly 0.0). A tiny, FIXED,
        pair-index-based shift (self.i is always < self.j, from
        triu_indices) makes a and b differ even at exact coincidence, so the
        split -- and thus the escaping force -- is never exactly zero, while
        the shift is negligible (and provably inert: `out` is exactly 0 via
        smooth_hinge's compact support whenever inner is comfortably <= 0)
        for any pair with a real gap.
        """
        i, j, g = self.i, self.j, self.gamma
        t = self.tie_break
        a = pos[i] + size[i] + self.gap - pos[j] + t
        b = pos[j] + size[j] + self.gap - pos[i] - t
        inner = lse2(a, b, -g)                   # smooth min
        out = smooth_hinge(inner, self.hinge)    # hardened max with 0
        sa, sb = d_lse2(a, b, -g)
        d_di = d_smooth_hinge(inner, self.hinge) * (sa - sb)
        return out, d_di

    def value(self, x, y, xsym):
        ox, _ = self._half(x, self.p.W)
        oy, _ = self._half(y, self.p.H)
        return float(np.sum(ox * oy))

    def grad(self, x, y, xsym):
        ox, dox = self._half(x, self.p.W)
        oy, doy = self._half(y, self.p.H)
        gx = np.zeros_like(x)
        gy = np.zeros_like(y)
        cx, cy = oy * dox, ox * doy
        np.add.at(gx, self.i, cx)
        np.add.at(gx, self.j, -cx)
        np.add.at(gy, self.i, cy)
        np.add.at(gy, self.j, -cy)
        return gx, gy, np.zeros_like(xsym)

    def overflow(self, x, y):
        """Exact O_OVL (Eq. 1): hard max/min, normalized by area_total."""
        i, j = self.i, self.j
        ox = np.maximum(np.minimum(x[i] + self.p.W[i] + self.gap - x[j],
                                   x[j] + self.p.W[j] + self.gap - x[i]), 0.0)
        oy = np.maximum(np.minimum(y[i] + self.p.H[i] + self.gap - y[j],
                                   y[j] + self.p.H[j] + self.gap - y[i]), 0.0)
        return float(np.sum(ox * oy) / self.area_total)


class Compactness:
    """Area-weighted moment of inertia about the centroid -- a whitespace term
    that reaches EVERY module, not just the extreme ones.

    BoundingBoxArea's gradient lands only on the modules defining the box
    (softmax of the extremes), so holes inside the box cost nothing and
    survive global placement. Here every module is pulled toward the common
    centroid in proportion to its area and distance, so the module on the far
    side of a hole moves into it; overlap is what stops it.

    value = 6 * sum_i A_i |c_i - c|^2 / A^2, c the area-weighted centroid,
    A = sum A_i -- 1.0 for a solid square of area A (I = A^2/6; a few
    discrete modules packed square score a little less, 4 unit squares 0.75),
    larger the more spread out. d/dx_i = 12 A_i (cx_i - cx) / A^2: the
    centroid's own derivative drops out since sum_i A_i (cx_i - cx) = 0.
    """

    def __init__(self, problem):
        self.p = problem
        self.a = np.asarray(problem.W, float) * np.asarray(problem.H, float)
        self.A = float(self.a.sum()) or 1.0

    def _d(self, x, y):
        cx = x + 0.5 * np.asarray(self.p.W, float)
        cy = y + 0.5 * np.asarray(self.p.H, float)
        return cx - np.dot(self.a, cx) / self.A, cy - np.dot(self.a, cy) / self.A

    def value(self, x, y, xsym):
        dx, dy = self._d(x, y)
        return float(6.0 * np.dot(self.a, dx * dx + dy * dy) / self.A ** 2)

    def grad(self, x, y, xsym):
        dx, dy = self._d(x, y)
        k = 12.0 * self.a / self.A ** 2
        return k * dx, k * dy, np.zeros_like(xsym)


class BoundingBoxArea:
    """Smooth bounding-box area, normalized by total cell area.

    Not part of Zhu et al.'s Eq. 4 objective -- added so the placer has an
    explicit whitespace term. The Overlap penalty only forbids overlap; it is
    indifferent to how much empty space sits between non-overlapping modules,
    so from a compact warm start global_place otherwise relaxes to a sparser
    arrangement with nothing pulling it back. This term is that inward pull.

    Per axis, span = smoothmax_i(pos_i + size_i) - smoothmin_i(pos_i) via the
    same gamma-scaled LSE bracket SignalWirelength uses; softmax over-states
    the max and under-states the min, so span (and the area) upper-bounds the
    true one. value = span_x * span_y / area_total -- dimensionless, roughly
    1 / utilization.
    """

    def __init__(self, problem, gamma=1.0, area_total=100.0):
        self.p = problem
        self.g = float(gamma)
        self.area_total = float(area_total)

    def _span(self, pos, size):
        """Smooth (max(pos + size) - min(pos)) and per-module d(span)/d(pos_i).

        smax = g*logsumexp((pos+size)/g);  d smax/d pos_i = softmax_hi_i
        smin = -g*logsumexp(-pos/g);       d smin/d pos_i = softmax_lo_i
        """
        g = self.g
        hi = pos + size
        mh = np.max(hi / g)
        eh = np.exp(hi / g - mh)
        sh = eh / eh.sum()
        ml = np.max(-pos / g)
        el = np.exp(-pos / g - ml)
        sl = el / el.sum()
        span = g * (mh + np.log(eh.sum())) + g * (ml + np.log(el.sum()))
        return span, sh - sl

    def value(self, x, y, xsym):
        sx, _ = self._span(x, self.p.W)
        sy, _ = self._span(y, self.p.H)
        return float(sx * sy / self.area_total)

    def grad(self, x, y, xsym):
        sx, dsx = self._span(x, self.p.W)
        sy, dsy = self._span(y, self.p.H)
        inv = 1.0 / self.area_total
        return (sy * inv) * dsx, (sx * inv) * dsy, np.zeros_like(xsym)


class AspectWindow:
    """Bounding-box aspect penalty: zero while W/H stays in [lo, hi], else
    the squared log excess, q = ln(span_x / span_y),
    value = max(q - ln hi, 0)^2 + max(ln lo - q, 0)^2.

    The area terms are indifferent to a strip (a row packs as small as a
    square), and the 32-start runs came out 3.9 : 1 on ldo_flat and
    sar_adc_6b. arjita_sk's placer adds theta * (W - r H)^2 for a target r;
    a window in log space instead leaves any shape inside it free and is
    scale-free. Spans are BoundingBoxArea's smooth LSE brackets; overflow()
    is the exact log excess."""

    def __init__(self, problem, lo=0.5, hi=2.0, gamma=1.0):
        self.p = problem
        self.lo, self.hi = np.log(float(lo)), np.log(float(hi))
        self._bb = BoundingBoxArea(problem, gamma=gamma, area_total=1.0)

    def _excess(self, q):
        return max(q - self.hi, 0.0) - max(self.lo - q, 0.0)

    def value(self, x, y, xsym):
        sx, _ = self._bb._span(x, self.p.W)
        sy, _ = self._bb._span(y, self.p.H)
        return float(self._excess(np.log(sx / sy)) ** 2)

    def grad(self, x, y, xsym):
        sx, dsx = self._bb._span(x, self.p.W)
        sy, dsy = self._bb._span(y, self.p.H)
        d = 2.0 * self._excess(np.log(sx / sy))
        return d * dsx / sx, -d * dsy / sy, np.zeros_like(xsym)

    def overflow(self, x, y):
        sx = float(np.max(x + self.p.W) - np.min(x))
        sy = float(np.max(y + self.p.H) - np.min(y))
        return abs(self._excess(np.log(sx / sy)))


class Asymmetry:
    """Squared-deviation symmetry penalty (Eq. 13).

    x_sym is a free variable per group -- Eq. 13 is unbounded below in it
    otherwise (spec section 4.1). For direction 'H' the axis is horizontal and
    the roles of x and y swap.
    """

    def __init__(self, problem):
        self.p = problem
        self.groups = problem.sym_groups
        self.n_constraints = sum(len(g.pairs) + len(g.selfsym) for g in self.groups)

    def _axes(self, g, x, y):
        """Return (along, across, size_along) for this group's axis convention."""
        if g.direction == "V":
            return x, y, self.p.W
        return y, x, self.p.H

    def value(self, x, y, xsym):
        if self.n_constraints == 0:
            return 0.0
        total = 0.0
        for gi, g in enumerate(self.groups):
            a, c, size = self._axes(g, x, y)
            s = xsym[gi]
            for i, j in g.pairs:
                total += (a[i] + size[i] + a[j] - 2.0 * s) ** 2 + (c[i] - c[j]) ** 2
            for i in g.selfsym:
                total += (a[i] + 0.5 * size[i] - s) ** 2
        return float(total / self.n_constraints)

    def grad(self, x, y, xsym):
        gx = np.zeros_like(x)
        gy = np.zeros_like(y)
        gs = np.zeros_like(xsym)
        if self.n_constraints == 0:
            return gx, gy, gs
        scale = 1.0 / self.n_constraints
        for gi, g in enumerate(self.groups):
            ga, gc = (gx, gy) if g.direction == "V" else (gy, gx)
            a, c, size = self._axes(g, x, y)
            s = xsym[gi]
            for i, j in g.pairs:
                r = a[i] + size[i] + a[j] - 2.0 * s
                ga[i] += scale * 2.0 * r
                ga[j] += scale * 2.0 * r
                gs[gi] += scale * -4.0 * r
                d = c[i] - c[j]
                gc[i] += scale * 2.0 * d
                gc[j] += scale * -2.0 * d
            for i in g.selfsym:
                r = a[i] + 0.5 * size[i] - s
                ga[i] += scale * 2.0 * r
                gs[gi] += scale * -2.0 * r
        return gx, gy, gs

    def overflow(self, x, y, xsym):
        """Exact O_ASYM (Eq. 2), absolute values rather than squares."""
        if self.n_constraints == 0:
            return 0.0
        total = 0.0
        for gi, g in enumerate(self.groups):
            a, c, size = self._axes(g, x, y)
            s = xsym[gi]
            for i, j in g.pairs:
                total += abs(a[i] + size[i] + a[j] - 2.0 * s) + abs(c[i] - c[j])
            for i in g.selfsym:
                total += abs(a[i] + 0.5 * size[i] - s)
        return float(total / self.n_constraints)


class SignalFlow:
    """System signal flow straightness cost (Eq. 5-6).

    For every pair (j, k) with k >= j+2 along a path, the module at
    l = floor((j+k)/2) is scored on how much the path bends there, as
    1 - cos(theta) in [0, 2]. Norms are softened by eps_sq so the term stays
    differentiable when two pins on a path coincide (spec section 4.5).

    Deliberate deviation from Eq. 5-6, which SUMS over triples: value() and
    grad() return the MEAN over triples instead. A path set's straightness
    weight must not depend on how many triples it happens to contain -- a
    longer path, several paths sharing a stage, or duplicate-module padding
    from `derive_signal_paths` would otherwise silently scale SSF up against
    wirelength. A triple whose three pins are all on one module carries no
    placement information (constant value, zero gradient) and is not built.

    Consequence for the schedule: with a per-triple-small gradient norm,
    `norm_swl / norm_ssf` in Eq. 15 always exceeds `lambda_max`, so `lam_ssf`
    pins at `lambda_max` every iteration. That is intentional -- the effective
    SSF strength is then constant across designs -- but it makes `lambda_max`
    the only SSF knob.
    """

    def __init__(self, problem, paths, eps_sq=1e-12):
        self.p = problem
        self.eps_sq = float(eps_sq)
        # flattened triples: module indices and pin offsets for j, l, k
        jj, ll, kk, w = [], [], [], []
        ojx, ojy, olx, oly, okx, oky = [], [], [], [], [], []
        for weight, pins in paths:
            m = len(pins)
            for j in range(m - 2):
                for k in range(j + 2, m):
                    l = (j + k) // 2
                    if pins[j][0] == pins[l][0] == pins[k][0]:
                        # all three pins on one module: u and v are both fixed
                        # by that module's rigid pin geometry, so the term is
                        # a constant with zero gradient. Skip it.
                        continue
                    for dst_i, dst_x, dst_y, src in (
                        (jj, ojx, ojy, pins[j]),
                        (ll, olx, oly, pins[l]),
                        (kk, okx, oky, pins[k]),
                    ):
                        idx, formal = src
                        off = problem.pin_offsets[(idx, formal)]
                        dst_i.append(idx)
                        dst_x.append(off[0])
                        dst_y.append(off[1])
                    w.append(weight)
        self.j = np.array(jj, dtype=int)
        self.l = np.array(ll, dtype=int)
        self.k = np.array(kk, dtype=int)
        self.w = np.array(w, dtype=float)
        self.ojx, self.ojy = np.array(ojx), np.array(ojy)
        self.olx, self.oly = np.array(olx), np.array(oly)
        self.okx, self.oky = np.array(okx), np.array(oky)

    @property
    def n_triples(self):
        return int(self.j.size)

    def _vectors(self, x, y):
        pjx, pjy = x[self.j] + self.ojx, y[self.j] + self.ojy
        plx, ply = x[self.l] + self.olx, y[self.l] + self.oly
        pkx, pky = x[self.k] + self.okx, y[self.k] + self.oky
        ux, uy = plx - pjx, ply - pjy
        vx, vy = pkx - plx, pky - ply
        return ux, uy, vx, vy

    def value(self, x, y, xsym):
        if self.n_triples == 0:
            return 0.0
        ux, uy, vx, vy = self._vectors(x, y)
        nu = np.sqrt(ux * ux + uy * uy + self.eps_sq)
        nv = np.sqrt(vx * vx + vy * vy + self.eps_sq)
        dot = ux * vx + uy * vy
        # Mean, not sum: the term must measure per-triple straightness, so a
        # path set that emits more triples (a longer path, several paths
        # sharing a stage, or duplicate-module padding from derivation) does
        # not thereby out-weight wirelength. Bounded in [0, 2] regardless.
        return float(np.sum(self.w * (1.0 - dot / (nu * nv))) / self.n_triples)

    def grad(self, x, y, xsym):
        gx = np.zeros_like(x)
        gy = np.zeros_like(y)
        if self.n_triples == 0:
            return gx, gy, np.zeros_like(xsym)
        ux, uy, vx, vy = self._vectors(x, y)
        nu = np.sqrt(ux * ux + uy * uy + self.eps_sq)
        nv = np.sqrt(vx * vx + vy * vy + self.eps_sq)
        dot = ux * vx + uy * vy
        inv = 1.0 / (nu * nv)

        # dc/du and dc/dv for c = dot/(nu*nv)
        dcux = vx * inv - dot * ux / (nu ** 3 * nv)
        dcuy = vy * inv - dot * uy / (nu ** 3 * nv)
        dcvx = ux * inv - dot * vx / (nu * nv ** 3)
        dcvy = uy * inv - dot * vy / (nu * nv ** 3)

        # f = 1 - c; u = p_l - p_j; v = p_k - p_l. w carries the 1/n_triples
        # mean factor applied in value().
        w = self.w / self.n_triples
        np.add.at(gx, self.j, w * dcux)
        np.add.at(gy, self.j, w * dcuy)
        np.add.at(gx, self.k, -w * dcvx)
        np.add.at(gy, self.k, -w * dcvy)
        np.add.at(gx, self.l, w * (-dcux + dcvx))
        np.add.at(gy, self.l, w * (-dcuy + dcvy))
        return gx, gy, np.zeros_like(xsym)


class OneSidedSeparation:
    """Smooth one-sided hinge penalty for a FIXED list of directed pairs
    (i, j, gap) on one axis, each requiring pos[j] >= pos[i] + size[i] + gap.

    Stands in for legalize()'s exact precedence rows (topology edges, Order,
    Spread's minimum distance) as a smooth term for a Lagrangian-relaxation
    legalizer. Direction is decided by the CALLER (a discrete topology from
    build_constraint_graph, or Order's own instance sequence) and baked into
    which index is `i` vs `j` -- unlike Overlap, which derives direction
    from a symmetric softmin of the current positions and can therefore land
    on an exact tie with zero gradient (see Overlap's tie_break docstring),
    this term has no such degenerate point: its direction never depends on
    the current positions at all.

    `gap` (the third element of each tuple) generalizes plain precedence
    (gap=0, same shape as a topology edge or an Order row) to Spread's
    minimum-distance requirement (gap=distance) with the same formula.
    """

    def __init__(self, problem, pairs, axis, hinge=0.05):
        self.axis = axis
        self.size = problem.W if axis == "x" else problem.H
        if pairs:
            self.i = np.array([i for i, j, _ in pairs], dtype=int)
            self.j = np.array([j for i, j, _ in pairs], dtype=int)
            self.gap = np.array([g for _, _, g in pairs], dtype=float)
        else:
            self.i = np.zeros(0, dtype=int)
            self.j = np.zeros(0, dtype=int)
            self.gap = np.zeros(0, dtype=float)
        self.hinge = float(hinge)

    def _t(self, x, y):
        pos = x if self.axis == "x" else y
        return pos[self.i] + self.size[self.i] + self.gap - pos[self.j]

    def value(self, x, y, xsym):
        if self.i.size == 0:
            return 0.0
        t = self._t(x, y)
        return float(np.sum(smooth_hinge(t, self.hinge) ** 2))

    def grad(self, x, y, xsym):
        gx = np.zeros_like(x)
        gy = np.zeros_like(y)
        if self.i.size:
            t = self._t(x, y)
            h = smooth_hinge(t, self.hinge)
            dh = d_smooth_hinge(t, self.hinge)
            coeff = 2.0 * h * dh
            g = gx if self.axis == "x" else gy
            np.add.at(g, self.i, coeff)
            np.add.at(g, self.j, -coeff)
        return gx, gy, np.zeros_like(xsym)


class EqualityPenalty:
    """Smooth quadratic penalty for a FIXED list of (i0, i1, offset) triples
    on one axis, each requiring pos[i0] - pos[i1] == offset.

    Stands in for legalize()'s Align rows (an exact equality) as a smooth
    term for a Lagrangian-relaxation legalizer -- same shape as Asymmetry's
    own pair residual, generalized to an arbitrary caller-supplied offset
    instead of always being "mirrored about a shared s".
    """

    def __init__(self, problem, triples, axis):
        self.axis = axis
        if triples:
            self.i0 = np.array([a for a, _, _ in triples], dtype=int)
            self.i1 = np.array([b for _, b, _ in triples], dtype=int)
            self.offset = np.array([d for _, _, d in triples], dtype=float)
        else:
            self.i0 = np.zeros(0, dtype=int)
            self.i1 = np.zeros(0, dtype=int)
            self.offset = np.zeros(0, dtype=float)

    def _r(self, x, y):
        pos = x if self.axis == "x" else y
        return pos[self.i0] - pos[self.i1] - self.offset

    def value(self, x, y, xsym):
        if self.i0.size == 0:
            return 0.0
        return float(np.sum(self._r(x, y) ** 2))

    def grad(self, x, y, xsym):
        gx = np.zeros_like(x)
        gy = np.zeros_like(y)
        if self.i0.size:
            r = self._r(x, y)
            g = gx if self.axis == "x" else gy
            np.add.at(g, self.i0, 2.0 * r)
            np.add.at(g, self.i1, -2.0 * r)
        return gx, gy, np.zeros_like(xsym)


class SelfsymRepulsion:
    """Proactive repulsion, on the ACROSS axis only, between every pair of
    self-symmetric members of the same symmetry group.

    Every self-symmetric member of a group is pulled (by Asymmetry) toward
    the SAME along-axis centre -- so any two such members are effectively
    guaranteed to overlap on that axis once resolved. For a legal final
    placement the only way two things centred at the same point can avoid
    overlapping is separation on the OTHER (across) axis: y for a
    'V'-direction group, x for 'H'. That is certain in advance for every
    selfsym pair, not something Overlap needs to discover incidentally --
    so this term makes the pressure to separate continuous and proactive
    from early iterations, instead of leaving it to Overlap's own generic
    (and, at exact ties, degenerate) pairwise resolution or a reactive kick
    after the fact. Confirmed on a real circuit: two selfsym members needed
    the reactive kick (nlp._break_selfsym_band_conflicts) fired six times
    in a single run without ever settling, then still needed a large
    legalize()-time correction.

    Same smoothed-hinge-of-a-softmin shape as Overlap (squared, matching
    OneSidedSeparation's convention), but on the single across axis only --
    there is no x-vs-y product gating here, since overlap on the along axis
    isn't a fact this term waits to detect, it is assumed.
    """

    def __init__(self, problem, gamma=2.0, hinge=0.05, area_total=100.0,
                tie_break=1e-3):
        self.p = problem
        self.gamma = float(gamma)
        self.hinge = float(hinge)
        self.area_total = float(area_total)
        px, py = [], []
        for g in problem.sym_groups:
            selfsym = sorted(g.selfsym)
            target = py if g.direction == "V" else px
            for a in range(len(selfsym)):
                for b in range(a + 1, len(selfsym)):
                    target.append((selfsym[a], selfsym[b]))
        self.ix = np.array([a for a, _ in px], dtype=int)
        self.jx = np.array([b for _, b in px], dtype=int)
        self.iy = np.array([a for a, _ in py], dtype=int)
        self.jy = np.array([b for _, b in py], dtype=int)
        # A tie only arises when two selfsym members share the exact same
        # size AND position -- rarer than the symmetric-pair case (those are
        # literally the same device by construction; selfsym members
        # usually are not), but defensively cheap to guard the same way.
        self.tie_break = float(tie_break)

    def _half(self, pos, size, i_idx, j_idx):
        if i_idx.size == 0:
            zero = np.zeros(0)
            return zero, zero
        g, t = self.gamma, self.tie_break
        a = pos[i_idx] + size[i_idx] - pos[j_idx] + t
        b = pos[j_idx] + size[j_idx] - pos[i_idx] - t
        inner = lse2(a, b, -g)
        h = smooth_hinge(inner, self.hinge)
        sa, sb = d_lse2(a, b, -g)
        dh = d_smooth_hinge(inner, self.hinge) * (sa - sb)
        return h * h, 2.0 * h * dh

    def value(self, x, y, xsym):
        ox, _ = self._half(x, self.p.W, self.ix, self.jx)
        oy, _ = self._half(y, self.p.H, self.iy, self.jy)
        return float(np.sum(ox) + np.sum(oy))

    def grad(self, x, y, xsym):
        gx = np.zeros_like(x)
        gy = np.zeros_like(y)
        _, dox = self._half(x, self.p.W, self.ix, self.jx)
        if self.ix.size:
            np.add.at(gx, self.ix, dox)
            np.add.at(gx, self.jx, -dox)
        _, doy = self._half(y, self.p.H, self.iy, self.jy)
        if self.iy.size:
            np.add.at(gy, self.iy, doy)
            np.add.at(gy, self.jy, -doy)
        return gx, gy, np.zeros_like(xsym)

    def overflow(self, x, y):
        """Exact (hard max, no smoothing) across-axis overlap sum, for the
        gate that decides whether this term's multiplier keeps ascending --
        mirrors Overlap.overflow's role for the exact Eq. 1 measure."""
        total = 0.0
        for pos, size, i_idx, j_idx in ((x, self.p.W, self.ix, self.jx),
                                        (y, self.p.H, self.iy, self.jy)):
            if i_idx.size == 0:
                continue
            ov = np.minimum(pos[i_idx] + size[i_idx] - pos[j_idx],
                            pos[j_idx] + size[j_idx] - pos[i_idx])
            total += float(np.sum(np.maximum(ov, 0.0)))
        return total / self.area_total


class DeviceCluster:
    """Soft preference keeping same-well-type, same-Vt-flavor FET groups in
    non-interleaving bands, ranked bottom-to-top ('V') or left-to-right
    ('H') in the ORDER THE CALLER LISTS THEM -- e.g. the NMOS band stays
    below the PMOS band, instead of wherever net-sharing scatters
    individual devices (a reset-switch FET sharing CLK with a tail device
    can otherwise end up sandwiched inside an NMOS stack between two
    separate PMOS rows -- observed on a real strong-arm-latch placement).

    This is NOT a pull-together-into-one-row term (an earlier version of
    this class minimized sum((c_i - mean(c))**2) over each group's member
    centers, which is exactly the bug: on strong-arm-latch, ALL FOUR pfets
    share one SPICE model regardless of their different sizes/roles -- two
    unrelated symmetric pairs -- and forcing all four toward one shared
    mean crowded them together, which tripped legalize's overlap check on
    some seeds). Non-interleaving between DIFFERENT groups is the actual
    property wanted; nothing requires devices WITHIN a group to co-locate
    beyond what Overlap/legalize already enforce for any device.

    Implemented as OneSidedSeparation between each pair of RANK-ADJACENT
    groups sharing a direction: group k's `pos + size` <= group k+1's
    `pos`, for every member of k against every member of k+1. Transitivity
    of that inequality across the chain (group k+1's own bottom <= its own
    top, trivially) means adjacent-pairs-only still orders the WHOLE chain,
    without the O(groups^2) pairs that direct all-pairs separation would
    need. Direction between any two groups is fixed by the caller's list
    order (sp2placement.py ranks nfet-before-pfet, then by model name) --
    not decided dynamically from current positions the way Overlap's own
    softmin picks a side, since two groups swapping order mid-optimization
    is exactly the kind of instability a FIXED target band exists to avoid.
    """

    def __init__(self, problem, groups, area_total=100.0, gap_frac=0.25):
        self.p = problem
        self.area_total = float(area_total)
        # groups: [(direction, [index, ...]), ...], already resolved from
        # instance names to integer indices by build_module_problem, same
        # division of labor as Asymmetry's sym_groups. List order is rank
        # order (bottom-to-top / left-to-right); only consecutive groups
        # of the SAME direction are chained, since an 'H' group and a 'V'
        # group constrain different axes and have no ordering relationship.
        cleaned = [(d, np.asarray(idxs, dtype=int)) for d, idxs in groups
                   if len(idxs) >= 1]
        # Target gap between adjacent bands: gap_frac of the median grouped
        # device size on that axis. The squared hinge's force fades to zero
        # right at the boundary, so with gap=0 a run settles a little short
        # of it -- measured on strong_arm_latch: bands never once fully
        # separated before legalize (mean residual ~120nm), and legalize
        # then resolved that residual side by side instead of stacked. The
        # gap puts the settling point on the separated side; legalize
        # compacts the slack away afterwards.
        gap = {"x": 0.0, "y": 0.0}
        for axis, sizes in (("y", problem.H), ("x", problem.W)):
            members = [i for d, idxs in cleaned
                       if ("y" if d == "V" else "x") == axis for i in idxs]
            if members:
                gap[axis] = float(gap_frac) * float(np.median(sizes[members]))
        pairs = {"x": [], "y": []}
        prev = {}
        for direction, idxs in cleaned:
            axis = "y" if direction == "V" else "x"
            if axis in prev:
                for i in prev[axis]:
                    for j in idxs:
                        pairs[axis].append((int(i), int(j), gap[axis]))
            prev[axis] = idxs
        # A plain sum over pairs, like SelfsymRepulsion -- not a mean. The
        # starting multiplier comes from init_lambda's gradient-norm ratio,
        # which absorbs any constant scale anyway; what a per-pair mean DID
        # change is the penalty ascent (lam += eta * value), shrinking it 20x
        # on strong_arm_latch's 20 pairs so the multiplier barely moved over
        # a whole run (0.56 -> 0.84 against Overlap's 0.15 -> 8.6).
        self._sep_x = OneSidedSeparation(problem, pairs["x"], "x")
        self._sep_y = OneSidedSeparation(problem, pairs["y"], "y")

    def value(self, x, y, xsym):
        return self._sep_x.value(x, y, xsym) + self._sep_y.value(x, y, xsym)

    def grad(self, x, y, xsym):
        gx1, gy1, gs1 = self._sep_x.grad(x, y, xsym)
        gx2, gy2, gs2 = self._sep_y.grad(x, y, xsym)
        return gx1 + gx2, gy1 + gy2, gs1 + gs2

    def overflow(self, x, y):
        """Exact (unsmoothed) band interleave, summed over every chained pair
        -- what gates this term's multiplier ascent and global_place's
        convergence, the same role SelfsymRepulsion.overflow plays for its
        own. Measured WITHOUT the target gap: bands that are actually apart
        count as satisfied. With the gap included, a run whose bands had
        separated still never converged (all 20 strong_arm_latch seeds ran
        to max_outer), since the hinge settles just short of its target."""
        total = 0.0
        for sep in (self._sep_x, self._sep_y):
            if sep.i.size:
                total += float(np.sum(np.maximum(sep._t(x, y) - sep.gap, 0.0)))
        return total / self.area_total


class Anchors:
    """Spring holding chosen modules' centres near fixed targets (incremental
    placement): sum_k w_k * ((cx - tx_k)^2 + (cy - ty_k)^2), in scaled units.
    `idx` are module indices, `tx`/`ty` target CENTRES, `w` per-entry weights."""

    def __init__(self, problem, idx, tx, ty, w):
        self.p = problem
        self.idx = np.asarray(idx, dtype=int)
        self.tx = np.asarray(tx, dtype=float)
        self.ty = np.asarray(ty, dtype=float)
        self.w = np.asarray(w, dtype=float)

    def _d(self, x, y):
        i = self.idx
        return (x[i] + self.p.W[i] / 2.0 - self.tx,
                y[i] + self.p.H[i] / 2.0 - self.ty)

    def value(self, x, y, xsym):
        dx, dy = self._d(x, y)
        return float(np.sum(self.w * (dx * dx + dy * dy)))

    def grad(self, x, y, xsym):
        dx, dy = self._d(x, y)
        gx = np.zeros_like(x, dtype=float); gy = np.zeros_like(y, dtype=float)
        np.add.at(gx, self.idx, 2.0 * self.w * dx)
        np.add.at(gy, self.idx, 2.0 * self.w * dy)
        return gx, gy, np.zeros_like(xsym, dtype=float)

    def unit_grad_norm(self, L):
        """L2 norm of the gradient with every anchored centre displaced by L
        from its target in both x and y (a reference stiffness scale)."""
        n = self.p.W.shape[0]
        x = np.zeros(n); y = np.zeros(n)
        x[self.idx] = self.tx + L - self.p.W[self.idx] / 2.0
        y[self.idx] = self.ty + L - self.p.H[self.idx] / 2.0
        gx, gy, _ = self.grad(x, y, np.zeros(0))
        return float(np.sqrt(np.sum(gx * gx) + np.sum(gy * gy)))
