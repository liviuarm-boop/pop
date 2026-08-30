"""flowbot -- the execution half of the Order Flow Scalper.

The Pine indicator in `pine/` decides *whether a setup exists*. This package
decides *whether the trade is worth taking on this venue, right now, at a size
that cannot liquidate you*. Those are different questions, and the second one
cannot be answered inside TradingView: Pine cannot see the order book, cannot
see your equity, and cannot see how far away the exchange would close you.

Nothing here places an order. `executor.PaperExecutor` is the only executor
implemented, deliberately -- the scaffold is complete and testable without a
single API key in the process.
"""

from __future__ import annotations

__all__ = ["costs", "executor", "gate", "schema", "sizing", "venue", "webhook"]
