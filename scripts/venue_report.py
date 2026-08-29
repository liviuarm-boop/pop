#!/usr/bin/env python3
"""Print the live cost floor for a perp, measured against the venue right now.

The perp counterpart to `cost_report.py`. Where that one models an AMM from
configured parameters, this one goes and looks: it pulls the real book, the real
spread and the real funding rate from the exchange's public API and prices a
round trip against them.

Read it before trusting a single number the indicator draws. The chart carries
an estimated cost because Pine cannot see an order book; this is what the round
trip actually costs, and if the two disagree the chart is wrong.

Usage:
    python scripts/venue_report.py BTCUSDT [--equity-usd 1000] [--risk-pct 0.5]
                                   [--taker-fee-bps 4.5] [--mm-rate 0.004]
                                   [--exchange-leverage 20]

Requires network access to the venue. Nothing here is authenticated and nothing
here can place an order.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flowbot.costs import breakeven_win_rate, compute_perp_breakedge
from flowbot.sizing import SizingConfig, size_position
from flowbot.venue import BinanceUsdMPublic, VenueError, venue_symbol

SIZE_LADDER_USD = (250.0, 500.0, 1_000.0, 2_500.0, 5_000.0, 10_000.0, 25_000.0, 50_000.0)

# The four payoff shapes a scalper actually chooses between, as (win bps, loss bps).
PAYOFF_SHAPES = {
    "tight scalp  (+20 / -15)": (20.0, 15.0),
    "scalp        (+40 / -20)": (40.0, 20.0),
    "swing scalp  (+80 / -40)": (80.0, 40.0),
    "runner      (+250 / -50)": (250.0, 50.0),
}


def rule(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def section_market(snapshot) -> None:
    rule(f"1. LIVE MARKET — {snapshot.symbol}")
    book = snapshot.book
    print(f"{'best bid':<28}{book.best_bid:>18,.4f}")
    print(f"{'best ask':<28}{book.best_ask:>18,.4f}")
    print(f"{'mid':<28}{book.mid:>18,.4f}")
    print(f"{'spread':<28}{book.spread_bps:>18.3f} bps")
    print(f"{'mark price':<28}{snapshot.funding.mark_price:>18,.4f}")
    print(f"{'funding rate':<28}{snapshot.funding.last_funding_rate * 1e4:>18.3f} bps / 8h")
    print(f"{'next funding in':<28}{snapshot.funding.seconds_to_funding() / 60:>18.1f} min")
    print(f"{'tick / lot':<28}{snapshot.info.tick_size:>9g} /{snapshot.info.step_size:>8g}")
    print(f"{'min notional':<28}${snapshot.info.min_notional:>17,.2f}")
    print(f"{'visible bid depth':<28}${sum(p * q for p, q in book.bids):>17,.0f}")
    print(f"{'visible ask depth':<28}${sum(p * q for p, q in book.asks):>17,.0f}")
    print(f"{'snapshot age':<28}{snapshot.age_seconds():>18.2f} s")
    print(
        f"\nConfigured, not measured: {', '.join(snapshot.configured_fields)}."
        f"\n  taker fee {snapshot.taker_fee * 1e4:.2f} bps, maintenance margin "
        f"{snapshot.maintenance_margin_rate * 1e4:.0f} bps."
        "\n  Both are account- and tier-specific and need a signed endpoint to read,"
        "\n  so set them to yours or every number below is approximately right."
    )


def section_cost_ladder(snapshot, hold_minutes: float) -> None:
    rule("2. BREAKEDGE BY POSITION SIZE (what the market must give you to finish flat)")
    print(f"{'size USD':>12}{'fee':>9}{'spread':>9}{'slip':>9}{'funding':>9}"
          f"{'BreakEdge':>12}  dominant")
    for size in SIZE_LADDER_USD:
        try:
            c = compute_perp_breakedge(size, snapshot, hold_minutes=hold_minutes)
        except VenueError as exc:
            print(f"{size:>12,.0f}   -- {exc}")
            continue
        print(
            f"{size:>12,.0f}{c.taker_fee_bps:>9.2f}{c.spread_bps:>9.2f}"
            f"{c.slippage_bps:>9.2f}{c.funding_bps:>9.2f}"
            f"{c.total_bps:>12.2f}  {c.dominant_component}"
        )
    print(
        "\nUnlike an AMM, a perp has no fixed per-transaction cost, so BreakEdge does"
        "\nnot fall as size rises -- it is flat until the order starts walking the book"
        "\nand then it climbs. There is no optimum size here, only a ceiling."
    )


def section_sizing(snapshot, equity: float, risk_pct: float, exchange_leverage: float | None,
                   hold_minutes: float) -> None:
    rule("3. WHAT YOUR ACCOUNT WOULD ACTUALLY SEND")
    entry = snapshot.book.mid
    cfg = SizingConfig(exchange_leverage=exchange_leverage)
    print(f"{'stop %':>9}{'qty':>14}{'notional':>14}{'lev':>8}{'liq dist':>11}"
          f"{'BreakEdge':>12}  status")
    for stop_pct in (0.10, 0.20, 0.30, 0.50, 0.80, 1.20):
        stop = entry * (1 - stop_pct / 100.0)
        d = size_position(
            equity_usd=equity, entry=entry, stop=stop, risk_pct=risk_pct,
            maintenance_margin_rate=snapshot.maintenance_margin_rate,
            info=snapshot.info, config=cfg,
        )
        if not d.accepted:
            print(f"{stop_pct:>9.2f}{'-':>14}{'-':>14}{'-':>8}"
                  f"{d.liquidation_distance_frac * 100:>10.2f}%{'-':>12}  {d.reason}")
            continue
        try:
            be = compute_perp_breakedge(d.notional_usd, snapshot, hold_minutes=hold_minutes)
            be_txt = f"{be.total_bps:>12.2f}"
        except VenueError:
            be_txt = f"{'n/a':>12}"
        print(
            f"{stop_pct:>9.2f}{d.qty:>14.6f}{d.notional_usd:>14,.2f}{d.leverage:>8.1f}"
            f"{d.liquidation_distance_frac * 100:>10.2f}%{be_txt}  {d.binding_constraint}"
        )
    if exchange_leverage:
        print(
            f"\nWith {exchange_leverage:g}x pinned on the venue, liquidation sits a fixed"
            "\ndistance away no matter how small the position is. Any stop wider than"
            "\nthat distance divided by the safety factor is unreachable -- the exchange"
            "\nwould close the position before your own stop ever filled."
        )


def section_win_rates(snapshot, notional: float, hold_minutes: float) -> None:
    rule(f"4. WIN RATE NEEDED TO BREAK EVEN (at ${notional:,.0f} notional)")
    try:
        cost = compute_perp_breakedge(notional, snapshot, hold_minutes=hold_minutes)
    except VenueError as exc:
        print(f"cannot price this size: {exc}")
        return
    print(f"round trip costs {cost.total_bps:.2f} bps, charged on every trade\n")
    print(f"{'payoff shape':<28}{'gross':>10}{'net of cost':>14}")
    for label, (win, loss) in PAYOFF_SHAPES.items():
        gross = breakeven_win_rate(0.0, win, loss)
        net = breakeven_win_rate(cost.total_bps, win, loss)
        net_txt = "impossible" if net == float("inf") else f"{net * 100:.1f}%"
        print(f"{label:<28}{gross * 100:>9.1f}%{net_txt:>14}")
    print(
        "\nThe tighter the scalp, the more of it the round trip eats. A target only a"
        "\nfew bps wider than the cost is a coin flip you pay to enter -- which is why"
        "\nthe indicator refuses to fire when the expected move does not clear the floor."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("symbol", nargs="?", default="BTCUSDT",
                        help="Venue or TradingView symbol (default: %(default)s)")
    parser.add_argument("--equity-usd", type=float, default=1_000.0)
    parser.add_argument("--risk-pct", type=float, default=0.5)
    parser.add_argument("--taker-fee-bps", type=float, default=4.5,
                        help="Your taker fee in bps (default: %(default)s)")
    parser.add_argument("--mm-rate", type=float, default=0.004,
                        help="Maintenance margin rate (default: %(default)s)")
    parser.add_argument("--exchange-leverage", type=float, default=None,
                        help="Leverage pinned on the venue, if any")
    parser.add_argument("--hold-minutes", type=float, default=10.0)
    args = parser.parse_args()

    symbol = venue_symbol(args.symbol)
    client = BinanceUsdMPublic()
    try:
        snapshot = client.snapshot(
            symbol,
            taker_fee=args.taker_fee_bps / 1e4,
            maintenance_margin_rate=args.mm_rate,
        )
    except VenueError as exc:
        print(f"could not reach the venue: {exc}", file=sys.stderr)
        return 1

    section_market(snapshot)
    section_cost_ladder(snapshot, args.hold_minutes)
    section_sizing(snapshot, args.equity_usd, args.risk_pct,
                   args.exchange_leverage, args.hold_minutes)
    section_win_rates(snapshot, min(args.equity_usd * 2, 5_000.0), args.hold_minutes)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
