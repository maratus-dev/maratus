"""The rows behind a cell of a state: the intervals in force in the cell, with the days each belongs to it."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .drill import shown_t
from .errors import Conflict
from .resolve import Inst, _show


def _c(name: str, table: str | None = None) -> exp.Column:
    """A column of the engine's own names (unquoted)."""
    return t.col(name, table, quoted=False)


@dataclass(frozen=True, slots=True)
class StateRows:
    """The rows behind a cell of a state: one row per interval and piece of the calendar, with its value in the cell
    and the days it holds in it."""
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
        if len({b.origin(m) for m in self.targets}) > 1:
            raise Conflict(f"rows: the measures {', '.join(map(_show, self.targets))} are read from different rows; ask for the rows of each")
        if len({m.trim for m in self.targets}) > 1:
            raise Conflict(f"rows: the measures {', '.join(map(_show, self.targets))} read rows cut by different trims; ask for the rows of each")
        if len({(tuple(b.keys_t(m)), tuple(b.conds_t(m)), m.per, m.window, b.span(m), b.makes_rows(m)) for m in self.targets}) > 1:
            raise Conflict(f"rows: the measures {', '.join(map(_show, self.targets))} are read from different rows; ask for the rows of each")
        for m in self.targets:
            x = b.m.measures[m.measure]
            if x.merge_overlaps is not None:
                raise Conflict(f"rows: {_show(m)} counts the time several rows of one {x.merge_overlaps} hold at once a single time: the rows' own times do "
                               f"not make its value, not built yet; ask for the rows of the same measure without union")
            if x.on == "each_day" and x.agg == "count_distinct":
                raise Conflict(f"rows: {_show(m)} counts distinct values once a day: its rows would be the intervals day by day, not built yet; "
                               f"ask for a state read on its days as a count or a sum")
            if b.reads_day(m) and x.on in ("each_day", "average"):
                raise Conflict(f"rows: {_show(m)} reads {{day}} on each day its rows hold: one row per interval is not its value, not built yet")
        found = [(s, ms) for s, ms in groups.items() if any(t in ms for t in self.targets)]
        if not found:
            fact, miss = b.missing(i)
            if miss:
                raise Conflict(f"rows: {_show(i)} has no rows behind the cell: its fact {fact} has no link to {', '.join(miss)} "
                               f"(the answer is empty there, with a note)")
            raise Conflict(f"rows: {_show(i)} has no rows behind the cell")
        st = b.origin(i)
        if not any(c.alias == st for c in ctes):
            raise Conflict(f"rows: the state of {_show(i)} is not read as intervals here; ask for its rows on a date (read: started or ended)")
        keys = b.keys_t(i)
        js = [j for j, _ in keys]
        days = t.func("greatest", t.lit(0), t.plus(b.d.days_t(_c("__b"), _c("__a")), t.lit(1)))
        trim = i.trim
        unit_col = b.trim_key_t(trim[0]) if trim is not None else None
        unit = unit_col is not None and unit_col.name != "__entity"
        cols: list[exp.Expr] = [
            t.alias(_c("__entity"), "__entity", quoted=False),
            t.alias(_c("__d0"), "__day", quoted=False),
            t.alias(_c("__anchor"), "__anchor", quoted=False),
            t.alias(days, "__days", quoted=False),
            *([t.alias(unit_col, "__unit", quoted=False)] if unit_col is not None and unit else []),
            *(t.alias(e, f"k{j}", quoted=False) for j, e in keys),
            *(t.alias(t.col(f"__d_{c}"), f"x{n}", quoted=False) for n, c in enumerate(self.columns)),
            *(t.alias(shown_t(b, m), f"v{n}", quoted=False) for n, m in enumerate(self.targets)),
        ]
        own = b.conds_t(i)
        inner = t.select(cols, t.table(st), where=t.and_(*own) if own else None)
        where = [c for j, c in self.where if j in js]
        if trim is not None:
            name, rank = trims.names[trim], trims.ranks[trim]
            if not any(c.alias == name for c in ctes):
                ctes.extend(b.outliers_t(name, trim[0], rank))
            rjs = [j for j in b.kept(rank) if j in js]
            on = t.compare(_c("__entity", "o"), "=", _c("__unit" if unit else "__entity", "x"))
            same = b.same_keys_t("o", "x", rjs, keyed=True)
            on = t.and_(same, on) if same is not None else on
            capped = b.m.modifiers[trim[0]].kind == "cap"
            carry: list[exp.Expr] = [
                *(t.alias(t.col(f"k{j}", "x", quoted=False), f"k{j}", quoted=False) for j in js),
                t.alias(_c("__entity", "x"), "__entity", quoted=False),
                t.alias(_c("__day", "x"), "__day", quoted=False),
                t.alias(_c("__anchor", "x"), "__anchor", quoted=False),
                t.alias(_c("__days", "x"), "__days", quoted=False),
                *(t.alias(t.col(f"x{n}", "x", quoted=False), f"x{n}", quoted=False) for n in range(len(self.columns))),
                *(t.alias(t.times(t.col(f"v{n}", "x", quoted=False), t.func("coalesce", _c("__f", "o"), t.lit(1)))
                          if capped else t.col(f"v{n}", "x", quoted=False), f"v{n}", quoted=False) for n in range(len(self.targets))),
            ]
            src = t.subquery(t.select(carry, t.subquery(inner, "x"), joins=[t.join(t.table(name, "o"), on, "LEFT")],
                                      where=None if capped else t.is_null(_c("__hit", "o"))), "r")
        else:
            src = t.subquery(inner, "r")
        shown: list[exp.Expr] = [
            *([_c("__entity", "r")] if self.keep[0] else []),
            _c("__day", "r"),
            *([_c("__anchor", "r")] if self.keep[1] else []),
            _c("__days", "r"),
            *(t.col(f"x{n}", "r", quoted=False) for n in range(len(self.columns))),
            *(t.col(f"v{n}", "r", quoted=False) for n in range(len(self.targets))),
        ]
        out = [t.alias(c, n) for c, n in zip(shown, self.names)]
        order = [] if self.limit is None else [t.ordered(c) for c in
                                               [_c("__day", "r"), _c("__entity", "r"),
                                                *(t.col(f"v{n}", "r", quoted=False) for n in range(len(self.targets))), _c("__days", "r")]]
        tree = t.select(out, src, where=t.and_(*where) if where else None, order_by=order,
                        limit=self.limit + 1 if self.limit is not None else None)
        return t.with_(tree, *b.mark_ctes_t(), *b.lookup_ctes_t(), *ctes)
