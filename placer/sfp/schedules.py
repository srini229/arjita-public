"""Multiplier and smoothing schedules (Eq. 14-17)."""


def gamma_update(phi, phi_max, kappa=100.0, gamma_h=2.0, gamma_l=0.4):
    """Reciprocal map [0, Phi*] -> [Gamma_L, Gamma_H] (Eq. 17).

    Large gamma (smooth) while the penalty is high, small gamma (accurate)
    once it is resolved. Verified: gamma(0) == gamma_l, gamma(phi_max) == gamma_h.
    """
    if phi_max <= 0.0:
        return gamma_l
    a = (kappa * kappa - kappa) * phi_max * (gamma_h - gamma_l)
    b = (1.0 - kappa) * gamma_h + kappa * gamma_l
    return -a / (phi - kappa * phi_max) + b


def init_lambda(norm_swl, norm_other, lambda_max=30.0):
    """Match gradient L2 norms against SWL, capped (Eq. 14)."""
    if norm_other <= 0.0:
        return lambda_max
    return min(norm_swl / norm_other, lambda_max)


def update_objective_lambda(t, norm_swl, norm_other, w_swl, w_other, zeta=0.98):
    """Objective multipliers (PWL/SSF): norm matching decaying to a constant (Eq. 15)."""
    ratio = 0.0 if norm_other <= 0.0 else norm_swl / norm_other
    weight_ratio = 0.0 if w_other <= 0.0 else w_swl / w_other
    return (zeta ** t) * ratio + weight_ratio


def update_penalty_lambda(lam, phi, eta=0.01):
    """Penalty multipliers (OVL/ASYM/CRF): subgradient ascent (Eq. 16)."""
    return lam + eta * phi
