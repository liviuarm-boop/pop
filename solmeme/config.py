"""Central configuration: every number that moves the cost floor lives here.

The design rule for this file: if a value changes how much edge a strategy
needs in order to break even, it belongs here as a named dial -- not buried
in a function. The whole point of the system is that you can move these and
watch the viable region grow or shrink.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

LAMPORTS_PER_SOL = 1_000_000_000

# Rent-exempt minimum for an SPL associated token account. Paid when you first
# receive a token, refunded when you close the account. It is not a fee, but it
# is capital locked per open position -- which matters a lot on a small account.
ATA_RENT_LAMPORTS = 2_039_280

# Base network fee per signature. Effectively a rounding error next to priority
# fees, but included so the model has no silent gaps.
BASE_TX_FEE_LAMPORTS = 5_000


@dataclass(frozen=True)
class VenueFees:
    """Per-side taker fee for a venue, expressed as a fraction of notional."""

    name: str
    taker_fee: float
    notes: str = ""


# Per-side swap fees. Sources: venue docs / on-chain program constants.
# These are the fee taken by the pool+protocol on each individual swap, so a
# round trip (buy then sell) pays this twice.
VENUES: dict[str, VenueFees] = {
    "pumpfun_curve": VenueFees("pumpfun_curve", 0.0100, "Bonding curve, 1% per trade"),
    "pumpswap": VenueFees("pumpswap", 0.0025, "PumpAMM: 0.20% LP + 0.05% protocol"),
    "raydium_ammv4": VenueFees("raydium_ammv4", 0.0025, "0.22% LP + 0.03% protocol"),
    "raydium_cpmm": VenueFees("raydium_cpmm", 0.0025, "Standard CPMM config"),
    "meteora_dlmm": VenueFees("meteora_dlmm", 0.0030, "Dynamic; 0.30% is a mid estimate"),
    "orca_whirlpool": VenueFees("orca_whirlpool", 0.0030, "Tier-dependent; 0.30% common on memes"),
}


@dataclass(frozen=True)
class ExecutionProfile:
    """How aggressively you transact. Drives the FIXED (per-transaction) cost.

    Fixed cost is the single most important thing to understand on a small
    account: it does not shrink with position size. A 0.0012 SOL fixed cost is
    ~5 bps on a $500 trade and ~480 bps on a $5 trade. Same trade, same edge
    required from the market -- 100x different hurdle.
    """

    name: str
    compute_units: int
    cu_price_microlamports: int
    jito_tip_lamports: int
    uses_private_mempool: bool
    # Extra adverse fill, in fraction of notional, from being sandwiched or
    # front-run in the public mempool. Zero when routed privately.
    mev_tax: float
    # Probability the transaction fails to land and must be retried. Failed
    # transactions still burn the fee.
    fail_rate: float
    notes: str = ""


EXECUTION_PROFILES: dict[str, ExecutionProfile] = {
    # Racing to be first into a launch. Expensive and exposed.
    "sniper_aggressive": ExecutionProfile(
        name="sniper_aggressive",
        compute_units=300_000,
        cu_price_microlamports=5_000_000,
        jito_tip_lamports=3_000_000,
        uses_private_mempool=True,
        mev_tax=0.0,
        fail_rate=0.35,
        notes="Front-of-queue launch sniping via Jito bundle.",
    ),
    # Normal discretionary entry with MEV protection.
    "standard_protected": ExecutionProfile(
        name="standard_protected",
        compute_units=200_000,
        cu_price_microlamports=1_000_000,
        jito_tip_lamports=500_000,
        uses_private_mempool=True,
        mev_tax=0.0,
        fail_rate=0.08,
        notes="Jito bundle, moderate tip. No sandwich exposure.",
    ),
    # Cheapest per transaction, but you pay it back in sandwich tax.
    "standard_public": ExecutionProfile(
        name="standard_public",
        compute_units=200_000,
        cu_price_microlamports=500_000,
        jito_tip_lamports=0,
        uses_private_mempool=False,
        mev_tax=0.0075,
        fail_rate=0.12,
        notes="Public mempool. No tip, but sandwich-exposed.",
    ),
    # Patient entry, low congestion, no race.
    "patient": ExecutionProfile(
        name="patient",
        compute_units=200_000,
        cu_price_microlamports=100_000,
        jito_tip_lamports=100_000,
        uses_private_mempool=True,
        mev_tax=0.0,
        fail_rate=0.04,
        notes="Non-urgent entry on an established pool.",
    ),
}


@dataclass(frozen=True)
class AccountConfig:
    """The capital reality. Drives which position sizes are even reachable."""

    equity_usd: float = 540.0  # ~EUR 500
    sol_price_usd: float = 200.0
    # Fraction of equity you are willing to have in open positions at once.
    max_deployed_fraction: float = 0.60
    # Max fraction of equity in any single position.
    max_position_fraction: float = 0.05

    @property
    def max_concurrent_positions(self) -> int:
        return int(self.max_deployed_fraction / self.max_position_fraction)


@dataclass(frozen=True)
class CostConfig:
    """Everything needed to price a round trip."""

    account: AccountConfig = field(default_factory=AccountConfig)
    venue: str = "raydium_ammv4"
    execution: str = "standard_protected"
    # Round trip = 2 transactions (entry + exit) unless you scale in/out.
    entry_legs: int = 1
    exit_legs: int = 1

    def with_(self, **kwargs) -> "CostConfig":
        """Return a copy with fields replaced -- for sweeping dials."""
        return replace(self, **kwargs)


# Position sizes to evaluate, in USD notional. Deliberately spans from
# "what a EUR500 account can actually do" up to sizes that show how the
# fixed-cost drag disappears with scale.
DEFAULT_SIZE_LADDER_USD: tuple[float, ...] = (5, 10, 25, 50, 100, 250, 500, 1_000, 5_000)

# Pool liquidity tiers, in USD of total pool value (both sides).
# Memecoin pools span an enormous range; slippage is driven by this.
DEFAULT_LIQUIDITY_TIERS_USD: dict[str, float] = {
    "micro": 5_000,       # fresh launch, pre-migration
    "small": 25_000,
    "medium": 100_000,
    "large": 500_000,
    "deep": 2_000_000,
}
