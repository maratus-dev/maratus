"""The rows behind a cell of a window over dates: the fact's rows on the days of the window, each once."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .drill import shown_t
from .errors import Conflict, QueryError
from .resolve import Inst, _show


def _c(name: str, table: str | None = None) -> exp.Column:
    """A column of the engine's own names (unquoted)."""
    return t.col(name, table, quoted=False)


@dataclass(frozen=True, slots=True)
class WindowRows:
    """The rows behind a cell of an instance over a window over dates."""
    fact: str
    columns: tuple[str, ...]
    targets: tuple[Inst, ...]
    names: tuple[str, ...]
    keep: tuple[bool, bool]
    cells: dict[str, Any]
    where: tuple[tuple[int, exp.Expr], ...]
    limit: int | None

    def rows(self, b: Any, groups: dict[Any, list[Inst]], trims: Any, ctes: list[exp.CTE]) -> exp.Expr:
        i = self.targets[0]
        fact, miss = b.missing(i)
        if miss:           # the answer is empty there: its rows would be the fact's, without the condition it cannot read
            raise Conflict(f"rows: {_show(i)} has no rows behind the cell: its fact {fact} has no link to {', '.join(miss)} (the answer is empty there, "
                           f"with a note)")
        keys = b.keys_t(i)
        js = [j for j, _ in keys]
        ids = {(b.fact(m).name, b.source_t(m, b.fact(m).table), tuple(b.keys_t(m)), tuple(b.conds_t(m)), b.per_t(m) if m.per else None, m.window, m.trim,
                b.span(m), b.makes_rows(m)) for m in self.targets}
        if len(ids) > 1:
            raise Conflict(f"rows: the measures {', '.join(map(_show, self.targets))} are read from different rows; ask for the rows of each")
        cal, other, cond, t_ = b.window_frame(i)
        empty = (span := b.span(i)) is not None and span[0] > b.window_cap(i)
        wcols = [t.alias(_date_lit(b.q.by[j], self.cells[b.q.by[j]]), f"k{j}", quoted=False) for j in cal]
        w = t.subquery(t.select(wcols), "w") if wcols else t.subquery(t.select([t.alias(t.lit(1), "__one", quoted=False)]), "w")
        if i.trim is not None:
            name = trims.names.get(i.trim)
            if name is None:
                raise Conflict(f"rows: the trim {i.trim[0]} of {self.targets[0].measure} is not built for a window over dates")
            if not any(c.alias == name for c in ctes):
                if i.trim[1].pool:
                    raise Conflict("rows: a trim or cap whose threshold pools both sides of a comparison in a window over dates is not built; "
                                   "ask for one side")
                b.drill_w = w
                try:
                    ctes.extend(b.outliers_t(name, i.trim[0], trims.ranks[i.trim]))
                finally:
                    b.drill_w = None
        source = b.source(i)
        own = "__date0" if "__date0" in b.names.get(source, ()) else "__date"
        unit_col = b.trim_key_t(i.trim[0]) if i.trim is not None else None
        unit = unit_col is not None and unit_col.name != "__entity"
        values: list[tuple[exp.Expr, str]] = [(_c("__entity"), "__entity"), (_c(own), "__day"), (_c("__anchor"), "__anchor")]
        if unit_col is not None and unit:
            values.append((unit_col, "__unit"))
        values += [(t.col(f"__d_{c}"), f"x{n}") for n, c in enumerate(self.columns)]
        values += [(shown_t(b, m), f"v{n}") for n, m in enumerate(self.targets)]
        r = b.window_rows(i, values, cal, other, cond, t_)
        inner: list[exp.Expr] = [
            *(t.alias(t.col(f"k{j}", "w", quoted=False), f"k{j}", quoted=False) for j in cal),
            *(t.alias(t.col(f"k{j}", "r", quoted=False), f"k{j}", quoted=False) for j, _ in other),
            t.alias(_c("__entity", "r"), "__entity", quoted=False),
            t.alias(_c("__day", "r"), "__day", quoted=False),
            t.alias(_c("__anchor", "r"), "__anchor", quoted=False),
            *([t.alias(_c("__unit", "r"), "__unit", quoted=False)] if unit else []),
            *(t.alias(t.col(f"x{n}", "r", quoted=False), f"x{n}", quoted=False) for n in range(len(self.columns))),
            *(t.alias(t.col(f"v{n}", "r", quoted=False), f"v{n}", quoted=False) for n in range(len(self.targets))),
        ]
        base = t.select(inner, r, joins=[t.join(w, how="CROSS")], where=t.lit(False) if empty else cond)
        where = [c for j, c in self.where if j in js]
        if i.trim is not None:
            name, rank = trims.names[i.trim], trims.ranks[i.trim]
            rjs = [j for j in b.kept(rank) if j in js]
            unit_name = "__unit" if unit else "__entity"
            on = t.compare(_c("__entity", "o"), "=", _c(unit_name, "x"))
            same = b.same_keys_t("o", "x", rjs, keyed=True)
            on = t.and_(same, on) if same is not None else on
            capped = b.m.modifiers[i.trim[0]].kind == "cap"
            carry: list[exp.Expr] = [
                *(t.alias(t.col(f"k{j}", "x", quoted=False), f"k{j}", quoted=False) for j in js),
                t.alias(_c("__entity", "x"), "__entity", quoted=False),
                t.alias(_c("__day", "x"), "__day", quoted=False),
                t.alias(_c("__anchor", "x"), "__anchor", quoted=False),
                *(t.alias(t.col(f"x{n}", "x", quoted=False), f"x{n}", quoted=False) for n in range(len(self.columns))),
                *(t.alias(t.times(t.col(f"v{n}", "x", quoted=False), t.func("coalesce", _c("__f", "o"), t.lit(1)))
                          if capped else t.col(f"v{n}", "x", quoted=False), f"v{n}", quoted=False) for n in range(len(self.targets))),
            ]
            src = t.subquery(t.select(carry, t.subquery(base, "x"), joins=[t.join(t.table(name, "o"), on, "LEFT")],
                                      where=None if capped else t.is_null(_c("__hit", "o"))), "r")
        else:
            src = t.subquery(base, "r")
        shown: list[exp.Expr] = [
            *([_c("__entity", "r")] if self.keep[0] else []),
            _c("__day", "r"),
            *([_c("__anchor", "r")] if self.keep[1] else []),
            *(t.col(f"x{n}", "r", quoted=False) for n in range(len(self.columns))),
            *(t.col(f"v{n}", "r", quoted=False) for n in range(len(self.targets))),
        ]
        out = [t.alias(c, n) for c, n in zip(shown, self.names)]
        order = [] if self.limit is None else [t.ordered(c) for c in
                                               [_c("__day", "r"), _c("__entity", "r"), *(t.col(f"v{n}", "r", quoted=False) for n in range(len(self.targets)))]]
        tree = t.select(out, src, where=t.and_(*where) if where else None, order_by=order,
                        limit=self.limit + 1 if self.limit is not None else None)
        return t.with_(tree, *b.mark_ctes_t(), *b.lookup_ctes_t(), *ctes)


def _date_lit(name: str, v: Any) -> exp.Expr:
    if v is None:
        return t.cast(exp.Null(), "DATE")
    if isinstance(v, dt.datetime):
        v = v.date()
    if isinstance(v, str):
        try:
            v = dt.date.fromisoformat(v)
        except ValueError as e:
            raise QueryError(f"rows: cell.{name} is a date, not {v!r}") from e
    if isinstance(v, dt.date):
        return t.lit(v)
    raise QueryError(f"rows: cell.{name} is a date, not {v!r}")
