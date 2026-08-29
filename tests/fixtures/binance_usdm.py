"""Stand-in Binance USD-M public responses, and a session that serves them.

HONEST LABEL: these payloads were written to the shapes documented for the
USD-M public REST endpoints, not captured from a live call -- the environment
this was built in denies egress to the exchange. They are therefore correct
about *structure* (field names, string-encoded numbers, filter layout, the
list-vs-object shape of premiumIndex) and only plausible about *values*.

That distinction matters for what these tests can prove. They prove the parsing,
the book walk, the cost arithmetic and every gate branch. They do not prove that
the venue still returns this shape today. `test_flowbot_venue.py::TestLiveVenue`
is the test that proves that, and it is marked `live` so it only runs when you
ask for it:

    python -m pytest -m live

Run it on a machine with network access before pointing the bot at anything.
"""

from __future__ import annotations

import json
import time


def make_depth(
    symbol: str = "BTCUSDT",
    mid: float = 42150.0,
    spread: float = 0.2,
    levels: int = 20,
    qty_per_level: float = 1.5,
    tick: float = 0.1,
    spacing_ticks: int = 10,
) -> dict:
    """A two-sided book with uniform depth, quoted the way the venue quotes it.

    `qty_per_level` and `spacing_ticks` are the two dials that separate a major
    perp from an illiquid one: a deep book has size at every tick, a thin one has
    scraps scattered across wide gaps. Both matter to a walk, and only varying
    both can reproduce a book where slippage outweighs fees.
    """
    step = tick * spacing_ticks
    best_bid = round(mid - spread / 2, 1)
    best_ask = round(mid + spread / 2, 1)
    bids = [[f"{best_bid - i * step:.1f}", f"{qty_per_level:.3f}"] for i in range(levels)]
    asks = [[f"{best_ask + i * step:.1f}", f"{qty_per_level:.3f}"] for i in range(levels)]
    return {"lastUpdateId": 1, "E": 1735689600000, "T": 1735689600000, "bids": bids, "asks": asks}


def make_exchange_info(symbol: str = "BTCUSDT") -> dict:
    return {
        "timezone": "UTC",
        "serverTime": 1735689600000,
        "symbols": [
            {
                "symbol": symbol,
                "pair": symbol,
                "contractType": "PERPETUAL",
                "status": "TRADING",
                "filters": [
                    {"filterType": "PRICE_FILTER", "tickSize": "0.10", "minPrice": "556.80",
                     "maxPrice": "4529764"},
                    {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001",
                     "maxQty": "1000"},
                    {"filterType": "NOTIONAL", "notional": "100"},
                ],
            }
        ],
    }


def make_premium_index(
    symbol: str = "BTCUSDT",
    mark: float = 42150.0,
    funding_rate: float = 0.0001,
    next_funding_ms: int | None = None,
) -> dict:
    if next_funding_ms is None:
        # Comfortably outside any sane funding blackout window.
        next_funding_ms = int((time.time() + 4 * 3600) * 1000)
    return {
        "symbol": symbol,
        "markPrice": f"{mark:.8f}",
        "indexPrice": f"{mark:.8f}",
        "lastFundingRate": f"{funding_rate:.8f}",
        "nextFundingTime": next_funding_ms,
        "interestRate": "0.00010000",
        "time": int(time.time() * 1000),
    }


class FakeResponse:
    def __init__(self, payload: object, status: int = 200) -> None:
        self._payload = payload
        self.status_code = status
        self.text = json.dumps(payload)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> object:
        return self._payload


class FakeSession:
    """Serves the fixtures above and records what was asked for.

    `calls` exists so tests can assert the TTL cache actually prevents repeat
    requests -- a cache that silently does nothing is worse than no cache.
    """

    def __init__(self, depth: dict | None = None, info: dict | None = None,
                 premium: dict | None = None) -> None:
        self.depth = depth if depth is not None else make_depth()
        self.info = info if info is not None else make_exchange_info()
        self.premium = premium if premium is not None else make_premium_index()
        self.calls: list[str] = []

    def get(self, url: str, params: dict | None = None, timeout: float | None = None):
        self.calls.append(url)
        if url.endswith("/fapi/v1/depth"):
            return FakeResponse(self.depth)
        if url.endswith("/fapi/v1/exchangeInfo"):
            return FakeResponse(self.info)
        if url.endswith("/fapi/v1/premiumIndex"):
            return FakeResponse(self.premium)
        return FakeResponse({"error": "unknown endpoint"}, status=404)
