"""Statistics for deciding whether a searched edge is real.

Searching a parameter grid guarantees you will find a best cell. The whole
question is whether that cell is signal or the maximum of a pile of noise, and
the answer depends on how many cells you looked at. A t-stat of 2.2 is strong
evidence from one pre-registered test and worthless as the winner of a
500-cell sweep.

Everything here exists to make that correction explicit rather than implicit.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np

EULER_MASCHERONI = 0.5772156649015329
_NORM = NormalDist()


@dataclass(frozen=True)
class EdgeStatistics:
    """Summary of a per-trade return series, in bps."""

    n_trades: int
    mean_bps: float
    std_bps: float
    median_bps: float
    win_rate: float
    t_stat: float
    ci_low_bps: float
    ci_high_bps: float
    prob_positive: float
    # Fraction of total profit contributed by the single best trade. A value
    # near 1 means the "edge" is one lucky outcome, not a repeatable process.
    top_trade_share: float

    @property
    def is_positive(self) -> bool:
        return self.mean_bps > 0

    @property
    def ci_excludes_zero(self) -> bool:
        return self.ci_low_bps > 0.0


def summarize_edge(
    returns_bps: np.ndarray,
    confidence: float = 0.95,
    n_bootstrap: int = 2_000,
    seed: int = 0,
) -> EdgeStatistics:
    """Describe a per-trade return series without assuming normality.

    Memecoin return distributions are extremely right-skewed -- a handful of
    outcomes carry everything -- so the confidence interval is bootstrapped
    rather than taken from a t-distribution, and `top_trade_share` is reported
    so a one-trade artefact cannot hide inside a healthy-looking mean.
    """
    returns_bps = np.asarray(returns_bps, dtype=float)
    n = returns_bps.size
    if n == 0:
        raise ValueError("returns_bps is empty")

    mean = float(returns_bps.mean())
    std = float(returns_bps.std(ddof=1)) if n > 1 else 0.0
    t_stat = mean / (std / math.sqrt(n)) if std > 0 and n > 1 else 0.0

    rng = np.random.default_rng(seed)
    if n > 1:
        idx = rng.integers(0, n, size=(n_bootstrap, n))
        boot_means = returns_bps[idx].mean(axis=1)
        alpha = (1.0 - confidence) / 2.0
        ci_low = float(np.quantile(boot_means, alpha))
        ci_high = float(np.quantile(boot_means, 1.0 - alpha))
        prob_positive = float((boot_means > 0).mean())
    else:
        ci_low = ci_high = mean
        prob_positive = 1.0 if mean > 0 else 0.0

    total_profit = float(returns_bps[returns_bps > 0].sum())
    top_share = (
        float(returns_bps.max()) / total_profit if total_profit > 0 else 0.0
    )

    return EdgeStatistics(
        n_trades=n,
        mean_bps=mean,
        std_bps=std,
        median_bps=float(np.median(returns_bps)),
        win_rate=float((returns_bps > 0).mean()),
        t_stat=t_stat,
        ci_low_bps=ci_low,
        ci_high_bps=ci_high,
        prob_positive=prob_positive,
        top_trade_share=min(top_share, 1.0),
    )


def expected_max_t_under_null(n_trials: int) -> float:
    """Expected largest t-stat from `n_trials` independent worthless strategies.

    Uses the Gumbel-based approximation from the deflated-Sharpe literature
    (Bailey & Lopez de Prado): for N independent standard normals,

        E[max] ~ (1 - g) * Phi^-1(1 - 1/N) + g * Phi^-1(1 - 1/(N*e))

    with g the Euler-Mascheroni constant. This is the bar a swept cell has to
    clear before "it beat the others" means anything at all.
    """
    if n_trials < 1:
        raise ValueError("n_trials must be >= 1")
    if n_trials == 1:
        return 0.0
    a = _NORM.inv_cdf(1.0 - 1.0 / n_trials)
    b = _NORM.inv_cdf(1.0 - 1.0 / (n_trials * math.e))
    return (1.0 - EULER_MASCHERONI) * a + EULER_MASCHERONI * b


def multiple_testing_threshold(n_trials: int, safety_margin: float = 1.0) -> float:
    """t-stat a swept cell must exceed to be taken seriously.

    `safety_margin` is added on top of the expected null maximum. The default
    of 1.0 is deliberately conservative: grid cells are highly correlated with
    their neighbours, which cuts the effective number of independent trials,
    but they are also selected on the same data used to measure them, which
    pushes the other way and generally wins.
    """
    return expected_max_t_under_null(n_trials) + safety_margin


def deflated_t_stat(observed_t: float, n_trials: int) -> float:
    """How far a cell clears the multiple-testing bar. Negative means it does not."""
    return observed_t - expected_max_t_under_null(n_trials)


def rank_correlation(a: np.ndarray, b: np.ndarray) -> float:
    """Spearman rank correlation, used as a persistence test between periods.

    A parameter setting that ranks well in-sample and randomly out-of-sample
    is a fitted artefact. This is the same check applied to whale selection in
    the earlier prediction-market work, kept identical so results are
    comparable across projects.
    """
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    if a.size != b.size:
        raise ValueError("inputs must be the same length")
    if a.size < 2:
        return 0.0

    def ranks(x: np.ndarray) -> np.ndarray:
        order = x.argsort()
        r = np.empty_like(order, dtype=float)
        r[order] = np.arange(x.size, dtype=float)
        # Average ranks within ties so constant series do not blow up.
        _, inverse, counts = np.unique(x, return_inverse=True, return_counts=True)
        if counts.max() > 1:
            sums = np.zeros(counts.size)
            np.add.at(sums, inverse, r)
            r = (sums / counts)[inverse]
        return r

    ra, rb = ranks(a), ranks(b)
    if ra.std() == 0 or rb.std() == 0:
        return 0.0
    return float(np.corrcoef(ra, rb)[0, 1])


def minimum_trades_for_detection(
    edge_bps: float, volatility_bps: float, t_target: float = 2.0
) -> int:
    """Trades needed before an edge of this size is distinguishable from noise.

    Rearranges t = edge / (vol / sqrt(n)). Worth computing before a backtest,
    not after: if the answer exceeds the number of trades your data can
    produce, the experiment cannot settle the question no matter what it
    returns, and a negative result from it means nothing.
    """
    if edge_bps <= 0:
        return 2**31 - 1
    if volatility_bps <= 0:
        return 1
    return max(1, math.ceil((t_target * volatility_bps / edge_bps) ** 2))
