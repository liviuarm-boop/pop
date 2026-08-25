#!/usr/bin/env python3
"""Print the BreakEdge dial board for a given account size.

This is the report to read before writing a single line of strategy code. It
answers, in order:

  1. What does one round trip cost me, and where does the money go?
  2. What is the cheapest position size for each pool depth?
  3. Can my account actually reach that size?
  4. Given a realistic payoff shape, what win rate do I need to survive?

Usage:
    python scripts/cost_report.py [--equity-usd 540] [--sol-price 200]
                                  [--max-position-pct 5]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solmeme.config import (  # noqa: E402
    DEFAULT_LIQUIDITY_TIERS_USD,
    EXECUTION_PROFILES,
    AccountConfig,
    CostConfig,
)
from solmeme.costs.cost_model import (  # noqa: E402
    breakeven_win_rate,
    compute_breakedge,
    fixed_cost_sol_per_tx,
)
from solmeme.costs.floor_table import (  # noqa: E402
    cheapest_configuration,
    optimal_size_by_liquidity,
)


def rule(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def section_execution_profiles(account: AccountConfig) -> None:
    rule("1. FIXED COST PER TRANSACTION (does not shrink with position size)")
    print(f"{'profile':<22}{'SOL/tx':>12}{'USD/tx':>10}{'attempts':>10}  notes")
    for name, profile in EXECUTION_PROFILES.items():
        sol, attempts = fixed_cost_sol_per_tx(profile)
        print(
            f"{name:<22}{sol:>12.6f}{sol * account.sol_price_usd:>10.4f}"
            f"{attempts:>10.2f}  {profile.notes}"
        )
    print(
        "\nA round trip is two transactions. On a $10 position, a $0.14/tx profile\n"
        "is already 280 bps of hurdle before the market does anything at all."
    )


def section_size_curve(config: CostConfig) -> None:
    rule("2. BREAKEDGE vs POSITION SIZE  (the U-curve)")
    sizes = (5, 10, 25, 50, 100, 250, 500, 1_000, 5_000)
    header = f"{'pool liq':>12}" + "".join(f"{f'${s}':>9}" for s in sizes)
    print(header)
    for tier, liq in DEFAULT_LIQUIDITY_TIERS_USD.items():
        cells = []
        for s in sizes:
            be = compute_breakedge(s, liq, config).total_bps
            cells.append(f"{be:>9.0f}")
        print(f"{tier:>6} ${liq / 1000:>4.0f}k" + "".join(cells))
    print("\nAll values in bps of notional. Read down a row: cost falls as fixed")
    print("costs amortise, then rises as your own price impact takes over.")


def section_optima(config: CostConfig) -> None:
    rule("3. CHEAPEST SIZE PER POOL DEPTH -- and whether you can reach it")
    account = config.account
    cap = account.equity_usd * account.max_position_fraction
    print(
        f"Account ${account.equity_usd:,.0f} | max {account.max_position_fraction:.0%} "
        f"per position = ${cap:,.2f} | up to {account.max_concurrent_positions} concurrent\n"
    )
    print(
        f"{'pool liq':>12}{'best size':>12}{'BreakEdge':>12}"
        f"{'at $5':>10}{'reachable':>12}{'penalty':>10}"
    )
    for opt in optimal_size_by_liquidity(config):
        if opt.reachable:
            penalty = "-"
        else:
            at_cap = compute_breakedge(cap, opt.pool_liquidity_usd, config).total_bps
            penalty = f"+{at_cap - opt.breakedge_at_optimum_bps:.0f}b"
        print(
            f"${opt.pool_liquidity_usd:>11,.0f}${opt.optimal_size_usd:>11,.2f}"
            f"{opt.breakedge_at_optimum_bps:>11.0f}b{opt.breakedge_at_min_size_bps:>9.0f}b"
            f"{str(opt.reachable):>12}{penalty:>10}"
        )
    print(
        "\n'penalty' is the extra hurdle you pay because the account cap forces you\n"
        "below the cheapest size. It is a capital constraint, not a strategy flaw."
    )


def section_cheapest_config(config: CostConfig) -> None:
    account = config.account
    size = account.equity_usd * account.max_position_fraction
    rule(f"4. CHEAPEST EXECUTION for a ${size:,.0f} position")
    for liq in (25_000.0, 250_000.0):
        df = cheapest_configuration(size, liq, config)
        print(f"\n-- pool ${liq:,.0f} -- top 5 of {len(df)} configurations")
        top = df.head(5)[
            ["venue", "execution", "variable_bps", "fixed_bps", "breakedge_bps"]
        ]
        print(top.to_string(index=False, float_format=lambda x: f"{x:8.1f}"))
        worst = df.iloc[-1]
        best = df.iloc[0]
        print(
            f"   spread best->worst: {best['breakedge_bps']:.0f}b -> "
            f"{worst['breakedge_bps']:.0f}b "
            f"({worst['breakedge_bps'] / best['breakedge_bps']:.1f}x)"
        )


def section_win_rates(config: CostConfig) -> None:
    rule("5. WIN RATE REQUIRED, given a payoff shape")
    account = config.account
    size = account.equity_usd * account.max_position_fraction
    shapes = {
        "scalp   (+15% / -10%)": (1_500.0, 1_000.0),
        "swing   (+50% / -25%)": (5_000.0, 2_500.0),
        "runner  (+300% / -40%)": (30_000.0, 4_000.0),
        "lottery (+1900% / -70%)": (190_000.0, 7_000.0),
    }
    print(f"Position ${size:,.0f}. Columns are pool depth.\n")
    tiers = list(DEFAULT_LIQUIDITY_TIERS_USD.items())
    print(f"{'payoff shape':<26}" + "".join(f"{t:>11}" for t, _ in tiers))
    for label, (win, loss) in shapes.items():
        cells = []
        for _, liq in tiers:
            be = compute_breakedge(size, liq, config).total_bps
            wr = breakeven_win_rate(be, win, loss)
            cells.append("IMPOSSIBLE" if wr == float("inf") else f"{wr:.1%}")
        print(f"{label:<26}" + "".join(f"{c:>11}" for c in cells))
    print(
        "\nThis is the honest translation of the cost floor into something you can\n"
        "check against reality: if you cannot hit these hit-rates, that shape is dead."
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--equity-usd", type=float, default=540.0)
    ap.add_argument("--sol-price", type=float, default=200.0)
    ap.add_argument("--max-position-pct", type=float, default=5.0)
    ap.add_argument("--venue", default="raydium_ammv4")
    ap.add_argument("--execution", default="standard_protected")
    args = ap.parse_args()

    account = AccountConfig(
        equity_usd=args.equity_usd,
        sol_price_usd=args.sol_price,
        max_position_fraction=args.max_position_pct / 100.0,
    )
    config = CostConfig(account=account, venue=args.venue, execution=args.execution)

    print(f"BreakEdge report | venue={args.venue} execution={args.execution}")
    section_execution_profiles(account)
    section_size_curve(config)
    section_optima(config)
    section_cheapest_config(config)
    section_win_rates(config)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
