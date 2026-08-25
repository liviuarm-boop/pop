"""The dial board: BreakEdge across every combination of the levers you control.

The single most useful output of this module is `optimal_size_by_liquidity`.
BreakEdge as a function of position size is U-shaped:

  * small positions are dominated by FIXED cost (priority fee, tip, retries),
    which is a huge fraction of a tiny notional;
  * large positions are dominated by PRICE IMPACT, which grows linearly with
    size relative to the pool.

So for any given pool there is a size that minimises the hurdle, and trading
away from it -- in either direction -- means demanding more from the market
than you have to. On a small account this is free money in the sense that it
costs nothing to capture: it is a sizing decision, not a forecast.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import pandas as pd

from solmeme.config import (
    DEFAULT_LIQUIDITY_TIERS_USD,
    DEFAULT_SIZE_LADDER_USD,
    EXECUTION_PROFILES,
    VENUES,
    CostConfig,
)
from solmeme.costs.cost_model import compute_breakedge


@dataclass(frozen=True)
class SizeOptimum:
    """The cheapest position size for one (pool, venue, execution) cell."""

    pool_liquidity_usd: float
    venue: str
    execution: str
    optimal_size_usd: float
    breakedge_at_optimum_bps: float
    # BreakEdge if you instead traded the smallest size on the ladder --
    # quantifies what the sizing decision alone is worth.
    breakedge_at_min_size_bps: float
    min_size_usd: float
    # Whether the optimum is reachable given account limits.
    reachable: bool
    max_affordable_size_usd: float


def build_floor_table(
    config: CostConfig | None = None,
    sizes_usd: tuple[float, ...] = DEFAULT_SIZE_LADDER_USD,
    liquidity_tiers_usd: dict[str, float] | None = None,
    venues: tuple[str, ...] | None = None,
    executions: tuple[str, ...] | None = None,
) -> pd.DataFrame:
    """Full grid of BreakEdge over size x liquidity x venue x execution."""
    config = config or CostConfig()
    liquidity_tiers_usd = liquidity_tiers_usd or DEFAULT_LIQUIDITY_TIERS_USD
    venues = venues or tuple(VENUES)
    executions = executions or tuple(EXECUTION_PROFILES)

    rows = []
    for tier_name, liq in liquidity_tiers_usd.items():
        for venue in venues:
            for execution in executions:
                cell_cfg = config.with_(venue=venue, execution=execution)
                for size in sizes_usd:
                    row = compute_breakedge(size, liq, cell_cfg).as_row()
                    row["liquidity_tier"] = tier_name
                    rows.append(row)
    return pd.DataFrame(rows)


def _golden_section_min_size(
    liquidity_usd: float,
    config: CostConfig,
    lo_usd: float,
    hi_usd: float,
    iterations: int = 80,
) -> float:
    """Minimise BreakEdge over a continuous size range.

    BreakEdge is fixed_cost/size + variable(size); the first term is strictly
    convex decreasing and the second strictly increasing, so the sum is
    unimodal and golden-section search converges reliably without derivatives.
    """
    inv_phi = (math.sqrt(5.0) - 1.0) / 2.0
    a, b = lo_usd, hi_usd
    c = b - inv_phi * (b - a)
    d = a + inv_phi * (b - a)
    fc = compute_breakedge(c, liquidity_usd, config).total_bps
    fd = compute_breakedge(d, liquidity_usd, config).total_bps
    for _ in range(iterations):
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - inv_phi * (b - a)
            fc = compute_breakedge(c, liquidity_usd, config).total_bps
        else:
            a, c, fc = c, d, fd
            d = a + inv_phi * (b - a)
            fd = compute_breakedge(d, liquidity_usd, config).total_bps
        if abs(b - a) < 1e-6 * max(1.0, abs(b)):
            break
    return (a + b) / 2.0


def optimal_size_by_liquidity(
    config: CostConfig | None = None,
    liquidity_tiers_usd: dict[str, float] | None = None,
    search_lo_usd: float = 1.0,
    search_hi_usd: float = 50_000.0,
    reference_min_size_usd: float = 5.0,
) -> list[SizeOptimum]:
    """Cheapest reachable position size for each pool liquidity tier.

    `reachable` compares the unconstrained optimum against what the account is
    actually allowed to put into one position. When the optimum is out of
    reach, the account is structurally paying more per trade than a larger
    account would for the identical signal -- which is a capital problem, not
    a strategy problem, and worth naming as such.
    """
    config = config or CostConfig()
    account = config.account
    max_affordable = account.equity_usd * account.max_position_fraction

    out: list[SizeOptimum] = []
    for liq in (liquidity_tiers_usd or DEFAULT_LIQUIDITY_TIERS_USD).values():
        best_size = _golden_section_min_size(liq, config, search_lo_usd, search_hi_usd)
        out.append(
            SizeOptimum(
                pool_liquidity_usd=liq,
                venue=config.venue,
                execution=config.execution,
                optimal_size_usd=best_size,
                breakedge_at_optimum_bps=compute_breakedge(
                    best_size, liq, config
                ).total_bps,
                breakedge_at_min_size_bps=compute_breakedge(
                    reference_min_size_usd, liq, config
                ).total_bps,
                min_size_usd=reference_min_size_usd,
                reachable=best_size <= max_affordable,
                max_affordable_size_usd=max_affordable,
            )
        )
    return out


def cheapest_configuration(
    notional_usd: float,
    pool_liquidity_usd: float,
    config: CostConfig | None = None,
) -> pd.DataFrame:
    """Rank every (venue, execution) pair for one size and pool.

    Use this to answer "what is the cheapest legal way to make this exact
    trade?" before asking whether the trade is any good.
    """
    config = config or CostConfig()
    rows = []
    for venue in VENUES:
        for execution in EXECUTION_PROFILES:
            cell = config.with_(venue=venue, execution=execution)
            rows.append(compute_breakedge(notional_usd, pool_liquidity_usd, cell).as_row())
    df = pd.DataFrame(rows).sort_values("breakedge_bps").reset_index(drop=True)
    return df
