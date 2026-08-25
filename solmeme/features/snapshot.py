"""Point-in-time view of a token, with lookahead made structurally impossible.

Every backtest on this asset class dies the same way: a feature quietly uses
information that did not exist yet. The token had 3,000 holders *eventually*;
the LP was burned *later*; the creator turned out to be a serial rugger *after*
you would have bought. Any of those, used at entry, manufactures an edge that
cannot be traded.

The defence here is structural rather than procedural. A `TokenSnapshot`
carries the timestamp it was taken at, and every field that came from an
observation carries its own timestamp. `validate_no_lookahead` then refuses any
snapshot containing an observation from the future. Feature functions consume
snapshots and nothing else, so they cannot reach around the check.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta


class LookaheadError(ValueError):
    """Raised when a snapshot contains information from after its own timestamp."""


@dataclass(frozen=True)
class Observation:
    """A single measured value and when it was measured."""

    value: float
    observed_at: datetime

    def __post_init__(self) -> None:
        if self.observed_at.tzinfo is None:
            raise ValueError("observed_at must be timezone-aware")


@dataclass(frozen=True)
class CreatorHistory:
    """What the deployer wallet had already done before this launch.

    The single most predictive family of features on this asset class, and the
    one most often skipped because it needs wallet-level history rather than
    price candles. All counts must be computed from launches strictly earlier
    than the snapshot time.
    """

    wallet: str
    as_of: datetime
    prior_launches: int = 0
    prior_rugs: int = 0
    # Launches that reached at least 10x their initial market cap.
    prior_runners: int = 0
    median_prior_peak_mcap_usd: float = 0.0
    # SOL the deployer has extracted from previous launches.
    realized_extraction_sol: float = 0.0

    @property
    def rug_rate(self) -> float:
        """Prior rug rate, shrunk toward the base rate for small samples.

        A wallet with one prior launch that rugged is not a 100% rugger. The
        shrinkage constant is deliberately heavy: deployer history is sparse,
        and an unshrunk rate on n=1 is the fastest way to fit noise.
        """
        base_rate, prior_weight = 0.70, 5.0
        if self.prior_launches == 0:
            return base_rate
        observed = self.prior_rugs / self.prior_launches
        w = self.prior_launches / (self.prior_launches + prior_weight)
        return w * observed + (1.0 - w) * base_rate

    @property
    def is_known_deployer(self) -> bool:
        return self.prior_launches > 0


@dataclass(frozen=True)
class TokenSnapshot:
    """Everything knowable about a token at `observed_at`, and nothing more.

    Fields are plain floats where the value is definitionally current (price,
    liquidity) and `Observation`s where a stale reading is possible and its
    age matters.
    """

    mint: str
    observed_at: datetime
    pool_created_at: datetime

    # Market state
    price_usd: float
    liquidity_usd: float
    market_cap_usd: float
    venue: str

    # Distribution
    holders: int
    top10_share: float
    dev_holding_share: float

    # Liquidity safety
    lp_burned: bool
    lp_locked_until: datetime | None

    # Recent flow, measured over the window ending at observed_at
    buys_5m: int
    sells_5m: int
    unique_buyers_5m: int
    volume_5m_usd: float

    # Launch microstructure
    bundled_buy_count: int  # buys landing in the launch bundle/block
    sniper_share: float     # supply taken by wallets buying in the first slot

    creator: CreatorHistory

    # Authority state. None means "not checked", which is deliberately distinct
    # from False: an unknown authority must never be silently treated as safe,
    # and must never be silently treated as a rug either. The search decides
    # what to do with unknowns; the schema refuses to guess.
    mint_authority_revoked: bool | None = None
    freeze_authority_revoked: bool | None = None

    # Social, optional -- absent for most tokens
    first_social_mention_at: datetime | None = None
    social_reach: float = 0.0

    extra: dict[str, Observation] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.observed_at.tzinfo is None:
            raise ValueError("observed_at must be timezone-aware")
        if self.liquidity_usd < 0 or self.price_usd < 0:
            raise ValueError("price and liquidity must be non-negative")
        if not 0.0 <= self.top10_share <= 1.0:
            raise ValueError("top10_share must be a fraction in [0, 1]")
        if not 0.0 <= self.dev_holding_share <= 1.0:
            raise ValueError("dev_holding_share must be a fraction in [0, 1]")
        if not 0.0 <= self.sniper_share <= 1.0:
            raise ValueError("sniper_share must be a fraction in [0, 1]")

    @property
    def age(self) -> timedelta:
        return self.observed_at - self.pool_created_at

    @property
    def age_minutes(self) -> float:
        return self.age.total_seconds() / 60.0

    @property
    def lp_is_secured(self) -> bool:
        """Burned, or locked past the moment we are looking at it."""
        if self.lp_burned:
            return True
        return self.lp_locked_until is not None and self.lp_locked_until > self.observed_at

    @property
    def authorities_known(self) -> bool:
        return (
            self.mint_authority_revoked is not None
            and self.freeze_authority_revoked is not None
        )

    @property
    def authorities_safe(self) -> bool:
        """Both authorities confirmed revoked. Unknown counts as not safe."""
        return (
            self.mint_authority_revoked is True
            and self.freeze_authority_revoked is True
        )

    @property
    def buy_sell_ratio(self) -> float:
        if self.sells_5m == 0:
            return float(self.buys_5m) if self.buys_5m else 1.0
        return self.buys_5m / self.sells_5m

    @property
    def minutes_since_first_mention(self) -> float | None:
        if self.first_social_mention_at is None:
            return None
        return (self.observed_at - self.first_social_mention_at).total_seconds() / 60.0


def validate_no_lookahead(snapshot: TokenSnapshot) -> None:
    """Refuse a snapshot that contains information from after its own timestamp.

    Called on every snapshot before it reaches a feature function. The check is
    cheap and the failure it prevents is silent and fatal, so it is not
    optional and there is no flag to disable it.
    """
    now = snapshot.observed_at

    if snapshot.pool_created_at > now:
        raise LookaheadError(
            f"{snapshot.mint}: pool created at {snapshot.pool_created_at} "
            f"which is after the snapshot time {now}"
        )
    if snapshot.creator.as_of > now:
        raise LookaheadError(
            f"{snapshot.mint}: creator history computed as of "
            f"{snapshot.creator.as_of}, after the snapshot time {now}"
        )
    if (
        snapshot.first_social_mention_at is not None
        and snapshot.first_social_mention_at > now
    ):
        raise LookaheadError(
            f"{snapshot.mint}: social mention at {snapshot.first_social_mention_at} "
            f"is after the snapshot time {now}"
        )
    for name, obs in snapshot.extra.items():
        if obs.observed_at > now:
            raise LookaheadError(
                f"{snapshot.mint}: extra field {name!r} observed at "
                f"{obs.observed_at}, after the snapshot time {now}"
            )

    # A lock expiring in the past is legal (the LP is simply unlocked now); a
    # lock is only suspicious if we somehow know about a future re-lock. That
    # is not representable here, which is deliberate.
