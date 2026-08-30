"""Tests for live venue data: parsing, the book walk, caching, staleness.

The offline tests run against fixtures whose provenance is documented in
`tests/fixtures/binance_usdm.py`. The one test that proves the venue still
speaks this shape is marked `live` and is skipped by default.
"""

from __future__ import annotations

import time

import pytest

from flowbot.venue import (
    BinanceUsdMPublic,
    BookSnapshot,
    VenueError,
    venue_symbol,
)
from tests.fixtures.binance_usdm import (
    FakeSession,
    make_depth,
    make_exchange_info,
    make_premium_index,
)


@pytest.fixture
def client() -> BinanceUsdMPublic:
    return BinanceUsdMPublic(session=FakeSession(), ttl=60.0)


class TestSymbolTranslation:
    @pytest.mark.parametrize(
        "tv,expected",
        [
            ("BINANCE:BTCUSDT.P", "BTCUSDT"),
            ("BTCUSDT.P", "BTCUSDT"),
            ("BTCUSDT", "BTCUSDT"),
            ("  binance:ethusdt.p  ", "ETHUSDT"),
        ],
    )
    def test_translates(self, tv, expected):
        assert venue_symbol(tv) == expected

    def test_rejects_empty(self):
        with pytest.raises(VenueError):
            venue_symbol("BINANCE:")


class TestParsing:
    def test_symbol_info(self, client):
        info = client.symbol_info("BTCUSDT")
        assert info.tick_size == pytest.approx(0.10)
        assert info.step_size == pytest.approx(0.001)
        assert info.min_notional == pytest.approx(100.0)

    def test_book(self, client):
        book = client.book("BTCUSDT")
        assert book.best_bid < book.best_ask
        assert book.mid == pytest.approx(42150.0, abs=0.05)

    def test_funding(self, client):
        f = client.funding("BTCUSDT")
        assert f.last_funding_rate == pytest.approx(0.0001)
        assert f.seconds_to_funding() > 0

    def test_premium_index_list_shape_is_handled(self):
        """The endpoint returns a bare object for one symbol and a list for all."""
        session = FakeSession(premium=[make_premium_index()])
        f = BinanceUsdMPublic(session=session).funding("BTCUSDT")
        assert f.mark_price == pytest.approx(42150.0)

    def test_missing_filters_are_an_error(self):
        info = make_exchange_info()
        info["symbols"][0]["filters"] = []
        client = BinanceUsdMPublic(session=FakeSession(info=info))
        with pytest.raises(VenueError, match="missing tick or lot size"):
            client.symbol_info("BTCUSDT")

    def test_unlisted_symbol_is_an_error(self):
        client = BinanceUsdMPublic(session=FakeSession(info={"symbols": []}))
        with pytest.raises(VenueError, match="not listed"):
            client.symbol_info("NOPEUSDT")

    def test_empty_book_side_is_an_error(self):
        depth = make_depth()
        depth["asks"] = []
        client = BinanceUsdMPublic(session=FakeSession(depth=depth))
        with pytest.raises(VenueError, match="empty side"):
            client.book("BTCUSDT")


class TestBookWalk:
    def test_small_order_fills_at_the_touch(self, client):
        """An order inside the first level pays nothing beyond the touch."""
        book = client.book("BTCUSDT")
        assert book.walk_bps(1_000.0, buy=True) == pytest.approx(0.0, abs=1e-9)

    def test_slippage_grows_with_size(self, client):
        book = client.book("BTCUSDT")
        small = book.walk_bps(100_000.0, buy=True)
        large = book.walk_bps(400_000.0, buy=True)
        assert 0 < small < large

    def test_both_directions_are_priced(self, client):
        book = client.book("BTCUSDT")
        assert book.walk_bps(200_000.0, buy=True) > 0
        assert book.walk_bps(200_000.0, buy=False) > 0

    def test_order_larger_than_the_book_is_refused(self, client):
        """Refusing to price it is the point: this order cannot be filled."""
        book = client.book("BTCUSDT")
        with pytest.raises(VenueError, match="cannot fill"):
            book.walk_bps(50_000_000.0, buy=True)

    def test_non_positive_size_is_rejected(self, client):
        with pytest.raises(ValueError):
            client.book("BTCUSDT").walk_bps(0.0, buy=True)

    def test_spread_is_measured_from_mid(self, client):
        book = client.book("BTCUSDT")
        expected = (book.best_ask - book.best_bid) / book.mid * 1e4
        assert book.spread_bps == pytest.approx(expected)


class TestCachingAndStaleness:
    def test_repeat_calls_inside_ttl_hit_the_cache(self):
        session = FakeSession()
        client = BinanceUsdMPublic(session=session, ttl=60.0)
        for _ in range(5):
            client.book("BTCUSDT")
        assert sum(1 for c in session.calls if c.endswith("/depth")) == 1

    def test_cache_expires(self):
        session = FakeSession()
        client = BinanceUsdMPublic(session=session, ttl=0.0)
        client.book("BTCUSDT")
        client.book("BTCUSDT")
        assert sum(1 for c in session.calls if c.endswith("/depth")) == 2

    def test_snapshot_age_follows_the_oldest_component(self, client):
        snap = client.snapshot("BTCUSDT")
        assert snap.age_seconds() < 1.0
        assert snap.age_seconds(now=time.time() + 30) == pytest.approx(30, abs=1)

    def test_configured_fields_are_labelled(self, client):
        """Fee and maintenance margin cannot be fetched anonymously."""
        snap = client.snapshot("BTCUSDT")
        assert "taker_fee" in snap.configured_fields
        assert "maintenance_margin_rate" in snap.configured_fields


class TestBookSnapshotDirect:
    def test_empty_book_raises_on_access(self):
        book = BookSnapshot("X", (), (), time.time())
        with pytest.raises(VenueError):
            _ = book.best_bid


@pytest.mark.live
class TestLiveVenue:
    """Proves the venue still returns the shape the fixtures assume.

    Not run by default. `python -m pytest -m live` on a machine with network
    access to the exchange.
    """

    def test_real_snapshot_is_usable(self):
        client = BinanceUsdMPublic()
        snap = client.snapshot("BTCUSDT")
        assert snap.book.best_bid < snap.book.best_ask
        assert 0 < snap.book.spread_bps < 100
        assert snap.info.tick_size > 0
        assert snap.info.step_size > 0
        assert snap.funding.mark_price > 0
        assert snap.age_seconds() < 30
        # A $1,000 order on the biggest perp in the world should not move it.
        assert snap.book.walk_bps(1_000.0, buy=True) < 5.0
