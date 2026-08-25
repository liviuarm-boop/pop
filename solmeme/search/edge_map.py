"""The output of a search: a map of where edge survives cost, not a verdict.

A single winning parameter cell is not a result. Three things have to hold
before a cell means anything:

  1. It beats the cost floor, not just zero. Gross alpha that does not clear
     BreakEdge is a rounding error you pay to discover.
  2. It clears the multiple-testing bar for the number of cells searched.
     The best of 80,000 cells needs a much larger t-stat than the best of 12.
  3. Its neighbours also work. Real edges are plateaus, because the mechanism
     generating them does not know where you drew your thresholds. An isolated
     winning spike surrounded by failures is an overfit, and this module is
     built to make that visible rather than reportable as a discovery.

When nothing is viable, the map still carries the useful part: how close the
best region came, and which single lever would close the gap.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from solmeme.search.space import Cell, ParamSpace
from solmeme.search.statistics import (
    EdgeStatistics,
    multiple_testing_threshold,
    summarize_edge,
)


@dataclass(frozen=True)
class CellResult:
    """What one parameter setting produced."""

    cell: Cell
    is_stats: EdgeStatistics
    breakedge_bps: float
    oos_stats: EdgeStatistics | None = None

    @property
    def params(self) -> dict[str, Any]:
        return dict(self.cell)

    @property
    def net_edge_bps(self) -> float:
        """In-sample mean return after the cost floor."""
        return self.is_stats.mean_bps - self.breakedge_bps

    @property
    def oos_net_edge_bps(self) -> float | None:
        if self.oos_stats is None:
            return None
        return self.oos_stats.mean_bps - self.breakedge_bps

    @property
    def confirmed_out_of_sample(self) -> bool:
        oos = self.oos_net_edge_bps
        return oos is not None and oos > 0

    def is_viable(
        self,
        t_threshold: float,
        min_trades: int = 30,
        max_top_trade_share: float = 0.5,
        require_oos: bool = True,
    ) -> bool:
        """All the conditions, applied together and explicitly."""
        if self.is_stats.n_trades < min_trades:
            return False
        if self.net_edge_bps <= 0:
            return False
        if self.is_stats.t_stat < t_threshold:
            return False
        if self.is_stats.top_trade_share > max_top_trade_share:
            return False
        # Deliberately not collapsed: each viability rule reads as its own
        # guard, so one can be added, removed or traced without
        # restructuring the others.
        if require_oos and not self.confirmed_out_of_sample:  # noqa: SIM103
            return False
        return True


@dataclass(frozen=True)
class Plateau:
    """A connected region of viable cells. Size is the robustness evidence."""

    cells: tuple[Cell, ...]
    mean_net_edge_bps: float
    min_net_edge_bps: float
    total_trades: int

    @property
    def size(self) -> int:
        return len(self.cells)

    def center(self, space: ParamSpace) -> Cell:
        """The cell closest to the region's centroid in grid coordinates.

        Deploying the centre of a plateau rather than its best-scoring cell is
        the whole point: the centre is the setting least sensitive to being
        slightly wrong about any one parameter.
        """
        coords = np.array([space.index_of(c) for c in self.cells], dtype=float)
        centroid = coords.mean(axis=0)
        distances = np.abs(coords - centroid).sum(axis=1)
        return self.cells[int(distances.argmin())]


@dataclass
class EdgeMap:
    """Every cell that was searched, and what survived."""

    space: ParamSpace
    results: list[CellResult] = field(default_factory=list)
    safety_margin: float = 1.0

    @property
    def n_searched(self) -> int:
        return len(self.results)

    @property
    def t_threshold(self) -> float:
        """The bar, set by how many cells were actually evaluated."""
        return multiple_testing_threshold(max(1, self.n_searched), self.safety_margin)

    def viable(self, **criteria) -> list[CellResult]:
        return [
            r for r in self.results if r.is_viable(self.t_threshold, **criteria)
        ]

    def plateaus(self, min_size: int = 2, **criteria) -> list[Plateau]:
        """Connected components of viable cells, largest first.

        Connectivity uses the space's single-step neighbourhood, so membership
        means "changing any one parameter by one notch still works".
        """
        viable = {r.cell: r for r in self.viable(**criteria)}
        seen: set[Cell] = set()
        out: list[Plateau] = []

        for start in viable:
            if start in seen:
                continue
            component: list[Cell] = []
            queue = deque([start])
            seen.add(start)
            while queue:
                current = queue.popleft()
                component.append(current)
                for neighbor in self.space.neighbors(current):
                    if neighbor in viable and neighbor not in seen:
                        seen.add(neighbor)
                        queue.append(neighbor)
            if len(component) < min_size:
                continue
            edges = [viable[c].net_edge_bps for c in component]
            out.append(
                Plateau(
                    cells=tuple(component),
                    mean_net_edge_bps=float(np.mean(edges)),
                    min_net_edge_bps=float(np.min(edges)),
                    total_trades=sum(viable[c].is_stats.n_trades for c in component),
                )
            )
        return sorted(out, key=lambda p: (p.size, p.mean_net_edge_bps), reverse=True)

    def best_cell(self) -> CellResult | None:
        """Highest net edge, viable or not. Reported for the gap analysis only."""
        if not self.results:
            return None
        return max(self.results, key=lambda r: r.net_edge_bps)

    def gap_analysis(self) -> dict[str, Any] | None:
        """When nothing is viable, say how close it came and what would close it.

        This is the deliverable in the negative case. "No strategy worked" is
        not actionable; "the best region was 40 bps short of the cost floor,
        and moving to patient execution removes 90 bps of that floor" is.
        """
        best = self.best_cell()
        if best is None:
            return None
        reasons: list[str] = []
        if best.is_stats.n_trades < 30:
            reasons.append(
                f"too few trades ({best.is_stats.n_trades}) to measure anything"
            )
        if best.net_edge_bps <= 0:
            reasons.append(
                f"gross edge {best.is_stats.mean_bps:.0f} bps is "
                f"{abs(best.net_edge_bps):.0f} bps short of the "
                f"{best.breakedge_bps:.0f} bps cost floor"
            )
        if best.is_stats.t_stat < self.t_threshold:
            reasons.append(
                f"t-stat {best.is_stats.t_stat:.2f} below the "
                f"{self.t_threshold:.2f} bar for {self.n_searched:,} cells searched"
            )
        if best.is_stats.top_trade_share > 0.5:
            reasons.append(
                f"one trade carries {best.is_stats.top_trade_share:.0%} of the profit"
            )
        if not best.confirmed_out_of_sample and best.oos_stats is not None:
            reasons.append("did not confirm out of sample")
        return {
            "best_params": best.params,
            "gross_edge_bps": best.is_stats.mean_bps,
            "breakedge_bps": best.breakedge_bps,
            "net_edge_bps": best.net_edge_bps,
            "shortfall_bps": max(0.0, -best.net_edge_bps),
            "t_stat": best.is_stats.t_stat,
            "t_threshold": self.t_threshold,
            "n_trades": best.is_stats.n_trades,
            "blocking_reasons": reasons,
        }

    def to_frame(self) -> pd.DataFrame:
        rows = []
        for r in self.results:
            row = dict(r.params)
            row.update(
                n_trades=r.is_stats.n_trades,
                gross_edge_bps=r.is_stats.mean_bps,
                breakedge_bps=r.breakedge_bps,
                net_edge_bps=r.net_edge_bps,
                t_stat=r.is_stats.t_stat,
                win_rate=r.is_stats.win_rate,
                top_trade_share=r.is_stats.top_trade_share,
                oos_net_edge_bps=r.oos_net_edge_bps,
                viable=r.is_viable(self.t_threshold),
            )
            rows.append(row)
        return pd.DataFrame(rows)

    def summary(self) -> str:
        """Human-readable verdict-free report."""
        lines = [
            f"searched {self.n_searched:,} cells | bar t > {self.t_threshold:.2f}"
        ]
        viable = self.viable()
        if not viable:
            lines.append("no cell cleared every viability condition.")
            gap = self.gap_analysis()
            if gap:
                lines.append(
                    f"closest: net {gap['net_edge_bps']:+.0f} bps "
                    f"(gross {gap['gross_edge_bps']:.0f} vs floor "
                    f"{gap['breakedge_bps']:.0f}), t={gap['t_stat']:.2f}, "
                    f"n={gap['n_trades']}"
                )
                for reason in gap["blocking_reasons"]:
                    lines.append(f"  blocked by: {reason}")
            return "\n".join(lines)

        plateaus = self.plateaus()
        lines.append(f"{len(viable)} viable cells in {len(plateaus)} plateau(s)")
        for i, p in enumerate(plateaus[:5], 1):
            center = dict(p.center(self.space))
            lines.append(
                f"  plateau {i}: {p.size} cells, net edge "
                f"{p.mean_net_edge_bps:.0f} bps (worst {p.min_net_edge_bps:.0f}), "
                f"{p.total_trades:,} trades"
            )
            lines.append(f"    center: {center}")
        isolated = len(viable) - sum(p.size for p in plateaus)
        if isolated:
            lines.append(
                f"  {isolated} isolated viable cell(s) ignored as likely overfit"
            )
        return "\n".join(lines)


def build_edge_map(
    space: ParamSpace,
    returns_by_cell: dict[Cell, np.ndarray],
    breakedge_by_cell: dict[Cell, float] | float,
    oos_returns_by_cell: dict[Cell, np.ndarray] | None = None,
    *,
    safety_margin: float = 1.0,
    seed: int = 0,
) -> EdgeMap:
    """Assemble an EdgeMap from per-cell trade returns.

    `breakedge_by_cell` may be a single float when the cost floor does not vary
    across the grid, or a per-cell mapping when it does -- which it usually
    does, since liquidity and size filters move the floor directly.
    """
    edge_map = EdgeMap(space=space, safety_margin=safety_margin)
    for cell, returns in returns_by_cell.items():
        if np.asarray(returns).size == 0:
            continue
        floor = (
            breakedge_by_cell
            if isinstance(breakedge_by_cell, (int, float))
            else breakedge_by_cell[cell]
        )
        oos_stats = None
        if oos_returns_by_cell is not None:
            oos = oos_returns_by_cell.get(cell)
            if oos is not None and np.asarray(oos).size > 0:
                oos_stats = summarize_edge(oos, seed=seed)
        edge_map.results.append(
            CellResult(
                cell=cell,
                is_stats=summarize_edge(returns, seed=seed),
                breakedge_bps=float(floor),
                oos_stats=oos_stats,
            )
        )
    return edge_map
