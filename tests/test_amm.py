"""Tests for constant-product AMM mechanics.

The properties pinned here are the ones whose violation would silently make a
backtest optimistic, so they are asserted against closed forms rather than
against previously-observed outputs.
"""

from __future__ import annotations

import math

import pytest

from solmeme.costs.amm import (
    Pool,
    buy_price_impact,
    entry_drag,
    exit_drag,
    isolated_round_trip_loss,
    max_size_for_drag_budget,
    round_trip_drag,
)


def make_pool(liquidity_usd: float = 25_000.0, fee: float = 0.0025) -> Pool:
    return Pool.from_usd_liquidity(liquidity_usd, sol_price_usd=200.0, fee=fee)


class TestPoolInvariants:
    def test_rejects_non_positive_reserves(self):
        with pytest.raises(ValueError):
            Pool(reserve_sol=0.0, reserve_token=1.0, fee=0.0)
        with pytest.raises(ValueError):
            Pool(reserve_sol=1.0, reserve_token=-1.0, fee=0.0)

    def test_rejects_out_of_range_fee(self):
        with pytest.raises(ValueError):
            Pool(reserve_sol=1.0, reserve_token=1.0, fee=1.0)
        with pytest.raises(ValueError):
            Pool(reserve_sol=1.0, reserve_token=1.0, fee=-0.01)

    def test_zero_fee_pool_conserves_k(self):
        pool = make_pool(fee=0.0)
        _, after = pool.buy(1.0)
        assert after.k == pytest.approx(pool.k, rel=1e-12)

    def test_fee_grows_k(self):
        """With a fee, the pool keeps the fee, so k strictly increases."""
        pool = make_pool(fee=0.0025)
        _, after = pool.buy(1.0)
        assert after.k > pool.k

    def test_balanced_construction_splits_value_evenly(self):
        pool = Pool.from_usd_liquidity(10_000.0, sol_price_usd=200.0, fee=0.0025)
        assert pool.reserve_sol * 200.0 == pytest.approx(5_000.0)


class TestPriceImpact:
    def test_buy_impact_is_size_over_reserve(self):
        """Exact closed form for constant product."""
        pool = make_pool()
        for sol_in in (0.001, 0.1, 1.0, 10.0):
            assert buy_price_impact(pool, sol_in) == pytest.approx(
                sol_in / pool.reserve_sol, rel=1e-12
            )

    def test_impact_is_monotonic_in_size(self):
        pool = make_pool()
        impacts = [buy_price_impact(pool, s) for s in (0.1, 1.0, 5.0, 20.0)]
        assert impacts == sorted(impacts)


class TestDrag:
    def test_entry_drag_matches_closed_form(self):
        """entry_drag == fee/(1-fee) + sol_in/reserve_sol."""
        pool = make_pool()
        for sol_in in (0.01, 0.25, 2.5):
            expected = pool.fee / (1 - pool.fee) + sol_in / pool.reserve_sol
            assert entry_drag(pool, sol_in) == pytest.approx(expected, rel=1e-10)

    def test_entry_drag_limit_is_fee_only(self):
        pool = make_pool()
        tiny = entry_drag(pool, 1e-9)
        assert tiny == pytest.approx(pool.fee / (1 - pool.fee), rel=1e-6)

    def test_exit_drag_is_positive_and_monotonic(self):
        pool = make_pool()
        drags = [exit_drag(pool, t) for t in (1e3, 1e5, 1e6, 1e7)]
        assert all(d > 0 for d in drags)
        assert drags == sorted(drags)

    def test_round_trip_drag_grows_with_size(self):
        """The property the naive model gets backwards."""
        pool = make_pool()
        drags = [round_trip_drag(pool, s) for s in (0.025, 0.125, 0.5, 2.5)]
        assert drags == sorted(drags)
        assert drags[0] < drags[-1]

    def test_round_trip_drag_shrinks_with_deeper_pool(self):
        notional_sol = 0.5
        drags = [
            round_trip_drag(make_pool(liq), notional_sol)
            for liq in (5_000, 25_000, 100_000, 1_000_000)
        ]
        assert drags == sorted(drags, reverse=True)

    def test_zero_fee_round_trip_drag_is_pure_impact(self):
        pool = make_pool(fee=0.0)
        drag = round_trip_drag(pool, 1.0)
        assert drag > 0
        # Entry impact alone is 1/reserve_sol; exit adds a similar term.
        assert drag == pytest.approx(
            entry_drag(pool, 1.0) + exit_drag(pool, 1.0 / pool.spot_price), rel=1e-12
        )


class TestIsolatedRoundTripContrast:
    def test_isolated_loss_converges_to_two_sided_fee(self):
        """Impact cancels itself; only the fee survives."""
        pool = make_pool(fee=0.0025)
        loss = isolated_round_trip_loss(pool, 1e-6)
        assert loss == pytest.approx(1 - (1 - pool.fee) ** 2, rel=1e-6)

    def test_isolated_loss_is_zero_without_fee(self):
        pool = make_pool(fee=0.0)
        assert isolated_round_trip_loss(pool, 1.0) == pytest.approx(0.0, abs=1e-12)

    def test_naive_model_understates_real_drag(self):
        """The headline reason a memecoin backtest lies.

        On a thin pool at a realistic size the naive 'buy and sell back'
        number is an order of magnitude below the true hurdle.
        """
        pool = make_pool(liquidity_usd=25_000.0)
        notional_sol = 2.5  # $500 at SOL=$200
        naive = isolated_round_trip_loss(pool, notional_sol)
        real = round_trip_drag(pool, notional_sol)
        assert real > 10 * naive


class TestSizeBudget:
    def test_respects_budget(self):
        pool = make_pool()
        budget = 0.02
        size = max_size_for_drag_budget(pool, budget)
        assert round_trip_drag(pool, size) == pytest.approx(budget, rel=1e-4)

    def test_returns_zero_when_fee_alone_busts_budget(self):
        pool = make_pool(fee=0.01)  # pump.fun curve
        # Two-sided fee floor is ~2.01%, so a 1% budget is unreachable.
        assert max_size_for_drag_budget(pool, 0.01) == 0.0

    def test_bigger_budget_allows_bigger_size(self):
        pool = make_pool()
        assert max_size_for_drag_budget(pool, 0.05) > max_size_for_drag_budget(pool, 0.01)

    def test_deeper_pool_allows_bigger_size(self):
        budget = 0.02
        small = max_size_for_drag_budget(make_pool(10_000), budget)
        big = max_size_for_drag_budget(make_pool(1_000_000), budget)
        assert big > small
        # Constant product: capacity scales linearly with reserves.
        assert big / small == pytest.approx(100.0, rel=0.05)


def test_no_nan_or_inf_anywhere():
    pool = make_pool()
    values = [
        entry_drag(pool, 0.5),
        exit_drag(pool, 1e5),
        round_trip_drag(pool, 0.5),
        isolated_round_trip_loss(pool, 0.5),
        max_size_for_drag_budget(pool, 0.03),
    ]
    assert all(math.isfinite(v) for v in values)
