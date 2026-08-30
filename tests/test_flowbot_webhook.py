"""Tests for the webhook router: token, freshness, idempotency, dispatch.

The router is deliberately separable from HTTP, so all of this runs without
opening a socket.
"""

from __future__ import annotations

import json
import time

from flowbot.executor import PaperExecutor
from flowbot.gate import AccountState, GateConfig
from flowbot.venue import BinanceUsdMPublic
from flowbot.webhook import RouterConfig, SignalRouter
from tests.fixtures.binance_usdm import FakeSession

ENTRY = 42_150.0


def payload(**overrides) -> dict:
    now_ms = int(time.time() * 1000)
    body = {
        "v": 1,
        "id": f"BINANCE:BTCUSDT.P-1-{now_ms}-stack_break-L",
        "sym": "BINANCE:BTCUSDT.P",
        "tf": "1",
        "side": "long",
        "setup": "stack_break",
        "tier": "A",
        "regime": "trend_up",
        "t": now_ms,
        "entry": ENTRY,
        "stop": ENTRY * 0.998,
        "tp1": ENTRY * 1.004,
        "tp2": ENTRY * 1.006,
        "rr": 2.0,
        "conf": 0.78,
        "edge_bps": 40.0,
        "cost_bps": 11.0,
        "net_bps": 29.0,
        "risk_pct": 0.5,
        "token": "secret",
    }
    body.update(overrides)
    return body


def body_of(**overrides) -> bytes:
    return json.dumps(payload(**overrides)).encode()


def make_router(session: FakeSession | None = None, **cfg) -> SignalRouter:
    return SignalRouter(
        client=BinanceUsdMPublic(session=session or FakeSession(), ttl=60.0),
        account=AccountState(equity_usd=1_000.0),
        executor=PaperExecutor(),
        config=RouterConfig(token="secret", **cfg),
        gate_config=GateConfig(),
    )


class TestHappyPath:
    def test_a_good_signal_is_accepted_and_recorded(self):
        router = make_router()
        status, body = router.handle(body_of())
        assert status == 200
        assert body["accept"] is True, body
        assert router.executor.open_count == 1

    def test_the_recorded_fill_carries_the_decision(self):
        router = make_router()
        router.handle(body_of())
        fill = router.executor.fills[0]
        assert fill.symbol == "BTCUSDT"
        assert fill.qty > 0
        assert fill.breakedge_bps > 0
        assert fill.net_bps > 0

    def test_a_declined_signal_is_still_a_200(self):
        """The request was fine; the answer is no. That is not an HTTP error."""
        router = make_router()
        status, body = router.handle(body_of(rr=0.5))
        assert status == 200
        assert body["accept"] is False
        assert router.executor.open_count == 0


class TestToken:
    def test_wrong_token_is_rejected(self):
        router = make_router()
        status, _ = router.handle(body_of(token="wrong"))
        assert status == 401
        assert router.executor.open_count == 0

    def test_missing_token_is_rejected(self):
        router = make_router()
        body = payload()
        del body["token"]
        status, _ = router.handle(json.dumps(body).encode())
        assert status == 401

    def test_unconfigured_token_accepts_but_warns(self, caplog):
        router = SignalRouter(
            client=BinanceUsdMPublic(session=FakeSession(), ttl=60.0),
            account=AccountState(equity_usd=1_000.0),
            config=RouterConfig(token=""),
        )
        with caplog.at_level("WARNING"):
            status, _ = router.handle(body_of())
        assert status == 200
        assert any("no webhook token" in r.message for r in caplog.records)


class TestFreshness:
    def test_old_signal_is_refused(self):
        router = make_router(max_signal_age_seconds=60)
        old = int((time.time() - 3_600) * 1000)
        status, body = router.handle(body_of(t=old))
        assert status == 409
        assert "old" in body["error"]

    def test_future_signal_is_refused(self):
        router = make_router()
        ahead = int((time.time() + 3_600) * 1000)
        status, body = router.handle(body_of(t=ahead))
        assert status == 409
        assert "future" in body["error"]

    def test_small_clock_skew_is_tolerated(self):
        router = make_router()
        skewed = int((time.time() + 10) * 1000)
        status, _ = router.handle(body_of(t=skewed))
        assert status == 200


class TestIdempotency:
    def test_the_same_signal_twice_opens_one_position(self):
        """TradingView delivery is at-least-once. This is the defence."""
        router = make_router()
        raw = body_of()
        first_status, first = router.handle(raw)
        second_status, second = router.handle(raw)
        assert first_status == second_status == 200
        assert first.get("accept") is True
        assert second.get("duplicate") is True
        assert router.executor.open_count == 1

    def test_distinct_signals_both_land(self):
        router = make_router(seen_ids_capacity=8)
        router.gate_config = GateConfig(max_concurrent_positions=10)
        assert router.handle(body_of(id="sig-1"))[1]["accept"] is True
        assert router.handle(body_of(id="sig-2"))[1]["accept"] is True
        assert router.executor.open_count == 2

    def test_the_seen_set_is_bounded(self):
        router = make_router(seen_ids_capacity=4)
        for i in range(20):
            router.handle(body_of(id=f"sig-{i}"))
        assert len(router._seen) <= 4


class TestMalformed:
    def test_not_json(self):
        status, body = make_router().handle(b"this is not json")
        assert status == 400
        assert "malformed" in body["error"]

    def test_invalid_utf8(self):
        status, _ = make_router().handle(b"\xff\xfe\x00")
        assert status == 400

    def test_schema_violation(self):
        status, body = make_router().handle(body_of(tier="C"))
        assert status == 400
        assert "real order flow" in body["error"]


class TestVenueFailure:
    def test_unreachable_venue_is_a_503(self):
        """Retryable, and explicitly not an acceptance."""
        session = FakeSession(info={"symbols": []})
        router = make_router(session=session)
        status, body = router.handle(body_of())
        assert status == 503
        assert router.executor.open_count == 0
        assert "not listed" in body["error"]

    def test_a_503_does_not_consume_the_signal_id(self):
        """503 invites a retry, so the retry has to be allowed to work.

        Recording the id on the way in would mark a signal handled that nobody
        ever evaluated: the sender retries, gets answered "duplicate", and a
        good signal is dropped permanently by the very mechanism meant to
        protect against double-fills.
        """
        session = FakeSession(info={"symbols": []})
        router = make_router(session=session)
        raw = body_of()

        assert router.handle(raw)[0] == 503

        # Venue recovers.
        router.client = BinanceUsdMPublic(session=FakeSession(), ttl=60.0)
        status, body = router.handle(raw)
        assert status == 200
        assert body.get("duplicate") is not True
        assert body["accept"] is True
        assert router.executor.open_count == 1

    def test_a_rejected_signal_still_consumes_its_id(self):
        """A decision was reached. Redelivering it must not re-evaluate."""
        router = make_router()
        raw = body_of(rr=0.5)
        first = router.handle(raw)[1]
        second = router.handle(raw)[1]
        assert first["accept"] is False
        assert second.get("duplicate") is True
