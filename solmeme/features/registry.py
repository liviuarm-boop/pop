"""Feature functions, grouped by the mechanism each one is a proxy for.

Every feature here is documented with *why* it might predict, not just what it
computes. That is not decoration: a feature with no mechanism behind it is a
free parameter for the search to overfit, and on a grid this size you get as
many spurious winners as you supply spurious inputs. If the mechanism cannot
be stated in a sentence, the feature does not belong.

Deliberately absent: anything derived only from the price path. Momentum,
RSI-style oscillators and candle patterns on a two-hour-old token are noise
with a chart attached, and the cost floor from `solmeme.costs` is far above
whatever they could deliver. The features that separate outcomes on this asset
class are about *who holds the token and who created it*, which is why the
data layer is wallet-oriented rather than candle-oriented.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from solmeme.config import CostConfig
from solmeme.costs.cost_model import compute_breakedge
from solmeme.features.snapshot import TokenSnapshot, validate_no_lookahead

FeatureFn = Callable[[TokenSnapshot], float]


@dataclass(frozen=True)
class Feature:
    """A named feature and the mechanism it stands in for."""

    name: str
    family: str
    fn: FeatureFn
    mechanism: str
    # True when a higher value is expected to be better for a buyer. Used to
    # sanity-check that a fitted direction matches the stated prior; a feature
    # that "works" backwards is usually a data bug.
    higher_is_better: bool | None

    def __call__(self, snapshot: TokenSnapshot) -> float:
        return self.fn(snapshot)


# --------------------------------------------------------------------------
# Deployer risk. Who made this, and what did they do last time?
# --------------------------------------------------------------------------

def creator_rug_rate(s: TokenSnapshot) -> float:
    return s.creator.rug_rate


def creator_is_known(s: TokenSnapshot) -> float:
    return 1.0 if s.creator.is_known_deployer else 0.0


def creator_runner_rate(s: TokenSnapshot) -> float:
    if s.creator.prior_launches == 0:
        return 0.0
    return s.creator.prior_runners / s.creator.prior_launches


def creator_extraction_per_launch(s: TokenSnapshot) -> float:
    if s.creator.prior_launches == 0:
        return 0.0
    return s.creator.realized_extraction_sol / s.creator.prior_launches


# --------------------------------------------------------------------------
# Distribution. Who can dump on you, and how fast?
# --------------------------------------------------------------------------

def top10_share(s: TokenSnapshot) -> float:
    return s.top10_share


def dev_holding_share(s: TokenSnapshot) -> float:
    return s.dev_holding_share


def holder_count(s: TokenSnapshot) -> float:
    return float(s.holders)


def log_holders(s: TokenSnapshot) -> float:
    """Holder count is heavily right-skewed; log makes thresholds comparable."""
    return math.log10(max(1, s.holders))


def sniper_share(s: TokenSnapshot) -> float:
    return s.sniper_share


def bundled_buy_count(s: TokenSnapshot) -> float:
    """Buys landing in the launch bundle.

    A high count means the supply was distributed to coordinated wallets in
    the first slot rather than to a real market. Those wallets exit into the
    first genuine bid, which is yours.
    """
    return float(s.bundled_buy_count)


def holders_per_minute(s: TokenSnapshot) -> float:
    """Organic distribution rate, robust to the absolute age of the token."""
    return s.holders / max(1.0, s.age_minutes)


# --------------------------------------------------------------------------
# Liquidity safety. Can the floor be removed while you are standing on it?
# --------------------------------------------------------------------------

def lp_secured(s: TokenSnapshot) -> float:
    return 1.0 if s.lp_is_secured else 0.0


def mint_authority_revoked(s: TokenSnapshot) -> float:
    """1 revoked, 0 still held, -1 not checked.

    The three states are kept distinct on purpose. Folding "unknown" into
    either of the other two is how a safety filter quietly stops filtering.
    """
    if s.mint_authority_revoked is None:
        return -1.0
    return 1.0 if s.mint_authority_revoked else 0.0


def freeze_authority_revoked(s: TokenSnapshot) -> float:
    if s.freeze_authority_revoked is None:
        return -1.0
    return 1.0 if s.freeze_authority_revoked else 0.0


def authorities_safe(s: TokenSnapshot) -> float:
    return 1.0 if s.authorities_safe else 0.0


def liquidity_to_mcap(s: TokenSnapshot) -> float:
    """Depth relative to notional value.

    A token with a $2M market cap sitting on $8k of liquidity cannot be exited
    by its holders at anything near the quoted price. The ratio is what makes
    the quoted market cap meaningful or meaningless.
    """
    if s.market_cap_usd <= 0:
        return 0.0
    return s.liquidity_usd / s.market_cap_usd


# --------------------------------------------------------------------------
# Flow. What is actually happening right now?
# --------------------------------------------------------------------------

def buy_sell_ratio(s: TokenSnapshot) -> float:
    return s.buy_sell_ratio


def unique_buyer_ratio(s: TokenSnapshot) -> float:
    """Distinct buyers per buy transaction.

    Near 1.0 means many different wallets are buying once. Near 0 means a few
    wallets are trading back and forth, which is what wash volume looks like
    from the outside.
    """
    if s.buys_5m == 0:
        return 0.0
    return min(1.0, s.unique_buyers_5m / s.buys_5m)


def turnover(s: TokenSnapshot) -> float:
    """Five-minute volume against pool depth."""
    if s.liquidity_usd <= 0:
        return 0.0
    return s.volume_5m_usd / s.liquidity_usd


# --------------------------------------------------------------------------
# Timing.
# --------------------------------------------------------------------------

def age_minutes(s: TokenSnapshot) -> float:
    return s.age_minutes


def minutes_since_social(s: TokenSnapshot) -> float:
    """Minutes since the first social mention; large when there is none.

    Encoded as a sentinel rather than NaN so it can be thresholded directly:
    "no mention yet" and "mentioned a long time ago" are both late, for
    different reasons, and the search can separate them by other features.
    """
    value = s.minutes_since_first_mention
    return 10_000.0 if value is None else value


def has_social(s: TokenSnapshot) -> float:
    return 0.0 if s.first_social_mention_at is None else 1.0


# --------------------------------------------------------------------------
# Cost awareness. The feature that ties the system together.
# --------------------------------------------------------------------------

def breakedge_bps(
    s: TokenSnapshot, config: CostConfig | None = None, notional_usd: float | None = None
) -> float:
    """What this specific trade would have to return just to break even.

    Making the cost floor a feature rather than a post-hoc adjustment lets the
    search learn to avoid expensive trades directly, instead of finding gross
    edge and losing it at execution. In practice this single feature does more
    work than any signal, because it varies by an order of magnitude across
    the tokens a screener surfaces.
    """
    config = config or CostConfig()
    if notional_usd is None:
        notional_usd = config.account.equity_usd * config.account.max_position_fraction
    if s.liquidity_usd <= 0:
        return float("inf")
    return compute_breakedge(notional_usd, s.liquidity_usd, config).total_bps


REGISTRY: dict[str, Feature] = {}


def _register(
    name: str, family: str, fn: FeatureFn, mechanism: str, higher_is_better: bool | None
) -> None:
    REGISTRY[name] = Feature(name, family, fn, mechanism, higher_is_better)


_register(
    "creator_rug_rate", "deployer", creator_rug_rate,
    "Deployers repeat. A wallet that rugged its last five launches is telling "
    "you what it intends to do with this one.",
    higher_is_better=False,
)
_register(
    "creator_is_known", "deployer", creator_is_known,
    "A deployer with any history at all is a different population from a "
    "fresh wallet, in both directions -- it is the interaction with rug rate "
    "that carries the information.",
    higher_is_better=None,
)
_register(
    "creator_runner_rate", "deployer", creator_runner_rate,
    "A handful of deployers reliably produce tokens that run. Rare, and the "
    "sample is always small, hence the shrinkage on the underlying rate.",
    higher_is_better=True,
)
_register(
    "creator_extraction_per_launch", "deployer", creator_extraction_per_launch,
    "SOL previously extracted per launch measures how systematically this "
    "wallet monetises its buyers.",
    higher_is_better=False,
)
_register(
    "top10_share", "distribution", top10_share,
    "Concentrated supply is a queue of sellers ahead of you, all of whom are "
    "further in profit than you are.",
    higher_is_better=False,
)
_register(
    "dev_holding_share", "distribution", dev_holding_share,
    "Supply still in the deployer's hands is the most motivated seller there is.",
    higher_is_better=False,
)
_register(
    "holder_count", "distribution", holder_count,
    "More holders means the supply has actually dispersed rather than sitting "
    "in a handful of coordinated wallets.",
    higher_is_better=True,
)
_register(
    "log_holders", "distribution", log_holders,
    "Log scale so a threshold means the same thing at 100 and at 10,000 holders.",
    higher_is_better=True,
)
_register(
    "sniper_share", "distribution", sniper_share,
    "Supply taken in the first slot belongs to wallets whose entire strategy "
    "is selling it to the next buyer.",
    higher_is_better=False,
)
_register(
    "bundled_buy_count", "distribution", bundled_buy_count,
    "Buys landing in the launch bundle indicate the float was pre-allocated "
    "to coordinated wallets rather than sold to a market.",
    higher_is_better=False,
)
_register(
    "holders_per_minute", "distribution", holders_per_minute,
    "Organic distribution rate, comparable across tokens of different ages.",
    higher_is_better=True,
)
_register(
    "lp_secured", "safety", lp_secured,
    "Unburned, unlocked LP can be withdrawn at any moment, which converts "
    "your position to zero with no price path to exit on.",
    higher_is_better=True,
)
_register(
    "mint_authority_revoked", "safety", mint_authority_revoked,
    "An un-revoked mint authority means the supply you are pricing is not the "
    "supply that will exist. The deployer can dilute you to zero without ever "
    "selling a token on the market.",
    higher_is_better=True,
)
_register(
    "freeze_authority_revoked", "safety", freeze_authority_revoked,
    "An un-revoked freeze authority means your tokens can be made "
    "non-transferable while you hold them, which removes your exit entirely "
    "regardless of what the price does.",
    higher_is_better=True,
)
_register(
    "authorities_safe", "safety", authorities_safe,
    "Both hard rug vectors confirmed closed. Checkable before entry, unlike "
    "every behavioural signal, which makes it the cheapest filter available.",
    higher_is_better=True,
)
_register(
    "liquidity_to_mcap", "safety", liquidity_to_mcap,
    "A market cap unsupported by depth is a number, not a price you can sell at.",
    higher_is_better=True,
)
_register(
    "buy_sell_ratio", "flow", buy_sell_ratio,
    "Immediate order-flow imbalance. Weak on its own and trivially spoofable, "
    "included so the search can measure exactly how weak.",
    higher_is_better=True,
)
_register(
    "unique_buyer_ratio", "flow", unique_buyer_ratio,
    "Separates many wallets buying once from a few wallets trading with "
    "themselves, which is what wash volume looks like from outside.",
    higher_is_better=True,
)
_register(
    "turnover", "flow", turnover,
    "Volume against depth. Very high turnover on a thin pool is churn, and "
    "churn is where your cost floor gets paid repeatedly.",
    higher_is_better=None,
)
_register(
    "age_minutes", "timing", age_minutes,
    "Age separates the launch scrum from an established pool. The cost model "
    "already says the scrum is the expensive place to be.",
    higher_is_better=None,
)
_register(
    "minutes_since_social", "timing", minutes_since_social,
    "Distance from the first public mention. Buying before the crowd is the "
    "edge; buying after it is the exit liquidity.",
    higher_is_better=False,
)
_register(
    "has_social", "timing", has_social,
    "Whether anyone has mentioned it at all -- a precondition for the crowd "
    "that any exit depends on.",
    higher_is_better=None,
)
_register(
    "breakedge_bps", "cost", breakedge_bps,
    "What this trade must return to break even. Varies by an order of "
    "magnitude across screener output, so filtering on it directly is usually "
    "worth more than any signal.",
    higher_is_better=False,
)


def compute_features(
    snapshot: TokenSnapshot, names: tuple[str, ...] | None = None
) -> dict[str, float]:
    """Evaluate features for one snapshot, after the lookahead check.

    The validation is not optional and not a separate step callers can forget.
    """
    validate_no_lookahead(snapshot)
    selected = names or tuple(REGISTRY)
    out: dict[str, float] = {}
    for name in selected:
        if name not in REGISTRY:
            raise KeyError(f"unknown feature {name!r}")
        out[name] = REGISTRY[name](snapshot)
    return out


def families() -> dict[str, list[str]]:
    """Feature names grouped by family, for reporting and ablation."""
    out: dict[str, list[str]] = {}
    for name, feature in REGISTRY.items():
        out.setdefault(feature.family, []).append(name)
    return out
