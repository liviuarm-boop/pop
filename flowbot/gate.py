"""The decision layer: should this signal become a position, right now?

The Pine script already applied its own cost floor, but it applied it to an
*estimated* cost, because Pine cannot see an order book. That estimate is the
weakest number in the payload, and it is the one the whole trade depends on. So
the gate throws it away and reprices the round trip against the live book at the
size actually intended, then decides.

The checks are ordered cheapest-and-most-decisive first: provenance and
staleness before anything is fetched or computed, sizing before cost (because
cost depends on size), and the operator's portfolio limits last, since they are
the ones most likely to change between one signal and the next.

Every rejection carries a reason string. A bot that silently drops signals is
impossible to debug at the exact moment you need to understand it.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from flowbot.costs import PerpCostBreakdown, compute_perp_breakedge
from flowbot.schema import REAL_DATA_TIERS, Signal
from flowbot.sizing import SizingConfig, SizingDecision, size_position
from flowbot.venue import VenueError, VenueSnapshot


@dataclass(frozen=True)
class GateConfig:
    """Operator policy. Everything here is a refusal condition, not a target."""

    # Net of live cost, how much edge must remain for the trade to be worth it.
    min_net_bps: float = 5.0
    min_rr: float = 1.5
    min_confidence: float = 0.0
    max_concurrent_positions: int = 1
    cooldown_seconds: float = 60.0
    # Trading stops for the day once realised losses reach this. Negative PnL is
    # passed in as a negative number.
    daily_loss_limit_usd: float = 50.0
    # Venue data older than this is not data.
    max_data_age_seconds: float = 10.0
    # Funding settles at fixed times and can move against a leveraged position
    # for reasons unrelated to the setup. Stand aside near settlement.
    funding_blackout_seconds: float = 120.0
    # How much worse the live cost may be than the chart assumed before the
    # signal is treated as having been computed about a different market.
    max_cost_divergence_bps: float = 8.0
    allowed_tiers: frozenset[str] = field(default_factory=lambda: frozenset(REAL_DATA_TIERS))
    # Expected time in the trade, used to price the funding leg.
    expected_hold_minutes: float = 10.0


@dataclass(frozen=True)
class AccountState:
    """What the operator's account looks like at decision time."""

    equity_usd: float
    open_positions: int = 0
    realized_pnl_today_usd: float = 0.0
    last_signal_ts: float | None = None


@dataclass(frozen=True)
class Decision:
    """Accept or reject, with everything needed to explain it afterwards."""

    accept: bool
    reason: str
    signal_id: str
    cost: PerpCostBreakdown | None = None
    sizing: SizingDecision | None = None
    live_net_bps: float | None = None
    cost_divergence_bps: float | None = None

    def as_row(self) -> dict:
        return {
            "signal_id": self.signal_id,
            "accept": self.accept,
            "reason": self.reason,
            "live_net_bps": self.live_net_bps,
            "cost_divergence_bps": self.cost_divergence_bps,
            "breakedge_bps": self.cost.total_bps if self.cost else None,
            "dominant_cost": self.cost.dominant_component if self.cost else None,
            "qty": self.sizing.qty if self.sizing else None,
            "notional_usd": self.sizing.notional_usd if self.sizing else None,
            "leverage": self.sizing.leverage if self.sizing else None,
            "binding_constraint": self.sizing.binding_constraint if self.sizing else None,
        }


def evaluate(
    signal: Signal,
    snapshot: VenueSnapshot,
    account: AccountState,
    config: GateConfig | None = None,
    sizing_config: SizingConfig | None = None,
    now: float | None = None,
) -> Decision:
    """Decide whether `signal` should be traded on this venue at this moment."""
    config = config or GateConfig()
    now = time.time() if now is None else now

    def no(reason: str, **extra) -> Decision:
        return Decision(False, reason, signal.id, **extra)

    # 1. Provenance. A signal built on anything but measured order flow does not
    #    get to argue its case on edge.
    if signal.tier not in config.allowed_tiers:
        return no(f"data tier {signal.tier!r} not permitted")

    # 2. Staleness. Checked before any computation, because everything below is
    #    derived from this snapshot.
    age = snapshot.age_seconds(now)
    if age > config.max_data_age_seconds:
        return no(f"venue data is {age:.1f}s old (limit {config.max_data_age_seconds:g}s)")

    # 3. Shape of the trade, which needs no venue data at all.
    if signal.rr < config.min_rr:
        return no(f"R:R {signal.rr:.2f} below minimum {config.min_rr:.2f}")
    if signal.confidence < config.min_confidence:
        return no(f"confidence {signal.confidence:.2f} below minimum {config.min_confidence:.2f}")

    # 4. Portfolio limits.
    if account.open_positions >= config.max_concurrent_positions:
        return no(
            f"already holding {account.open_positions} position(s), "
            f"limit {config.max_concurrent_positions}"
        )
    if account.realized_pnl_today_usd <= -abs(config.daily_loss_limit_usd):
        return no(
            f"daily loss limit reached (${account.realized_pnl_today_usd:,.2f})"
        )
    if account.last_signal_ts is not None:
        elapsed = now - account.last_signal_ts
        if elapsed < config.cooldown_seconds:
            return no(f"cooldown: {elapsed:.0f}s since last signal")

    # 5. Funding blackout.
    to_funding = snapshot.funding.seconds_to_funding(now)
    if 0 <= to_funding <= config.funding_blackout_seconds:
        return no(f"funding settles in {to_funding:.0f}s")

    # 6. Size first: the cost of a round trip depends on how big it is.
    sizing = size_position(
        equity_usd=account.equity_usd,
        entry=signal.entry,
        stop=signal.stop,
        risk_pct=signal.risk_pct,
        maintenance_margin_rate=snapshot.maintenance_margin_rate,
        info=snapshot.info,
        config=sizing_config,
    )
    if not sizing.accepted:
        return no(f"sizing: {sizing.reason}", sizing=sizing)

    # 7. Reprice against the live book at that size. A book too thin to fill
    #    the order is a refusal, not an exception: "nobody is offering enough
    #    size to trade this" is a perfectly ordinary market condition and the
    #    correct response is to stand aside.
    try:
        cost = compute_perp_breakedge(
            notional_usd=sizing.notional_usd,
            snapshot=snapshot,
            hold_minutes=config.expected_hold_minutes,
            entry_is_buy=signal.is_long,
        )
    except VenueError as exc:
        return no(f"cannot price the round trip: {exc}", sizing=sizing)

    # The edge is recomputed from the payload's own prices rather than trusted.
    live_net = signal.measured_edge_bps() - cost.total_bps
    divergence = cost.total_bps - signal.cost_bps

    extra = {"cost": cost, "sizing": sizing, "live_net_bps": live_net,
             "cost_divergence_bps": divergence}

    # 8. The market the chart modelled is not the market in front of us. This
    #    fires when the book has thinned or the spread has blown out since the
    #    parameters were set, which is exactly when a scalp is most likely to be
    #    a losing trade that looked fine on the chart.
    if divergence > config.max_cost_divergence_bps:
        return no(
            f"live cost {cost.total_bps:.1f}bps exceeds the assumed "
            f"{signal.cost_bps:.1f}bps by {divergence:.1f}bps "
            f"(dominated by {cost.dominant_component})",
            **extra,
        )

    # 9. The gate that matters: is there anything left after paying to trade?
    if live_net < config.min_net_bps:
        return no(
            f"net edge {live_net:.1f}bps below minimum {config.min_net_bps:.1f}bps "
            f"(cost {cost.total_bps:.1f}bps, dominated by {cost.dominant_component})",
            **extra,
        )

    return Decision(True, "accepted", signal.id, **extra)
