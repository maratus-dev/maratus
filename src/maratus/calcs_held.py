"""What the forecasts and backtests of a statement add beside their windows (docs/design/forecasts.md): the columns of the
steps after the windows over the answer's rows (`wb`, `wc`), and what a forecast chose, shown in columns of its own."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from sqlglot import exp

from . import sqltree as t
from .calcs_season import Found

What = Literal["method", "alpha", "beta", "gamma", "phi", "season"]


@dataclass(frozen=True, slots=True)
class Pick:
    """What a forecast chose for each series: `what` the end of its column's name (`<measure>__<what>`), its value as a tree."""
    what: What
    value: exp.Expr


class Held(list[exp.Expr]):
    """The columns of the step after the windows over the answer's rows (`wb`), as trees `expr AS name`: each backtest's
    estimates of the periods it holds out, each candidate's estimates of forecast(x, n, auto); `later` those of the step
    after it (`wc`: each candidate's error, windows over `wb`), `picks` what each forecast(x, n, auto) chose (calcs_auto.py) and
    the seasons found; `seasons` those looked for before the windows (`wm`, calcs_season.py)."""
    __slots__ = ("later", "picks", "seasons")

    def __init__(self) -> None:
        super().__init__()
        self.later: list[exp.Expr] = []
        self.picks: list[Pick] = []
        self.seasons: list[Found] = []


def held_ctes_t(backs: Held, columns: Sequence[str], source: str) -> tuple[list[exp.CTE], str]:
    """wb: the rows of `source` (its `columns` as the builder names them) with each backtest's estimates of the periods
    it holds out; wc after it when `backs.later` has columns. The CTEs, and the name of the last."""
    ctes = [t.cte("wb", t.select([*(t.aliased(t.column(c, source), c) for c in columns), *backs], t.table(source)))]
    if not backs.later:
        return ctes, "wb"
    have = [*columns, *(b.alias for b in backs if isinstance(b, exp.Alias))]
    return [*ctes, t.cte("wc", t.select([*(t.aliased(t.column(c, "wb"), c) for c in have), *backs.later], t.table("wb")))], "wc"
