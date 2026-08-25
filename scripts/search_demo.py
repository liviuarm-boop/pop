#!/usr/bin/env python3
"""Demonstrate the search harness on SYNTHETIC data with a known answer.

*** This is not a backtest. No real market data is involved. ***

The point is to show that the harness behaves correctly in the two situations
that matter, before it is ever pointed at real data:

  Scenario A -- there is no edge. Every filter is cosmetic; outcomes are drawn
  from the same heavy-tailed distribution regardless of parameters. A search
  over hundreds of cells WILL find impressive-looking winners. The harness must
  report none of them.

  Scenario B -- there is a real edge. A specific region of the grid genuinely
  lowers the rug rate. The harness must find it, describe it as a plateau, and
  recommend a setting inside it.

If a harness cannot pass A, every positive result it ever produces is
worthless. If it cannot pass B, it will talk you out of real edges. Running
this is how you know which one you have.

Usage:
    python scripts/search_demo.py [--equity-usd 540] [--trades-per-cell 600]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solmeme.config import AccountConfig, CostConfig  # noqa: E402
from solmeme.costs.cost_model import compute_breakedge  # noqa: E402
from solmeme.search.edge_map import build_edge_map  # noqa: E402
from solmeme.search.space import ParamSpace  # noqa: E402
from solmeme.search.statistics import minimum_trades_for_detection  # noqa: E402


def memecoin_returns(
    n: int, rug_rate: float, rng: np.random.Generator
) -> np.ndarray:
    """Draw memecoin trade outcomes with a realistic shape.

    Two regimes, which is what the asset class actually looks like:
      * a rug or slow bleed to near-zero, capped by the stop loss;
      * a survivor whose upside is lognormal and fat-tailed.

    Returns are in bps, gross of costs.
    """
    is_rug = rng.random(n) < rug_rate
    # Losers: stopped out somewhere between -35% and -70%.
    losers = -rng.uniform(3_500, 7_000, n)
    # Winners: mostly small, occasionally enormous.
    winners = (np.exp(rng.normal(0.35, 1.15, n)) - 1.0) * 10_000
    return np.where(is_rug, losers, winners)


def build_grid() -> ParamSpace:
    """A small grid, so the multiple-testing bar stays interpretable."""
    return ParamSpace(
        {
            "min_holders": (50, 150, 400, 800, 1_500),
            "max_top10_share": (0.20, 0.35, 0.50, 0.70, 0.90),
            "min_age_minutes": (0, 15, 60, 240),
        }
    )


def rug_rate_no_edge(_params: dict) -> float:
    """Scenario A: filters do nothing. Base rate for the asset class."""
    return 0.72


def rug_rate_with_edge(params: dict) -> float:
    """Scenario B: concentration and holder count genuinely predict rugs.

    A plausible mechanism, not a fitted one: a token still held by very few
    wallets, with supply concentrated in the top ten, is one where the
    deployer can still exit into your bid. Requiring dispersion and some
    elapsed time removes a slice of that population.
    """
    rate = 0.72
    if params["min_holders"] >= 400:
        rate -= 0.10
    if params["max_top10_share"] <= 0.50:
        rate -= 0.08
    if params["min_age_minutes"] >= 60:
        rate -= 0.04
    return max(0.30, rate)


def run_scenario(
    label: str,
    rug_rate_fn,
    space: ParamSpace,
    breakedge_bps: float,
    trades_per_cell: int,
    seed: int,
) -> None:
    rng = np.random.default_rng(seed)
    returns, oos = {}, {}
    for cell in space.cells():
        params = dict(cell)
        rate = rug_rate_fn(params)
        returns[cell] = memecoin_returns(trades_per_cell, rate, rng)
        oos[cell] = memecoin_returns(trades_per_cell, rate, rng)

    edge_map = build_edge_map(
        space, returns, breakedge_by_cell=breakedge_bps, oos_returns_by_cell=oos
    )

    print(f"\n{'-' * 78}\n{label}\n{'-' * 78}")
    print(edge_map.summary())

    df = edge_map.to_frame()
    print(
        f"\n  cells with positive gross edge : {(df.gross_edge_bps > 0).sum():>4} / {len(df)}"
        f"\n  cells clearing the cost floor  : {(df.net_edge_bps > 0).sum():>4} / {len(df)}"
        f"\n  cells passing every condition  : {int(df.viable.sum()):>4} / {len(df)}"
        f"\n  best raw t-stat seen           : {df.t_stat.max():>7.2f}"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--equity-usd", type=float, default=540.0)
    ap.add_argument("--trades-per-cell", type=int, default=600)
    ap.add_argument("--pool-liquidity", type=float, default=50_000.0)
    args = ap.parse_args()

    account = AccountConfig(equity_usd=args.equity_usd)
    config = CostConfig(account=account, execution="patient")
    size = account.equity_usd * account.max_position_fraction
    floor = compute_breakedge(size, args.pool_liquidity, config)

    space = build_grid()

    print("=" * 78)
    print("SEARCH HARNESS DEMONSTRATION -- SYNTHETIC DATA, KNOWN ANSWER")
    print("=" * 78)
    print(
        f"account ${account.equity_usd:,.0f} | position ${size:,.2f} | "
        f"pool ${args.pool_liquidity:,.0f} | execution {config.execution}"
    )
    print(
        f"cost floor: {floor.total_bps:.0f} bps "
        f"(variable {floor.variable_bps:.0f} + fixed {floor.fixed_bps:.0f}), "
        f"dominated by {floor.dominant_component}"
    )
    print(f"grid: {space.size} cells x {args.trades_per_cell} trades")

    # State up front whether the experiment can even settle the question.
    sample = memecoin_returns(20_000, 0.72, np.random.default_rng(0))
    needed = minimum_trades_for_detection(500.0, float(sample.std()))
    print(
        f"detectability: a 500 bps edge against {sample.std():,.0f} bps volatility "
        f"needs ~{needed:,} trades to reach t=2"
    )
    if needed > args.trades_per_cell:
        print(
            f"  -> at {args.trades_per_cell} trades/cell this grid can only resolve "
            f"edges above ~{2 * sample.std() / (args.trades_per_cell ** 0.5):,.0f} bps"
        )

    run_scenario(
        "SCENARIO A -- no edge exists (harness must find nothing)",
        rug_rate_no_edge,
        space,
        floor.total_bps,
        args.trades_per_cell,
        seed=101,
    )
    run_scenario(
        "SCENARIO B -- a real edge exists (harness must find it)",
        rug_rate_with_edge,
        space,
        floor.total_bps,
        args.trades_per_cell,
        seed=202,
    )

    print(
        f"\n{'=' * 78}\n"
        "Scenario A finding nothing is the harness working, not failing.\n"
        "Scenario B is what a real positive result looks like: a plateau with a\n"
        "centre you can deploy, not a single winning cell.\n"
        f"{'=' * 78}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
