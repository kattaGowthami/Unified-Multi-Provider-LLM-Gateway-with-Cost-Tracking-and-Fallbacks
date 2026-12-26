"""The statistics behind "is the cheap model good enough?".

Each comparison is a pass (the cheap answer is at least as good) or a fail.
We want to promote only if the true pass rate is at least `target`.

Two traps are handled here:

* A raw percentage from a few samples proves little, so decisions use exact
  (Clopper-Pearson) confidence bounds instead of the observed rate.
* Checking repeatedly while data arrives ("peeking") gives luck many chances.
  Look number k may only spend alpha / (k * (k + 1)) of the error budget. Those
  shares add up to alpha, so the chance of EVER wrongly promoting within one
  evaluation round stays below alpha, however many looks there are.
"""

import math
from dataclasses import dataclass
from functools import lru_cache


def _cdf(k: int, n: int, p: float) -> float:
    """P(X <= k) for X ~ Binomial(n, p)."""
    if k < 0:
        return 0.0
    if k >= n or p <= 0:
        return 1.0
    if p >= 1:
        return 0.0
    log_p, log_q, log_n = math.log(p), math.log1p(-p), math.lgamma(n + 1)
    total = math.fsum(
        math.exp(log_n - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * log_p + (n - i) * log_q)
        for i in range(k + 1)
    )
    return min(total, 1.0)


@lru_cache(maxsize=8192)
def lower_bound(passes: int, n: int, alpha: float) -> float:
    """One-sided lower confidence bound for the true pass rate."""
    if passes == 0:
        return 0.0
    lo, hi = 0.0, passes / n
    for _ in range(40):
        mid = (lo + hi) / 2
        if 1 - _cdf(passes - 1, n, mid) < alpha:
            lo = mid
        else:
            hi = mid
    return lo


def upper_bound(passes: int, n: int, alpha: float) -> float:
    """One-sided upper bound: the mirror image of the lower bound for failures."""
    return 1 - lower_bound(n - passes, n, alpha)


def alpha_for_look(alpha: float, look: int) -> float:
    return alpha / (look * (look + 1))


@dataclass
class Decision:
    action: str  # "promote" | "rollback" | "continue"
    lower: float
    upper: float


def decide(passes: int, n: int, look: int, target: float, alpha: float) -> Decision:
    a = alpha_for_look(alpha, look)
    lower, upper = lower_bound(passes, n, a), upper_bound(passes, n, a)
    action = "promote" if lower >= target else "rollback" if upper < target else "continue"
    return Decision(action, lower, upper)
