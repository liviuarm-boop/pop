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

## Reading the dashboard

Top to bottom, what each row means and what healthy looks like.

| Row | Healthy | What it is telling you |
|---|---|---|
| header count | dozens to hundreds of `rows` | Ladder resolution on this bar. Two or three rows means the ladder is starved and every imbalance below it is noise. |
| **Data** | `A · native footprint rows` | Provenance. `B` is the reconstruction — real, coarser. `NO ORDER FLOW DATA` disarms everything. |
| **Agreement** | `ok · gap` under ~0.2 | How far apart two independent delta measurements are. Persistent `DISAGREE` means the sample is too thin to classify, and those bars cannot signal. |
| **Regime** | `trend_up`, `trend_down`, `balance` | Which family is armed. `dead` means the market cannot pay for a round trip — correct in chop, suspicious at a high `vol pct`. |
| **Delta** | swings both ways | Share of this bar's volume that was buyer-initiated, and its z-score. Pinned at ±99% every bar means classification has failed. |
| **Imbalance** | a handful, both sides over time | Diagonally imbalanced rows this bar. Can never exceed the header row count. All on one side for hours is a red flag. |
| **Levels** | 5–25 | Size of the live level book. Zero means nothing has been found worth trading against; at the cap, levels are being pruned by strength. |
| **Cost floor** | left number above right | Reachable move vs. required edge, in bps. This is the gate that silences the script in dead markets. |
| **Status** | a reason, or a firing signal | Either the setup, or which gate rejected the last candidate. |

`Status` is the one to read when nothing is happening. `no setup` means no trigger
matched. `score 0.41 < 0.55` means one did and it was too weak. `R:R 1.2 < 1.5`
means the nearest opposing level was too close to justify the stop. Each is a
different problem with a different fix.

## Reading the chart

- **Yellow step line** — POC of the rolling volume profile. Where trade is
  concentrating now.
- **Grey line with two coloured bands** — VWAP and its ±σ envelope. The regime
  gate reads price's distance from it in standard deviations.
- **Dotted horizontal lines with labels** (`stack_buy`, `stack_sell`,
  `absorb_bull`, `sweep_high`, …) — the level book. Opacity carries strength, so
  a faint line is one the script barely rates. They retire when price closes
  decisively through them or when decay drops them below the floor.
- **Triangles** — fired signals, below the bar for long, above for short.
- **Bar tint** — delta strength. Grey means the bar could not be measured, which
  is information: no signal can fire there.

## Knowing it actually works

Four checks, in the order worth doing them.

**1. Row count is sane.** Watch the header count through a full bar. It should
climb as the bar fills and land in the dozens or hundreds on a 1m crypto bar. If
it sits at two or three, the ladder is not resolving and every imbalance reading
is meaningless — raise the chart timeframe or lower *Native footprint row size*.
Cross-check: the count can never be smaller than the imbalance count.

**2. It does not repaint.** Note every triangle on the last 50 bars. Run bar
replay across the same range. The set must be identical. If it is not, something
is evaluating intrabar and no other result means anything until it is fixed.

**3. Delta agrees with the candles.** Pick a violent green bar and check that
`Delta` is strongly positive on it, and a violent red one for the reverse. This
sounds trivial; it is the check that catches a reversed ladder, which would
invert every imbalance in the script while still looking plausible.

**4. Levels land where price reacts.** Scroll back and look at where the level
lines sit relative to what price did next. They should cluster at turns and
consolidation edges. Levels scattered through the middle of trends mean the
strength scoring is not discriminating.

Passing all four says the plumbing is sound. It says nothing about whether the
signals make money — that needs the strategy twin and, honestly, more history
than TradingView will give you at this resolution.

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
