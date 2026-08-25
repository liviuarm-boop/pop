"""Round-trip cost model -> BreakEdge.

BreakEdge is the per-trade return a strategy must achieve, measured on the
prices it observed, purely to finish flat. It is the hurdle every candidate
edge is compared against, and it is the number this whole system is organised
around.

The model splits cost into two families, because they behave completely
differently on a small account:

  VARIABLE cost scales with position size -- swap fees, price impact, sandwich
  tax. Making your position smaller does not help; it is a constant fraction.

  FIXED cost is per transaction -- priority fee, Jito tip, base fee, and the
  fees burned on attempts that never land. As a *fraction of notional* it is
  inversely proportional to position size. This is what kills small accounts:
  the same 0.0007 SOL of fixed cost is 6 bps on a $500 position and 578 bps on
  a $5 one.

The practical consequence, and the reason this file exists before any strategy
code: on a EUR 500 account the binding constraint is almost never which signal
you trade. It is that fixed costs and pool thinness set a hurdle most edges
cannot clear, and the levers that move that hurdle (position size, venue,
execution profile, pool liquidity filter) are worth more than any thesis.
"""

from __future__ import annotations

from dataclasses import dataclass

from solmeme.config import (
    ATA_RENT_LAMPORTS,
    BASE_TX_FEE_LAMPORTS,
    EXECUTION_PROFILES,
    LAMPORTS_PER_SOL,
    VENUES,
    AccountConfig,
    CostConfig,
    ExecutionProfile,
)
from solmeme.costs.amm import Pool, round_trip_drag

BPS = 1e4


@dataclass(frozen=True)
class CostBreakdown:
    """Every component of a round trip, in basis points of notional.

    Components sum to `total_bps`, which is the BreakEdge.
    """

    notional_usd: float
    pool_liquidity_usd: float
    venue: str
    execution: str

    swap_fee_bps: float
    price_impact_bps: float
    mev_tax_bps: float
    priority_fee_bps: float
    jito_tip_bps: float
    base_fee_bps: float
    failed_tx_bps: float

    # Reported but not part of BreakEdge: refundable when the token account is
    # closed. Still real capital that cannot be deployed elsewhere.
    ata_rent_bps: float

    fixed_cost_usd: float
    expected_attempts_per_fill: float

    @property
    def variable_bps(self) -> float:
        return self.swap_fee_bps + self.price_impact_bps + self.mev_tax_bps

    @property
    def fixed_bps(self) -> float:
        return (
            self.priority_fee_bps
            + self.jito_tip_bps
            + self.base_fee_bps
            + self.failed_tx_bps
        )

    @property
    def total_bps(self) -> float:
        """The BreakEdge: required per-trade return to finish flat."""
        return self.variable_bps + self.fixed_bps

    @property
    def dominant_component(self) -> str:
        """Which single line item is the biggest -- i.e. which lever to pull."""
        parts = {
            "swap_fee": self.swap_fee_bps,
            "price_impact": self.price_impact_bps,
            "mev_tax": self.mev_tax_bps,
            "priority_fee": self.priority_fee_bps,
            "jito_tip": self.jito_tip_bps,
            "failed_tx": self.failed_tx_bps,
            "base_fee": self.base_fee_bps,
        }
        return max(parts, key=parts.get)

    def as_row(self) -> dict:
        return {
            "notional_usd": self.notional_usd,
            "pool_liquidity_usd": self.pool_liquidity_usd,
            "venue": self.venue,
            "execution": self.execution,
            "swap_fee_bps": self.swap_fee_bps,
            "price_impact_bps": self.price_impact_bps,
            "mev_tax_bps": self.mev_tax_bps,
            "priority_fee_bps": self.priority_fee_bps,
            "jito_tip_bps": self.jito_tip_bps,
            "base_fee_bps": self.base_fee_bps,
            "failed_tx_bps": self.failed_tx_bps,
            "ata_rent_bps": self.ata_rent_bps,
            "variable_bps": self.variable_bps,
            "fixed_bps": self.fixed_bps,
            "breakedge_bps": self.total_bps,
            "fixed_cost_usd": self.fixed_cost_usd,
            "expected_attempts_per_fill": self.expected_attempts_per_fill,
            "dominant_component": self.dominant_component,
        }


def fixed_cost_sol_per_tx(profile: ExecutionProfile) -> tuple[float, float]:
    """Expected SOL burned per *landed* transaction, and attempts required.

    A transaction that never lands still burns its base fee and priority fee;
    a Jito tip is only charged when the bundle lands. With a landing
    probability of `1 - fail_rate`, the expected number of attempts per fill is
    `1 / (1 - fail_rate)`, and only the non-tip portion is multiplied by it.
    """
    if not 0.0 <= profile.fail_rate < 1.0:
        raise ValueError("fail_rate must be in [0, 1)")

    priority_lamports = profile.cu_price_microlamports * profile.compute_units / 1e6
    burn_per_attempt = BASE_TX_FEE_LAMPORTS + priority_lamports
    attempts = 1.0 / (1.0 - profile.fail_rate)

    total_lamports = profile.jito_tip_lamports + burn_per_attempt * attempts
    return total_lamports / LAMPORTS_PER_SOL, attempts


def compute_breakedge(
    notional_usd: float,
    pool_liquidity_usd: float,
    config: CostConfig | None = None,
    include_ata_rent: bool = True,
) -> CostBreakdown:
    """Price a full round trip and return the itemised BreakEdge.

    Args:
        notional_usd: position size in USD.
        pool_liquidity_usd: total value in the pool, both sides.
        config: venue / execution / account dials. Defaults to `CostConfig()`.
        include_ata_rent: report the refundable token-account rent line.
    """
    config = config or CostConfig()
    account: AccountConfig = config.account
    venue = VENUES[config.venue]
    profile = EXECUTION_PROFILES[config.execution]

    if notional_usd <= 0:
        raise ValueError("notional_usd must be positive")
    if pool_liquidity_usd <= 0:
        raise ValueError("pool_liquidity_usd must be positive")

    pool = Pool.from_usd_liquidity(
        pool_value_usd=pool_liquidity_usd,
        sol_price_usd=account.sol_price_usd,
        fee=venue.taker_fee,
    )
    notional_sol = notional_usd / account.sol_price_usd

    # Split the AMM drag into its fee and impact halves so the breakdown shows
    # which one is binding. `round_trip_drag` is the ground truth; the fee half
    # is the limit of that drag as size goes to zero.
    total_drag = round_trip_drag(pool, notional_sol)
    fee_half = venue.taker_fee / (1.0 - venue.taker_fee) + venue.taker_fee
    impact_half = max(0.0, total_drag - fee_half)

    n_legs = config.entry_legs + config.exit_legs
    mev_tax = profile.mev_tax * n_legs

    per_tx_sol, attempts = fixed_cost_sol_per_tx(profile)
    fixed_sol = per_tx_sol * n_legs
    fixed_usd = fixed_sol * account.sol_price_usd

    # Re-derive the individual fixed lines so they are attributable, using the
    # same attempts multiplier as `fixed_cost_sol_per_tx`.
    priority_lamports = profile.cu_price_microlamports * profile.compute_units / 1e6
    priority_usd = (
        priority_lamports / LAMPORTS_PER_SOL * account.sol_price_usd * n_legs
    )
    base_usd = BASE_TX_FEE_LAMPORTS / LAMPORTS_PER_SOL * account.sol_price_usd * n_legs
    tip_usd = (
        profile.jito_tip_lamports / LAMPORTS_PER_SOL * account.sol_price_usd * n_legs
    )
    # Everything the retries add on top of a single successful attempt.
    failed_usd = fixed_usd - (priority_usd + base_usd + tip_usd)

    ata_usd = (
        ATA_RENT_LAMPORTS / LAMPORTS_PER_SOL * account.sol_price_usd
        if include_ata_rent
        else 0.0
    )

    to_bps = lambda usd: usd / notional_usd * BPS  # noqa: E731

    return CostBreakdown(
        notional_usd=notional_usd,
        pool_liquidity_usd=pool_liquidity_usd,
        venue=config.venue,
        execution=config.execution,
        swap_fee_bps=fee_half * BPS,
        price_impact_bps=impact_half * BPS,
        mev_tax_bps=mev_tax * BPS,
        priority_fee_bps=to_bps(priority_usd),
        jito_tip_bps=to_bps(tip_usd),
        base_fee_bps=to_bps(base_usd),
        failed_tx_bps=to_bps(failed_usd),
        ata_rent_bps=to_bps(ata_usd),
        fixed_cost_usd=fixed_usd,
        expected_attempts_per_fill=attempts,
    )


def breakeven_win_rate(breakedge_bps: float, avg_win_bps: float, avg_loss_bps: float) -> float:
    """Win rate needed for a strategy to break even, given its payoff shape.

    Both `avg_win_bps` and `avg_loss_bps` are gross magnitudes measured on
    observed prices; BreakEdge is charged on every trade regardless of outcome.

    Returns a fraction in [0, 1], or `float('inf')` when no win rate suffices
    (the case where even a winning trade does not cover the round-trip cost).
    """
    net_win = avg_win_bps - breakedge_bps
    net_loss = avg_loss_bps + breakedge_bps
    if net_win <= 0:
        return float("inf")
    return net_loss / (net_win + net_loss)


def required_edge_for_target(
    breakedge_bps: float, target_return_bps: float, trades: int
) -> float:
    """Gross per-trade edge needed to hit a target over `trades` trades.

    Answers the question a EUR 500 account actually cares about: "if I want
    +X% over N trades, how good does each individual trade have to be?"
    """
    if trades <= 0:
        raise ValueError("trades must be positive")
    return target_return_bps / trades + breakedge_bps
