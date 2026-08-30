"""Position sizing, and the constraint that actually binds at high leverage.

The ordinary rule is simple: risk a fixed fraction of equity per trade, so
position size is `risk / stop distance`. Every risk-management article stops
there. On a leveraged perpetual that rule is incomplete in a way that can cost
the entire position rather than the intended 1R.

Leverage sets a liquidation price. For isolated margin the exchange closes you
when the position has moved roughly `1/leverage - maintenance_margin_rate`
against your entry. The stop is *your* exit; liquidation is *theirs*, and theirs
is not negotiable. If the risk-derived size implies leverage high enough that
liquidation sits nearer than the stop, the stop will never be reached: a wick
through the liquidation price closes the position for a total loss on the
margin, and it happens before the order that was supposed to limit the loss.

So leverage is computed here, never accepted as an input. It is the smallest of

  * what the risk budget implies,
  * what the operator allows,
  * what keeps liquidation a safe multiple further away than the stop,

and when the liquidation constraint is the binding one, the position is smaller
than the risk budget asked for. That is the correct outcome and the decision
says so explicitly rather than silently taking the trade at the requested size.

One property worth knowing before trusting this: with a safety factor of 2, the
liquidation limit cannot bind before the risk limit unless risk per trade
exceeds ~50% of equity, because risk-derived leverage is `risk_frac/stop_frac`
while the liquidation ceiling is `~1/(2*stop_frac)`. Disciplined sizing keeps
you far from liquidation automatically. That is a reassuring result, not a
reason to remove the check -- and it is not the dangerous case anyway.

The dangerous case is `exchange_leverage`. Perp venues let you fix a leverage
setting on the symbol, and isolated margin is then posted as `notional/leverage`
regardless of what the risk budget wanted. Someone who sets 100x on the venue
has liquidation ~0.6% away no matter how small the position is, and a 0.8% ATR
stop behind it is unreachable. Set `exchange_leverage` to whatever the venue is
configured to and the guard checks the boundary that actually exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from flowbot.venue import SymbolInfo


@dataclass(frozen=True)
class SizingConfig:
    """Operator limits on how large and how leveraged a position may get."""

    max_leverage: float = 20.0
    # Liquidation must be this many times further away than the stop. 2.0 means
    # the market has to travel twice the stop distance past the stop before the
    # exchange takes over -- room for the wick that takes out the stop without
    # taking out the account.
    liquidation_safety_factor: float = 2.0
    max_notional_usd: float = 100_000.0
    # The leverage configured on the venue for this symbol, when it is pinned
    # rather than derived from position size. None means isolated margin is
    # posted at the leverage this sizer computes, so liquidation distance
    # follows the position; a number means the venue decides it and the stop
    # has to fit inside what that leaves.
    exchange_leverage: float | None = None

    def __post_init__(self) -> None:
        if self.max_leverage <= 0:
            raise ValueError("max_leverage must be positive")
        if self.liquidation_safety_factor < 1.0:
            raise ValueError("liquidation_safety_factor must be at least 1")
        if self.max_notional_usd <= 0:
            raise ValueError("max_notional_usd must be positive")
        if self.exchange_leverage is not None and self.exchange_leverage <= 0:
            raise ValueError("exchange_leverage must be positive when set")


@dataclass(frozen=True)
class SizingDecision:
    """What to send, or why nothing should be sent."""

    accepted: bool
    reason: str
    qty: float
    notional_usd: float
    leverage: float
    # Fraction of entry price at which the exchange would liquidate.
    liquidation_distance_frac: float
    stop_distance_frac: float
    risk_usd: float
    # Which limit produced the final leverage. When this is "liquidation" the
    # position is deliberately smaller than the risk budget requested.
    binding_constraint: str


def _floor_to_step(value: float, step: float) -> float:
    """Round a quantity down to the venue's lot step, exactly.

    `math.floor(v / step) * step` is the obvious form and it is wrong in a way
    that reaches the exchange: floor(0.0593 / 0.001) * 0.001 is
    0.059000000000000004, not 0.059, and a venue that validates quantity
    precision against its own step size rejects the order. Decimal does the
    arithmetic in the base the step is actually expressed in.
    """
    if step <= 0:
        return value
    dv = Decimal(str(value))
    ds = Decimal(str(step))
    return float((dv / ds).to_integral_value(rounding=ROUND_FLOOR) * ds)


def liquidation_distance_frac(leverage: float, maintenance_margin_rate: float) -> float:
    """How far price must move against an isolated position before liquidation.

    Expressed as a fraction of entry price. This is the standard isolated-margin
    approximation: initial margin is `1/leverage` of notional, and the position
    is closed once equity falls to the maintenance requirement. It ignores fees
    and funding accrued while in the trade, both of which move liquidation
    *closer*, so the real boundary is slightly tighter than this returns --
    another reason the safety factor exists.
    """
    if leverage <= 0:
        raise ValueError("leverage must be positive")
    return max(0.0, 1.0 / leverage - maintenance_margin_rate)


def size_position(
    equity_usd: float,
    entry: float,
    stop: float,
    risk_pct: float,
    maintenance_margin_rate: float,
    info: SymbolInfo,
    config: SizingConfig | None = None,
) -> SizingDecision:
    """Size one trade, with liquidation distance as a hard constraint.

    Args:
        equity_usd: account equity backing the position.
        entry: intended entry price.
        stop: protective stop price.
        risk_pct: percent of equity to lose if the stop fills exactly.
        maintenance_margin_rate: venue maintenance margin for this symbol.
        info: instrument constraints, for lot rounding and minimum notional.
        config: operator limits.

    Returns:
        A `SizingDecision`. Check `accepted` before using `qty`.
    """
    config = config or SizingConfig()

    if equity_usd <= 0:
        raise ValueError("equity_usd must be positive")
    if entry <= 0:
        raise ValueError("entry must be positive")
    if not 0.0 < risk_pct <= 100.0:
        raise ValueError("risk_pct must be in (0, 100]")

    stop_frac = abs(entry - stop) / entry
    reject = lambda reason: SizingDecision(
        False, reason, 0.0, 0.0, 0.0, 0.0, stop_frac, 0.0, "rejected"
    )

    if stop_frac <= 0:
        return reject("stop is at the entry price")

    risk_usd = equity_usd * risk_pct / 100.0

    # 1. What the risk budget alone implies.
    lev_risk = risk_usd / (equity_usd * stop_frac)

    # 2. What keeps liquidation the required distance beyond the stop.
    #    stop_frac <= (1/L - mm) / safety  =>  L <= 1 / (safety*stop_frac + mm)
    denominator = config.liquidation_safety_factor * stop_frac + maintenance_margin_rate
    if denominator <= 0:
        return reject("degenerate liquidation constraint")
    lev_liq = 1.0 / denominator
    if lev_liq <= 0:
        return reject("stop is further away than liquidation at any leverage")

    # 3. The operator's ceiling.
    lev_max = config.max_leverage

    leverage = min(lev_risk, lev_liq, lev_max)
    binding = (
        "risk" if leverage == lev_risk else "liquidation" if leverage == lev_liq else "max_leverage"
    )

    notional = min(equity_usd * leverage, config.max_notional_usd)
    if notional < equity_usd * leverage:
        binding = "max_notional"
        leverage = notional / equity_usd

    qty = _floor_to_step(notional / entry, info.step_size)
    if qty <= 0:
        return reject(
            f"size rounds to zero at lot step {info.step_size:g} "
            f"(wanted {notional / entry:.8f})"
        )

    notional = qty * entry
    leverage = notional / equity_usd

    # When the venue pins leverage, that setting decides where liquidation sits
    # -- not the size this function chose.
    effective_leverage = (
        config.exchange_leverage if config.exchange_leverage is not None else leverage
    )
    liq_frac = liquidation_distance_frac(effective_leverage, maintenance_margin_rate)

    if notional < info.min_notional:
        return reject(
            f"notional ${notional:,.2f} below venue minimum ${info.min_notional:,.2f}"
        )

    # Recheck after rounding rather than trusting the algebra: lot rounding can
    # only reduce size, but min_notional and max_notional can interact, and this
    # is the one invariant that must hold when real money is at stake.
    if stop_frac * config.liquidation_safety_factor > liq_frac:
        # Reported with the real measurements rather than the generic zeros, so
        # the log line says how far outside the boundary the trade actually was.
        return SizingDecision(
            accepted=False,
            reason=(
                f"stop at {stop_frac * 100:.2f}% is inside the liquidation buffer "
                f"({liq_frac * 100:.2f}% at {effective_leverage:.1f}x, safety factor "
                f"{config.liquidation_safety_factor:g})"
            ),
            qty=0.0,
            notional_usd=0.0,
            leverage=effective_leverage,
            liquidation_distance_frac=liq_frac,
            stop_distance_frac=stop_frac,
            risk_usd=0.0,
            binding_constraint="liquidation",
        )

    return SizingDecision(
        accepted=True,
        reason="ok",
        qty=qty,
        notional_usd=notional,
        leverage=leverage,
        liquidation_distance_frac=liq_frac,
        stop_distance_frac=stop_frac,
        risk_usd=notional * stop_frac,
        binding_constraint=binding,
    )
