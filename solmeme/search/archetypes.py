"""Known memecoin strategy archetypes, priced against the cost model.

*** Read this before reading the numbers. ***

The payoff shapes below are PRIORS, not measurements. They are the hypothesis
each archetype implies, written down explicitly so it can be tested and, more
importantly, so it can be falsified cheaply. Nothing here has been measured on
real data by this package. Anyone quoting these as results is quoting a guess.

What the screen *does* establish without any data at all is which archetypes
are structurally impossible at a given account size. That part is arithmetic,
not opinion: if an archetype's own claimed payoff shape cannot clear its own
cost floor, no amount of skill at executing it changes the outcome, and it can
be discarded before a single line of backtest code is written.

That is the cheapest research there is, and it is why this file exists before
the backtest engine rather than after it.
"""

from __future__ import annotations

from dataclasses import dataclass

from solmeme.config import CostConfig
from solmeme.costs.cost_model import breakeven_win_rate, compute_breakedge
from solmeme.search.statistics import minimum_trades_for_detection


@dataclass(frozen=True)
class Archetype:
    """One way people claim to make money, stated precisely enough to test."""

    name: str
    thesis: str
    execution: str
    venue: str
    # Pool depth at the moment of entry -- the driver of the cost floor.
    typical_liquidity_usd: float
    # PRIOR payoff shape, in bps. Not measured.
    avg_win_bps: float
    avg_loss_bps: float
    # PRIOR hit rate, as a range. Not measured.
    claimed_win_rate: tuple[float, float]
    trades_per_day: float
    # What has to be true about the world for this to work at all.
    requires: tuple[str, ...]
    # The specific reason it usually fails.
    failure_mode: str
    # Set when the archetype cannot be executed at all, regardless of how good
    # the signal is. Favourable arithmetic on an unimplementable strategy is
    # the most seductive failure mode in this whole exercise, so it is a field
    # rather than a footnote.
    hard_blocker: str | None = None


ARCHETYPES: tuple[Archetype, ...] = (
    Archetype(
        name="launch sniping",
        thesis="Buy within the first slots of a launch, sell into the first "
               "wave of buyers minutes later.",
        execution="sniper_aggressive",
        venue="pumpfun_curve",
        typical_liquidity_usd=4_000.0,
        avg_win_bps=12_000.0,
        avg_loss_bps=7_000.0,
        claimed_win_rate=(0.15, 0.30),
        trades_per_day=30.0,
        requires=(
            "sub-second reaction from a co-located node",
            "private orderflow to avoid being the sandwich",
            "capital to absorb a high failed-transaction rate",
        ),
        failure_mode="You are racing operators with better infrastructure and "
                     "100x the capital. Your fixed cost per attempt is the "
                     "same as theirs, but it is a far larger fraction of your "
                     "position.",
    ),
    Archetype(
        name="graduation front-run",
        thesis="Buy on the bonding curve shortly before it migrates to a real "
               "AMM, sell into the migration liquidity event.",
        execution="standard_protected",
        venue="pumpfun_curve",
        typical_liquidity_usd=25_000.0,
        avg_win_bps=6_000.0,
        avg_loss_bps=4_500.0,
        claimed_win_rate=(0.25, 0.40),
        trades_per_day=8.0,
        requires=(
            "reliable detection of curve progress before migration",
            "the migration actually attracting external buyers",
        ),
        failure_mode="The 1% bonding-curve fee is charged on both legs, and "
                     "the migration is widely watched, so the move is largely "
                     "priced before you can act on it.",
    ),
    Archetype(
        name="smart-money copy",
        thesis="Mirror wallets with a measured history of profitable exits.",
        execution="standard_protected",
        venue="raydium_ammv4",
        typical_liquidity_usd=60_000.0,
        avg_win_bps=5_000.0,
        avg_loss_bps=3_500.0,
        claimed_win_rate=(0.30, 0.45),
        trades_per_day=6.0,
        requires=(
            "wallet skill that persists out of sample, not just in sample",
            "latency low enough that you are not buying their exit",
            "enough capital that their position size is meaningful to copy",
        ),
        failure_mode="Wallet rankings rarely persist across periods, and by "
                     "the time a wallet is identifiable as smart, copying it "
                     "at any latency means paying the price impact it created.",
    ),
    Archetype(
        name="social first-mention",
        thesis="Buy on the first mention by an account with real reach, before "
               "the broader crowd arrives.",
        execution="standard_protected",
        venue="raydium_ammv4",
        typical_liquidity_usd=40_000.0,
        avg_win_bps=9_000.0,
        avg_loss_bps=5_000.0,
        claimed_win_rate=(0.20, 0.35),
        trades_per_day=4.0,
        requires=(
            "a streaming feed of mentions, not a polled one",
            "reach scoring that is not gamed by bought engagement",
            "the mention being genuinely first, not an echo",
        ),
        failure_mode="Most accounts with reach are paid to post, which makes "
                     "the mention a signal of someone else's exit rather than "
                     "of demand.",
    ),
    Archetype(
        name="safety-filtered survivor hold",
        thesis="Buy only tokens passing every checkable safety filter -- LP "
               "secured, authorities revoked, supply dispersed, deployer clean "
               "-- and hold for the rare large move.",
        execution="patient",
        venue="raydium_ammv4",
        typical_liquidity_usd=120_000.0,
        avg_win_bps=25_000.0,
        avg_loss_bps=5_500.0,
        claimed_win_rate=(0.10, 0.20),
        trades_per_day=2.0,
        requires=(
            "filters that genuinely lower the rug rate rather than just the "
            "opportunity count",
            "the discipline to hold through drawdown for the tail outcome",
        ),
        failure_mode="Filters that everyone applies stop selecting; the "
                     "surviving population may simply be priced accordingly.",
    ),
    Archetype(
        name="momentum scalping",
        thesis="Trade five-minute price and volume patterns on active tokens.",
        execution="standard_public",
        venue="raydium_ammv4",
        typical_liquidity_usd=80_000.0,
        avg_win_bps=1_500.0,
        avg_loss_bps=1_000.0,
        claimed_win_rate=(0.45, 0.55),
        trades_per_day=25.0,
        requires=("a genuine short-horizon predictive signal in the price path",),
        failure_mode="The payoff is symmetric and small, so the cost floor is "
                     "a large fraction of the average win. Being right 55% of "
                     "the time is not enough after paying it twice per trade.",
    ),
    Archetype(
        name="paid-promotion fade",
        thesis="Identify tokens whose visibility was bought, and take the "
               "other side of the buyers it attracts.",
        execution="patient",
        venue="raydium_ammv4",
        typical_liquidity_usd=90_000.0,
        avg_win_bps=3_000.0,
        avg_loss_bps=4_000.0,
        claimed_win_rate=(0.55, 0.70),
        trades_per_day=3.0,
        requires=(
            "a borrow or short venue, which mostly does not exist for these "
            "tokens",
            "or an inventory position taken before the promotion, which is a "
            "different strategy",
        ),
        failure_mode="Being right about direction is worth nothing without an "
                     "instrument to express it in.",
        hard_blocker="No borrow or perp market exists for tokens at this size, "
                     "so the position cannot be opened at all.",
    ),
)


@dataclass(frozen=True)
class ArchetypeVerdict:
    """Arithmetic on one archetype. Not a forecast -- a feasibility check."""

    archetype: Archetype
    position_usd: float
    breakedge_bps: float
    required_win_rate: float
    claimed_win_rate: tuple[float, float]
    # Detectability at the midpoint of the claimed hit rate, and at its
    # optimistic end. The optimistic figure is the one that matters when
    # deciding what to test: it answers "if this strategy is as good as its
    # advocates claim, how long until I could tell?". When even that exceeds
    # the horizon you have, the experiment cannot settle the question, and a
    # negative result from it would carry no information.
    trades_to_detect: int
    days_to_detect: float
    trades_to_detect_optimistic: int
    days_to_detect_optimistic: float

    @property
    def structurally_impossible(self) -> bool:
        """True when even a winning trade cannot cover the round trip."""
        return self.required_win_rate == float("inf")

    @property
    def clears_on_optimistic_prior(self) -> bool:
        return (
            not self.structurally_impossible
            and self.claimed_win_rate[1] > self.required_win_rate
        )

    @property
    def clears_on_pessimistic_prior(self) -> bool:
        return (
            not self.structurally_impossible
            and self.claimed_win_rate[0] > self.required_win_rate
        )

    @property
    def margin_bps(self) -> float:
        """Expected value per trade at the midpoint of the claimed hit rate."""
        if self.structurally_impossible:
            return float("-inf")
        p = sum(self.claimed_win_rate) / 2.0
        gross = p * self.archetype.avg_win_bps - (1 - p) * self.archetype.avg_loss_bps
        return gross - self.breakedge_bps

    def is_answerable(self, horizon_days: float = 90.0) -> bool:
        """Whether the optimistic case could be confirmed within a horizon."""
        return self.days_to_detect_optimistic <= horizon_days

    @property
    def is_blocked(self) -> bool:
        return self.archetype.hard_blocker is not None

    @property
    def status(self) -> str:
        if self.is_blocked:
            return "BLOCKED"
        if self.structurally_impossible:
            return "IMPOSSIBLE"
        if self.clears_on_pessimistic_prior:
            return "TESTABLE"
        if self.clears_on_optimistic_prior:
            return "MARGINAL"
        return "DEAD ON PRIOR"


def screen_archetype(
    archetype: Archetype, config: CostConfig | None = None, position_usd: float | None = None
) -> ArchetypeVerdict:
    """Price one archetype's own claimed shape against its own cost floor."""
    config = config or CostConfig()
    if position_usd is None:
        position_usd = config.account.equity_usd * config.account.max_position_fraction

    cell = config.with_(venue=archetype.venue, execution=archetype.execution)
    floor = compute_breakedge(position_usd, archetype.typical_liquidity_usd, cell).total_bps

    required = breakeven_win_rate(floor, archetype.avg_win_bps, archetype.avg_loss_bps)

    def detectability(win_rate: float) -> tuple[int, float]:
        """Trades and days needed to confirm the edge implied by a hit rate."""
        mean = win_rate * archetype.avg_win_bps - (1 - win_rate) * archetype.avg_loss_bps
        variance = (
            win_rate * (archetype.avg_win_bps - mean) ** 2
            + (1 - win_rate) * (-archetype.avg_loss_bps - mean) ** 2
        )
        trades = minimum_trades_for_detection(mean - floor, variance**0.5)
        return trades, trades / max(archetype.trades_per_day, 1e-9)

    mid_trades, mid_days = detectability(sum(archetype.claimed_win_rate) / 2.0)
    opt_trades, opt_days = detectability(archetype.claimed_win_rate[1])

    return ArchetypeVerdict(
        archetype=archetype,
        position_usd=position_usd,
        breakedge_bps=floor,
        required_win_rate=required,
        claimed_win_rate=archetype.claimed_win_rate,
        trades_to_detect=mid_trades,
        days_to_detect=mid_days,
        trades_to_detect_optimistic=opt_trades,
        days_to_detect_optimistic=opt_days,
    )


def screen_all(
    config: CostConfig | None = None, position_usd: float | None = None
) -> list[ArchetypeVerdict]:
    """Screen every archetype.

    Blocked archetypes sort last regardless of their arithmetic. Ranking an
    unimplementable strategy first because its numbers look good is exactly
    the mistake this screen exists to prevent.
    """
    verdicts = [screen_archetype(a, config, position_usd) for a in ARCHETYPES]
    return sorted(verdicts, key=lambda v: (not v.is_blocked, v.margin_bps), reverse=True)
