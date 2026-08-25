"""Tests for the round-trip cost model and the BreakEdge dial board."""

from __future__ import annotations

import pytest

from solmeme.config import (
    BASE_TX_FEE_LAMPORTS,
    EXECUTION_PROFILES,
    LAMPORTS_PER_SOL,
    AccountConfig,
    CostConfig,
)
from solmeme.costs.cost_model import (
    breakeven_win_rate,
    compute_breakedge,
    fixed_cost_sol_per_tx,
    required_edge_for_target,
)
from solmeme.costs.floor_table import (
    build_floor_table,
    cheapest_configuration,
    optimal_size_by_liquidity,
)


class TestFixedCost:
    def test_no_failures_means_single_attempt(self):
        profile = EXECUTION_PROFILES["standard_protected"]
        never_fails = type(profile)(**{**profile.__dict__, "fail_rate": 0.0})
        cost, attempts = fixed_cost_sol_per_tx(never_fails)
        assert attempts == 1.0
        expected = (
            never_fails.jito_tip_lamports
            + BASE_TX_FEE_LAMPORTS
            + never_fails.cu_price_microlamports * never_fails.compute_units / 1e6
        ) / LAMPORTS_PER_SOL
        assert cost == pytest.approx(expected, rel=1e-12)

    def test_failures_increase_cost(self):
        profile = EXECUTION_PROFILES["standard_protected"]
        flaky = type(profile)(**{**profile.__dict__, "fail_rate": 0.5})
        assert fixed_cost_sol_per_tx(flaky)[0] > fixed_cost_sol_per_tx(profile)[0]

    def test_tip_is_not_multiplied_by_retries(self):
        """Jito tips are only charged when the bundle lands."""
        profile = EXECUTION_PROFILES["standard_protected"]
        flaky = type(profile)(**{**profile.__dict__, "fail_rate": 0.9})
        cost, attempts = fixed_cost_sol_per_tx(flaky)
        tip_sol = profile.jito_tip_lamports / LAMPORTS_PER_SOL
        burn = (
            BASE_TX_FEE_LAMPORTS + profile.cu_price_microlamports * profile.compute_units / 1e6
        ) / LAMPORTS_PER_SOL
        assert cost == pytest.approx(tip_sol + burn * attempts, rel=1e-12)

    def test_rejects_certain_failure(self):
        profile = EXECUTION_PROFILES["standard_protected"]
        doomed = type(profile)(**{**profile.__dict__, "fail_rate": 1.0})
        with pytest.raises(ValueError):
            fixed_cost_sol_per_tx(doomed)

    def test_aggressive_sniping_is_far_more_expensive(self):
        aggressive, _ = fixed_cost_sol_per_tx(EXECUTION_PROFILES["sniper_aggressive"])
        patient, _ = fixed_cost_sol_per_tx(EXECUTION_PROFILES["patient"])
        assert aggressive > 30 * patient


class TestBreakEdge:
    def test_components_sum_to_total(self):
        b = compute_breakedge(50.0, 50_000.0)
        assert b.variable_bps + b.fixed_bps == pytest.approx(b.total_bps, rel=1e-12)

    def test_fixed_cost_fraction_is_inverse_in_size(self):
        """Doubling notional halves the fixed-cost share."""
        small = compute_breakedge(10.0, 100_000.0)
        big = compute_breakedge(20.0, 100_000.0)
        assert big.fixed_bps == pytest.approx(small.fixed_bps / 2.0, rel=1e-9)

    def test_price_impact_grows_with_size(self):
        small = compute_breakedge(10.0, 100_000.0)
        big = compute_breakedge(1_000.0, 100_000.0)
        assert big.price_impact_bps > small.price_impact_bps

    def test_breakedge_is_u_shaped_in_size(self):
        """Fixed cost dominates at the bottom, impact at the top."""
        liq = 100_000.0
        sizes = (2, 5, 20, 85, 400, 2_000, 10_000)
        curve = [(s, compute_breakedge(s, liq).total_bps) for s in sizes]
        values = [v for _, v in curve]
        trough = values.index(min(values))
        assert 0 < trough < len(values) - 1, "expected an interior minimum"
        assert values[:trough] == sorted(values[:trough], reverse=True)
        assert values[trough:] == sorted(values[trough:])

    def test_dominant_component_flips_with_size(self):
        liq = 100_000.0
        assert compute_breakedge(3.0, liq).dominant_component in {"jito_tip", "priority_fee"}
        assert compute_breakedge(5_000.0, liq).dominant_component == "price_impact"

    def test_public_mempool_carries_mev_tax(self):
        cfg = CostConfig()
        protected = compute_breakedge(50.0, 100_000.0, cfg.with_(execution="standard_protected"))
        public = compute_breakedge(50.0, 100_000.0, cfg.with_(execution="standard_public"))
        assert protected.mev_tax_bps == 0.0
        assert public.mev_tax_bps > 0.0

    def test_pumpfun_curve_is_costlier_than_raydium(self):
        cfg = CostConfig()
        curve = compute_breakedge(50.0, 100_000.0, cfg.with_(venue="pumpfun_curve"))
        ray = compute_breakedge(50.0, 100_000.0, cfg.with_(venue="raydium_ammv4"))
        assert curve.swap_fee_bps > ray.swap_fee_bps

    def test_deeper_pool_lowers_breakedge(self):
        thin = compute_breakedge(100.0, 10_000.0)
        deep = compute_breakedge(100.0, 1_000_000.0)
        assert deep.total_bps < thin.total_bps

    def test_rejects_bad_inputs(self):
        with pytest.raises(ValueError):
            compute_breakedge(0.0, 10_000.0)
        with pytest.raises(ValueError):
            compute_breakedge(10.0, 0.0)

    def test_sol_price_scales_fixed_cost_only(self):
        """Fixed costs are denominated in SOL, so a SOL rally raises the hurdle."""
        cheap = CostConfig(account=AccountConfig(sol_price_usd=100.0))
        rich = CostConfig(account=AccountConfig(sol_price_usd=400.0))
        b_cheap = compute_breakedge(50.0, 100_000.0, cheap)
        b_rich = compute_breakedge(50.0, 100_000.0, rich)
        assert b_rich.fixed_bps == pytest.approx(4 * b_cheap.fixed_bps, rel=1e-9)
        assert b_rich.variable_bps == pytest.approx(b_cheap.variable_bps, rel=1e-9)


class TestPayoffMath:
    def test_breakeven_win_rate_symmetric_case(self):
        """Zero cost, symmetric payoff -> 50%."""
        assert breakeven_win_rate(0.0, 100.0, 100.0) == pytest.approx(0.5)

    def test_cost_raises_required_win_rate(self):
        assert breakeven_win_rate(50.0, 100.0, 100.0) > 0.5

    def test_impossible_when_cost_exceeds_win(self):
        assert breakeven_win_rate(200.0, 100.0, 100.0) == float("inf")

    def test_lottery_payoff_tolerates_low_win_rate(self):
        """A 20x winner needs very few wins even with a heavy cost floor."""
        rate = breakeven_win_rate(600.0, avg_win_bps=20_000.0, avg_loss_bps=9_000.0)
        assert 0.0 < rate < 0.5

    def test_required_edge_decreases_with_more_trades(self):
        few = required_edge_for_target(200.0, 5_000.0, trades=10)
        many = required_edge_for_target(200.0, 5_000.0, trades=100)
        assert many < few
        assert many > 200.0  # can never go below the cost floor

    def test_required_edge_rejects_zero_trades(self):
        with pytest.raises(ValueError):
            required_edge_for_target(200.0, 5_000.0, trades=0)


class TestFloorTable:
    def test_grid_covers_every_combination(self):
        df = build_floor_table(
            sizes_usd=(10.0, 100.0),
            liquidity_tiers_usd={"a": 10_000.0, "b": 100_000.0},
            venues=("raydium_ammv4", "pumpfun_curve"),
            executions=("patient", "standard_protected"),
        )
        assert len(df) == 2 * 2 * 2 * 2
        assert df["breakedge_bps"].notna().all()
        assert (df["breakedge_bps"] > 0).all()

    def test_optimum_beats_the_minimum_size(self):
        for opt in optimal_size_by_liquidity():
            assert opt.breakedge_at_optimum_bps < opt.breakedge_at_min_size_bps

    def test_optimal_size_grows_with_liquidity(self):
        opts = optimal_size_by_liquidity()
        sizes = [o.optimal_size_usd for o in opts]
        assert sizes == sorted(sizes)

    def test_small_account_cannot_reach_deep_pool_optimum(self):
        """The capital constraint, stated as a test rather than an opinion."""
        opts = optimal_size_by_liquidity(CostConfig(account=AccountConfig(equity_usd=540.0)))
        assert any(not o.reachable for o in opts)

    def test_large_account_reaches_more_optima(self):
        small = optimal_size_by_liquidity(CostConfig(account=AccountConfig(equity_usd=540.0)))
        large = optimal_size_by_liquidity(CostConfig(account=AccountConfig(equity_usd=50_000.0)))
        assert sum(o.reachable for o in large) > sum(o.reachable for o in small)

    def test_cheapest_configuration_is_sorted_and_complete(self):
        df = cheapest_configuration(50.0, 100_000.0)
        assert df["breakedge_bps"].is_monotonic_increasing
        assert len(df) == 6 * 4  # venues x execution profiles
