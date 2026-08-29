"""Where an accepted signal would become an order, and deliberately does not.

Only `PaperExecutor` is implemented. That is not an unfinished corner of the
scaffold -- it is the point of this pass. Everything upstream (parsing,
provenance checks, live cost, liquidation-aware sizing, idempotency) can be
exercised end to end against the real venue's public data without a single
credential in the process, which means the parts that decide *whether* to trade
can be trusted before the part that *can* trade exists.

Wiring a live venue means implementing `Executor` against an authenticated
client, and it should be a separate, deliberate change with its own review --
not a flag someone flips at 2am.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from flowbot.schema import Signal
from flowbot.sizing import SizingDecision


@dataclass(frozen=True)
class Fill:
    """A recorded intent to trade, with the reasoning that produced it."""

    signal_id: str
    symbol: str
    side: str
    qty: float
    entry: float
    stop: float
    tp1: float
    tp2: float
    notional_usd: float
    leverage: float
    breakedge_bps: float
    net_bps: float


class Executor(Protocol):
    """The one operation the rest of the system needs from a venue."""

    def submit(self, signal: Signal, sizing: SizingDecision, fill: Fill) -> None: ...


@dataclass
class PaperExecutor:
    """Records what would have been sent. Places nothing."""

    fills: list[Fill] = field(default_factory=list)

    def submit(self, signal: Signal, sizing: SizingDecision, fill: Fill) -> None:
        self.fills.append(fill)

    @property
    def open_count(self) -> int:
        return len(self.fills)
