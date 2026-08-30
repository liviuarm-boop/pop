"""Tests for the alert contract between the Pine script and the bot."""

from __future__ import annotations

import pytest

from flowbot.schema import Signal, SignalError, parse_signal

VALID = {
    "v": 1,
    "id": "BINANCE:BTCUSDT.P-1-1735689600000-stack_break-L",
    "sym": "BINANCE:BTCUSDT.P",
    "tf": "1",
    "side": "long",
    "setup": "stack_break",
    "tier": "A",
    "regime": "trend_up",
    "t": 1735689600000,
    "entry": 42150.0,
    "stop": 42065.7,
    "tp1": 42318.6,
    "tp2": 42360.0,
    "rr": 2.0,
    "conf": 0.78,
    "edge_bps": 40.0,
    "cost_bps": 11.0,
    "net_bps": 29.0,
    "risk_pct": 0.5,
    "token": "shared-secret",
}


def payload(**overrides) -> dict:
    return {**VALID, **overrides}


class TestHappyPath:
    def test_parses_a_well_formed_long(self):
        s = parse_signal(payload())
        assert isinstance(s, Signal)
        assert s.is_long
        assert s.symbol == "BINANCE:BTCUSDT.P"
        assert s.setup == "stack_break"

    def test_parses_a_well_formed_short(self):
        s = parse_signal(payload(side="short", stop=42234.3, tp1=41981.4, tp2=41940.0))
        assert not s.is_long

    def test_numeric_strings_are_accepted(self):
        """TradingView sends everything through string formatting."""
        s = parse_signal(payload(entry="42150.0", rr="2.0", t="1735689600000"))
        assert s.entry == pytest.approx(42150.0)
        assert s.bar_time_ms == 1735689600000

    def test_edge_is_recomputed_not_trusted(self):
        """A payload claiming a better edge than its own prices support."""
        s = parse_signal(payload(edge_bps=999.0))
        assert s.measured_edge_bps() == pytest.approx(40.0, abs=0.1)


class TestRealDataOnly:
    def test_estimated_tier_is_rejected(self):
        """The proxy tier the source indicators used does not exist here."""
        with pytest.raises(SignalError, match="not real order flow data"):
            parse_signal(payload(tier="C"))

    def test_unknown_tier_is_rejected(self):
        with pytest.raises(SignalError, match="not real order flow data"):
            parse_signal(payload(tier="estimated"))

    @pytest.mark.parametrize("tier", ["A", "B"])
    def test_real_tiers_are_accepted(self, tier):
        assert parse_signal(payload(tier=tier)).tier == tier


class TestGeometry:
    def test_long_stop_above_entry_is_rejected(self):
        with pytest.raises(SignalError, match="long geometry invalid"):
            parse_signal(payload(stop=42200.0))

    def test_long_target_below_entry_is_rejected(self):
        with pytest.raises(SignalError, match="long geometry invalid"):
            parse_signal(payload(tp1=42000.0))

    def test_short_stop_below_entry_is_rejected(self):
        with pytest.raises(SignalError, match="short geometry invalid"):
            parse_signal(payload(side="short", stop=42000.0, tp1=41900.0, tp2=41800.0))

    def test_second_target_nearer_than_first_is_rejected(self):
        with pytest.raises(SignalError, match="tp2 is nearer"):
            parse_signal(payload(tp2=42200.0))

    @pytest.mark.parametrize("field", ["entry", "stop", "tp1", "tp2"])
    def test_non_positive_prices_are_rejected(self, field):
        with pytest.raises(SignalError, match="must be positive"):
            parse_signal(payload(**{field: 0.0}))


class TestMalformed:
    def test_not_an_object(self):
        with pytest.raises(SignalError, match="not a JSON object"):
            parse_signal([1, 2, 3])

    def test_wrong_version(self):
        with pytest.raises(SignalError, match="unsupported payload version"):
            parse_signal(payload(v=2))

    @pytest.mark.parametrize("field", ["id", "sym", "side", "entry", "t", "conf"])
    def test_missing_required_field(self, field):
        body = payload()
        del body[field]
        with pytest.raises(SignalError, match=f"missing field '{field}'"):
            parse_signal(body)

    def test_non_numeric_price(self):
        with pytest.raises(SignalError, match="not a number"):
            parse_signal(payload(entry="not-a-price"))

    def test_infinite_price(self):
        with pytest.raises(SignalError, match="not finite"):
            parse_signal(payload(entry=float("inf")))

    def test_booleans_are_not_numbers(self):
        with pytest.raises(SignalError, match="not a number"):
            parse_signal(payload(rr=True))

    def test_unknown_setup(self):
        with pytest.raises(SignalError, match="unexpected value"):
            parse_signal(payload(setup="hunch"))

    def test_unknown_regime(self):
        with pytest.raises(SignalError, match="unexpected value"):
            parse_signal(payload(regime="dead"))

    @pytest.mark.parametrize("conf", [-0.1, 1.1])
    def test_confidence_out_of_range(self, conf):
        with pytest.raises(SignalError, match="confidence out of range"):
            parse_signal(payload(conf=conf))

    @pytest.mark.parametrize("risk", [0.0, 100.1])
    def test_risk_pct_out_of_range(self, risk):
        with pytest.raises(SignalError, match="risk_pct out of range"):
            parse_signal(payload(risk_pct=risk))


class TestTargetOrdering:
    """The invariant that silently broke the Pine-to-bot handoff.

    tp1 is placed at real structure and can land well beyond the fixed tp2
    multiple; tp2 was computed independently at 2.5R. Whenever structure sat
    further out than that, the indicator emitted tp2 < tp1, this parser rejected
    the entire payload, and a signal visible on the chart never reached the bot.
    The Pine now clamps tp2 so it can never be nearer than tp1 -- these lock the
    contract from this side.
    """

    def test_distant_structure_target_is_accepted(self):
        far = VALID["entry"] + (VALID["tp1"] - VALID["entry"]) * 4
        s = parse_signal(payload(tp1=far, tp2=far))
        assert s.tp2 >= s.tp1

    def test_equal_targets_are_valid(self):
        """Clamping collapses tp2 onto tp1 when structure is beyond the multiple."""
        s = parse_signal(payload(tp2=VALID["tp1"]))
        assert s.tp2 == s.tp1

    def test_short_side_ordering(self):
        far = VALID["entry"] - 400.0
        s = parse_signal(payload(side="short", stop=42234.3, tp1=far, tp2=far))
        assert s.tp2 <= s.tp1


class TestDerived:
    def test_stop_distance_fraction(self):
        s = parse_signal(payload())
        assert s.stop_distance_frac == pytest.approx(20e-4, abs=1e-5)

    def test_token_defaults_to_empty(self):
        body = payload()
        del body["token"]
        assert parse_signal(body).token == ""
