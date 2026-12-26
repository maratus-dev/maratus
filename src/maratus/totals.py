"""The rows of a request that are not its breakdown's: the totals and subtotal rows' order, groups sorted by their
subtotals, `limit` with subtotals, total rows from the scan of the rows (GROUPING SETS), whether small groups are merged
(min_group)."""
from __future__ import annotations

from collections.abc import Callable
from functools import partial

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .calc_words import CalcCall
from .dialect import DuckDB
from .formula import parse_formula
from .model import (
    Model,
    refs_under,
)
from .request import ESTIMATE, FORECAST, OTHER, SUBTOTAL, TOTAL, Query, interval_columns, key_of, subtotal_flags, subtotal_sets
from .resolve import Inst
from .sqltree import Piece

# Aggregates that GROUPING SETS computes for every level of the total rows in the one scan of the rows, faster than a
# statement per level (bench/totals.py); a distinct count is not reliably faster that way.
ONE_SCAN = frozenset({"sum", "count", "min", "max", "avg"})


MERGED_KINDS = frozenset({"dimension", "stage"})       # the keys a merge of groups empties


class NotOneScan(Exception):
    """The total rows of the request cannot come from the scan of its rows: each level is a statement of its own."""


def _one_scan(b: _Builder, members: list[Inst]) -> bool:
    """Whether the total rows can be the same scan grouped by fewer keys (GROUPING SETS): every measure a plain aggregate
    of rows (no life window, window, shift, trim, nesting, state, funnel, rollup, @total or @ignore), the keys dimensions
    of the rows or dates, none behind a bridge (a row met once per value, counted once in a total)."""
    model = b.m
    def plain(i: Inst) -> bool:
        x = model.measures[i.measure]
        return (x.agg in ONE_SCAN and not (i.life or i.window or i.shift or i.trim or i.per or i.whole or i.keep or i.ignore)
                and not b.version_keys(i) and not b.fact(i).stored_totals and not b.fact(i).needs_one and not b.state(i) and b.funnel_of(i) is None and i not in b.rolled and not b.bridged_keys(i))
    return all(k.kind in ("dimension", "date", "clock") for k in b.by) and all(plain(i) for i in members)


def _levels(q: Query) -> list[tuple[int, ...]]:
    """The total rows of a request as the positions of the keys of `by` they keep: each subtotal's, then () for the totals row."""
    return [tuple(q.by.index(k) for k in s) for s in subtotal_sets(q)] + ([()] if q.totals else [])


def _marks(q: Query) -> list[tuple[str, tuple[int, ...]]]:
    """The flags of the total rows, each with the keys whose grouping() is 1 where it is true: a subtotal's flag its key's;
    the totals row's the first key's along `by`, every key's over subsets (a cube adds up the first key in other rows too)."""
    return ([(f, (q.by.index(f[len(SUBTOTAL):]),)) for f in subtotal_flags(q.by, q.subtotals, q.sets)]
            + ([(TOTAL, tuple(range(len(q.by))) if q.sets else (0,))] if q.totals else []))


def mark_t(keys: tuple[int, ...]) -> exp.Expr:
    """A flag of total rows from the marks t<j> of the keys (grouping(), 1 where a key is added up): true where all are 1."""
    if len(keys) == 1:
        return t.cast(t.col(f"t{keys[0]}", quoted=False), "BOOLEAN")
    added: exp.Expr = t.col(f"t{keys[0]}", quoted=False)
    for j in keys[1:]:
        added = t.plus(added, t.col(f"t{j}", quoted=False))
    return t.cast(t.compare(added, "=", t.lit(len(keys))), "BOOLEAN")


def _total_order(q: Query, merge: bool) -> list[exp.Ordered]:
    """The order of an answer with total rows. With the totals row only: after the others. With subtotals, as a pivot
    table shows them: the rows of each value of a subtotal's dimension, then its subtotal; `sort` orders the rows within
    the deepest subtotal (a key of `by` before it: that key's direction), and with `sort_groups` the groups of each
    subtotal too, by their subtotal's values of its measures (the columns __g..., `_answer` adds them); the totals row
    last."""
    if q.sets:
        return _cube_order(q, merge)
    if not q.subtotals:
        return [t.ordered(t.col(TOTAL)), *_order(q, merge)]
    flags = subtotal_flags(q.by, q.subtotals)
    def rolled(j: int) -> str | None:
        return SUBTOTAL + q.by[j] if SUBTOTAL + q.by[j] in flags else TOTAL if q.totals else None

    def key(j: int) -> exp.Ordered:
        return _key(q, j)
    last = q.by.index(q.subtotals[-1])
    out = []
    for j in range(last + 1):
        grouped = _group_sorted(q) if q.sort_groups and q.by[j] in q.subtotals else []
        group = [t.ordered(t.col(_group_column(j, k), quoted=False), way == "desc") for k, (_, way) in enumerate(grouped)]
        out += [t.ordered(t.col(g)) for g in [rolled(j)] if g] + ([t.ordered(t.col(OTHER))] if merge and j == 0 else []) + group + [key(j)]
    out.append(t.ordered(t.col(SUBTOTAL + q.by[last + 1])))              # a subtotal after the rows it adds up
    out += _sorted(q, q.by[:last + 1])
    return out + [key(j) for j in range(last + 1, len(q.by)) if q.by[j] not in dict(q.sort or ())]


def _cube_order(q: Query, merge: bool) -> list[exp.Ordered]:
    """The order of an answer with subtotals over subsets of `by` (a cube), as a pivot table: key by key along `by`, the
    rows with a value of the key, then those that add it up (a subtotal after the rows it adds up); `sort` orders the rows
    of the last key within the others (a key of `by`: that key's direction); the totals row last. So the rows of a
    country, its subtotal, the next country, ..., then the rows that add up every country (the totals by columns), and
    the totals row."""
    flags = subtotal_flags(q.by, (), q.sets)

    def rolled(j: int) -> list[exp.Ordered]:
        flag = SUBTOTAL + q.by[j] if SUBTOTAL + q.by[j] in flags else TOTAL if q.totals else None
        return [t.ordered(t.col(flag))] if flag else []

    def key(j: int) -> exp.Ordered:
        return _key(q, j)
    last = len(q.by) - 1
    out = []
    for j in range(last):
        out += [*rolled(j), *([t.ordered(t.col(OTHER))] if merge and j == 0 else []), key(j)]
    out += rolled(last)
    out += _sorted(q, q.by[:last])
    return out + ([key(last)] if q.by[last] not in dict(q.sort or ()) else [])


def _key(q: Query, j: int) -> exp.Ordered:
    """A key of `by` in its place of the hierarchy: in the direction `sort` gives it, else ascending."""
    return t.ordered(t.col(q.by[j]), dict(q.sort or ()).get(q.by[j]) == "desc")


def _sorted(q: Query, placed: tuple[str, ...] = ()) -> list[exp.Ordered]:
    """The columns of `sort` in their order, but the ones already placed."""
    return [t.ordered(t.col(c), way == "desc") for c, way in q.sort or () if c not in placed]


def _group_sorted(q: Query) -> list[tuple[str, str]]:
    """With `sort_groups`: the measures of `sort`, which order the groups (a key of `by` keeps its place in the hierarchy)."""
    return [(c, way) for c, way in q.sort or () if c in q.measures]


def _group_column(j: int, k: int) -> str:
    """The column of the subtotal's value of level j for the k-th measure of `sort`."""
    return f"__g{j}_{k}" if k else f"__g{j}"


def _group_of(q: Query, merge: bool, j: int) -> list[exp.Expr]:
    """The columns that tell the rows of a group of level j apart: its keys, and whether it is the merged one."""
    return [t.col(c) for c in [*([OTHER] if merge else []), *q.by[:j + 1]]]


def group_sorts(q: Query, merge: bool) -> list[exp.Expr]:
    """With `sort_groups`, the columns __g... of each subtotal's level: the values of its subtotal row of the measures of
    `sort` in each row of its group, which the order of the answer sorts the groups by (_total_order); the probe of filter
    values (probe.py) adds them as the answer does."""
    return [t.alias(t.window(t.func("max", t.case([(_level(q, j), t.col(c))])), partition=_group_of(q, merge, j)), _group_column(j, k), quoted=False)
            for j in (q.by.index(s) for s in q.subtotals) for k, (c, _) in enumerate(_group_sorted(q))]


def _answer(q: Query, merge: bool, rows: Piece, forecast: bool = False, uncut: bool = False, chosen: tuple[str, ...] = (),
            estimate: bool = False) -> exp.Select:
    """The answer with total rows (`rows`: the rows of the breakdown and the total rows stacked) in its order. With
    subtotals, `sort_groups` orders the groups of each subtotal by their subtotal's value (a window over the group), and
    `limit` keeps the first rows of the breakdown in that order (Looker: sorted, then cut): a subtotal row is kept with
    the group it adds up while one of the group's rows is (it still adds up the rows past the limit, as the totals row
    does), and the totals row always. `uncut`: without subtotals too, the rows of the breakdown are not cut by `limit`
    yet (a rank among the rows of every level is ranked before the cut): the first of them are kept here. `estimate`: the
    answer has the column is_estimate (a projection) after the flag is_other."""
    def order() -> list[exp.Ordered]:                       # a node stands in one place of a tree: written anew for each
        return _total_order(q, merge)
    if not (q.subtotals or q.sets) and q.limit and uncut:
        columns = [*q.by, *q.measures, *interval_columns(q), *chosen, *([FORECAST] if forecast else []), *([OTHER] if merge else []), *([ESTIMATE] if estimate else []),
                   *([TOTAL] if q.totals else [])]
        numbered = t.select([t.star("u"), t.alias(t.window(t.func("row_number"), order=order()), "__n", quoted=False)], t.subquery(rows, "u"))  # the totals row is the last one
        return t.select([t.alias(t.col(c, "s"), c) for c in columns], t.subquery(numbered, "s"),
                        where=t.or_(t.col(TOTAL, "s"), t.compare(t.col("__n", "s", quoted=False), "<=", t.lit(q.limit))), order_by=order())
    if not (q.subtotals or q.sets) or not (q.limit or q.sort_groups):
        return t.select([t.star()], t.subquery(rows, "u"), order_by=order())
    if q.sort_groups:
        sql = t.select([t.star("u"), *group_sorts(q, merge)], t.subquery(rows, "u"))
    else:
        sql = t.select([t.star()], t.subquery(rows, "u"))
    where = None
    if q.limit:
        def body() -> exp.Expr:                             # along `by`, every total row adds up the last dimension of `by`
            if q.sets:
                return t.not_(t.paren(t.or_(*(t.col(f) for f in (*subtotal_flags(q.by, (), q.sets), *([TOTAL] if q.totals else []))))))
            return t.not_(t.col(SUBTOTAL + q.by[-1]))
        def n() -> exp.Expr:
            return t.col("__n", quoted=False)
        counted = t.window(t.func("sum", t.case([(body(), t.lit(1))], t.lit(0))), order=order(), frame="running")
        sql = t.select([t.star("s"), t.alias(counted, "__n", quoted=False)], t.subquery(sql, "s"))
        groups = _groups(q, merge)
        firsts = [t.alias(t.window(t.func("min", t.case([(body(), n())])), partition=keys()), f"__f{j}", quoted=False) for j, _, keys in groups]
        sql = t.select([t.star("s"), *firsts], t.subquery(sql, "s"))
        # a group without rows of its own (`having` left them all out) is kept where its next row would be
        kept = [(level(), t.compare(t.func("coalesce", t.col(f"__f{j}", quoted=False), t.plus(n(), t.lit(1))), "<=", t.lit(q.limit)))
                for j, level, _ in groups]
        where = t.case([(body(), t.compare(n(), "<=", t.lit(q.limit))), *kept], t.lit(True))
    columns = [*q.by, *q.measures, *interval_columns(q), *chosen, *([FORECAST] if forecast else []), *([OTHER] if merge else []), *([ESTIMATE] if estimate else []),
               *subtotal_flags(q.by, q.subtotals, q.sets), *([TOTAL] if q.totals else [])]
    return t.select([t.alias(t.col(c, "s"), c) for c in columns], t.subquery(sql, "s"), where=where, order_by=order())


def _groups(q: Query, merge: bool) -> list[tuple[int, Callable[[], exp.Expr], Callable[[], list[exp.Expr]]]]:
    """Each level of subtotal rows (the totals row aside) as (its number, whether a row is of the level, the columns that
    tell its groups apart: the keys it keeps), each written anew where it is used (a node stands in one place of a tree).
    Along `by` a level's number is its last key's position."""
    if not q.sets:
        return [(j, partial(_level, q, j), partial(_group_of, q, merge, j)) for j in (q.by.index(s) for s in q.subtotals)]
    return [(n, partial(_set_level, q, s), partial(_set_group, merge, s)) for n, s in enumerate(q.sets)]


def _set_level(q: Query, kept: tuple[str, ...]) -> exp.Expr:
    """The row is a subtotal row of the subset `kept` of a cube: the keys it leaves out added up, the ones it keeps not."""
    flags = subtotal_flags(q.by, (), q.sets)
    return t.paren(t.and_(*(t.col(SUBTOTAL + k) if k not in kept else t.not_(t.col(SUBTOTAL + k)) for k in q.by if SUBTOTAL + k in flags),
                          *([t.not_(t.col(TOTAL))] if q.totals else [])))


def _set_group(merge: bool, kept: tuple[str, ...]) -> list[exp.Expr]:
    """The columns that tell the groups of a cube's subset apart: its keys, and whether it is the merged one."""
    return [t.col(c) for c in [*([OTHER] if merge else []), *kept]]


def _ranked_levels(q: Query, merge: bool, rows: Piece, ranks: dict[str, CalcCall], dialect: DuckDB, forecast: bool = False,
                   chosen: tuple[str, ...] = ()) -> exp.Select:
    """The rows of every level stacked (`rows`), with each rank(x, ..., all_levels) ranked among all of them at once, as
    SQL's rank over a GROUP BY ROLLUP: within the values of the keys it names, a row where a key is added up
    ranking with the others where it is added up, not with those where it is empty (SQL's GROUPING() in the PARTITION
    BY); each column holds the value it ranks by until here. `having` on such a
    rank keeps or drops rows of every level, since it is computed among them."""
    flags = (*subtotal_flags(q.by, q.subtotals, q.sets), *([TOTAL] if q.totals else []))

    def within_key(k: str) -> list[exp.Expr]:              # the key's value, and whether the row adds the key up
        added = SUBTOTAL + k if SUBTOTAL + k in flags else TOTAL if q.totals else None
        return [t.col(k, "r"), *([t.col(added, "r")] if added else [])]

    def column(c: str) -> exp.Expr:
        if c not in ranks:
            return t.alias(t.col(c, "r"), c)
        keys = [*(e for k in dict.fromkeys(ranks[c].within or ()) for e in within_key(k)), *([t.col(OTHER, "r")] if merge else [])]
        rank = t.window(t.func("rank"), partition=keys, order=[t.ordered(t.col(c, "r"), desc=True)])
        ranked = [t.not_(t.is_null(t.col(c, "r"))), *([t.not_(t.col(OTHER, "r"))] if merge else [])]      # the merged row has no rank, as in any other
        return t.alias(t.case([(t.and_(*ranked), rank)]), c)
    columns = [*q.by, *q.measures, *interval_columns(q), *chosen, *([FORECAST] if forecast else []), *([OTHER] if merge else []),
               *subtotal_flags(q.by, q.subtotals, q.sets), *([TOTAL] if q.totals else [])]
    sql = t.select([column(c) for c in columns], t.subquery(rows, "r"))
    kept = [a.sql_t(t.col(m, "l"), dialect) for m, a in q.having if m in ranks]
    return t.select([t.star()], t.subquery(sql, "l"), where=t.and_(*(t.paren(k) for k in kept))) if kept else sql


def _level(q: Query, j: int) -> exp.Expr:
    """The row is a subtotal row of level j, the keys up to by[j] kept and the ones after it added up."""
    above = SUBTOTAL + q.by[j]
    stop = t.col(above) if above in subtotal_flags(q.by, q.subtotals) else t.col(TOTAL) if q.totals else t.lit(False)
    return t.paren(t.and_(t.col(SUBTOTAL + q.by[j + 1]), t.not_(stop)))


def _merges(model: Model, q: Query) -> bool:
    """Are groups of this request merged into one row: the rows shown (`totals: shown`), those `others` does not keep, or the small ones (the model's min_group)? The latter only when the request reads a
    fact the condition's measures are on, as Snowflake applies an aggregation policy to the queries that read its table:
    `sellers >= 30` merges the rows of a request on sales, not those of reviews by month."""
    if q.of_shown:
        return True
    if q.kept is not None:
        return bool(_merged_keys(model, q))
    return small_groups(model, q)


def small_groups(model: Model, q: Query) -> bool:
    """Whether the request reads the condition of the model's min_group, to merge the groups that fail it."""
    return bool(model.min_group and q.min_group and _merged_keys(model, q)) and bool(_facts_read(model, str(model.min_group)) & _facts_read(model, *q.measures, *(m for m, _ in q.having)))


def _merged_keys(model: Model, q: Query) -> list[int]:
    """The positions of `by` whose values a merge of small groups empties: a dimension or a stage. A calendar key, a
    cohort key, a step of life or an axis is never merged (Tableau's, Looker's and Power BI's "Other" is a member of a
    category, the time axis stays): `by: [month, country]` merges the small countries of each month."""
    return [j for j, n in enumerate(q.by) if key_of(model, n).kind in MERGED_KINDS]


def _facts_read(model: Model, *texts: str) -> set[str]:
    """The facts the base measures under these formulas or references are on (formulas, guards, nested measures and
    the measures trims rank by followed down)."""
    names = frozenset(model.measures)
    out: set[str] = set()
    for text in texts:
        for r in parse_formula(text, names).refs:
            out.update(str(x.fact) for n, _ in refs_under(model, r.name, tuple(r.mods)) if (x := model.measures[n]).base)
    return out


def _order(q: Query, other: bool = False) -> list[exp.Ordered]:
    return (([t.ordered(t.col(OTHER))] if other else []) + _sorted(q)
            + [t.ordered(t.col(n)) for n in q.by if n not in dict(q.sort or ())])
