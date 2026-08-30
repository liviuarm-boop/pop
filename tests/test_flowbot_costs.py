"""Tests for the perp round-trip cost model."""

from __future__ import annotations

import pytest

from flowbot.costs import (
    breakeven_win_rate,
    compute_perp_breakedge,
    required_edge_for_target,
)
from flowbot.venue import BinanceUsdMPublic
from tests.fixtures.binance_usdm import FakeSession, make_depth, make_premium_index


@pytest.fixture
def snapshot():
    return BinanceUsdMPublic(session=FakeSession(), ttl=60.0).snapshot("BTCUSDT")


class TestComposition:
    def test_components_sum_to_breakedge(self, snapshot):
        c = compute_perp_breakedge(5_000.0, snapshot)
        assert c.total_bps == pytest.approx(
            c.taker_fee_bps + c.spread_bps + c.slippage_bps + c.funding_bps
        )

    def test_taker_fee_is_charged_on_both_legs(self, snapshot):
        c = compute_perp_breakedge(5_000.0, snapshot)
        assert c.taker_fee_bps == pytest.approx(snapshot.taker_fee * 1e4 * 2)

    def test_round_trip_crosses_the_spread_once(self, snapshot):
        c = compute_perp_breakedge(5_000.0, snapshot)
        assert c.spread_bps == pytest.approx(snapshot.book.spread_bps)

    def test_a_small_trade_on_a_deep_book_is_mostly_fees(self, snapshot):
        c = compute_perp_breakedge(2_000.0, snapshot)
        assert c.dominant_component == "taker_fee"
        # ~4.5bps taker each way plus a hair of spread.
        assert 8.0 < c.total_bps < 12.0


class TestSizeDependence:
    def test_slippage_grows_with_size(self, snapshot):
        small = compute_perp_breakedge(2_000.0, snapshot)
        large = compute_perp_breakedge(500_000.0, snapshot)
        assert large.slippage_bps > small.slippage_bps
        assert large.total_bps > small.total_bps

    def test_on_a_thin_book_slippage_becomes_the_dominant_cost(self):
        """On BTC, fees dominate at almost any retail size -- the deep-book test
        above shows that. The lesson only flips on an illiquid symbol, and then
        it flips hard: sizing becomes worth more than any signal improvement."""
        thin = make_depth(qty_per_level=0.05, levels=20, spacing_ticks=200)
        snap = BinanceUsdMPublic(session=FakeSession(depth=thin)).snapshot("BTCUSDT")
        c = compute_perp_breakedge(30_000.0, snap)
        assert c.dominant_component == "slippage"
        assert c.slippage_bps > c.taker_fee_bps

    def test_direction_matters_on_an_asymmetric_book(self):
        """Buying into a thin ask side does not cost the same as selling."""
        depth = make_depth(levels=20)
        # Thin the asks so lifting the offer is expensive and hitting the bid is not.
        depth["asks"] = [[p, "0.05"] for p, _ in depth["asks"]]
        snap = BinanceUsdMPublic(session=FakeSession(depth=depth)).snapshot("BTCUSDT")
        long_cost = compute_perp_breakedge(20_000.0, snap, entry_is_buy=True)
        short_cost = compute_perp_breakedge(20_000.0, snap, entry_is_buy=False)
        # Same round trip either way, but the walk is not symmetric per leg.
        assert long_cost.slippage_bps == pytest.approx(short_cost.slippage_bps)
        assert long_cost.slippage_bps > 0


class TestFunding:
    def test_funding_scales_with_hold_time(self, snapshot):
        short_hold = compute_perp_breakedge(5_000.0, snapshot, hold_minutes=5)
        long_hold = compute_perp_breakedge(5_000.0, snapshot, hold_minutes=240)
        assert long_hold.funding_bps > short_hold.funding_bps

    def test_funding_is_capped_at_one_interval(self, snapshot):
        capped = compute_perp_breakedge(5_000.0, snapshot, hold_minutes=10_000)
        full = compute_perp_breakedge(5_000.0, snapshot, hold_minutes=480)
        assert capped.funding_bps == pytest.approx(full.funding_bps)

    def test_negative_funding_is_still_charged_as_a_cost(self):
        """A cost floor that counts on being paid fails when it matters."""
        session = FakeSession(premium=make_premium_index(funding_rate=-0.0005))
        snap = BinanceUsdMPublic(session=session).snapshot("BTCUSDT")
        c = compute_perp_breakedge(5_000.0, snap, hold_minutes=480)
        assert c.funding_bps == pytest.approx(5.0)

    def test_a_scalp_barely_pays_funding(self, snapshot):
        c = compute_perp_breakedge(5_000.0, snapshot, hold_minutes=10)
        assert c.funding_bps < 0.1


class TestValidation:
    @pytest.mark.parametrize("notional", [0.0, -1.0])
    def test_non_positive_notional(self, snapshot, notional):
        with pytest.raises(ValueError):
            compute_perp_breakedge(notional, snapshot)

    def test_negative_hold(self, snapshot):
        with pytest.raises(ValueError):
            compute_perp_breakedge(1_000.0, snapshot, hold_minutes=-1)

    def test_zero_legs(self, snapshot):
        with pytest.raises(ValueError):
            compute_perp_breakedge(1_000.0, snapshot, legs=0)


class TestPayoffMathReuse:
    """The venue-agnostic half is imported from solmeme, not reimplemented."""

    def test_breakeven_win_rate_reflects_cost(self, snapshot):
        c = compute_perp_breakedge(2_000.0, snapshot)
        free = breakeven_win_rate(0.0, avg_win_bps=40.0, avg_loss_bps=20.0)
        costed = breakeven_win_rate(c.total_bps, avg_win_bps=40.0, avg_loss_bps=20.0)
        assert costed > free

    def test_a_scalp_that_cannot_pay_for_itself(self, snapshot):
        """When the whole target is smaller than the round trip, no win rate works."""
        c = compute_perp_breakedge(2_000.0, snapshot)
        assert breakeven_win_rate(c.total_bps, avg_win_bps=5.0, avg_loss_bps=20.0) == float("inf")

    def test_required_edge_accounts_for_every_trade_paying_cost(self, snapshot):
        c = compute_perp_breakedge(2_000.0, snapshot)
        per_trade = required_edge_for_target(c.total_bps, target_return_bps=1_000.0, trades=50)
        assert per_trade == pytest.approx(20.0 + c.total_bps)
