"""Round-trip cost on a perpetual, priced against the live book -> BreakEdge.

This is the perp counterpart to `solmeme.costs.cost_model`, and it exists as a
separate function for a reason worth stating: the AMM model there prices price
impact against a constant-product curve and fixed per-transaction costs that do
not scale with size. A perp on a central limit order book has neither. Reusing
that function here would have produced numbers that look authoritative and are
about a different market.

What does transfer, and is imported rather than reimplemented, is the payoff
mathematics -- `breakeven_win_rate` and `required_edge_for_target` are venue
agnostic and already tested.

The structure of the answer is the same as the Solana model's, though, and for
the same reason: cost is split into components so the breakdown says *which
lever to pull*. On a perp scalp the answer is almost always the spread and the
walk, which is a venue and sizing decision, not a signal decision.
"""

from __future__ import annotations

from dataclasses import dataclass

from flowbot.venue import BPS, FUNDING_INTERVAL_MINUTES, VenueSnapshot
from solmeme.costs.cost_model import breakeven_win_rate, required_edge_for_target

__all__ = [
    "PerpCostBreakdown",
    "breakeven_win_rate",
    "compute_perp_breakedge",
    "required_edge_for_target",
]


@dataclass(frozen=True)
class PerpCostBreakdown:
    """Every component of a round trip, in basis points of notional.

    Components sum to `total_bps`, which is the BreakEdge: the move the trade
    must make, measured on the prices you saw when the signal fired, purely to
    finish flat.
    """

    symbol: str
    notional_usd: float
    hold_minutes: float

    taker_fee_bps: float
    spread_bps: float
    slippage_bps: float
    funding_bps: float

    @property
    def total_bps(self) -> float:
        """The BreakEdge."""
        return (
            self.taker_fee_bps + self.spread_bps + self.slippage_bps + self.funding_bps
        )

    @property
    def dominant_component(self) -> str:
        """Which line item is largest -- i.e. which lever is worth pulling."""
        parts = {
            "taker_fee": self.taker_fee_bps,
            "spread": self.spread_bps,
            "slippage": self.slippage_bps,
            "funding": self.funding_bps,
        }
        return max(parts, key=parts.get)

    def as_row(self) -> dict:
        return {
            "symbol": self.symbol,
            "notional_usd": self.notional_usd,
            "hold_minutes": self.hold_minutes,
            "taker_fee_bps": self.taker_fee_bps,
            "spread_bps": self.spread_bps,
            "slippage_bps": self.slippage_bps,
            "funding_bps": self.funding_bps,
            "breakedge_bps": self.total_bps,
            "dominant_component": self.dominant_component,
        }


def compute_perp_breakedge(
    notional_usd: float,
    snapshot: VenueSnapshot,
    hold_minutes: float = 10.0,
    entry_is_buy: bool = True,
    legs: int = 2,
) -> PerpCostBreakdown:
    """Price a full round trip against the venue's current book.

    Args:
        notional_usd: position size in USD.
        snapshot: live venue state. Its `book` is walked for real slippage.
        hold_minutes: expected time in the trade, which prices the funding leg.
        entry_is_buy: True for a long. The book is asymmetric, so entering long
            and entering short do not cost the same amount.
        legs: transactions in the round trip. Two unless you scale.

    Returns:
        An itemised breakdown whose `total_bps` is the BreakEdge.
    """
    if notional_usd <= 0:
        raise ValueError("notional_usd must be positive")
    if hold_minutes < 0:
        raise ValueError("hold_minutes cannot be negative")
    if legs < 1:
        raise ValueError("legs must be at least 1")

    taker_fee_bps = snapshot.taker_fee * BPS * legs

    # Both legs cross the spread: buy at the ask, sell at the bid. Each crossing
    # costs half the spread measured from mid, so a round trip costs the full
    # spread once per pair of legs.
    spread_bps = snapshot.book.spread_bps * (legs / 2.0)

    # The book is walked in both directions, because you leave the way you came
    # in but on the other side.
    entry_walk = snapshot.book.walk_bps(notional_usd, buy=entry_is_buy)
    exit_walk = snapshot.book.walk_bps(notional_usd, buy=not entry_is_buy)
    slippage_bps = (entry_walk + exit_walk) * (legs / 2.0)

    # Funding is charged at fixed settlement times, so a scalp usually escapes
    # it entirely. The expected charge is the rate scaled by the fraction of a
    # funding interval held. The magnitude is taken unsigned on purpose: you
    # might be paid instead, but a cost floor that counts on being paid is a
    # cost floor that fails exactly when the market turns against you.
    funding_fraction = min(hold_minutes / FUNDING_INTERVAL_MINUTES, 1.0)
    funding_bps = abs(snapshot.funding.last_funding_rate) * BPS * funding_fraction

    return PerpCostBreakdown(
        symbol=snapshot.symbol,
        notional_usd=notional_usd,
        hold_minutes=hold_minutes,
        taker_fee_bps=taker_fee_bps,
        spread_bps=spread_bps,
        slippage_bps=slippage_bps,
        funding_bps=funding_bps,
    )
