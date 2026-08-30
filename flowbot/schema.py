"""The alert contract between the Pine script and the bot.

Parsing is deliberately strict and total: every field is checked, and a payload
that fails any check is rejected with a reason rather than partially accepted.
A webhook endpoint is an unauthenticated door onto the public internet, so the
only safe posture is that nothing which reaches `Signal` is trusted until it
has been through here.

The geometric checks matter as much as the type checks. A payload whose stop
sits on the wrong side of its entry is not a valid trade under any
interpretation -- it is either a bug in the script or someone probing the
endpoint, and both deserve the same answer.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# Provenance values the Pine script emits. "A" is TradingView's native
# footprint; "B" is tick-rule classification of real intrabar prints. There is
# deliberately no tier for estimated data -- if the script cannot measure order
# flow it emits no signal at all, so any other value here is a malformed payload.
REAL_DATA_TIERS = frozenset({"A", "B"})

SIDES = frozenset({"long", "short"})

SETUPS = frozenset(
    {"stack_break", "delta_flip", "level_retest", "absorption", "stop_run", "cvd_divergence"}
)

REGIMES = frozenset({"trend_up", "trend_down", "balance"})

SUPPORTED_VERSION = 1


class SignalError(ValueError):
    """A payload that cannot be trusted, with a human-readable reason."""


@dataclass(frozen=True)
class Signal:
    """One complete, costed trade plan emitted on a confirmed bar."""

    id: str
    symbol: str
    timeframe: str
    side: str
    setup: str
    tier: str
    regime: str
    bar_time_ms: int

    entry: float
    stop: float
    tp1: float
    tp2: float

    rr: float
    confidence: float
    edge_bps: float
    cost_bps: float
    net_bps: float
    risk_pct: float

    token: str

    @property
    def is_long(self) -> bool:
        return self.side == "long"

    @property
    def stop_distance(self) -> float:
        return abs(self.entry - self.stop)

    @property
    def stop_distance_frac(self) -> float:
        """Stop distance as a fraction of entry price -- the sizing input."""
        return self.stop_distance / self.entry

    @property
    def target_distance_frac(self) -> float:
        return abs(self.tp1 - self.entry) / self.entry

    def measured_edge_bps(self) -> float:
        """Edge recomputed from the prices, not taken on faith from the payload.

        The script sends `edge_bps`, but it is derived from the same numbers we
        already have. Recomputing it costs nothing and means a payload cannot
        talk its way past the cost gate by simply claiming a better edge.
        """
        return self.target_distance_frac * 1e4


def _req(payload: dict, key: str) -> object:
    if key not in payload:
        raise SignalError(f"missing field {key!r}")
    return payload[key]


def _num(payload: dict, key: str) -> float:
    raw = _req(payload, key)
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise SignalError(f"field {key!r} is not a number: {raw!r}")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise SignalError(f"field {key!r} is not a number: {raw!r}") from exc
    if not math.isfinite(value):
        raise SignalError(f"field {key!r} is not finite: {raw!r}")
    return value


def _text(payload: dict, key: str, allowed: frozenset[str] | None = None) -> str:
    raw = _req(payload, key)
    if not isinstance(raw, str):
        raise SignalError(f"field {key!r} is not a string: {raw!r}")
    value = raw.strip()
    if not value:
        raise SignalError(f"field {key!r} is empty")
    if allowed is not None and value not in allowed:
        raise SignalError(f"field {key!r} has unexpected value {value!r}")
    return value


def parse_signal(payload: dict) -> Signal:
    """Validate a decoded webhook body and return a `Signal`.

    Raises:
        SignalError: with a reason suitable for logging. Never raises anything
            else for malformed input -- callers handle exactly one type.
    """
    if not isinstance(payload, dict):
        raise SignalError("payload is not a JSON object")

    version = _num(payload, "v")
    if int(version) != SUPPORTED_VERSION:
        raise SignalError(f"unsupported payload version {version:g}")

    tier = _text(payload, "tier")
    if tier not in REAL_DATA_TIERS:
        # The script only emits A or B. Anything else means either a tampered
        # payload or a build of the script that predates the real-data-only
        # rule, and neither should be allowed to trade.
        raise SignalError(f"tier {tier!r} is not real order flow data")

    side = _text(payload, "side", SIDES)
    entry = _num(payload, "entry")
    stop = _num(payload, "stop")
    tp1 = _num(payload, "tp1")
    tp2 = _num(payload, "tp2")

    for name, value in (("entry", entry), ("stop", stop), ("tp1", tp1), ("tp2", tp2)):
        if value <= 0:
            raise SignalError(f"{name} must be positive, got {value}")

    long_side = side == "long"
    if long_side and not (stop < entry < tp1):
        raise SignalError(f"long geometry invalid: stop {stop} entry {entry} tp1 {tp1}")
    if not long_side and not (stop > entry > tp1):
        raise SignalError(f"short geometry invalid: stop {stop} entry {entry} tp1 {tp1}")
    if long_side and tp2 < tp1:
        raise SignalError("long tp2 is nearer than tp1")
    if not long_side and tp2 > tp1:
        raise SignalError("short tp2 is nearer than tp1")

    confidence = _num(payload, "conf")
    if not 0.0 <= confidence <= 1.0:
        raise SignalError(f"confidence out of range: {confidence}")

    risk_pct = _num(payload, "risk_pct")
    if not 0.0 < risk_pct <= 100.0:
        raise SignalError(f"risk_pct out of range: {risk_pct}")

    bar_time = _num(payload, "t")
    if bar_time <= 0:
        raise SignalError("bar time must be positive")

    return Signal(
        id=_text(payload, "id"),
        symbol=_text(payload, "sym"),
        timeframe=_text(payload, "tf"),
        side=side,
        setup=_text(payload, "setup", SETUPS),
        tier=tier,
        regime=_text(payload, "regime", REGIMES),
        bar_time_ms=int(bar_time),
        entry=entry,
        stop=stop,
        tp1=tp1,
        tp2=tp2,
        rr=_num(payload, "rr"),
        confidence=confidence,
        edge_bps=_num(payload, "edge_bps"),
        cost_bps=_num(payload, "cost_bps"),
        net_bps=_num(payload, "net_bps"),
        risk_pct=risk_pct,
        token=str(payload.get("token", "")),
    )
