"""Constant-product AMM mechanics.

Raydium AMM v4/CPMM, PumpSwap and the pump.fun bonding curve are all
constant-product in the region we care about, so one implementation covers
the venues a memecoin actually trades on during its first hours of life.

A note on what "execution cost" means here, because getting this wrong is the
most common way a memecoin backtest flatters itself.

Buying into a constant-product pool and immediately selling back into that
same untouched pool loses you only the fees -- your own impact pushes the
price up on the way in and back down on the way out, and it cancels exactly.
That is `isolated_round_trip_loss`, and it is NOT your cost floor.

Your actual cost floor is measured against the price you *observed* when the
signal fired. You buy above that price and you sell below it, and neither
half is refunded. That is `round_trip_drag`, and it grows linearly with how
big you are relative to the pool. On a fresh memecoin pool a small account is
still large relative to the reserves, so this term dominates everything else.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Pool:
    """A constant-product pool priced in SOL.

    Attributes:
        reserve_sol: SOL-side reserve.
        reserve_token: token-side reserve.
        fee: per-swap taker fee as a fraction of the input amount.
    """

    reserve_sol: float
    reserve_token: float
    fee: float

    def __post_init__(self) -> None:
        if self.reserve_sol <= 0 or self.reserve_token <= 0:
            raise ValueError("Pool reserves must be positive")
        if not 0 <= self.fee < 1:
            raise ValueError("fee must be in [0, 1)")

    @property
    def spot_price(self) -> float:
        """SOL per token, ignoring fees and impact."""
        return self.reserve_sol / self.reserve_token

    @property
    def k(self) -> float:
        return self.reserve_sol * self.reserve_token

    def buy(self, sol_in: float) -> tuple[float, "Pool"]:
        """Spend `sol_in` SOL, receive tokens. Returns (tokens_out, new pool)."""
        if sol_in <= 0:
            raise ValueError("sol_in must be positive")
        effective_in = sol_in * (1.0 - self.fee)
        tokens_out = self.reserve_token * effective_in / (self.reserve_sol + effective_in)
        new_pool = Pool(
            reserve_sol=self.reserve_sol + sol_in,
            reserve_token=self.reserve_token - tokens_out,
            fee=self.fee,
        )
        return tokens_out, new_pool

    def sell(self, tokens_in: float) -> tuple[float, "Pool"]:
        """Sell `tokens_in` tokens, receive SOL. Returns (sol_out, new pool)."""
        if tokens_in <= 0:
            raise ValueError("tokens_in must be positive")
        effective_in = tokens_in * (1.0 - self.fee)
        sol_out = self.reserve_sol * effective_in / (self.reserve_token + effective_in)
        new_pool = Pool(
            reserve_sol=self.reserve_sol - sol_out,
            reserve_token=self.reserve_token + tokens_in,
            fee=self.fee,
        )
        return sol_out, new_pool

    @classmethod
    def from_usd_liquidity(
        cls,
        pool_value_usd: float,
        sol_price_usd: float,
        fee: float,
        token_price_usd: float = 0.0001,
    ) -> "Pool":
        """Build a balanced pool holding `pool_value_usd` of total value.

        A constant-product pool holds equal value on both sides, so each side
        is worth half the quoted pool value. `token_price_usd` only sets the
        token's unit price -- it cancels out of every drag calculation, and is
        exposed so tests can pin a readable price.
        """
        if pool_value_usd <= 0 or sol_price_usd <= 0 or token_price_usd <= 0:
            raise ValueError("pool value and prices must be positive")
        side_value_usd = pool_value_usd / 2.0
        return cls(
            reserve_sol=side_value_usd / sol_price_usd,
            reserve_token=side_value_usd / token_price_usd,
            fee=fee,
        )


def buy_price_impact(pool: Pool, sol_in: float) -> float:
    """Fee-free price impact of a buy, as a fraction of spot.

    For a constant-product pool this is exactly `sol_in / reserve_sol`: the
    fraction by which you inflate the quote-side reserve. It is the cleanest
    single number for "how big am I relative to this pool".
    """
    return sol_in / pool.reserve_sol


def entry_drag(pool: Pool, sol_in: float) -> float:
    """Fraction paid above observed spot when buying `sol_in` SOL of token.

    Includes the swap fee and your own price impact. Closed form for a
    constant-product pool is `fee/(1-fee) + sol_in/reserve_sol`; computed here
    by simulation so the two can be cross-checked in tests.
    """
    tokens_out, _ = pool.buy(sol_in)
    executed_price = sol_in / tokens_out
    return executed_price / pool.spot_price - 1.0


def exit_drag(pool: Pool, tokens_in: float) -> float:
    """Fraction received below observed spot when selling `tokens_in` tokens."""
    sol_out, _ = pool.sell(tokens_in)
    executed_price = sol_out / tokens_in
    return 1.0 - executed_price / pool.spot_price


def round_trip_drag(pool: Pool, notional_sol: float) -> float:
    """Total execution drag for a full position, measured against observed price.

    Entry and exit are both priced against a pool of this liquidity. That is
    the neutral assumption for a cost floor: it does not assume the pool has
    grown by the time you exit (which would flatter you), nor that it has
    collapsed (which most memecoins actually do, and which makes the real
    number worse than this one).

    Returns a positive fraction, e.g. 0.0123 == 123 bps.
    """
    entry = entry_drag(pool, notional_sol)
    # Exit a position whose value at spot equals the same notional.
    tokens_held = notional_sol / pool.spot_price
    exit_ = exit_drag(pool, tokens_held)
    return entry + exit_


def isolated_round_trip_loss(pool: Pool, sol_in: float) -> float:
    """Loss from buying then instantly selling back into your own pool.

    Converges to `1 - (1 - fee)**2` because your impact reverses itself. This
    is deliberately exposed to make the contrast with `round_trip_drag`
    testable and visible: it is what a naive cost model computes, and it
    understates the real hurdle by an order of magnitude on thin pools.
    """
    tokens_out, after_buy = pool.buy(sol_in)
    sol_back, _ = after_buy.sell(tokens_out)
    return (sol_in - sol_back) / sol_in


def max_size_for_drag_budget(
    pool: Pool, max_drag_fraction: float, tolerance: float = 1e-9
) -> float:
    """Largest SOL position whose round-trip drag stays within a budget.

    Answers "given this pool, how big can I go before execution alone eats
    X%?". Solved by bisection: round-trip drag is monotonic in size but has no
    convenient inverse.

    Returns 0.0 when even an infinitesimal trade exceeds the budget, which
    happens whenever the two-sided fee alone is above `max_drag_fraction`.
    """
    if max_drag_fraction <= 0:
        return 0.0
    fee_floor = pool.fee / (1.0 - pool.fee) + pool.fee
    if fee_floor >= max_drag_fraction:
        return 0.0

    lo = 0.0
    hi = pool.reserve_sol
    while round_trip_drag(pool, hi) < max_drag_fraction:
        hi *= 2.0
        if hi > pool.reserve_sol * 1e6:
            return hi
    while hi - lo > tolerance * max(1.0, hi):
        mid = (lo + hi) / 2.0
        if round_trip_drag(pool, mid) < max_drag_fraction:
            lo = mid
        else:
            hi = mid
    return lo
