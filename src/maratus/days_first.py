"""Rows added up by their day before a month is made of it, for DuckDB (docs/design/fewer-passes.md).

A part of a statement groups the rows of a fact by keys, and a key by month is `date_trunc('month', day)` of each row: 26 million times for thirty months,
each a call that takes the date apart. A day is a small number DuckDB groups by at once, and there are few of them. So:

- where every key of a part is made of one day of the row, its rows are added up by that day first, and the keys are made of the days: `sum` of the
  counts and the sums, `min` of the smallest. Other aggregates (a distinct count, a median) do not add up by days, and their part stays;
- where the day itself is among the keys (the rows a window over dates reads), the other keys made of it are made after the grouping: they tell
  nothing apart that the day does not.

A part with another key, a country, is left: by day it may have as many groups as rows. The values are the same but for the last bit of a sum of
floating numbers, which depends on the order they are added in as it is."""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from sqlglot import exp

from . import sqltree as t
from .savings import saves

DAYS = ("__date", "__date0")          # the columns of the day of a fact's row, as the builder names them: moved by a shift, and its own before that
DAY = "__of_day"
READS = {"expressions", "from_", "joins", "where", "group"}
INNER = {"expressions", "from_", "joins", "where"}


@dataclass(slots=True)
class _Part:
    """A SELECT that groups the rows of a query beside it: `SELECT r.k0 AS k0, count(r.v) AS c FROM (SELECT ... AS k0, ... AS v FROM f ...) AS r GROUP BY r.k0`."""
    node: exp.Select
    rows: exp.Select
    alias: str
    columns: dict[str, exp.Expr]           # of the rows, by name

    def grouped(self) -> list[str] | None:
        """The names of the columns it groups by; None when it groups by anything else."""
        group = self.node.args["group"]
        names = [x.name for x in group.expressions if self.reads(x)]
        return names if names and len(names) == len(group.expressions) and all(not v for k, v in group.args.items() if k != "expressions") else None

    def reads(self, x: exp.Expr | None) -> bool:
        """Whether x is a column of the rows."""
        return isinstance(x, exp.Column) and x.table == self.alias and x.name in self.columns


def days_first(tree: exp.Expr) -> exp.Expr:
    """The statement with the rows of each part that can be added up by their day first; the tree is changed in place."""
    moved: dict[str, exp.Expr | None] | None = None
    if not saves("days_first"):
        return tree
    for part in list(_parts(tree)):
        _whole_days(part)
        if (keys := part.grouped()) is None:
            continue
        made = {k: day for k in keys if (day := _day_of(part.columns[k])) is not None}
        if len(set(made.values())) != 1 or all(isinstance(part.columns[k], exp.Column) for k in made):
            continue
        day = next(iter(made.values()))
        plain = next((k for k in made if isinstance(part.columns[k], exp.Column)), None)
        if plain is not None:
            _after(part, plain, [k for k in made if k != plain])
        elif len(made) == len(keys):
            moved = _moved(tree) if moved is None else moved
            _twice(part, day, keys, moved)
    return tree


def _whole_days(part: _Part) -> None:
    """The day of a day is the day: `CAST(date_trunc('day', __date) AS DATE)` of a column of dates, a key by day, is the column."""
    for e in part.rows.expressions:
        x = e.unalias()
        if isinstance(x, exp.Cast) and x.is_type("DATE") and isinstance(x.this, (exp.DateTrunc, exp.TimestampTrunc)) and x.this.text("unit").upper() == "DAY" and _day_of(x.this.this) and isinstance(x.this.this, exp.Column):
            e.set("this", x.this.this.copy())
            part.columns[e.alias_or_name] = e.this


def _parts(tree: exp.Expr) -> Iterator[_Part]:
    for s in tree.find_all(exp.Select):
        if s.args.get("group") is None or any(v for k, v in s.args.items() if k not in READS):
            continue
        source = s.args["from_"].this if s.args.get("from_") is not None else None
        if not isinstance(source, exp.Subquery) or not isinstance(rows := source.this, exp.Select) or any(v for k, v in rows.args.items() if k not in INNER):
            continue
        columns = {e.alias_or_name: e.unalias() for e in rows.expressions}
        if len(columns) == len(rows.expressions) and "" not in columns and "*" not in columns:
            yield _Part(s, rows, source.alias, columns)


def _day_of(x: exp.Expr) -> str | None:
    """The day of the row that x is made of, and of nothing else."""
    if x.find(exp.Query, exp.AggFunc, exp.Window, exp.Anonymous, t.Text) is not None:
        return None
    names = {c.name if not c.table else "" for c in x.find_all(exp.Column)}
    return next(iter(names)) if len(names) == 1 and names <= set(DAYS) else None


def _after(part: _Part, day: str, made: list[str]) -> None:
    """The keys `made` of the day, itself the key `day`, made after the grouping."""
    if any(c.name in made and not isinstance(c.parent, (exp.Alias, exp.Group)) for e in (*part.node.expressions, *(part.node.args.get("joins") or []), part.node.args.get("where"))
           if e is not None for c in e.find_all(exp.Column) if c.table == part.alias):
        return
    group = part.node.args["group"]
    group.set("expressions", [x for x in group.expressions if x.name not in made])
    for e in part.node.expressions:
        if isinstance(e, exp.Alias) and part.reads(e.this) and e.this.name in made:
            e.set("this", _on(part.columns[e.this.name], t.column(day, part.alias)))
    part.rows.set("expressions", [e for e in part.rows.expressions if e.alias_or_name not in made])


def _twice(part: _Part, day: str, keys: list[str], moved: dict[str, exp.Expr | None]) -> None:
    """The part over its rows added up by `day`; left where an aggregate of it does not add up."""
    if part.node.args.get("joins") or part.node.args.get("where"):
        return
    sums: list[exp.Alias] = []
    out: list[exp.Expr] = []
    own = moved.get(part.rows.args["from_"].this.name) if day == "__date" and part.rows.args.get("from_") is not None else None
    read = t.column(DAY, part.alias)
    at = read if own is None else _on(own, read)            # the rows of a shift: their own day is there, moved once for each day
    for e in part.node.expressions:
        if not isinstance(e, exp.Alias):
            return
        if part.reads(e.this) and e.this.name in keys:
            out.append(t.alias(_on(part.columns[e.this.name], at), e.alias, quoted=e.args["alias"].quoted))
            continue
        if (whole := _added(part, e.this, f"__s{len(sums)}")) is None:
            return
        sums.append(whole[0])
        out.append(t.alias(whole[1], e.alias, quoted=e.args["alias"].quoted))
    column = t.column("__date0" if own is not None else day)
    part.rows.set("expressions", [t.aliased(column, DAY), *sums])
    part.rows.set("group", exp.Group(expressions=[column.copy()]))
    part.node.set("expressions", out)
    part.node.set("group", exp.Group(expressions=[_on(part.columns[k], at) for k in keys]))


def _added(part: _Part, x: exp.Expr, name: str) -> tuple[exp.Alias, exp.Expr] | None:
    """The aggregate x by day, as the column `name`, and x again over the days; None for one that does not add up."""
    def of(value: exp.Expr) -> exp.Alias:
        return t.aliased(value, name)
    again = t.column(name, part.alias)
    match x:
        case exp.Count() if not x.args.get("expressions"):
            what = x.this
            if isinstance(what, exp.Star):
                return of(x.copy()), t.cast(t.agg("sum", again), "BIGINT")
            return (of(exp.Count(this=part.columns[what.name].copy(), big_int=x.args.get("big_int"))), t.cast(t.agg("sum", again), "BIGINT")) if part.reads(what) else None
        case exp.Sum() | exp.Min() | exp.Max() if part.reads(x.this) and not x.args.get("expressions"):
            return of(type(x)(this=part.columns[x.this.name].copy())), type(x)(this=again)
        case _:
            return None


def _on(x: exp.Expr, day: exp.Expr) -> exp.Expr:
    """x of the day `day`."""
    if isinstance(x, exp.Column):
        return day.copy()
    out = x.copy()
    for c in list(out.find_all(exp.Column)):
        c.replace(day.copy())
    return out


def _moved(tree: exp.Expr) -> dict[str, exp.Expr | None]:
    """By the name of a CTE of rows moved by a shift: its `__date` as made of the rows' own day, `__date0`; None where CTEs of one name differ."""
    out: dict[str, exp.Expr | None] = {}
    for c in tree.find_all(exp.CTE):
        if "_shift_" not in c.alias or not isinstance(c.this, exp.Select):
            continue
        by = {e.alias_or_name: e.unalias() for e in c.this.expressions}
        x = by.get("__date") if "__date0" in by else None
        out[c.alias] = x if x is not None and _day_of(x) == "__date" and out.get(c.alias, x) == x else None
    return out
