"""Tests for the archetype screen.

The screen's job is to discard strategies before they cost anything, so the
tests check that it discards for the right reasons and does not quietly
recommend something unimplementable or unmeasurable.
"""

from __future__ import annotations

import pytest

from solmeme.config import AccountConfig, CostConfig
from solmeme.search.archetypes import ARCHETYPES, screen_all, screen_archetype


class TestArchetypeDefinitions:
    def test_every_archetype_states_a_thesis_and_failure_mode(self):
        for a in ARCHETYPES:
            assert len(a.thesis) > 40, a.name
            assert len(a.failure_mode) > 40, a.name
            assert a.requires, a.name

    def test_claimed_win_rates_are_ordered_fractions(self):
        for a in ARCHETYPES:
            lo, hi = a.claimed_win_rate
            assert 0.0 < lo <= hi < 1.0, a.name

    def test_payoffs_are_positive_magnitudes(self):
        for a in ARCHETYPES:
            assert a.avg_win_bps > 0 and a.avg_loss_bps > 0, a.name

    def test_venues_and_profiles_are_real(self):
        from solmeme.config import EXECUTION_PROFILES, VENUES

        for a in ARCHETYPES:
            assert a.venue in VENUES, a.name
            assert a.execution in EXECUTION_PROFILES, a.name


class TestScreening:
    def test_launch_sniping_has_the_highest_cost_floor(self):
        """Tiny pool, 1% venue fee, and the dearest execution profile."""
        verdicts = {v.archetype.name: v for v in screen_all()}
        floors = {n: v.breakedge_bps for n, v in verdicts.items()}
        assert max(floors, key=floors.get) == "launch sniping"

    def test_launch_sniping_is_dead_at_a_small_account(self):
        v = verdict_for("launch sniping", equity=540.0)
        assert v.claimed_win_rate[1] < v.required_win_rate
        assert v.status == "DEAD ON PRIOR"

    def test_patient_deep_pool_archetype_has_the_lowest_floor(self):
        v = verdict_for("safety-filtered survivor hold")
        others = [x for x in screen_all() if x.archetype.name != v.archetype.name]
        assert v.breakedge_bps <= min(o.breakedge_bps for o in others) + 5.0

    def test_asymmetric_payoff_needs_a_low_hit_rate(self):
        survivor = verdict_for("safety-filtered survivor hold")
        scalp = verdict_for("momentum scalping")
        assert survivor.required_win_rate < 0.25
        assert scalp.required_win_rate > 0.40

    def test_blocked_archetype_is_flagged_and_sorted_last(self):
        verdicts = screen_all()
        blocked = [v for v in verdicts if v.is_blocked]
        assert blocked, "expected at least one structurally blocked archetype"
        # Favourable arithmetic must not float an unimplementable strategy up.
        assert verdicts[-1].is_blocked
        assert all(v.archetype.hard_blocker for v in blocked)

    def test_blocked_status_overrides_good_arithmetic(self):
        fade = verdict_for("paid-promotion fade")
        assert fade.margin_bps > 0
        assert fade.status == "BLOCKED"

    def test_bigger_account_does_not_rescue_thin_pool_archetypes(self):
        """More capital in a $4k pool means more price impact, not less cost."""
        small = verdict_for("launch sniping", equity=540.0)
        large = verdict_for("launch sniping", equity=50_000.0)
        assert large.breakedge_bps > small.breakedge_bps

    def test_bigger_account_helps_deep_pool_archetypes_via_fixed_costs(self):
        tiny = verdict_for("safety-filtered survivor hold", equity=100.0)
        normal = verdict_for("safety-filtered survivor hold", equity=2_000.0)
        assert normal.breakedge_bps < tiny.breakedge_bps


class TestDetectability:
    def test_optimistic_detection_is_never_slower_than_midpoint(self):
        for v in screen_all():
            assert v.trades_to_detect_optimistic <= v.trades_to_detect

    def test_frequent_trading_is_confirmable_sooner(self):
        scalp = verdict_for("momentum scalping")
        survivor = verdict_for("safety-filtered survivor hold")
        # The better strategy takes far longer to prove, which is the tension
        # the report exists to name.
        assert survivor.required_win_rate < scalp.required_win_rate
        assert survivor.days_to_detect_optimistic > scalp.days_to_detect_optimistic

    def test_answerability_respects_the_horizon(self):
        scalp = verdict_for("momentum scalping")
        assert scalp.is_answerable(90.0)
        assert not scalp.is_answerable(1.0)

    def test_dead_archetypes_are_unmeasurable_at_the_midpoint(self):
        v = verdict_for("launch sniping")
        assert v.trades_to_detect > 10**8


class TestVerdictSemantics:
    def test_status_values_are_from_the_known_set(self):
        allowed = {"BLOCKED", "IMPOSSIBLE", "TESTABLE", "MARGINAL", "DEAD ON PRIOR"}
        assert {v.status for v in screen_all()} <= allowed

    def test_impossible_when_cost_exceeds_the_average_win(self):
        """Drive the floor above the win size and the verdict must flip."""
        from solmeme.search.archetypes import Archetype

        hopeless = Archetype(
            name="hopeless", thesis="x" * 50, execution="sniper_aggressive",
            venue="pumpfun_curve", typical_liquidity_usd=2_000.0,
            avg_win_bps=50.0, avg_loss_bps=50.0, claimed_win_rate=(0.5, 0.6),
            trades_per_day=10.0, requires=("nothing",), failure_mode="y" * 50,
        )
        v = screen_archetype(hopeless, CostConfig(account=AccountConfig(equity_usd=200.0)))
        assert v.structurally_impossible
        assert v.status == "IMPOSSIBLE"

    def test_margin_uses_the_midpoint_of_the_claim(self):
        v = verdict_for("momentum scalping")
        a = v.archetype
        p = sum(a.claimed_win_rate) / 2.0
        expected = p * a.avg_win_bps - (1 - p) * a.avg_loss_bps - v.breakedge_bps
        assert v.margin_bps == pytest.approx(expected)

    def test_screen_covers_every_archetype(self):
        assert len(screen_all()) == len(ARCHETYPES)


def verdict_for(name: str, equity: float = 540.0):
    config = CostConfig(account=AccountConfig(equity_usd=equity))
    for v in screen_all(config):
        if v.archetype.name == name:
            return v
    raise KeyError(name)
