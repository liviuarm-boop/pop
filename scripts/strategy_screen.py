#!/usr/bin/env python3
"""Screen every known memecoin strategy archetype against its own cost floor.

The payoff shapes are PRIORS, not measurements -- the hypothesis each archetype
implies, written down so it can be falsified cheaply. What the screen does
establish without any data is which archetypes are arithmetically dead at a
given account size, which is the cheapest research available.

Usage:
    python scripts/strategy_screen.py [--equity-usd 540] [--verbose]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solmeme.config import AccountConfig, CostConfig
from solmeme.search.archetypes import screen_all


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--equity-usd", type=float, default=540.0)
    ap.add_argument("--sol-price", type=float, default=200.0)
    ap.add_argument("--max-position-pct", type=float, default=5.0)
    ap.add_argument("--verbose", action="store_true", help="show requirements and failure modes")
    ap.add_argument(
        "--horizon-days", type=float, default=90.0,
        help="how long you are willing to spend confirming an edge",
    )
    args = ap.parse_args()

    account = AccountConfig(
        equity_usd=args.equity_usd,
        sol_price_usd=args.sol_price,
        max_position_fraction=args.max_position_pct / 100.0,
    )
    config = CostConfig(account=account)
    position = account.equity_usd * account.max_position_fraction
    verdicts = screen_all(config)

    print("=" * 96)
    print("STRATEGY ARCHETYPE SCREEN")
    print("=" * 96)
    print(
        f"account ${account.equity_usd:,.0f} | position ${position:,.2f} "
        f"| SOL ${account.sol_price_usd:,.0f}"
    )
    print(
        "\nWin rates below are PRIORS taken from how each strategy is described,"
        "\nnot measurements. The cost floor and the required win rate are arithmetic."
        "\nA strategy whose own claim cannot beat its own floor needs no backtest.\n"
    )

    header = (
        f"{'archetype':<32}{'floor':>8}{'needs':>8}{'claims':>13}"
        f"{'margin':>10}{'to detect':>12}  status"
    )
    print(header)
    print("-" * 96)
    for v in verdicts:
        needs = "n/a" if v.structurally_impossible else f"{v.required_win_rate:.0%}"
        claims = f"{v.claimed_win_rate[0]:.0%}-{v.claimed_win_rate[1]:.0%}"
        margin = "n/a" if v.margin_bps == float("-inf") else f"{v.margin_bps:+.0f}b"
        detect = (
            f"{v.trades_to_detect_optimistic:,}t/{v.days_to_detect_optimistic:,.0f}d"
            if v.trades_to_detect_optimistic < 10**8
            else "unmeasurable"
        )
        print(
            f"{v.archetype.name:<32}{v.breakedge_bps:>7.0f}b{needs:>8}{claims:>13}"
            f"{margin:>10}{detect:>12}  {v.status}"
        )

    print(
        "\n'to detect' assumes the OPTIMISTIC end of the claimed hit rate, and gives"
        "\ntrades and days at the archetype's own trade frequency to reach t=2. It is"
        "\nthe answer to 'if this is as good as claimed, how long until I could tell?'"
        "\nWhen that exceeds the horizon you have, the experiment cannot settle the"
        "\nquestion, and a negative result from it would carry no information."
    )

    if args.verbose:
        for v in verdicts:
            a = v.archetype
            print(f"\n{'-' * 96}\n{a.name.upper()}  [{v.status}]")
            print(f"  thesis      : {a.thesis}")
            print(
                f"  execution   : {a.execution} on {a.venue}, "
                f"pool ~${a.typical_liquidity_usd:,.0f}"
            )
            print(f"  cost floor  : {v.breakedge_bps:.0f} bps per round trip")
            if a.hard_blocker:
                print(f"  BLOCKED     : {a.hard_blocker}")
            print("  requires    :")
            for req in a.requires:
                print(f"      - {req}")
            print(f"  fails when  : {a.failure_mode}")

    blocked = [v for v in verdicts if v.is_blocked]
    testable = [v for v in verdicts if v.status == "TESTABLE"]
    marginal = [v for v in verdicts if v.status == "MARGINAL"]
    dead = [v for v in verdicts if v.status in {"DEAD ON PRIOR", "IMPOSSIBLE"}]

    print(f"\n{'=' * 96}")
    print(
        f"{len(testable)} testable | {len(marginal)} marginal | "
        f"{len(dead)} dead on their own prior | {len(blocked)} structurally blocked"
    )
    # A candidate is only worth testing if the experiment can finish. Ranking
    # by margin alone recommends strategies whose confirmation would take years.
    candidates = [
        v for v in testable + marginal if not v.is_blocked and v.is_answerable(args.horizon_days)
    ]
    unanswerable = [
        v
        for v in testable + marginal
        if not v.is_blocked and not v.is_answerable(args.horizon_days)
    ]

    if candidates:
        best = max(candidates, key=lambda v: v.claimed_win_rate[1] - v.required_win_rate)
        print(
            f"\nCheapest thing to test next: {best.archetype.name}."
            f"\n  Needs {best.required_win_rate:.0%}, claims "
            f"{best.claimed_win_rate[0]:.0%}-{best.claimed_win_rate[1]:.0%}, and the optimistic"
            f"\n  case is confirmable in ~{best.trades_to_detect_optimistic:,} trades "
            f"(~{best.days_to_detect_optimistic:,.0f} days)."
            f"\n  That is one narrow measurement -- does the filter set move the hit rate"
            f"\n  above {best.required_win_rate:.0%}? -- not a strategy build."
        )
    else:
        print(
            f"\nNothing is worth testing at ${position:,.0f} per position within "
            f"{args.horizon_days:.0f} days."
        )

    if unanswerable:
        print(
            f"\nNot confirmable by trading them -- even in their best case, more than"
            f"\n{args.horizon_days:.0f} days of live trades:"
        )
        for v in unanswerable:
            days = (
                f"{v.days_to_detect_optimistic:,.0f} days"
                if v.trades_to_detect_optimistic < 10**8
                else "an unbounded time"
            )
            print(
                f"  - {v.archetype.name}: {v.trades_to_detect_optimistic:,} trades "
                f"= {days} at {v.archetype.trades_per_day:.0f}/day"
            )
        print(
            "\n  THE TENSION, AND THE WAY OUT."
            "\n  The archetypes with the best economics are the slowest to confirm, because"
            "\n  what makes them good -- rare, asymmetric, patient -- is also what makes them"
            "\n  infrequent. At a few trades a day you cannot out-wait the noise."
            "\n"
            "\n  But 'trades' in a detection calculation are observations, not positions you"
            "\n  actually took. The same filter applied across the historical population of"
            "\n  tokens produces thousands of observations from data you can collect in an"
            "\n  afternoon. A filter needing 2,000 trades to confirm is a multi-year live"
            "\n  experiment and a one-day cross-sectional one."
            "\n"
            "\n  So the sequence is: measure the filter on history first, then trade it. Never"
            "\n  the other way round -- trading it to find out is the expensive path, and at"
            "\n  these frequencies it does not terminate."
        )
    print("=" * 96)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
