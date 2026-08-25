"""DexScreener client -- discovery, liquidity and flow.

Free and keyless, which makes it the right place to start and the wrong place
to finish. What it gives you is pair-level state: liquidity, volume, buy/sell
counts, pool creation time. What it cannot give you is who holds the token and
who deployed it, which is where the separation between outcomes actually lives.
Treat it as the screener, not the dataset.

Rate limits are published per endpoint family: 300 requests/minute for pair and
token lookups, 60/minute for profiles and boosts. The stricter limit is applied
to the whole client, since exceeding either one throttles the same IP.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from solmeme.data.sources.base import BaseClient, RateLimiter

SOL_MINT = "So11111111111111111111111111111111111111112"


@dataclass(frozen=True)
class Pair:
    """One trading pair as DexScreener reports it."""

    pair_address: str
    chain_id: str
    dex_id: str
    base_mint: str
    base_symbol: str
    quote_mint: str
    price_usd: float
    liquidity_usd: float
    fdv_usd: float
    market_cap_usd: float
    pair_created_at: datetime | None
    buys_5m: int
    sells_5m: int
    volume_5m_usd: float
    volume_24h_usd: float
    price_change_5m_pct: float

    @property
    def is_solana(self) -> bool:
        return self.chain_id == "solana"

    @property
    def age_minutes(self) -> float | None:
        if self.pair_created_at is None:
            return None
        delta = datetime.now(timezone.utc) - self.pair_created_at
        return delta.total_seconds() / 60.0

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> "Pair":
        """Parse one pair, tolerating the fields DexScreener omits.

        Missing numeric fields are common on very new pairs and are mapped to
        0.0 rather than None, so downstream filters compare cleanly. Missing
        `pairCreatedAt` stays None, because guessing an age would silently let
        a token through an age filter it should not pass.
        """

        def num(container: dict | None, *keys: str, default: float = 0.0) -> float:
            node: Any = container
            for key in keys:
                if not isinstance(node, dict) or key not in node:
                    return default
                node = node[key]
            try:
                return float(node)
            except (TypeError, ValueError):
                return default

        created_ms = raw.get("pairCreatedAt")
        created = (
            datetime.fromtimestamp(created_ms / 1000.0, tz=timezone.utc)
            if isinstance(created_ms, (int, float))
            else None
        )

        return cls(
            pair_address=raw.get("pairAddress", ""),
            chain_id=raw.get("chainId", ""),
            dex_id=raw.get("dexId", ""),
            base_mint=(raw.get("baseToken") or {}).get("address", ""),
            base_symbol=(raw.get("baseToken") or {}).get("symbol", ""),
            quote_mint=(raw.get("quoteToken") or {}).get("address", ""),
            price_usd=num(raw, "priceUsd"),
            liquidity_usd=num(raw, "liquidity", "usd"),
            fdv_usd=num(raw, "fdv"),
            market_cap_usd=num(raw, "marketCap"),
            pair_created_at=created,
            buys_5m=int(num(raw, "txns", "m5", "buys")),
            sells_5m=int(num(raw, "txns", "m5", "sells")),
            volume_5m_usd=num(raw, "volume", "m5"),
            volume_24h_usd=num(raw, "volume", "h24"),
            price_change_5m_pct=num(raw, "priceChange", "m5"),
        )


class DexScreenerClient(BaseClient):
    base_url = "https://api.dexscreener.com"
    # The strictest published family limit, applied globally.
    default_rate_limit = (60, 60.0)

    #: DexScreener accepts at most 30 addresses per token lookup.
    MAX_ADDRESSES_PER_CALL = 30

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("rate_limiter", RateLimiter(60, 60.0))
        super().__init__(*args, **kwargs)

    def pairs_for_tokens(self, mints: list[str]) -> list[Pair]:
        """Look up pairs for up to 30 mints, chunking automatically."""
        out: list[Pair] = []
        for i in range(0, len(mints), self.MAX_ADDRESSES_PER_CALL):
            chunk = mints[i : i + self.MAX_ADDRESSES_PER_CALL]
            data = self.request(f"/latest/dex/tokens/{','.join(chunk)}")
            out.extend(Pair.from_api(p) for p in (data.get("pairs") or []))
        return out

    def pair(self, pair_address: str, chain: str = "solana") -> Pair | None:
        data = self.request(f"/latest/dex/pairs/{chain}/{pair_address}")
        pairs = data.get("pairs") or []
        return Pair.from_api(pairs[0]) if pairs else None

    def search(self, query: str) -> list[Pair]:
        data = self.request("/latest/dex/search", params={"q": query})
        return [Pair.from_api(p) for p in (data.get("pairs") or [])]

    def latest_token_profiles(self) -> list[dict[str, Any]]:
        """Tokens that recently added a profile -- a weak liveness signal."""
        data = self.request("/token-profiles/latest/v1")
        return data if isinstance(data, list) else []

    def boosted_tokens(self, top: bool = False) -> list[dict[str, Any]]:
        """Tokens whose listing has been paid for.

        Worth collecting as a feature precisely because it is a *paid*
        promotion signal: it says someone is spending to attract buyers, which
        is information about intent, not about quality.
        """
        path = "/token-boosts/top/v1" if top else "/token-boosts/latest/v1"
        data = self.request(path)
        return data if isinstance(data, list) else []

    def solana_pairs_for_token(self, mint: str) -> list[Pair]:
        """Solana-only pairs for one mint, deepest pool first."""
        pairs = [p for p in self.pairs_for_tokens([mint]) if p.is_solana]
        return sorted(pairs, key=lambda p: p.liquidity_usd, reverse=True)
