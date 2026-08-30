"""Tests for the decision layer.

Every branch that can refuse a trade has a test, because a gate whose refusal
paths are untested is a gate that will let something through on the one day it
matters.
"""

from __future__ import annotations

import time

import pytest

from flowbot.gate import AccountState, GateConfig, evaluate
from flowbot.schema import parse_signal
from flowbot.sizing import SizingConfig
from flowbot.venue import BinanceUsdMPublic
from tests.fixtures.binance_usdm import FakeSession, make_depth, make_premium_index

ENTRY = 42_150.0

BASE_PAYLOAD = {
    "v": 1,
    "id": "BINANCE:BTCUSDT.P-1-1735689600000-stack_break-L",
    "sym": "BINANCE:BTCUSDT.P",
    "tf": "1",
    "side": "long",
    "setup": "stack_break",
    "tier": "A",
    "regime": "trend_up",
    "t": 1735689600000,
    "entry": ENTRY,
    "stop": ENTRY * 0.998,   # 20 bps
    "tp1": ENTRY * 1.004,    # 40 bps  => R:R 2.0
    "tp2": ENTRY * 1.006,
    "rr": 2.0,
    "conf": 0.78,
    "edge_bps": 40.0,
    "cost_bps": 11.0,
    "net_bps": 29.0,
    "risk_pct": 0.5,
    "token": "secret",
}


def signal(**overrides):
    return parse_signal({**BASE_PAYLOAD, **overrides})


@pytest.fixture
def snapshot():
    return BinanceUsdMPublic(session=FakeSession(), ttl=60.0).snapshot("BTCUSDT")


@pytest.fixture
def account():
    return AccountState(equity_usd=1_000.0)


class TestAcceptance:
    def test_a_good_signal_is_accepted(self, snapshot, account):
        d = evaluate(signal(), snapshot, account)
        assert d.accept, d.reason
        assert d.sizing is not None and d.sizing.accepted
        assert d.cost is not None
        assert d.live_net_bps is not None and d.live_net_bps > 0

    def test_the_decision_explains_itself(self, snapshot, account):
        row = evaluate(signal(), snapshot, account).as_row()
        assert row["accept"] is True
        assert row["breakedge_bps"] > 0
        assert row["notional_usd"] > 0
        assert row["binding_constraint"] == "risk"

    def test_live_cost_replaces_the_chart_estimate(self, snapshot, account):
        """The chart guessed 11 bps; the book says otherwise, and the book wins."""
        d = evaluate(signal(), snapshot, account)
        assert d.cost.total_bps != pytest.approx(11.0)
        assert d.live_net_bps == pytest.approx(
            signal().measured_edge_bps() - d.cost.total_bps
        )


class TestProvenanceAndFreshness:
    def test_tier_outside_the_allowed_set_is_refused(self, snapshot, account):
        cfg = GateConfig(allowed_tiers=frozenset({"A"}))
        d = evaluate(signal(tier="B"), snapshot, account, cfg)
        assert not d.accept
        assert "not permitted" in d.reason

    def test_stale_venue_data_is_refused(self, snapshot, account):
        d = evaluate(signal(), snapshot, account, now=time.time() + 3_600)
        assert not d.accept
        assert "venue data is" in d.reason

    def test_staleness_is_checked_before_anything_is_computed(self, snapshot, account):
        d = evaluate(signal(), snapshot, account, now=time.time() + 3_600)
        assert d.cost is None and d.sizing is None


class TestTradeShape:
    def test_poor_reward_to_risk_is_refused(self, snapshot, account):
        d = evaluate(signal(rr=0.9), snapshot, account)
        assert not d.accept
        assert "R:R" in d.reason

    def test_low_confidence_is_refused_when_a_floor_is_set(self, snapshot, account):
        d = evaluate(signal(conf=0.2), snapshot, account, GateConfig(min_confidence=0.5))
        assert not d.accept
        assert "confidence" in d.reason


class TestPortfolioLimits:
    def test_already_in_a_position(self, snapshot):
        acct = AccountState(equity_usd=1_000.0, open_positions=1)
        d = evaluate(signal(), snapshot, acct)
        assert not d.accept
        assert "already holding" in d.reason

    def test_daily_loss_limit_stops_trading(self, snapshot):
        acct = AccountState(equity_usd=1_000.0, realized_pnl_today_usd=-75.0)
        d = evaluate(signal(), snapshot, acct, GateConfig(daily_loss_limit_usd=50.0))
        assert not d.accept
        assert "daily loss limit" in d.reason

    def test_profit_does_not_trip_the_loss_limit(self, snapshot):
        acct = AccountState(equity_usd=1_000.0, realized_pnl_today_usd=75.0)
        assert evaluate(signal(), snapshot, acct).accept

    def test_cooldown_between_signals(self, snapshot):
        now = time.time()
        acct = AccountState(equity_usd=1_000.0, last_signal_ts=now - 10)
        d = evaluate(signal(), snapshot, acct, GateConfig(cooldown_seconds=60), now=now)
        assert not d.accept
        assert "cooldown" in d.reason

    def test_cooldown_expires(self, snapshot):
        now = time.time()
        acct = AccountState(equity_usd=1_000.0, last_signal_ts=now - 120)
        assert evaluate(signal(), snapshot, acct, GateConfig(cooldown_seconds=60), now=now).accept


class TestFundingBlackout:
    def test_stands_aside_near_settlement(self, account):
        soon = int((time.time() + 60) * 1000)
        session = FakeSession(premium=make_premium_index(next_funding_ms=soon))
        snap = BinanceUsdMPublic(session=session).snapshot("BTCUSDT")
        d = evaluate(signal(), snap, account, GateConfig(funding_blackout_seconds=120))
        assert not d.accept
        assert "funding settles" in d.reason

    def test_trades_outside_the_window(self, snapshot, account):
        assert evaluate(signal(), snapshot, account).accept


class TestCostGates:
    def test_edge_below_the_live_cost_floor_is_refused(self, snapshot, account):
        """A 12 bps target does not survive a ~9 bps round trip."""
        d = evaluate(
            signal(tp1=ENTRY * 1.0012, tp2=ENTRY * 1.002, rr=1.5, stop=ENTRY * 0.9992),
            snapshot,
            account,
        )
        assert not d.accept
        assert "net edge" in d.reason

    def test_cost_divergence_from_the_chart_is_refused(self, snapshot, account):
        """The chart priced a market that is not the one in front of us."""
        d = evaluate(signal(cost_bps=0.5), snapshot, account,
                     GateConfig(max_cost_divergence_bps=2.0))
        assert not d.accept
        assert "exceeds the assumed" in d.reason

    def test_cheaper_than_expected_is_not_a_rejection(self, snapshot, account):
        assert evaluate(signal(cost_bps=50.0), snapshot, account).accept

    def test_a_book_too_thin_to_fill_is_refused_not_raised(self, account):
        """"Nobody is offering enough size" is an ordinary market state."""
        session = FakeSession(depth=make_depth(qty_per_level=0.00001, levels=5))
        snap = BinanceUsdMPublic(session=session).snapshot("BTCUSDT")
        d = evaluate(signal(), snap, account)
        assert not d.accept
        assert "cannot price the round trip" in d.reason


class TestSizingIntegration:
    def test_sizing_refusal_propagates_with_its_reason(self, snapshot, account):
        cfg = SizingConfig(exchange_leverage=100)
        d = evaluate(signal(stop=ENTRY * 0.99, rr=2.0, tp1=ENTRY * 1.02, tp2=ENTRY * 1.03),
                     snapshot, account, sizing_config=cfg)
        assert not d.accept
        assert "sizing:" in d.reason
        assert "liquidation buffer" in d.reason

    def test_tiny_account_cannot_meet_the_venue_minimum(self, snapshot):
        acct = AccountState(equity_usd=20.0)
        d = evaluate(signal(), snapshot, acct)
        assert not d.accept
        assert "sizing:" in d.reason
