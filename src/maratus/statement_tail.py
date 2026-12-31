"""The statement's tail, called by statement.py in this order: the periods a fill adds, windows over the answer's rows (running, forecast,
payback ...), a part's value in the answer's row, and the rows kept, ordered and limited. Everything here is written as trees (sqltree.py)."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .builder import ADDITIVE_EMPTY, _Builder
from .builder.refitted import REPLICATE, RowsAgain
from .calcs import _windows
from .calcs_along import NAMED
from .calcs_anomaly import Medians, with_medians_t
from .calcs_backtest import Held
from .calcs_forecast import chosen_columns, date_along, owned_t
from .calcs_held import held_ctes_t
from .calcs_season import season_ctes_t
from .calcs_smooth import Run, joined_t, recursive
from .model import Model
from .notes import Note
from .request import ADDED, ESTIMATE, FORECAST, OTHER, WHOLE, Query, interval_columns
from .resolve import Inst, _show
from .statement_types import Lookup, Part
from .survival import Chains


def carried(columns: list[str], source: str) -> list[exp.Alias]:
    """The columns (as the builders name them: `k0`, `"r0"`) of a CTE read as they are in the next one."""
    return [t.aliased(t.column(c, source), c) for c in columns]


def fill_gaps(model: Model, b: _Builder, q: Query, ctes: list[exp.CTE], filled: tuple[exp.Expr, bool], ks: list[str], parts: list[Part],
              off: dict[Inst, Any], lookups: list[Lookup], insts: dict[Inst, str]) -> set[Inst]:
    """The periods of `period` and the lived cells of a triangle that no measure has rows for: the last CTE becomes `g0`, `g` adds the rows.
    Returns the measures that only give values to the rows, empty in a row the fill adds after as_of."""
    rows = ctes[-1].this
    rows.set("expressions", [t.alias(t.lit(1), "__g", quoted=False), *rows.expressions])     # __g: the row has values
    ctes[-1] = t.cte("g0", rows)
    gaps: list[tuple[str, Inst | None]] = [(insts[i], i) for _, members in parts for i in members]
    gaps += [(insts[i], None) for i in off]

    def agg(i: Inst) -> str | None:
        return i.per[1] if i.per else model.measures[i.measure].agg
    # ClickHouse plans a CTE again at each reference: the rows fill adds are stacked with g0's and grouped, g0 read twice, not three times
    on_stack = b.d.stack_parts
    late = b.late_row_t(at := "s" if on_stack else "a")     # a row added after as_of: empty, not 0

    def of(c: exp.Column) -> exp.Expr:
        return t.agg("max", c) if on_stack else c

    def missing() -> exp.Expr:
        """No measure has a value in the row: fill added it."""
        return t.is_null(of(t.col("__g", "s" if on_stack else "g0", quoted=False)))

    def value(c: str, i: Inst | None) -> exp.Expr:
        v = of(t.col(c, "s" if on_stack else "g0"))
        if i is None or agg(i) not in ADDITIVE_EMPTY:
            return v
        # a fact dated ahead (a plan) is known after as_of: 0 there too, but in the rows of a forecast past `period`
        gone = b.late_for_t(i, at)
        nil = t.case([(gone.test, t.lit(None))], t.lit(0)) if gone else t.lit(0)
        if agg(i) == "sum":
            return t.case([(missing(), nil)], v)
        if not late:
            return t.func("coalesce", v, t.lit(0))
        return t.case([(missing(), nil)], v if late.rows else t.func("coalesce", v, t.lit(0)))     # after as_of a part without rows is empty already (value), not 0
    add = [t.alias(value(c, i), c) for c, i in gaps]
    # a measure that only gives values to the rows (@ignore(period)), by every key: the same in such a row without its rows
    lazy = {i for _, members, js in lookups for i in members if len(js) == len(b.by) and agg(i) in ADDITIVE_EMPTY and not b.ahead(i)} if late else set()
    if lazy:
        assert late
        add.append(t.alias(t.case([(t.and_(missing(), t.paren(late.test)), t.lit(1))], t.lit(0)), "__late", quoted=False))
    if q.spine_keys:       # a feature spine: which rows its keys added (features_spine.py reads it)
        add.append(t.alias(t.case([(missing(), t.lit(1))], t.lit(0)), ADDED, quoted=False))
    if late and late.filled and (zeros := [i for i in [*(i for _, i in gaps if i is not None), *lazy] if not b.state(i) and not b.ahead(i)]):
        rank = {i: n for n, i in enumerate(insts)}
        zeros.sort(key=lambda i: rank.get(i, len(rank)))
        b.notes.append(Note("AFTER_AS_OF", f"{', '.join(dict.fromkeys(_show(i) for i in zeros))}: empty, not 0, in a row after as_of, "
                            f"{b.as_of}, without rows: nothing is known about it yet"))
    if on_stack:
        cols = [c for c, _ in gaps]
        stack = t.union_all([t.select([*(t.column(k) for k in ks), t.col("__g", quoted=False), *(t.col(c) for c in cols)], t.table("g0")),
                             t.select([*carried(ks, "f"), t.alias(t.lit(None), "__g", quoted=False), *(t.alias(t.lit(None), c) for c in cols)],
                                      t.subquery(filled[0], "f"))])
        ctes.append(t.cte("g", t.select([*carried(ks, "s"), *add], t.subquery(stack, "s"), group_by=[t.column(k, "s") for k in ks])))
    else:
        keys = t.union([t.select([t.column(k) for k in ks], t.table("g0")), *_arms(filled[0])])
        ctes.append(t.cte("g", t.select([*carried(ks, "a"), *add], t.subquery(keys, "a"), joins=[t.join(t.table("g0"), b.same_keys_t("a", "g0"), "LEFT")])))
    return lazy


def _arms(x: exp.Expr) -> list[exp.Expr]:
    """The queries a UNION is made of (the query itself when it is none): a UNION around it goes on from them."""
    return [*_arms(x.this), *_arms(x.expression)] if isinstance(x, exp.Union) and x.args.get("distinct") else [x]


def part_value(model: Model, b: _Builder, insts: dict[Inst, str], nested: set[Inst], scaling: bool, p: str, i: Inst, stacked: str | None = None,
               row: str | None = None, other: exp.Expr | None = None) -> exp.Expr:
    """A sum is 0 where its part has no rows for the key, and empty where its rows have only empty values; a count is 0.
    After as_of (`row` is the answer row's alias), empty rather than 0: nothing is known there yet, as in a row `fill`
    adds, whichever measure has rows in it (an answer's value does not depend on the other measures asked), with
    `period` or without (written only when the answer may have such rows: no `period` ends before them).
    A nested measure's row holds the inner answer's value, which is empty where nothing is known: only a key the
    inner answer has no row for is 0 (empty after as_of, a state's too). `stacked`: the parts are read stacked and
    grouped, this one's rows counted in the column of that name. `other`: of one stratum of a sample, the other
    stratum's number of rows: where only that one has rows the value is its own (empty where its rows' values are), so this
    one is empty, not 0."""
    c: exp.Expr = t.col(insts[i], p)
    has: exp.Expr = t.col(stacked or "__h", p, quoted=False)
    if stacked:
        c, has = t.agg("max", c), t.agg("max", has)
    agg = i.per[1] if i.per else model.measures[i.measure].agg
    late = b.late_for_t(i, row, b.kept(i)) if row and not i.windowed and (i in nested or not b.state(i)) else None
    known = late and (late.rows or (i in nested and b.state(i)))     # a state is empty after as_of whatever `period` says
    zero = t.case([(late.test, t.lit(None))], t.lit(0)) if late and known else t.lit(0)
    if other is not None:
        zero = t.case([(t.compare(other, ">", t.lit(0)), t.lit(None))], zero)
    v = c
    if agg == "sum" or (i in nested and agg in ADDITIVE_EMPTY):
        v = t.case([(t.compare(has, ">", t.lit(0)), c)], zero)
    elif agg in ADDITIVE_EMPTY:
        v = t.func("coalesce", c, zero)
    if scaling and (s := b.scale_t(i)) is not None:      # a sample: scaled back (a square: to the estimate's variance)
        v = t.times(t.cast(v, "DOUBLE"), s)
    return v


def _names(columns: list[exp.Expr]) -> list[str]:
    """The names of columns written `x AS name`, as the next step reads them."""
    return [f'"{c.alias}"' if c.args["alias"].args.get("quoted") else c.alias for c in columns]


def named_columns(b: _Builder) -> dict[str, exp.Expr]:
    """The columns of the periods two keys tell together (calcs_along.py), as they are written over the keys."""
    return {f"{NAMED}{n}": start for n, (_, start) in enumerate(b.told_together())}


def written_out(e: exp.Expr, named: dict[str, exp.Expr]) -> exp.Expr:
    """The expression with those columns written out: it is read over rows that have the keys alone too (a replicate's)."""
    return e.transform(lambda node: t.paren(t.fresh(named[node.name])) if isinstance(node, exp.Column) and not node.table and node.name in named else node)


def windows_over_rows(b: _Builder, exprs: list[tuple[str, exp.Expr]], by_keys: list[str], merge: bool, whole: str, pay: str, ctes: list[exp.CTE],
                      final: str, have: list[str], insts: dict[Inst, str], chains: Chains, zones: list[exp.Expr], shrunks: list[Any],
                      hidden: list[exp.Expr], owner: dict[str, Run | exp.Expr],
                      also: tuple[str, ...] = ()) -> tuple[list[tuple[str, exp.Expr]], str]:
    """running, first, rank, previous, next, payback, forecasts: windows over the rows of the answer (`final`, whose columns are `have`),
    written as CTEs after it. Returns the formulas as they are now and the CTE the answer is read from. `also`: columns that tell
    apart copies of the rows."""
    pre: list[exp.Expr] = []
    medians: list[Medians] = []
    runs: list[Run] = []
    backs = Held()                 # backtests: each one's estimates of the periods it holds out, a step after their windows
    calced: list[tuple[str, exp.Expr]] = []
    for n, e in exprs:
        ran, picked, chains.owner = len(runs), len(backs.picks), n
        calced.append((n, _windows(e, b, by_keys, merge, whole, hidden, insts, pay, medians=medians, chains=chains, pre=pre, zones=zones,
                                   shrunks=shrunks, runs=runs, backs=backs, also=also)))
        owner.update(owned_t(n, runs[ran:], backs.picks[picked:]))     # the run whose factors, or the method, a measure's columns show
    if (named := named_columns(b)) and any(c.name in named for e in (*(e for _, e in calced), *pre, *hidden) for c in e.find_all(exp.Column) if not c.table):
        calced = [(n, written_out(e, named)) for n, e in calced]
        pre, hidden[:] = [written_out(e, named) for e in pre], [written_out(e, named) for e in hidden]
        if pre or runs or medians or backs:      # the steps that read the rows by the names of their columns
            pre += [t.alias(t.fresh(e), n, quoted=False) for n, e in named.items()]
    if pre:            # a forecast, a score: the values of the whole rows first (no window's argument reads a subquery)
        ctes.append(t.cte("w0", t.select([*carried(have, final), *pre], t.table(final))))
        have, final = [*have, *_names(pre)], "w0"
    if backs.seasons:  # seasons found in the data, before the windows that read their length
        more, final = season_ctes_t(backs.seasons, have, final, b.d)
        ctes += more
        have = [*have, *(c for f in backs.seasons for c in f.columns)]
    if hidden:         # payback: the running sums and the targets first, then the first key where one reaches the other
        ctes.append(t.cte("w", t.select([*carried(have, final), *hidden], t.table(final))))
        final = "w"
    if medians:        # robust scores: each row's window as pairs, their medians grouped and joined back
        ctes += with_medians_t(medians, [*have, *_names(hidden)], b.d)
        final = "w2"
    if runs:           # smoothing run over each series (seasons, factors chosen, intervals): its last state joined to the rows
        now = [*have, *_names(hidden), *(c for md in medians for c in md.columns)]
        ctes += joined_t(runs, now, final, b.d)
        final = "wr"
    if backs:          # backtests: the estimates of the periods held out, whose errors are windows over them
        now = [*have, *_names(hidden), *(c for md in medians for c in md.columns), *(c for r in runs for c in r.columns)]
        more, final = held_ctes_t(backs, now, final)
        ctes += more
    if chains.calls:   # survival, projected: CTEs over the answer's rows, along the steps of life over the cohorts
        more, final = chains.ctes_t(final)
        ctes += more
    return calced, final


def rows_again(b: _Builder, exprs: list[tuple[str, exp.Expr]], by_keys: list[str], merge: bool, whole: str, pay: str, have: list[str],
               insts: dict[Inst, str], est: exp.Expr | None) -> RowsAgain:
    """What the bootstrap needs to compute a forecast, a projection or a survival curve again over each replicate's rows: the
    formulas before their windows, and the same windows over the replicates' rows (each replicate's its own)."""
    formulas = {n: e.copy() for n, e in exprs}

    def run(names: list[str], rows: str) -> tuple[list[exp.CTE], str, bool, dict[str, exp.Expr]]:
        said, ctes = list(b.notes), list[exp.CTE]()
        calced, last = windows_over_rows(b, [(n, formulas[n].copy()) for n in names], by_keys, merge, whole, pay, ctes, rows, [*have, REPLICATE], insts,
                                         Chains(None if est is None else est.copy(), b.d), [], [], [], {}, also=(REPLICATE,))
        b.notes[:] = said                  # the answer's own windows have said them
        return ctes, last, recursive(ctes) and not b.d.folds, dict(calced)
    return RowsAgain(formulas, have, run)


def shaped(model: Model, b: _Builder, q: Query, rows: exp.Select, info: dict[str, Any] | None, exprs: list[tuple[str, exp.Expr]], by_keys: list[str],
           zones: list[exp.Expr], over_rows: bool, hidden_having: list[str], ahead: list[Any], merge: bool, est: bool, whole_row: bool,
           order: list[exp.Ordered], beside: Sequence[str] = ()) -> exp.Select:
    """The rows kept (past `period`, `having`), their order and number; `beside`: columns of `rows` the answer does not show."""
    if zones and q.period and b.filled() != q.period:      # of the rows added past `period`, only those a forecast fills are kept
        j = date_along(b.by, b.m.calendar)
        k = t.column(by_keys[j]) if j < len(by_keys) else t.fresh(named_columns(b)[f"{NAMED}{j - len(by_keys)}"])
        rows.set("where", exp.Where(this=t.or_(t.is_null(k), t.compare(t.fresh(k), "<=", b.d.date_t(q.period[1])), *(t.paren(z) for z in dict.fromkeys(zones)))))
    if q.having and over_rows:  # windows see every row: `having` keeps rows of the answer once they are computed
        flagged = [*(interval_columns(q) if info is None else ()), *(col for _, col, _ in (chosen_columns(model, q) if info is None else [])),
                   *([FORECAST] if ahead and info is None else []), *([OTHER] if merge else []),
                   *([ESTIMATE] if est else []), *([WHOLE] if whole_row else [])]
        listed: list[exp.Expr] = [t.col(n, "a") for n in [*q.by, *q.measures, *flagged, *beside]] if hidden_having else [t.star()]
        rows = t.select(listed, t.subquery(rows, "a"), where=t.and_(*(t.paren(a.sql_t(t.col(m, "a"), b.d)) for m, a in q.having)))
    elif q.having:         # on the values of the answer's rows, before sort and limit: the measures' expressions, not their aliases
        ex = dict(exprs)
        rows.set("where", exp.Where(this=t.and_(*(t.paren(a.sql_t(t.paren(t.fresh(ex[m])), b.d)) for m, a in q.having))))
    if order:
        rows.set("order", exp.Order(expressions=[t.once(o) for o in order]))
    if q.limit:
        rows.set("limit", exp.Limit(expression=t.lit(q.limit)))
    return rows
