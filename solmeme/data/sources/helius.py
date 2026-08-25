"""Helius client -- the wallet-level data the edge actually lives in.

DexScreener tells you what a token's chart looks like. This tells you who owns
it, who made it, and whether the deployer can still mint more of it or freeze
yours. Those are the facts that separate outcomes, and they are the reason the
data layer here is wallet-oriented rather than candle-oriented.

Three capabilities are used:
  * DAS `getTokenAccounts` -- the full holder set, for concentration features.
  * DAS `getAsset` -- mint and freeze authority, the two hard rug vectors that
    are checkable before you buy rather than inferable after.
  * Enhanced Transactions -- a wallet's parsed history, for deployer profiling.

Requires an API key. The free tier is enough for research-scale backfill if you
respect the limiter; it is not enough to poll every new launch in real time.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from solmeme.data.sources.base import BaseClient, DataSourceError, RateLimiter


@dataclass(frozen=True)
class HolderDistribution:
    """Who holds the supply, and how concentrated it is."""

    mint: str
    holder_count: int
    total_supply: float
    top10_share: float
    top1_share: float

    @property
    def is_concentrated(self) -> bool:
        """A rough screen; the search decides the real threshold."""
        return self.top10_share > 0.5


@dataclass(frozen=True)
class MintAuthorities:
    """Powers the deployer may still hold over the token.

    Both of these are binary, checkable before entry, and fatal if present:
    an un-revoked mint authority means the supply you are pricing is not the
    supply that will exist, and an un-revoked freeze authority means your
    tokens can be made non-transferable while you hold them.
    """

    mint: str
    mint_authority: str | None
    freeze_authority: str | None
    is_mutable: bool

    @property
    def mint_revoked(self) -> bool:
        return self.mint_authority is None

    @property
    def freeze_revoked(self) -> bool:
        return self.freeze_authority is None

    @property
    def is_safe(self) -> bool:
        return self.mint_revoked and self.freeze_revoked


class HeliusClient(BaseClient):
    """DAS + enhanced-transaction access.

    Read-only by construction: no method here builds, signs or sends a
    transaction, and the client never needs a private key.
    """

    base_url = "https://mainnet.helius-rpc.com"
    enhanced_url = "https://api.helius.xyz/v0"
    default_rate_limit = (100, 60.0)

    def __init__(self, api_key: str, *args, **kwargs) -> None:
        if not api_key:
            raise ValueError("Helius requires an API key")
        kwargs.setdefault("rate_limiter", RateLimiter(100, 60.0))
        kwargs.setdefault("headers", {"Content-Type": "application/json"})
        super().__init__(*args, **kwargs)
        self._api_key = api_key

    def _rpc(self, method: str, params: Any) -> Any:
        payload = {"jsonrpc": "2.0", "id": "solmeme", "method": method, "params": params}
        data = self.request(f"/?api-key={self._api_key}", body=payload)
        if isinstance(data, dict) and "error" in data:
            raise DataSourceError(f"{method} failed: {data['error']}")
        return (data or {}).get("result")

    def get_asset(self, mint: str) -> dict[str, Any]:
        return self._rpc("getAsset", {"id": mint}) or {}

    def mint_authorities(self, mint: str) -> MintAuthorities:
        """Read the two authorities that matter, tolerating DAS shape drift."""
        asset = self.get_asset(mint)
        token_info = asset.get("token_info") or {}
        authorities = asset.get("authorities") or []

        mint_authority = token_info.get("mint_authority")
        freeze_authority = token_info.get("freeze_authority")
        # Older DAS responses expose the mint authority only in `authorities`.
        if mint_authority is None and authorities:
            for entry in authorities:
                if "full" in (entry.get("scopes") or []):
                    mint_authority = entry.get("address")
                    break

        return MintAuthorities(
            mint=mint,
            mint_authority=mint_authority or None,
            freeze_authority=freeze_authority or None,
            is_mutable=bool((asset.get("mutable") if "mutable" in asset else True)),
        )

    def holders(self, mint: str, max_pages: int = 20) -> HolderDistribution:
        """Page through every token account and compute concentration.

        `max_pages` bounds the work for tokens with very large holder sets. When
        the cap is hit the distribution is computed from the accounts fetched so
        far, which biases `holder_count` downward -- so the cap is set high
        enough that hitting it is itself a signal the token is well distributed.
        """
        balances: list[float] = []
        page = 1
        while page <= max_pages:
            result = self._rpc(
                "getTokenAccounts",
                {"mint": mint, "page": page, "limit": 1000, "options": {"showZeroBalance": False}},
            ) or {}
            accounts = result.get("token_accounts") or []
            if not accounts:
                break
            for account in accounts:
                try:
                    amount = float(account.get("amount", 0))
                except (TypeError, ValueError):
                    continue
                if amount > 0:
                    balances.append(amount)
            if len(accounts) < 1000:
                break
            page += 1

        if not balances:
            return HolderDistribution(mint, 0, 0.0, 0.0, 0.0)

        balances.sort(reverse=True)
        total = sum(balances)
        top10 = sum(balances[:10]) / total if total > 0 else 0.0
        top1 = balances[0] / total if total > 0 else 0.0
        return HolderDistribution(
            mint=mint,
            holder_count=len(balances),
            total_supply=total,
            top10_share=min(1.0, top10),
            top1_share=min(1.0, top1),
        )

    def wallet_transactions(
        self, address: str, limit: int = 100, before: str | None = None,
        tx_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """Parsed transaction history for one wallet.

        The raw material for deployer profiling: filter to token-creation
        events to reconstruct a wallet's prior launches, then join to those
        tokens' outcomes to get its rug rate.
        """
        url = (
            f"{self.enhanced_url}/addresses/{address}/transactions"
            f"?api-key={self._api_key}&limit={limit}"
        )
        if before:
            url += f"&before={before}"
        if tx_type:
            url += f"&type={tx_type}"
        saved, self.base_url = self.base_url, ""
        try:
            data = self.request(url)
        finally:
            self.base_url = saved
        return data if isinstance(data, list) else []

    def created_tokens(self, wallet: str, max_transactions: int = 1_000) -> list[str]:
        """Mints this wallet appears to have created, newest first.

        Detection is heuristic -- it keys on token-creation transaction types
        and initialise-mint instructions -- so treat the result as a candidate
        list to verify, not as ground truth. A deployer who launches through a
        program or a fresh funded wallet each time will not appear here, which
        is a known and unavoidable limitation of address-level attribution.
        """
        mints: list[str] = []
        seen: set[str] = set()
        before: str | None = None
        fetched = 0

        while fetched < max_transactions:
            batch = self.wallet_transactions(wallet, limit=100, before=before)
            if not batch:
                break
            for tx in batch:
                if tx.get("type") not in {"CREATE", "TOKEN_MINT", "INITIALIZE_MINT"}:
                    continue
                for transfer in tx.get("tokenTransfers") or []:
                    mint = transfer.get("mint")
                    if mint and mint not in seen:
                        seen.add(mint)
                        mints.append(mint)
            fetched += len(batch)
            before = batch[-1].get("signature")
            if not before or len(batch) < 100:
                break
        return mints
