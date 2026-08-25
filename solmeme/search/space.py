"""Parameter space definition and grid topology.

The topology matters as much as the values. A parameter setting that works
while every neighbouring setting fails is almost always a fitted artefact: real
edges are smooth in their parameters, because the market mechanism producing
them does not know where you drew your thresholds. So the space needs to know
which cells are adjacent, not just which cells exist.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from itertools import product
from typing import Any

# A cell is an immutable (name, value) tuple set so it can be a dict key.
Cell = tuple[tuple[str, Any], ...]


@dataclass(frozen=True)
class ParamSpace:
    """An ordered grid of parameter settings.

    Values within each dimension must be listed in a meaningful order --
    adjacency is defined by neighbouring indices, so shuffling a dimension
    destroys the plateau logic.
    """

    dims: dict[str, tuple]

    def __post_init__(self) -> None:
        if not self.dims:
            raise ValueError("ParamSpace needs at least one dimension")
        for name, values in self.dims.items():
            if len(values) == 0:
                raise ValueError(f"dimension {name!r} is empty")
            if len(set(values)) != len(values):
                raise ValueError(f"dimension {name!r} has duplicate values")

    @property
    def size(self) -> int:
        n = 1
        for values in self.dims.values():
            n *= len(values)
        return n

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self.dims)

    def cells(self) -> Iterator[Cell]:
        """Every combination, in a stable order."""
        names = self.names
        for combo in product(*(self.dims[n] for n in names)):
            yield tuple(zip(names, combo, strict=True))

    def to_dict(self, cell: Cell) -> dict[str, Any]:
        return dict(cell)

    def index_of(self, cell: Cell) -> tuple[int, ...]:
        """Grid coordinates of a cell."""
        return tuple(self.dims[name].index(value) for name, value in cell)

    def from_index(self, index: tuple[int, ...]) -> Cell:
        return tuple(
            (name, self.dims[name][i]) for name, i in zip(self.names, index, strict=True)
        )

    def neighbors(self, cell: Cell) -> list[Cell]:
        """Cells one step away along exactly one dimension.

        This is a von Neumann neighbourhood on the grid: it deliberately
        excludes diagonal moves, so a "plateau" means robustness to changing
        any single parameter, which is the property worth having.
        """
        idx = self.index_of(cell)
        out: list[Cell] = []
        for axis, name in enumerate(self.names):
            for step in (-1, 1):
                j = idx[axis] + step
                if 0 <= j < len(self.dims[name]):
                    neighbor_idx = list(idx)
                    neighbor_idx[axis] = j
                    out.append(self.from_index(tuple(neighbor_idx)))
        return out

    def subspace(self, **fixed: Any) -> ParamSpace:
        """Pin some dimensions to single values, for slicing a result map."""
        new_dims = dict(self.dims)
        for name, value in fixed.items():
            if name not in new_dims:
                raise KeyError(f"unknown dimension {name!r}")
            if value not in new_dims[name]:
                raise ValueError(f"{value!r} not in dimension {name!r}")
            new_dims[name] = (value,)
        return ParamSpace(new_dims)


def default_memecoin_space() -> ParamSpace:
    """A starting grid for Solana memecoin entries.

    Chosen so that every dimension is something you can actually observe
    before entering -- no dimension here requires knowing the future. The
    ranges are deliberately wide; the search narrows them, not the author.
    """
    return ParamSpace(
        {
            # Minimum pool liquidity at entry, USD. Directly trades off cost
            # floor against opportunity count.
            "min_liquidity_usd": (5_000, 25_000, 50_000, 100_000, 250_000),
            # Minutes since the pool was created. Excludes the launch scrum.
            "min_age_minutes": (0, 5, 30, 120, 720),
            # Maximum share of supply held by the top 10 wallets.
            "max_top10_share": (0.20, 0.35, 0.50, 0.75, 1.00),
            # Require the LP to be burned or locked.
            "require_lp_locked": (False, True),
            # Minimum number of distinct holders.
            "min_holders": (50, 200, 500, 1_000),
            # Take-profit multiple on entry price.
            "take_profit_x": (1.5, 2.0, 3.0, 5.0, 10.0),
            # Stop-loss as a fraction below entry.
            "stop_loss_pct": (0.20, 0.35, 0.50, 0.70),
            # Hard time exit, minutes.
            "max_hold_minutes": (15, 60, 240, 1_440),
        }
    )
