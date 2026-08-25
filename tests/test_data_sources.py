"""Tests for the data layer, run entirely offline against recorded shapes.

A data client that can only be exercised live is a client that is never
tested, and upstream schema drift then surfaces as a strategy result rather
than as a failure. Every test here injects a transport.
"""

from __future__ import annotations

import json

import pytest

from solmeme.data.sources.base import (
    BaseClient,
    DataSourceError,
    HttpResponse,
    RateLimiter,
    RateLimitError,
)
from solmeme.data.sources.dexscreener import SOL_MINT, DexScreenerClient, Pair
from solmeme.data.sources.helius import HeliusClient, MintAuthorities
from solmeme.data.sources.jupiter import JupiterClient


def transport_returning(payload, status: int = 200, record: list | None = None):
    def _send(url, headers, body):
        if record is not None:
            record.append((url, headers, body))
        text = payload if isinstance(payload, str) else json.dumps(payload)
        return HttpResponse(status=status, body=text)

    return _send


def sequence_transport(responses: list[tuple[int, object]], record: list | None = None):
    """Return each response in turn, repeating the last one forever."""
    state = {"i": 0}

    def _send(url, headers, body):
        if record is not None:
            record.append((url, headers, body))
        i = min(state["i"], len(responses) - 1)
        state["i"] += 1
        status, payload = responses[i]
        text = payload if isinstance(payload, str) else json.dumps(payload)
        return HttpResponse(status=status, body=text)

    return _send


class TestRateLimiter:
    def test_allows_calls_under_the_limit(self):
        slept = []
        limiter = RateLimiter(5, 60.0, _sleep=slept.append, _clock=lambda: 0.0)
        for _ in range(5):
            limiter.acquire()
        assert slept == []

    def test_sleeps_when_the_window_is_full(self):
        slept = []
        limiter = RateLimiter(2, 10.0, _sleep=slept.append, _clock=lambda: 0.0)
        for _ in range(4):
            limiter.acquire()
        assert slept == [10.0, 10.0]

    def test_window_expiry_releases_capacity(self):
        now = {"t": 0.0}
        slept = []
        limiter = RateLimiter(2, 10.0, _sleep=slept.append, _clock=lambda: now["t"])
        limiter.acquire()
        limiter.acquire()
        now["t"] = 11.0
        limiter.acquire()
        assert slept == []


class _Client(BaseClient):
    base_url = "https://example.test"
    default_rate_limit = (1000, 60.0)


class TestBaseClientRetries:
    def test_returns_parsed_json(self):
        client = _Client(transport=transport_returning({"ok": True}))
        assert client.request("/x") == {"ok": True}

    def test_retries_on_500_then_succeeds(self):
        calls = []
        client = _Client(
            transport=sequence_transport([(500, {}), (500, {}), (200, {"ok": 1})], calls),
            sleep=lambda _: None,
        )
        assert client.request("/x") == {"ok": 1}
        assert len(calls) == 3

    def test_retries_on_429_then_raises_rate_limit(self):
        client = _Client(
            transport=transport_returning({}, status=429), sleep=lambda _: None, max_retries=3
        )
        with pytest.raises(RateLimitError):
            client.request("/x")

    def test_does_not_retry_a_400(self):
        """Retrying a malformed request only burns the budget the backfill needs."""
        calls = []
        client = _Client(
            transport=transport_returning({}, status=400, record=calls), sleep=lambda _: None
        )
        with pytest.raises(DataSourceError):
            client.request("/x")
        assert len(calls) == 1

    def test_unparseable_body_is_an_error_not_a_silent_none(self):
        client = _Client(transport=transport_returning("<html>nope</html>"))
        with pytest.raises(DataSourceError):
            client.request("/x")

    def test_params_are_encoded_and_none_dropped(self):
        calls = []
        client = _Client(transport=transport_returning({}, record=calls))
        client.request("/x", params={"a": 1, "b": None, "c": "z"})
        url = calls[0][0]
        assert "a=1" in url and "c=z" in url and "b=" not in url


class TestDexScreenerParsing:
    def test_parses_a_full_pair(self):
        pair = Pair.from_api(
            {
                "pairAddress": "Pair1",
                "chainId": "solana",
                "dexId": "raydium",
                "baseToken": {"address": "Mint1", "symbol": "DOG"},
                "quoteToken": {"address": SOL_MINT},
                "priceUsd": "0.00004",
                "liquidity": {"usd": 38_000},
                "fdv": 420_000,
                "marketCap": 400_000,
                "pairCreatedAt": 1_756_000_000_000,
                "txns": {"m5": {"buys": 140, "sells": 95}},
                "volume": {"m5": 22_000, "h24": 900_000},
                "priceChange": {"m5": 12.5},
            }
        )
        assert pair.base_symbol == "DOG"
        assert pair.liquidity_usd == 38_000.0
        assert pair.buys_5m == 140
        assert pair.is_solana
        assert pair.pair_created_at is not None

    def test_missing_numeric_fields_become_zero(self):
        """Very new pairs omit most fields; filters must still compare cleanly."""
        pair = Pair.from_api({"pairAddress": "P", "chainId": "solana"})
        assert pair.liquidity_usd == 0.0
        assert pair.buys_5m == 0
        assert pair.volume_5m_usd == 0.0

    def test_missing_creation_time_stays_none(self):
        """Guessing an age would let a token through an age filter it should fail."""
        pair = Pair.from_api({"pairAddress": "P", "chainId": "solana"})
        assert pair.pair_created_at is None
        assert pair.age_minutes is None

    def test_garbage_numeric_does_not_crash(self):
        pair = Pair.from_api({"priceUsd": "not-a-number", "liquidity": {"usd": None}})
        assert pair.price_usd == 0.0
        assert pair.liquidity_usd == 0.0

    def test_non_solana_pair_is_flagged(self):
        assert not Pair.from_api({"chainId": "base"}).is_solana

    def test_token_lookup_chunks_at_thirty(self):
        calls = []
        client = DexScreenerClient(transport=transport_returning({"pairs": []}, record=calls))
        client.pairs_for_tokens([f"m{i}" for i in range(65)])
        assert len(calls) == 3  # 30 + 30 + 5

    def test_solana_pairs_sorted_by_depth(self):
        payload = {
            "pairs": [
                {"chainId": "solana", "pairAddress": "a", "liquidity": {"usd": 1_000}},
                {"chainId": "solana", "pairAddress": "b", "liquidity": {"usd": 90_000}},
                {"chainId": "base", "pairAddress": "c", "liquidity": {"usd": 500_000}},
            ]
        }
        client = DexScreenerClient(transport=transport_returning(payload))
        pairs = client.solana_pairs_for_token("Mint1")
        assert [p.pair_address for p in pairs] == ["b", "a"]

    def test_empty_pairs_key_is_handled(self):
        client = DexScreenerClient(transport=transport_returning({"pairs": None}))
        assert client.pairs_for_tokens(["m"]) == []


class TestJupiter:
    def test_quote_parsing(self):
        payload = {
            "inputMint": SOL_MINT,
            "outputMint": "Mint1",
            "inAmount": "1000000000",
            "outAmount": "25000000000",
            "priceImpactPct": "0.0123",
            "routePlan": [{"swapInfo": {}}, {"swapInfo": {}}],
        }
        client = JupiterClient(transport=transport_returning(payload))
        quote = client.quote(SOL_MINT, "Mint1", 1_000_000_000)
        assert quote.in_amount == 1_000_000_000
        assert quote.out_amount == 25_000_000_000
        assert quote.price_impact_pct == pytest.approx(0.0123)
        assert quote.route_hops == 2

    def test_round_trip_loss_is_measured_from_both_legs(self):
        """1 SOL in, 0.94 SOL back -> 600 bps."""
        responses = [
            (200, {"inAmount": "1000000000", "outAmount": "500000", "priceImpactPct": "0.02"}),
            (200, {"inAmount": "500000", "outAmount": "940000000", "priceImpactPct": "0.02"}),
        ]
        client = JupiterClient(transport=sequence_transport(responses))
        measurement = client.measure_round_trip("Mint1", 1.0)
        assert measurement.round_trip_loss_bps == pytest.approx(600.0)

    def test_no_route_raises(self):
        client = JupiterClient(
            transport=transport_returning({"inAmount": "1000000000", "outAmount": "0"})
        )
        with pytest.raises(ValueError, match="no route"):
            client.measure_round_trip("Mint1", 1.0)

    def test_rejects_non_positive_notional(self):
        client = JupiterClient(transport=transport_returning({}))
        with pytest.raises(ValueError):
            client.measure_round_trip("Mint1", 0.0)

    def test_client_exposes_no_swap_surface(self):
        """Research package: a bug here must not be able to spend anything."""
        forbidden = {"swap", "send", "sign", "execute", "submit"}
        methods = {m for m in dir(JupiterClient) if not m.startswith("_")}
        assert not (methods & forbidden)


class TestHelius:
    def test_requires_an_api_key(self):
        with pytest.raises(ValueError):
            HeliusClient("")

    def test_authorities_revoked_is_safe(self):
        payload = {"result": {"token_info": {}, "authorities": [], "mutable": False}}
        client = HeliusClient("key", transport=transport_returning(payload))
        auth = client.mint_authorities("Mint1")
        assert auth.mint_revoked and auth.freeze_revoked and auth.is_safe

    def test_live_mint_authority_is_unsafe(self):
        payload = {
            "result": {
                "token_info": {"mint_authority": "Dev1", "freeze_authority": None},
                "mutable": True,
            }
        }
        client = HeliusClient("key", transport=transport_returning(payload))
        auth = client.mint_authorities("Mint1")
        assert not auth.mint_revoked
        assert not auth.is_safe

    def test_freeze_authority_alone_is_unsafe(self):
        payload = {"result": {"token_info": {"freeze_authority": "Dev1"}}}
        client = HeliusClient("key", transport=transport_returning(payload))
        assert not client.mint_authorities("Mint1").is_safe

    def test_authority_read_falls_back_to_authorities_array(self):
        payload = {
            "result": {
                "token_info": {},
                "authorities": [{"address": "Dev1", "scopes": ["full"]}],
            }
        }
        client = HeliusClient("key", transport=transport_returning(payload))
        assert client.mint_authorities("Mint1").mint_authority == "Dev1"

    def test_rpc_error_is_raised_not_swallowed(self):
        client = HeliusClient("key", transport=transport_returning({"error": {"code": -32000}}))
        with pytest.raises(DataSourceError):
            client.get_asset("Mint1")

    def test_holder_concentration(self):
        accounts = [{"amount": str(a)} for a in [500, 200, 100] + [10] * 20]
        payload = {"result": {"token_accounts": accounts}}
        client = HeliusClient("key", transport=transport_returning(payload))
        dist = client.holders("Mint1")
        assert dist.holder_count == 23
        # 500+200+100 + 7*10 = 870 of 1000
        assert dist.top10_share == pytest.approx(0.87)
        assert dist.top1_share == pytest.approx(0.5)
        assert dist.is_concentrated

    def test_zero_balance_accounts_excluded(self):
        payload = {"result": {"token_accounts": [{"amount": "0"}, {"amount": "100"}]}}
        client = HeliusClient("key", transport=transport_returning(payload))
        assert client.holders("Mint1").holder_count == 1

    def test_empty_holder_set_is_not_a_crash(self):
        client = HeliusClient("key", transport=transport_returning({"result": {}}))
        dist = client.holders("Mint1")
        assert dist.holder_count == 0
        assert dist.top10_share == 0.0

    def test_malformed_amounts_are_skipped(self):
        payload = {"result": {"token_accounts": [{"amount": "abc"}, {"amount": "50"}]}}
        client = HeliusClient("key", transport=transport_returning(payload))
        assert client.holders("Mint1").holder_count == 1


def test_mint_authorities_dataclass_semantics():
    assert MintAuthorities("m", None, None, False).is_safe
    assert not MintAuthorities("m", "d", None, False).is_safe
    assert not MintAuthorities("m", None, "d", False).is_safe
