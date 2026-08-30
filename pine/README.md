# Order Flow Scalper — TradingView side

Two scripts built from one signal core, for regime-gated order flow scalping on
crypto perpetuals.

| file | what it is |
|---|---|
| `dist/orderflow_scalper.pine` | The indicator. Draws the level book and emits JSON alerts carrying a complete trade plan. |
| `dist/orderflow_scalper_strategy.pine` | The strategy twin. Same signals, wrapped in `strategy()` so you can inspect the mechanics. |
| `src/*.pine` | Fragments. `core.pine` holds the signal logic; the heads and tails differ only in declaration and output. |

Rebuild after editing anything in `src/`:

```bash
python scripts/build_pine.py
```

The build script also runs the structural checks Pine's fragment layout invites
you to fail — a function accidentally indented into a block, a stray second
declaration, an import that drifted out of the header.

## Installing

1. `python scripts/build_pine.py`
2. Copy the whole contents of `dist/orderflow_scalper.pine`
3. TradingView → Pine Editor → Open → New indicator → select all → paste
4. Save, then Add to chart

## The first thing to look at

The dashboard's **Data** row. Everything else depends on it.

| reading | meaning |
|---|---|
| `A · native footprint rows` | `request.footprint()` is serving a real, exchange-classified price ladder built from tick data. Best case. |
| `B · tick-rule intrabar` | Real intrabar prints, classified by the tick rule. Real data, coarser inference. |
| `NO ORDER FLOW DATA` | Neither source is available for this symbol. **No signals will fire, by design.** |

There is deliberately no third mode. The `volume × (close−low) / (high−low)`
proxy that most published order flow indicators run on is invented data: it
reports a confident positive delta on a bar where every single trade was a
sell. It is not in this script, and there is no setting that turns it on.

The **Agreement** row is the second check. When the TradingView `ta` library can
serve an independent 1-tick delta, the two measurements are compared, and a bar
where they disagree beyond the tolerance is marked unreliable and cannot signal.
Two honest measurements disagreeing means the intrabar sample was too thin to
classify — which is exactly the kind of bar you do not want to trade.

## Two things that can stop it compiling

Both are one-line fixes, and both are here because these are the only two
external APIs the script depends on.

**1. The `ta` library version.** The script imports `TradingView/ta/12`, the
release whose `requestUpAndDownVolume` compares trade price against bid and ask
on 1-tick data. TradingView increments this number over time. If the editor
reports that the library or version cannot be found:

```bash
python scripts/build_pine.py --ta-version <number shown on the library's script page>
```

**2. `request.footprint()` needs Premium or Ultimate.** On a lesser plan the
call still compiles and returns `na`; the script detects that and runs on Tier B.
You lose the native delta, not the indicator.

**3. The native footprint row API.** The ladder is built from `footprint.rows()`
and the `volume_row` accessors. If your editor rejects any of them, rebuild
without that block and the script falls back to the tick-rule reconstruction,
which needs no footprint API at all:

```bash
python scripts/build_pine.py --no-native-rows
```

You lose ladder resolution, not the indicator. The dashboard will read
`B · tick-rule intrabar` instead of `A`.

**4. Ticks-based timeframes need an Expert-tier plan.** Setting *Cross-check
resolution* to `1T` on a lesser plan compiles fine and then fails at runtime with
`This script uses ticks-based timeframes, which are only available to users with
Expert and higher-tier plans`. Tick data is the strongest classification Pine can
reach — the library compares trade price against bid and ask — so it is offered,
but the default is `1S`, which works on any paid plan. This one only bites if you
change the setting.

If the footprint call itself is rejected by your editor, the first argument is
row count and the second is value-area percent — check them against the
signature your editor's autocomplete shows, since this is a recent addition to
Pine and the reference is the authority.

## Wiring the alert to the bot

1. Add the **indicator** (not the strategy) to your chart.
2. Set **Webhook shared token** in settings to the same value as `FLOWBOT_TOKEN`.
3. Create an alert on the indicator.
   - Condition: `Order Flow Scalper` → **Any alert() function call**
   - **Leave the message box empty.** The script supplies the JSON itself.
   - Frequency: **Once Per Bar Close**
   - Notifications → Webhook URL: `https://your-host/tv`
4. Start the receiver: `FLOWBOT_TOKEN=... python -m flowbot.webhook`

The script only ever calls `alert()` with `alert.freq_once_per_bar_close` on a
confirmed bar. That is not a preference — on any other frequency a signal can
appear and vanish inside a forming bar, and the bot will have already acted.

## The settings that actually change behaviour

Most inputs are cosmetic. These are not:

- **Estimated round-trip cost (bps)** — set it to your venue. It drives the dead
  regime gate, which is the difference between an order flow scalper that stands
  aside in chop and one that bleeds in it. Run `python scripts/venue_report.py`
  to get the real number for your symbol and size.
- **Required edge as multiple of cost** — 2.0 means a setup must be worth twice
  the round trip before it can fire.
- **Minimum score** — raise it for fewer, better signals. The score also travels
  to the bot as `conf`, so it can size on conviction.
- **Intrabar resolution** — `1S` gives the finest ladder. Drop to `1` only if
  your plan cannot serve seconds data.
- **Stop padding (×ATR)** and **Minimum reward:risk** — these set the trade
  geometry, and the R:R gate discards signals whose nearest opposing level is
  too close to justify the stop.

## Checking it does not repaint

Worth doing once, before you trust it with money:

1. Note every signal on the last 50 bars.
2. Run bar replay across the same range.
3. The set must be identical.

If it is not, something in your configuration is evaluating intrabar, and no
result from the strategy twin means anything until it is fixed.

## What this is not

- **It is not level 2.** TradingView serves classified trade data, not resting
  limit orders. "Imbalance" here means aggressor imbalance in prints that already
  happened. That is real and useful; it is not the same as seeing size resting on
  the bid, and no Pine script can show you that.
- **The strategy twin is not evidence.** Lower-timeframe history on TradingView
  is measured in days, so a Tier A/B backtest cannot produce a meaningful sample.
  Use it to confirm the mechanics and see the cost drag, not to estimate an edge.
- **The cost number on the chart is an estimate.** Pine cannot see an order book.
  The bot recomputes the round trip against live depth and overrides it, and will
  refuse a trade the chart was happy with if the real book disagrees.
