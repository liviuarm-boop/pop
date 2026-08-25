"""Tests for the search statistics and the edge map.

The important tests here are the two adversarial ones at the bottom: a grid of
pure noise must produce no viable plateau, and a grid with a planted edge must
recover it. A search harness that fails either is worse than useless, because
it produces confident results in both cases.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from solmeme.search.edge_map import build_edge_map
from solmeme.search.space import ParamSpace, default_memecoin_space
from solmeme.search.statistics import (
    deflated_t_stat,
    expected_max_t_under_null,
    minimum_trades_for_detection,
    multiple_testing_threshold,
    rank_correlation,
    summarize_edge,
)


class TestSummarizeEdge:
    def test_rejects_empty(self):
        with pytest.raises(ValueError):
            summarize_edge(np.array([]))

    def test_basic_moments(self):
        r = np.array([100.0, -50.0, 200.0, -50.0])
        s = summarize_edge(r)
        assert s.n_trades == 4
        assert s.mean_bps == pytest.approx(50.0)
        assert s.win_rate == pytest.approx(0.5)

    def test_t_stat_scales_with_sample_size(self):
        rng = np.random.default_rng(1)
        small = summarize_edge(rng.normal(100, 1000, 50), seed=1)
        big = summarize_edge(rng.normal(100, 1000, 5000), seed=1)
        assert abs(big.t_stat) > abs(small.t_stat)

    def test_ci_brackets_the_mean(self):
        s = summarize_edge(np.random.default_rng(2).normal(80, 500, 300), seed=2)
        assert s.ci_low_bps < s.mean_bps < s.ci_high_bps

    def test_top_trade_share_flags_single_outcome_edge(self):
        """A mean carried entirely by one trade must be visible as such."""
        r = np.full(200, -10.0)
        r[0] = 50_000.0
        s = summarize_edge(r)
        assert s.mean_bps > 0
        assert s.top_trade_share > 0.9

    def test_top_trade_share_low_for_broad_edge(self):
        r = np.random.default_rng(3).normal(100, 200, 500)
        assert summarize_edge(r, seed=3).top_trade_share < 0.1

    def test_single_trade_is_handled(self):
        s = summarize_edge(np.array([250.0]))
        assert s.n_trades == 1
        assert s.t_stat == 0.0


class TestMultipleTesting:
    def test_single_trial_has_no_penalty(self):
        assert expected_max_t_under_null(1) == 0.0

    def test_bar_rises_with_trials(self):
        bars = [expected_max_t_under_null(n) for n in (10, 100, 1_000, 10_000)]
        assert bars == sorted(bars)

    def test_bar_matches_known_magnitudes(self):
        """Sanity-anchored against sqrt(2 ln N), the asymptotic form."""
        for n in (100, 1_000, 10_000):
            assert expected_max_t_under_null(n) == pytest.approx(
                math.sqrt(2 * math.log(n)), rel=0.25
            )

    def test_deflated_t_is_negative_below_the_bar(self):
        assert deflated_t_stat(2.0, 1_000) < 0
        assert deflated_t_stat(6.0, 1_000) > 0

    def test_threshold_includes_safety_margin(self):
        assert multiple_testing_threshold(100, 1.0) == pytest.approx(
            expected_max_t_under_null(100) + 1.0
        )

    def test_rejects_zero_trials(self):
        with pytest.raises(ValueError):
            expected_max_t_under_null(0)


class TestDetectability:
    def test_small_edges_need_impractical_samples(self):
        """A 50 bps edge against memecoin volatility is not measurable."""
        assert minimum_trades_for_detection(50, 3_000) > 10_000

    def test_large_asymmetric_edges_are_detectable(self):
        assert minimum_trades_for_detection(2_000, 15_000) < 500

    def test_zero_edge_is_never_detectable(self):
        assert minimum_trades_for_detection(0, 1_000) > 10**9

    def test_more_volatility_needs_more_trades(self):
        assert minimum_trades_for_detection(100, 5_000) > minimum_trades_for_detection(
            100, 1_000
        )


class TestRankCorrelation:
    def test_perfect_agreement(self):
        a = np.array([1.0, 2.0, 3.0, 4.0])
        assert rank_correlation(a, a * 3 + 1) == pytest.approx(1.0)

    def test_perfect_inversion(self):
        a = np.array([1.0, 2.0, 3.0, 4.0])
        assert rank_correlation(a, -a) == pytest.approx(-1.0)

    def test_constant_series_is_zero_not_nan(self):
        a = np.array([1.0, 2.0, 3.0])
        assert rank_correlation(a, np.ones(3)) == 0.0

    def test_length_mismatch_raises(self):
        with pytest.raises(ValueError):
            rank_correlation(np.ones(3), np.ones(4))


class TestParamSpace:
    def test_size_is_the_product(self):
        assert ParamSpace({"a": (1, 2, 3), "b": (1, 2)}).size == 6

    def test_default_space_is_large_enough_to_need_correction(self):
        assert default_memecoin_space().size > 10_000

    def test_cells_are_unique_and_complete(self):
        space = ParamSpace({"a": (1, 2, 3), "b": ("x", "y")})
        cells = list(space.cells())
        assert len(cells) == len(set(cells)) == space.size

    def test_corner_has_fewer_neighbors_than_interior(self):
        space = ParamSpace({"a": (1, 2, 3), "b": (1, 2, 3)})
        corner = space.from_index((0, 0))
        interior = space.from_index((1, 1))
        assert len(space.neighbors(corner)) == 2
        assert len(space.neighbors(interior)) == 4

    def test_neighbors_differ_in_exactly_one_dimension(self):
        space = ParamSpace({"a": (1, 2, 3), "b": (1, 2, 3), "c": (1, 2)})
        cell = space.from_index((1, 1, 0))
        for neighbor in space.neighbors(cell):
            diffs = sum(1 for x, y in zip(cell, neighbor, strict=True) if x != y)
            assert diffs == 1

    def test_neighbourhood_is_symmetric(self):
        space = ParamSpace({"a": (1, 2, 3), "b": (1, 2, 3)})
        for cell in space.cells():
            for neighbor in space.neighbors(cell):
                assert cell in space.neighbors(neighbor)

    def test_rejects_empty_and_duplicate_dimensions(self):
        with pytest.raises(ValueError):
            ParamSpace({})
        with pytest.raises(ValueError):
            ParamSpace({"a": ()})
        with pytest.raises(ValueError):
            ParamSpace({"a": (1, 1, 2)})

    def test_subspace_pins_a_dimension(self):
        space = ParamSpace({"a": (1, 2, 3), "b": ("x", "y")})
        assert space.subspace(b="y").size == 3
        with pytest.raises(KeyError):
            space.subspace(missing=1)
        with pytest.raises(ValueError):
            space.subspace(b="z")


def _grid_space() -> ParamSpace:
    return ParamSpace({"threshold": tuple(range(8)), "horizon": tuple(range(8))})


class TestEdgeMapAdversarial:
    """The two tests the harness exists to pass."""

    def test_pure_noise_yields_no_viable_plateau(self):
        """64 cells of nothing. Some will look good. None may survive."""
        space = _grid_space()
        rng = np.random.default_rng(42)
        returns = {c: rng.normal(0.0, 3_000.0, 300) for c in space.cells()}
        oos = {c: rng.normal(0.0, 3_000.0, 300) for c in space.cells()}

        edge_map = build_edge_map(space, returns, breakedge_by_cell=150.0,
                                  oos_returns_by_cell=oos)

        # Something always wins a 64-way race.
        best = edge_map.best_cell()
        assert best is not None and best.is_stats.t_stat > 1.5

        # But nothing may clear the bar for having run 64 races.
        assert edge_map.plateaus() == []
        assert "no cell cleared" in edge_map.summary()

    def test_planted_edge_is_recovered_as_a_plateau(self):
        """A genuine edge in one corner, noise everywhere else."""
        space = _grid_space()
        rng = np.random.default_rng(7)

        def has_edge(cell) -> bool:
            params = dict(cell)
            return params["threshold"] >= 5 and params["horizon"] >= 5

        returns, oos = {}, {}
        for cell in space.cells():
            mu = 900.0 if has_edge(cell) else 0.0
            returns[cell] = rng.normal(mu, 1_500.0, 900)
            oos[cell] = rng.normal(mu, 1_500.0, 900)

        edge_map = build_edge_map(space, returns, breakedge_by_cell=150.0,
                                  oos_returns_by_cell=oos)
        plateaus = edge_map.plateaus()

        assert plateaus, "planted edge was not recovered"
        biggest = plateaus[0]
        # The planted region is 3x3 = 9 cells.
        assert biggest.size >= 6
        # Every recovered cell must come from the planted region, not around it.
        assert all(has_edge(c) for c in biggest.cells)
        # And the recommended setting sits inside it.
        assert has_edge(biggest.center(space))

    def test_isolated_spike_is_not_promoted_to_a_plateau(self):
        """One lucky cell in a field of noise must not be reported."""
        space = _grid_space()
        rng = np.random.default_rng(11)
        returns, oos = {}, {}
        spike = space.from_index((3, 3))
        for cell in space.cells():
            mu = 4_000.0 if cell == spike else 0.0
            returns[cell] = rng.normal(mu, 1_200.0, 400)
            oos[cell] = rng.normal(mu, 1_200.0, 400)

        edge_map = build_edge_map(space, returns, breakedge_by_cell=150.0,
                                  oos_returns_by_cell=oos)
        # The spike itself may be viable, but with no viable neighbours it
        # cannot form a plateau at min_size=2.
        assert all(spike not in p.cells for p in edge_map.plateaus(min_size=2))

    def test_oos_failure_kills_an_in_sample_winner(self):
        space = _grid_space()
        rng = np.random.default_rng(13)
        returns, oos = {}, {}
        for cell in space.cells():
            params = dict(cell)
            strong = params["threshold"] >= 5 and params["horizon"] >= 5
            returns[cell] = rng.normal(900.0 if strong else 0.0, 1_500.0, 900)
            oos[cell] = rng.normal(0.0, 1_500.0, 900)  # edge vanishes OOS

        edge_map = build_edge_map(space, returns, breakedge_by_cell=150.0,
                                  oos_returns_by_cell=oos)
        assert edge_map.plateaus() == []

    def test_cost_floor_alone_can_kill_a_real_edge(self):
        """Gross alpha that exists but does not clear cost is not tradeable."""
        space = _grid_space()
        rng = np.random.default_rng(17)
        returns = {c: rng.normal(120.0, 800.0, 1_500) for c in space.cells()}
        oos = {c: rng.normal(120.0, 800.0, 1_500) for c in space.cells()}

        cheap = build_edge_map(space, returns, 50.0, oos)
        dear = build_edge_map(space, returns, 400.0, oos)

        assert cheap.viable(), "edge should survive a low cost floor"
        assert not dear.viable(), "same edge must die under a high cost floor"

    def test_gap_analysis_names_the_blocking_reason(self):
        space = _grid_space()
        rng = np.random.default_rng(19)
        returns = {c: rng.normal(100.0, 900.0, 800) for c in space.cells()}
        oos = {c: rng.normal(100.0, 900.0, 800) for c in space.cells()}
        edge_map = build_edge_map(space, returns, breakedge_by_cell=600.0,
                                  oos_returns_by_cell=oos)

        gap = edge_map.gap_analysis()
        assert gap is not None
        assert gap["shortfall_bps"] > 0
        assert any("cost floor" in r for r in gap["blocking_reasons"])

    def test_frame_round_trips_every_cell(self):
        space = ParamSpace({"a": (0, 1, 2), "b": (0, 1)})
        rng = np.random.default_rng(23)
        returns = {c: rng.normal(0, 500, 100) for c in space.cells()}
        df = build_edge_map(space, returns, 100.0).to_frame()
        assert len(df) == space.size
        assert {"a", "b", "net_edge_bps", "viable"} <= set(df.columns)
