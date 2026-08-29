"""Live public market data from the venue, and honesty about what is not live.

Every number the cost floor depends on is fetched from the exchange's public
REST API at decision time: the real spread, the real book depth the order would
walk, the real funding rate, the real tick and lot sizes. None of it is a
constant baked into this file, because a cost model built on constants stops
describing the market the moment the market moves.

Two inputs genuinely cannot be fetched anonymously:

  * your taker fee, which depends on your VIP tier and any fee discounts;
  * the maintenance margin rate, which the venue publishes on a documentation
    page but only serves through a signed endpoint.

Those are configured, not fetched, and `VenueSnapshot` labels them as such so
that nothing downstream can mistake a configured default for a measurement. If
you have not set them for your account, the numbers are approximately right for
a standard account and exactly right for nobody.

Staleness is treated as a failure, not a warning. Every snapshot carries the
wall-clock time it was fetched, and the gate refuses to trade on data older than
its configured limit. A cached spread from ninety seconds ago is not the spread.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import requests

BPS = 1e4

BINANCE_USDM_BASE = "https://fapi.binance.com"

# Standard Binance USD-M taker fee for an account with no VIP tier and no BNB
# discount. Override it with your own; see the module docstring.
DEFAULT_TAKER_FEE = 0.00045

# Tier-1 maintenance margin rate for the major USD-M perpetuals. Higher tiers
# and smaller-cap symbols are worse, never better, so this is the optimistic
# end -- which is the wrong end to be optimistic about. Set it per symbol.
DEFAULT_MAINTENANCE_MARGIN_RATE = 0.004

# Binance USD-M funding settles every eight hours.
FUNDING_INTERVAL_MINUTES = 480.0


class VenueError(RuntimeError):
    """The venue could not be reached, or returned something unusable."""


@dataclass(frozen=True)
class SymbolInfo:
    """Instrument constraints. Fetched from /fapi/v1/exchangeInfo."""

    symbol: str
    tick_size: float
    step_size: float
    min_notional: float
    fetched_at: float


@dataclass(frozen=True)
class BookSnapshot:
    """A real order book, deep enough to walk an order through."""

    symbol: str
    bids: tuple[tuple[float, float], ...]
    asks: tuple[tuple[float, float], ...]
    fetched_at: float

    @property
    def best_bid(self) -> float:
        if not self.bids:
            raise VenueError(f"{self.symbol}: empty bid side")
        return self.bids[0][0]

    @property
    def best_ask(self) -> float:
        if not self.asks:
            raise VenueError(f"{self.symbol}: empty ask side")
        return self.asks[0][0]

    @property
    def mid(self) -> float:
        return (self.best_bid + self.best_ask) / 2.0

    @property
    def spread_bps(self) -> float:
        """Full spread. Crossing it once costs half of this."""
        return (self.best_ask - self.best_bid) / self.mid * BPS

    def walk_bps(self, notional_usd: float, buy: bool) -> float:
        """Average price impact of a market order, in bps beyond the touch.

        This is the number the naive model gets wrong. Taking the top-of-book
        price and calling it the fill price is fine for a $50 order and badly
        wrong for one that clears three levels. So the order is actually walked
        against the levels the venue is showing right now.

        Raises:
            VenueError: when the visible book cannot fill the order at all --
                which is itself a reason not to send it.
        """
        if notional_usd <= 0:
            raise ValueError("notional_usd must be positive")
        levels = self.asks if buy else self.bids
        if not levels:
            raise VenueError(f"{self.symbol}: empty book side")

        touch = levels[0][0]
        remaining = notional_usd
        spent = 0.0
        filled = 0.0
        for price, qty in levels:
            level_notional = price * qty
            take = min(remaining, level_notional)
            spent += take
            filled += take / price
            remaining -= take
            if remaining <= 0:
                break

        if remaining > 0:
            raise VenueError(
                f"{self.symbol}: visible book cannot fill ${notional_usd:,.0f} "
                f"(short by ${remaining:,.0f})"
            )

        avg_price = spent / filled
        # Positive in both directions: buying fills above the touch, selling below.
        return abs(avg_price - touch) / touch * BPS


@dataclass(frozen=True)
class FundingSnapshot:
    """Live funding state. Fetched from /fapi/v1/premiumIndex."""

    symbol: str
    mark_price: float
    last_funding_rate: float
    next_funding_time_ms: int
    fetched_at: float

    def seconds_to_funding(self, now: float | None = None) -> float:
        now = time.time() if now is None else now
        return self.next_funding_time_ms / 1000.0 - now


@dataclass(frozen=True)
class VenueSnapshot:
    """Everything the cost floor and the sizer need, with its provenance."""

    symbol: str
    book: BookSnapshot
    info: SymbolInfo
    funding: FundingSnapshot

    # Configured, not fetched. See the module docstring.
    taker_fee: float
    maintenance_margin_rate: float
    configured_fields: tuple[str, ...] = field(
        default=("taker_fee", "maintenance_margin_rate")
    )

    def age_seconds(self, now: float | None = None) -> float:
        """Age of the oldest component. Staleness is decided by the worst part."""
        now = time.time() if now is None else now
        return now - min(
            self.book.fetched_at, self.info.fetched_at, self.funding.fetched_at
        )


class BinanceUsdMPublic:
    """Read-only client for Binance USD-M public endpoints.

    Public means public: no key, no secret, no signing, and no endpoint that
    could place, modify or cancel an order is reachable from this class. That
    is a deliberate boundary, not an omission -- the scaffold is meant to be
    safe to run against production while it is still being built.

    Responses are cached for `ttl` seconds because a scalping bot evaluating
    several signals in the same second should not hit the venue several times,
    and because the exchange publishes weight limits worth respecting.
    """

    def __init__(
        self,
        base_url: str = BINANCE_USDM_BASE,
        session: requests.Session | None = None,
        timeout: float = 5.0,
        ttl: float = 2.0,
        depth_limit: int = 100,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.session = session or requests.Session()
        self.timeout = timeout
        self.ttl = ttl
        self.depth_limit = depth_limit
        self._cache: dict[tuple, tuple[float, object]] = {}

    # -- plumbing ---------------------------------------------------------
    def _get(self, path: str, params: dict | None = None) -> object:
        url = f"{self.base_url}{path}"
        try:
            response = self.session.get(url, params=params, timeout=self.timeout)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            raise VenueError(f"GET {path} failed: {exc}") from exc
        except ValueError as exc:
            raise VenueError(f"GET {path} returned non-JSON") from exc

    def _cached(self, key: tuple, build):
        now = time.time()
        hit = self._cache.get(key)
        if hit is not None and now - hit[0] < self.ttl:
            return hit[1]
        value = build()
        self._cache[key] = (now, value)
        return value

    # -- endpoints --------------------------------------------------------
    def symbol_info(self, symbol: str) -> SymbolInfo:
        def build() -> SymbolInfo:
            data = self._get("/fapi/v1/exchangeInfo", {"symbol": symbol})
            symbols = data.get("symbols") if isinstance(data, dict) else None
            if not symbols:
                raise VenueError(f"{symbol}: not listed on this venue")
            entry = symbols[0]
            tick = step = notional = 0.0
            for f in entry.get("filters", []):
                kind = f.get("filterType")
                if kind == "PRICE_FILTER":
                    tick = float(f["tickSize"])
                elif kind == "LOT_SIZE":
                    step = float(f["stepSize"])
                elif kind in ("MIN_NOTIONAL", "NOTIONAL"):
                    notional = float(f.get("notional", f.get("minNotional", 0.0)))
            if tick <= 0 or step <= 0:
                raise VenueError(f"{symbol}: exchange info missing tick or lot size")
            return SymbolInfo(symbol, tick, step, notional, time.time())

        return self._cached(("info", symbol), build)

    def book(self, symbol: str) -> BookSnapshot:
        def build() -> BookSnapshot:
            data = self._get(
                "/fapi/v1/depth", {"symbol": symbol, "limit": self.depth_limit}
            )
            if not isinstance(data, dict):
                raise VenueError(f"{symbol}: unexpected depth response")
            bids = tuple((float(p), float(q)) for p, q in data.get("bids", []))
            asks = tuple((float(p), float(q)) for p, q in data.get("asks", []))
            if not bids or not asks:
                raise VenueError(f"{symbol}: depth response has an empty side")
            return BookSnapshot(symbol, bids, asks, time.time())

        return self._cached(("book", symbol), build)

    def funding(self, symbol: str) -> FundingSnapshot:
        def build() -> FundingSnapshot:
            data = self._get("/fapi/v1/premiumIndex", {"symbol": symbol})
            if isinstance(data, list):
                data = data[0] if data else {}
            if not isinstance(data, dict) or "markPrice" not in data:
                raise VenueError(f"{symbol}: unexpected premiumIndex response")
            return FundingSnapshot(
                symbol=symbol,
                mark_price=float(data["markPrice"]),
                last_funding_rate=float(data.get("lastFundingRate", 0.0)),
                next_funding_time_ms=int(data.get("nextFundingTime", 0)),
                fetched_at=time.time(),
            )

        return self._cached(("funding", symbol), build)

    def snapshot(
        self,
        symbol: str,
        taker_fee: float = DEFAULT_TAKER_FEE,
        maintenance_margin_rate: float = DEFAULT_MAINTENANCE_MARGIN_RATE,
    ) -> VenueSnapshot:
        """Fetch everything needed to price and size one trade."""
        return VenueSnapshot(
            symbol=symbol,
            book=self.book(symbol),
            info=self.symbol_info(symbol),
            funding=self.funding(symbol),
            taker_fee=taker_fee,
            maintenance_margin_rate=maintenance_margin_rate,
        )


def venue_symbol(tv_symbol: str) -> str:
    """Translate a TradingView ticker id into a venue symbol.

    TradingView identifies a perpetual as `BINANCE:BTCUSDT.P`; the venue calls
    the same instrument `BTCUSDT`. Getting this wrong does not raise -- it
    quietly prices the wrong instrument -- so it is one function with one job.
    """
    symbol = tv_symbol.strip().upper()
    if ":" in symbol:
        symbol = symbol.split(":", 1)[1]
    symbol = symbol.removesuffix(".P")
    if not symbol:
        raise VenueError(f"cannot derive a venue symbol from {tv_symbol!r}")
    return symbol
