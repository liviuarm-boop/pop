"""Tests for position sizing and the liquidation guard."""

from __future__ import annotations

import time

import pytest

from flowbot.sizing import (
    SizingConfig,
    _floor_to_step,
    liquidation_distance_frac,
    size_position,
)
from flowbot.venue import SymbolInfo

ENTRY = 42_150.0


@pytest.fixture
def info() -> SymbolInfo:
    return SymbolInfo("BTCUSDT", tick_size=0.1, step_size=0.001,
                      min_notional=100.0, fetched_at=time.time())


def long_stop(pct: float) -> float:
    return ENTRY * (1.0 - pct)


class TestLiquidationDistance:
    def test_lower_leverage_is_further_from_liquidation(self):
        assert liquidation_distance_frac(5, 0.004) > liquidation_distance_frac(50, 0.004)

    def test_maintenance_margin_pulls_liquidation_closer(self):
        assert liquidation_distance_frac(50, 0.01) < liquidation_distance_frac(50, 0.004)

    def test_never_negative(self):
        """Past a certain leverage the position is already unmaintainable."""
        assert liquidation_distance_frac(1000, 0.05) == 0.0

    def test_rejects_non_positive_leverage(self):
        with pytest.raises(ValueError):
            liquidation_distance_frac(0, 0.004)


class TestRiskSizing:
    def test_stop_loss_costs_exactly_the_risk_budget(self, info):
        d = size_position(10_000, ENTRY, long_stop(0.005), 1.0, 0.004, info)
        assert d.accepted
        # $10k equity, 1% risk => $100 lost if the stop fills, within lot rounding.
        assert d.risk_usd == pytest.approx(100.0, rel=0.01)

    def test_tighter_stop_means_larger_position(self, info):
        wide = size_position(10_000, ENTRY, long_stop(0.010), 1.0, 0.004, info)
        tight = size_position(10_000, ENTRY, long_stop(0.002), 1.0, 0.004, info)
        assert tight.notional_usd > wide.notional_usd
        # ...but the same money at risk. That is the whole point of the rule.
        assert tight.risk_usd == pytest.approx(wide.risk_usd, rel=0.02)

    def test_risk_is_the_binding_constraint_for_sane_settings(self, info):
        d = size_position(10_000, ENTRY, long_stop(0.005), 0.5, 0.004, info)
        assert d.binding_constraint == "risk"

    def test_operator_leverage_ceiling_binds(self, info):
        d = size_position(1_000, ENTRY, long_stop(0.001), 5.0, 0.004, info,
                          SizingConfig(max_leverage=3.0))
        assert d.accepted
        assert d.leverage <= 3.0 + 1e-9

    def test_max_notional_binds(self, info):
        d = size_position(1_000_000, ENTRY, long_stop(0.005), 1.0, 0.004, info,
                          SizingConfig(max_notional_usd=50_000))
        assert d.accepted
        assert d.notional_usd <= 50_000


class TestExchangeLeverageGuard:
    """The failure mode that actually matters at high leverage."""

    def test_wide_stop_behind_liquidation_is_refused(self, info):
        """At 100x, liquidation is ~0.6% away. An 0.8% stop is unreachable."""
        d = size_position(1_000, ENTRY, long_stop(0.008), 0.5, 0.004, info,
                          SizingConfig(exchange_leverage=100))
        assert not d.accepted
        assert "liquidation buffer" in d.reason
        assert d.binding_constraint == "liquidation"

    def test_the_same_stop_is_fine_at_moderate_leverage(self, info):
        d = size_position(1_000, ENTRY, long_stop(0.008), 0.5, 0.004, info,
                          SizingConfig(exchange_leverage=20))
        assert d.accepted

    def test_rejection_reports_the_real_measurements(self, info):
        d = size_position(1_000, ENTRY, long_stop(0.008), 0.5, 0.004, info,
                          SizingConfig(exchange_leverage=100))
        assert d.liquidation_distance_frac == pytest.approx(0.006, abs=1e-9)
        assert d.stop_distance_frac == pytest.approx(0.008, abs=1e-9)

    def test_safety_factor_tightens_the_requirement(self, info):
        stop = long_stop(0.006)
        lenient = size_position(1_000, ENTRY, stop, 0.5, 0.004, info,
                                SizingConfig(exchange_leverage=50, liquidation_safety_factor=1.0))
        strict = size_position(1_000, ENTRY, stop, 0.5, 0.004, info,
                               SizingConfig(exchange_leverage=50, liquidation_safety_factor=3.0))
        assert lenient.accepted
        assert not strict.accepted

    def test_derived_leverage_keeps_liquidation_far_away(self, info):
        """Without a pinned venue setting, disciplined sizing is self-protecting."""
        d = size_position(1_000, ENTRY, long_stop(0.008), 0.5, 0.004, info)
        assert d.accepted
        assert d.liquidation_distance_frac > d.stop_distance_frac * 10


class TestVenueConstraints:
    def test_below_minimum_notional_is_refused(self, info):
        """Lot rounding leaves 0.001 BTC (~$42), under the venue's $100 floor."""
        d = size_position(1_000, ENTRY, long_stop(0.08), 0.5, 0.004, info)
        assert not d.accepted
        assert "below venue minimum" in d.reason

    def test_quantity_is_floored_to_the_lot_step(self, info):
        d = size_position(10_000, ENTRY, long_stop(0.005), 1.0, 0.004, info)
        assert d.accepted
        steps = d.qty / info.step_size
        assert steps == pytest.approx(round(steps), abs=1e-6)

    def test_size_rounding_to_zero_is_refused(self):
        coarse = SymbolInfo("X", 0.1, step_size=1.0, min_notional=0.0, fetched_at=time.time())
        d = size_position(100, ENTRY, long_stop(0.05), 0.5, 0.004, coarse)
        assert not d.accepted
        assert "rounds to zero" in d.reason


class TestValidation:
    def test_stop_at_entry(self, info):
        d = size_position(1_000, ENTRY, ENTRY, 0.5, 0.004, info)
        assert not d.accepted
        assert "stop is at the entry price" in d.reason

    @pytest.mark.parametrize("equity", [0.0, -100.0])
    def test_non_positive_equity(self, info, equity):
        with pytest.raises(ValueError):
            size_position(equity, ENTRY, long_stop(0.005), 0.5, 0.004, info)

    @pytest.mark.parametrize("risk", [0.0, 101.0])
    def test_risk_pct_out_of_range(self, info, risk):
        with pytest.raises(ValueError):
            size_position(1_000, ENTRY, long_stop(0.005), risk, 0.004, info)

    def test_config_validation(self):
        with pytest.raises(ValueError):
            SizingConfig(max_leverage=0)
        with pytest.raises(ValueError):
            SizingConfig(liquidation_safety_factor=0.5)
        with pytest.raises(ValueError):
            SizingConfig(exchange_leverage=-1)

    def test_short_side_sizes_identically(self, info):
        long_d = size_position(10_000, ENTRY, ENTRY * 0.995, 1.0, 0.004, info)
        short_d = size_position(10_000, ENTRY, ENTRY * 1.005, 1.0, 0.004, info)
        assert long_d.qty == pytest.approx(short_d.qty, rel=0.01)


class TestLotRounding:
    """Exchanges validate quantity precision against their own step size.

    The obvious `floor(v / step) * step` yields 0.059000000000000004 for a
    0.001 step, which is not a multiple of 0.001 in the base the venue checks.
    """

    def test_rounds_exactly_to_the_step(self):
        assert _floor_to_step(0.0593, 0.001) == 0.059
        assert repr(_floor_to_step(0.0593, 0.001)) == "0.059"

    @pytest.mark.parametrize(
        "value,step,expected",
        [
            (1.23456, 0.01, 1.23),
            (7.0, 1.0, 7.0),
            (0.4, 0.001, 0.4),
            (0.0009, 0.001, 0.0),
            (99.999, 0.1, 99.9),
        ],
    )
    def test_floors_never_rounds_up(self, value, step, expected):
        assert _floor_to_step(value, step) == pytest.approx(expected, abs=1e-12)

    def test_zero_step_passes_through(self):
        assert _floor_to_step(1.2345, 0.0) == 1.2345

    def test_sized_quantity_is_an_exact_multiple(self, info):
        from decimal import Decimal

        d = size_position(10_000, ENTRY, long_stop(0.005), 1.0, 0.004, info)
        assert d.accepted
        remainder = Decimal(str(d.qty)) % Decimal(str(info.step_size))
        assert remainder == 0
