"""Tests for snapshots and features.

The lookahead tests carry the weight. A feature bug produces a weak strategy;
a lookahead bug produces a strong one that cannot be traded, which is far more
expensive because you act on it.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import pytest

from solmeme.features.registry import (
    REGISTRY,
    compute_features,
    families,
)
from solmeme.features.snapshot import (
    CreatorHistory,
    LookaheadError,
    Observation,
    TokenSnapshot,
    validate_no_lookahead,
)

NOW = datetime(2026, 8, 25, 12, 0, tzinfo=timezone.utc)


def make_snapshot(**overrides) -> TokenSnapshot:
    defaults: dict = {
        "mint": "Mint111",
        "observed_at": NOW,
        "pool_created_at": NOW - timedelta(minutes=45),
        "price_usd": 0.00004,
        "liquidity_usd": 38_000.0,
        "market_cap_usd": 420_000.0,
        "venue": "raydium_ammv4",
        "holders": 612,
        "top10_share": 0.31,
        "dev_holding_share": 0.02,
        "lp_burned": True,
        "lp_locked_until": None,
        "buys_5m": 140,
        "sells_5m": 95,
        "unique_buyers_5m": 118,
        "volume_5m_usd": 22_000.0,
        "bundled_buy_count": 3,
        "sniper_share": 0.06,
        "creator": CreatorHistory(
            "Dev1", NOW, prior_launches=8, prior_rugs=3, prior_runners=2
        ),
    }
    defaults.update(overrides)
    return TokenSnapshot(**defaults)


class TestLookahead:
    def test_clean_snapshot_passes(self):
        validate_no_lookahead(make_snapshot())

    def test_future_pool_creation_rejected(self):
        s = make_snapshot(pool_created_at=NOW + timedelta(minutes=1))
        with pytest.raises(LookaheadError, match="pool created"):
            validate_no_lookahead(s)

    def test_future_creator_history_rejected(self):
        """The subtlest and most damaging case: 'this dev turned out to rug'."""
        s = make_snapshot(
            creator=CreatorHistory("Dev1", NOW + timedelta(days=30), prior_launches=8, prior_rugs=8)
        )
        with pytest.raises(LookaheadError, match="creator history"):
            validate_no_lookahead(s)

    def test_future_social_mention_rejected(self):
        s = make_snapshot(first_social_mention_at=NOW + timedelta(minutes=10))
        with pytest.raises(LookaheadError, match="social mention"):
            validate_no_lookahead(s)

    def test_future_extra_observation_rejected(self):
        s = make_snapshot(
            extra={"late": Observation(1.0, NOW + timedelta(seconds=1))}
        )
        with pytest.raises(LookaheadError, match="extra field"):
            validate_no_lookahead(s)

    def test_past_observations_are_fine(self):
        s = make_snapshot(extra={"early": Observation(1.0, NOW - timedelta(hours=2))})
        validate_no_lookahead(s)

    def test_compute_features_enforces_the_check(self):
        """The guard cannot be bypassed by going straight to features."""
        s = make_snapshot(pool_created_at=NOW + timedelta(minutes=1))
        with pytest.raises(LookaheadError):
            compute_features(s)

    def test_naive_datetime_rejected(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            make_snapshot(observed_at=datetime(2026, 8, 25, 12, 0))  # noqa: DTZ001
        with pytest.raises(ValueError, match="timezone-aware"):
            Observation(1.0, datetime(2026, 8, 25, 12, 0))  # noqa: DTZ001


class TestSnapshotValidation:
    @pytest.mark.parametrize("field", ["top10_share", "dev_holding_share", "sniper_share"])
    def test_shares_must_be_fractions(self, field):
        with pytest.raises(ValueError):
            make_snapshot(**{field: 1.5})
        with pytest.raises(ValueError):
            make_snapshot(**{field: -0.1})

    def test_negative_price_or_liquidity_rejected(self):
        with pytest.raises(ValueError):
            make_snapshot(price_usd=-1.0)
        with pytest.raises(ValueError):
            make_snapshot(liquidity_usd=-1.0)


class TestLpSecurity:
    def test_burned_lp_is_secured(self):
        assert make_snapshot(lp_burned=True).lp_is_secured

    def test_lock_expiring_in_future_is_secured(self):
        s = make_snapshot(lp_burned=False, lp_locked_until=NOW + timedelta(days=30))
        assert s.lp_is_secured

    def test_expired_lock_is_not_secured(self):
        s = make_snapshot(lp_burned=False, lp_locked_until=NOW - timedelta(days=1))
        assert not s.lp_is_secured

    def test_no_lock_at_all_is_not_secured(self):
        assert not make_snapshot(lp_burned=False, lp_locked_until=None).lp_is_secured


class TestCreatorHistory:
    def test_unknown_deployer_gets_base_rate(self):
        c = CreatorHistory("New", NOW)
        assert c.rug_rate == pytest.approx(0.70)
        assert not c.is_known_deployer

    def test_single_rug_is_shrunk_far_below_one(self):
        """n=1 must not produce a 100% estimate."""
        c = CreatorHistory("Dev", NOW, prior_launches=1, prior_rugs=1)
        assert 0.70 < c.rug_rate < 0.80

    def test_large_sample_approaches_observed_rate(self):
        c = CreatorHistory("Dev", NOW, prior_launches=100, prior_rugs=100)
        assert c.rug_rate > 0.95

    def test_clean_deployer_pulled_below_base_rate(self):
        c = CreatorHistory("Dev", NOW, prior_launches=50, prior_rugs=5)
        assert c.rug_rate < 0.30

    def test_shrinkage_is_monotonic_in_sample_size(self):
        rates = [
            CreatorHistory("D", NOW, prior_launches=n, prior_rugs=n).rug_rate
            for n in (1, 5, 20, 100)
        ]
        assert rates == sorted(rates)


class TestFeatures:
    def test_every_feature_is_finite_on_a_normal_snapshot(self):
        values = compute_features(make_snapshot())
        assert len(values) == len(REGISTRY)
        assert all(math.isfinite(v) for v in values.values())

    def test_every_feature_has_a_stated_mechanism(self):
        """A feature with no mechanism is a free parameter to overfit."""
        for feature in REGISTRY.values():
            assert len(feature.mechanism) > 40, feature.name

    def test_unknown_feature_name_raises(self):
        with pytest.raises(KeyError):
            compute_features(make_snapshot(), names=("not_a_feature",))

    def test_families_partition_the_registry(self):
        assert sum(len(v) for v in families().values()) == len(REGISTRY)

    def test_no_price_path_features(self):
        """Momentum/candle features are excluded by design."""
        banned = {"rsi", "macd", "ema", "sma", "momentum", "bollinger"}
        for name in REGISTRY:
            assert not any(b in name.lower() for b in banned)

    def test_zero_denominators_do_not_explode(self):
        s = make_snapshot(
            buys_5m=0, sells_5m=0, unique_buyers_5m=0, volume_5m_usd=0.0,
            market_cap_usd=0.0, holders=0,
        )
        values = compute_features(s)
        assert all(
            math.isfinite(v) for k, v in values.items() if k != "breakedge_bps"
        )

    def test_breakedge_feature_tracks_liquidity(self):
        thin = compute_features(make_snapshot(liquidity_usd=8_000.0))["breakedge_bps"]
        deep = compute_features(make_snapshot(liquidity_usd=800_000.0))["breakedge_bps"]
        assert thin > deep

    def test_breakedge_is_infinite_without_liquidity(self):
        assert compute_features(make_snapshot(liquidity_usd=0.0))["breakedge_bps"] == float("inf")

    def test_missing_social_uses_sentinel_not_nan(self):
        v = compute_features(make_snapshot(first_social_mention_at=None))
        assert v["minutes_since_social"] == 10_000.0
        assert v["has_social"] == 0.0

    def test_unique_buyer_ratio_detects_wash_pattern(self):
        organic = compute_features(make_snapshot(buys_5m=100, unique_buyers_5m=95))
        wash = compute_features(make_snapshot(buys_5m=100, unique_buyers_5m=4))
        assert organic["unique_buyer_ratio"] > wash["unique_buyer_ratio"]

    def test_holders_per_minute_normalises_age(self):
        young = make_snapshot(holders=100, pool_created_at=NOW - timedelta(minutes=10))
        old = make_snapshot(holders=100, pool_created_at=NOW - timedelta(minutes=1000))
        assert (
            compute_features(young)["holders_per_minute"]
            > compute_features(old)["holders_per_minute"]
        )
