"""Jupiter quote client -- measured execution cost instead of modelled cost.

`solmeme.costs` models slippage from pool reserves. This client asks the
aggregator what a specific size would actually fill at, across every route it
can find. The two should agree; where they diverge, the quote is right and the
model needs a correction factor.

Running `measure_round_trip` against live pools is the cheapest possible
validation of the entire cost layer, and it costs nothing but requests. Do it
before trusting a single BreakEdge number in production.
"""

from __future__ import annotations

from dataclasses import dataclass

from solmeme.data.sources.base import BaseClient, RateLimiter
from solmeme.data.sources.dexscreener import SOL_MINT

LAMPORTS_PER_SOL = 1_000_000_000


@dataclass(frozen=True)
class Quote:
    """A routable quote for one direction of a swap."""

    input_mint: str
    output_mint: str
    in_amount: int
    out_amount: int
    price_impact_pct: float
    route_hops: int
    slippage_bps: int

    @property
    def price(self) -> float:
        """Output units per input unit."""
        if self.in_amount == 0:
            return 0.0
        return self.out_amount / self.in_amount


@dataclass(frozen=True)
class RoundTripMeasurement:
    """What a buy-then-sell actually costs, measured rather than assumed."""

    mint: str
    notional_sol: float
    buy: Quote
    sell: Quote
    round_trip_loss_bps: float

    @property
    def sol_returned(self) -> float:
        return self.sell.out_amount / LAMPORTS_PER_SOL


class JupiterClient(BaseClient):
    """Quote-only client. Deliberately has no swap or signing surface.

    This package is for research. Keeping transaction construction out of it
    means a bug here cannot spend anything, and there is no key material for
    it to reach.
    """

    #: The keyless tier. The hosted tier is api.jup.ag/swap/v1 and takes an
    #: API key header; pass `base_url` to switch.
    base_url = "https://lite-api.jup.ag/swap/v1"
    default_rate_limit = (60, 60.0)

    def __init__(self, *args, base_url: str | None = None, **kwargs) -> None:
        kwargs.setdefault("rate_limiter", RateLimiter(60, 60.0))
        super().__init__(*args, **kwargs)
        if base_url:
            self.base_url = base_url

    def quote(
        self,
        input_mint: str,
        output_mint: str,
        amount: int,
        slippage_bps: int = 100,
        only_direct_routes: bool = False,
    ) -> Quote:
        """Quote `amount` of `input_mint` (in its smallest unit) into `output_mint`."""
        data = self.request(
            "/quote",
            params={
                "inputMint": input_mint,
                "outputMint": output_mint,
                "amount": amount,
                "slippageBps": slippage_bps,
                "onlyDirectRoutes": str(only_direct_routes).lower(),
            },
        )
        return Quote(
            input_mint=data.get("inputMint", input_mint),
            output_mint=data.get("outputMint", output_mint),
            in_amount=int(data.get("inAmount", 0)),
            out_amount=int(data.get("outAmount", 0)),
            price_impact_pct=float(data.get("priceImpactPct", 0.0) or 0.0),
            route_hops=len(data.get("routePlan") or []),
            slippage_bps=slippage_bps,
        )

    def measure_round_trip(
        self, mint: str, notional_sol: float, slippage_bps: int = 100
    ) -> RoundTripMeasurement:
        """Quote SOL -> token -> SOL and report the realised loss.

        The second leg is quoted on the exact token amount the first leg would
        deliver, so the measurement includes your own impact on both sides --
        the same definition `costs.amm.round_trip_drag` models.
        """
        lamports_in = int(round(notional_sol * LAMPORTS_PER_SOL))
        if lamports_in <= 0:
            raise ValueError("notional_sol must be positive")

        buy = self.quote(SOL_MINT, mint, lamports_in, slippage_bps)
        if buy.out_amount <= 0:
            raise ValueError(f"no route into {mint} for {notional_sol} SOL")

        sell = self.quote(mint, SOL_MINT, buy.out_amount, slippage_bps)
        loss = (lamports_in - sell.out_amount) / lamports_in
        return RoundTripMeasurement(
            mint=mint,
            notional_sol=notional_sol,
            buy=buy,
            sell=sell,
            round_trip_loss_bps=loss * 10_000.0,
        )

    def liquidity_ladder(
        self, mint: str, sizes_sol: tuple[float, ...], slippage_bps: int = 100
    ) -> list[RoundTripMeasurement]:
        """Measure round-trip cost across a ladder of sizes.

        The empirical version of the U-curve in `costs.floor_table`: it shows
        where this specific token stops being tradeable at your size, using
        the routes that actually exist rather than a single pool's reserves.
        """
        out = []
        for size in sizes_sol:
            try:
                out.append(self.measure_round_trip(mint, size, slippage_bps))
            except (ValueError, Exception) as exc:  # noqa: BLE001
                # A size with no route is a real answer -- record the boundary
                # and keep going rather than aborting the ladder.
                if "no route" not in str(exc).lower():
                    raise
        return out
