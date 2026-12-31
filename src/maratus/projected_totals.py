"""projected(x) in the total and subtotal rows (docs/design/survival.md, "Totals"): the sum of the projected cells under
the row, as R's ChainLadder prints its Total row, with Mack's (1993) error of a total as its band.

Each level of total rows is a statement of its own over its own rows, which has no cohort and step to chain along: there
projected(...) is empty (calcs_windows.py). The breakdown's statement adds, after its columns, each projected call's value in
the row (and, of a bound of the band, the estimate's squared error, Mack's parameter term shared by the cohorts of a step,
the cohort's last lived step, and for a level that adds up steps what the row's step adds to the error), and whether the
row is an estimate's (`columns`). Once the levels are stacked, one step over their rows (`summed`) reads them: a level's row gets each call's sum over the breakdown's rows of its group
(windows partitioned by the level's keys), and the measure is its formula over those sums. A group the level's statement
has no row for (the cells of a tail, estimates of a cohort's steps under a level that keeps both) gets one, copied from
its first row of the breakdown; the stacked rows are read once (no CTE read twice: ClickHouse and Trino plan a CTE again
at each reference)."""
from __future__ import annotations

from dataclasses import dataclass
from statistics import NormalDist

from sqlglot import exp

from . import sqltree as t
from .calc_words import CalcCall, _calc
from .dialect import DuckDB
from .errors import Conflict
from .model import Model
from .request import ESTIMATE, SUBTOTAL, TOTAL, Query, key_of, subtotal_flags
from .resolve import Resolver
from .rounding import places_asked
from .survival import Chains, chain_axes
from .whole_numbers import rounded_t

LEVEL = "__lvl"         # how many keys of `by` a row of the stacked levels keeps (len(by): a row of the breakdown)
EST = "__pq"            # 1 in a row of the breakdown whose cell is an estimate's, else 0


@dataclass(frozen=True, slots=True)
class Summed:
    """A measure of the request that holds projected(...): its formula with each call k as the column __c<k>, and the
    calls in the order the statement adds them (the formula's, depth first)."""
    measure: int
    formula: exp.Expr
    calls: tuple[CalcCall, ...]
    across: bool = False        # a level adds up steps of life (`_drops_step`): the bounds need each step's own error

    def names(self) -> list[str]:
        """The breakdown's columns of the calls: the value of each, then of a bound its squared error, its shared term and
        the cohort's last lived step, and `across`, the error of the row's step: the process's and the factor's."""
        out = []
        for k, c in enumerate(self.calls):
            out.append(f"__pv{self.measure}_{k}")
            if c.band != "value":
                out += [f"__pe{self.measure}_{k}", f"__pw{self.measure}_{k}", f"__pa{self.measure}_{k}"]
                if self.across:
                    out += [f"__pp{self.measure}_{k}", f"__pd{self.measure}_{k}"]
        return out


def summed(model: Model, q: Query) -> dict[int, Summed]:
    """The measures of the request (by position) whose total rows are sums of projected cells; refused where a formula
    mixes projected(...) with what a total row has no sum of."""
    r = Resolver(model, q.guards, q.period)
    out: dict[int, Summed] = {}
    axes = chain_axes(q.by, [key_of(model, k) for k in q.by], model.calendar)
    across = axes is not None and _drops_step(q, q.by.index(axes.step))
    for m, name in enumerate(q.measures):
        e = r.ref(name).copy()
        calls = [(n, c) for n in e.dfs() if (c := _calc(n)) is not None and c.kind == "projected"]
        if not calls:
            continue
        for k, (n, _) in enumerate(calls):
            n.replace(exp.column(f"__c{k}"))
        left = [n for n in e.walk() if _calc(n) is not None or (isinstance(n, exp.Column) and not n.name.startswith("__c"))]
        if left:
            raise Conflict(f"{name}: in a total or subtotal row projected(x) is the sum of the cells under it, and this formula also reads "
                           f"{'a calculation over the rows' if _calc(left[0]) is not None else 'a measure'} outside projected(...), which has no "
                           f"such sum: ask for its parts as measures of their own")
        digits = None if q.exact else places_asked(model, name)       # the sum of the cells as computed, then rounded
        out[m] = Summed(m, e if digits is None else rounded_t(e, digits), tuple(c for _, c in calls), across)
    return out


def _c(name: str, table: str | None = None) -> exp.Column:
    """A column of the engine's own names (unquoted): k0, c.__s10__pv0_0."""
    return t.col(name, table, quoted=False)


def columns_t(q: Query, chains: Chains, est: exp.Expr) -> list[exp.Expr]:
    """The breakdown statement's columns the total rows read (Summed.names, in the order of the request's measures and of
    the calls in each), and EST."""
    out: list[exp.Expr] = []
    across = chains.axes is not None and _drops_step(q, int(chains.axes.step[1:]))
    for m, name in enumerate(q.measures):
        for k, p in enumerate(p for p in chains.parts if p.owner == name):
            out.append(t.alias(t.fresh(p.value), f"__pv{m}_{k}", quoted=False))
            if p.band != "value":
                assert p.mse is not None and p.shared is not None and p.lived is not None
                out += [t.alias(t.fresh(p.mse), f"__pe{m}_{k}", quoted=False), t.alias(t.fresh(p.shared), f"__pw{m}_{k}", quoted=False),
                        t.alias(t.fresh(p.lived), f"__pa{m}_{k}", quoted=False)]
                if across:
                    assert p.process is not None and p.factor is not None
                    out += [t.alias(t.fresh(p.process), f"__pp{m}_{k}", quoted=False), t.alias(t.fresh(p.factor), f"__pd{m}_{k}", quoted=False)]
    return [*out, t.alias(t.case([(est, t.lit(1))], t.lit(0)), EST, quoted=False)]


def placeholders_t(sums: dict[int, Summed], level: int, d: DuckDB) -> list[exp.Expr]:
    """A level statement's columns in place of the breakdown's hidden ones: empty, and the level (how many keys it keeps)."""
    return [*(t.alias(d.null_of_t("INTEGER" if n.startswith("__pa") else "DOUBLE"), n, quoted=False) for s in sums.values() for n in s.names()),
            t.alias(t.lit(0), EST, quoted=False), t.alias(t.lit(level), LEVEL, quoted=False)]


def stacked_t(model: Model, q: Query, rows: exp.Expr, cols: list[str], sums: dict[int, Summed], d: DuckDB) -> exp.Expr:
    """The stacked rows of every level (`rows`: the breakdown's with its hidden columns, then each level's with the
    placeholders, each with LEVEL; the flags of total rows left out) with the projected measures of the total rows
    summed, a row added for each group a level has none for, `having` applied to the rows of the breakdown, and the
    flags of the total rows from LEVEL. `cols`: the answer's columns before the flags."""
    nb, keys = len(q.by), list(q.by)
    kinds = [key_of(model, k) for k in q.by]
    levels = [q.by.index(s) + 1 for s in q.subtotals] + ([0] if q.totals else [])
    hidden = [n for s in sums.values() for n in s.names()]

    def part(n: int, *more: str) -> list[exp.Expr]:
        ks = [*keys[:n], *(k for k in more if k not in keys[:n])]
        return [t.col(k) for k in ks]

    # 1. per level: how many rows of its own each group has, and its first row of the breakdown (the copied one when none)
    s1: list[exp.Expr] = [t.alias(t.window(t.agg("count", t.case([(t.compare(_c(LEVEL, "u"), "=", t.lit(n)), t.lit(1))])), partition=part(n)),
                                    f"__c{n}", quoted=False) for n in levels]
    s1 += [t.alias(t.window(t.func("row_number"), partition=part(n), order=[t.ordered(_c(LEVEL, "u"), desc=True), *(t.ordered(t.col(k)) for k in keys)]),
                              f"__r{n}", quoted=False) for n in levels]
    sql: exp.Expr = t.select([t.star("u"), *s1], t.subquery(rows, "u"))
    # 2. the rows, and the copies that stand for a group's missing total row (only its keys kept)
    def less_zero(table: str) -> exp.Expr:
        return t.compare(_c("n", table), "<", t.lit(0))

    copy: list[exp.Expr] = [*(t.alias(t.case([(t.or_(less_zero("l"), t.compare(_c("n", "l"), ">", t.lit(j))), t.col(k, "s"))]), k) for j, k in enumerate(keys)),
                            *(t.alias(t.case([(less_zero("l"), t.col(c, "s"))]), c) for c in cols[nb:]),
                            *(t.alias(t.case([(less_zero("l"), _c(h, "s"))]), h, quoted=False) for h in [*hidden, EST]),
                            t.alias(t.case([(less_zero("l"), _c(LEVEL, "s"))], _c("n", "l")), LEVEL, quoted=False)]
    ns = t.union_all([t.select([t.alias(t.lit(n), "n", quoted=False)]) for n in [-1, *levels]])
    missing = t.or_(*(t.paren(t.and_(t.compare(_c("n", "l"), "=", t.lit(n)), t.compare(_c(f"__r{n}", "s"), "=", t.lit(1)),
                                     t.compare(_c(f"__c{n}", "s"), "=", t.lit(0)))) for n in levels))
    where = t.or_(less_zero("l"), t.paren(t.and_(t.compare(_c(LEVEL, "s"), "=", t.lit(nb)), t.paren(missing))))
    sql = t.select(copy, t.subquery(sql, "s"), joins=[t.join(t.subquery(ns, "l"), how="CROSS")], where=where)
    # 3. each call's sum over the breakdown's rows of each level's group, the estimates under it without a value, and of
    # a bound, where the level keeps the step, the values of the cohorts after the row's at its step (Mack's covariance)
    axes = chain_axes(keys, kinds, model.calendar)
    assert axes is not None

    def body(n: int) -> exp.Expr:
        return t.compare(_c(LEVEL, "c"), "=", t.lit(nb))

    def estimated(n: int) -> exp.Expr:
        return t.and_(body(n), t.compare(_c(EST, "c"), "=", t.lit(1)))

    def missing_error(n: int, e: str) -> exp.Expr:       # the estimates under the row whose error is empty
        return t.window(t.agg("sum", t.case([(t.and_(body(n), t.compare(_c(EST, "c"), "=", t.lit(1)), t.is_null(_c(e, "c"))), t.lit(1))], t.lit(0))),
                        partition=part(n))

    s3: list[exp.Expr] = []
    s4: list[exp.Expr] = []
    s5: list[exp.Expr] = []
    for n in levels:
        s3.append(t.alias(t.window(t.agg("sum", t.case([(body(n), _c(EST, "c"))], t.lit(0))), partition=part(n)), f"__q{n}", quoted=False))
        for s in sums.values():
            for k, call in enumerate(s.calls):
                v = f"__pv{s.measure}_{k}"
                s3 += [t.alias(t.window(t.agg("sum", t.case([(body(n), _c(v, "c"))])), partition=part(n)), f"__s{n}{v}", quoted=False),
                       t.alias(t.window(t.agg("sum", t.case([(t.and_(body(n), t.compare(_c(EST, "c"), "=", t.lit(1)), t.is_null(_c(v, "c"))),
                                                                  t.lit(1))], t.lit(0))), partition=part(n)), f"__e{n}{v}", quoted=False)]
                if call.band != "value" and _keeps_step(keys, axes.step, n):
                    e, w, a = (f"__p{x}{s.measure}_{k}" for x in "ewa")
                    after = t.framed(t.agg("sum", t.case([(body(n), _c(v, "c"))])), part(n, *axes.others, axes.step),
                                           [t.ordered(_c(a, "c"), desc=True), t.ordered(t.col(axes.cohort, "c"))],
                                           (1, "FOLLOWING", "UNBOUNDED", "FOLLOWING"))
                    s3.append(t.alias(after, f"__r{n}{v}", quoted=False))
                    shared = t.plus(_c(e, "c"), t.times(t.times(t.times(t.lit(2), _c(v, "c")), _c(w, "c")),
                                                        t.func("coalesce", _c(f"__r{n}{v}", "c"), t.lit(0))))
                    s4 += [t.alias(t.window(t.agg("sum", t.case([(body(n), shared)])), partition=part(n)), f"__m{n}{v}", quoted=False),
                           t.alias(missing_error(n, e), f"__n{n}{v}", quoted=False)]
                elif call.band != "value":
                    # a level that adds up steps: an error made at a step grows with the factors after it into every later cell
                    # of the row, so a cohort's own (`process`) counts once times the square of the cohort's sum of estimates
                    # from the step on (__x), a factor's times the square of all the cohorts' (__y)
                    e, own, of_factor = (f"__p{x}{s.measure}_{k}" for x in "epd")
                    x, y = f"__x{n}{v}", f"__y{n}{v}"
                    on = t.framed(t.agg("sum", t.case([(estimated(n), _c(v, "c"))])), part(n, *axes.others, axes.cohort),
                                  [t.ordered(t.col(axes.step, "c"))], t.REST)
                    s3.append(t.alias(on, x, quoted=False))
                    s4 += [t.alias(t.window(t.agg("sum", t.case([(estimated(n), _c(x, "c"))])), partition=part(n, *axes.others, axes.step)), y, quoted=False),
                           t.alias(missing_error(n, e), f"__n{n}{v}", quoted=False)]
                    error = t.plus(t.times(t.times(_c(x, "c"), _c(x, "c")), _c(own, "c")), t.times(t.times(_c(x, "c"), _c(y, "c")), _c(of_factor, "c")))
                    s5.append(t.alias(t.window(t.agg("sum", t.case([(estimated(n), error), (body(n), t.lit(0.0))])), partition=part(n)),
                                      f"__m{n}{v}", quoted=False))
    for more in (s3, s4, s5):
        if more:
            sql = t.select([t.star("c"), *more], t.subquery(sql, "c"))
    # 4. the answer's columns: a level's row of a summed measure its formula over the sums; the flags from the level
    def total(s: Summed, n: int) -> exp.Expr:
        def put(node: exp.Expr) -> exp.Expr:
            if isinstance(node, exp.Column) and node.name.startswith("__c"):
                k = int(node.name[3:])
                return t.paren(_sum(s, k, n))
            return node
        return s.formula.transform(put)

    out: list[exp.Expr] = []
    for j, c in enumerate(cols):
        m = j - nb
        if 0 <= m < len(q.measures) and m in sums:
            out.append(t.alias(t.case([
                (t.compare(_c(LEVEL, "c"), "=", t.lit(nb)), t.col(c, "c")),
                *((t.compare(_c(LEVEL, "c"), "=", t.lit(n)), total(sums[m], n)) for n in levels),
            ]), c))
        elif c == ESTIMATE:
            out.append(t.alias(t.case([
                (t.compare(_c(LEVEL, "c"), "=", t.lit(nb)), t.col(c, "c")),
                *((t.compare(_c(LEVEL, "c"), "=", t.lit(n)), t.cast(t.compare(_c(f"__q{n}", "c"), ">", t.lit(0)), "BOOLEAN")) for n in levels),
            ]), c))
        else:
            out.append(t.alias(t.col(c, "c"), c))
    out += [t.alias(t.cast(t.compare(_c(LEVEL, "c"), "<=", t.lit(q.by.index(f[len(SUBTOTAL):]))), "BOOLEAN"), f) for f in subtotal_flags(q.by, q.subtotals)]
    out += [t.alias(t.cast(t.compare(_c(LEVEL, "c"), "=", t.lit(0)), "BOOLEAN"), TOTAL)] if q.totals else []
    sql = t.select(out, t.subquery(sql, "c"))
    if q.having:      # on the rows of the breakdown, once every total row has summed them all (HAVING_NOT_IN_TOTALS)
        flag = SUBTOTAL + q.by[-1] if q.subtotals else TOTAL        # true in every total row
        cond = t.and_(*(t.paren(a.sql_t(t.col(m, "h"), d)) for m, a in q.having))
        sql = t.select([t.star()], t.subquery(sql, "h"), where=t.or_(t.col(flag, "h"), t.paren(cond)))
    return sql


def _sum(s: Summed, k: int, n: int) -> exp.Expr:
    """SQL over the summed rows: call k of a measure in a row of the level that keeps n keys. Its value: the sum of the
    cells under the row, empty when an estimate among them is. A bound of its band: that sum minus (plus) z times the
    square root of Mack's squared error of a total."""
    call, v = s.calls[k], f"__pv{s.measure}_{k}"

    def value() -> exp.Expr:
        return t.case([(t.compare(_c(f"__e{n}{v}", "c"), ">", t.lit(0)), exp.Null())], _c(f"__s{n}{v}", "c"))
    if call.band == "value":
        return value()
    z = abs(NormalDist().inv_cdf(1 - (1 - call.level) / 2))
    cond = t.or_(t.compare(_c(f"__e{n}{v}", "c"), ">", t.lit(0)), t.compare(_c(f"__n{n}{v}", "c"), ">", t.lit(0)),
                 t.not_(t.compare(_c(f"__m{n}{v}", "c"), ">=", t.lit(0))))
    edge = t.times(t.lit(z), t.sqrt(_c(f"__m{n}{v}", "c")))
    return t.case([(cond, exp.Null())], t.minus(_c(f"__s{n}{v}", "c"), edge) if call.band == "low" else t.plus(_c(f"__s{n}{v}", "c"), edge))


def _keeps_step(keys: list[str], step: str, n: int) -> bool:
    """Whether a level that keeps n keys keeps the step of life: its rows add up cohorts at one step."""
    return keys.index(step) < n


def _drops_step(q: Query, step: int) -> bool:
    """Whether a level of the total rows adds up steps of life (the key `step` of `by`)."""
    return q.totals or any(q.by.index(s) < step for s in q.subtotals)


def refused(q: Query, ranked: bool) -> None:
    """What total rows with projections are not built with: a rank among every level, `having` on a measure not shown."""
    words = "projected(...) in total and subtotal rows sums the cells under them once the levels are stacked"
    if q.sets:
        raise Conflict(f"{words}, level by level along `by`; subtotals over other subsets of `by` (a cube) are not built with it: "
                       f"ask for subtotals along `by` (\"subtotals\": true), or for each subset in a request of its own")
    if ranked:
        raise Conflict(f"{words}; a rank among the rows of every level (all_levels) is not built with it: ask for it in another request")
    if hidden := [m for m, _ in q.having if m not in q.measures]:
        raise Conflict(f"having.{hidden[0]}: {words}, and `having` keeps the rows of the breakdown after that: ask for {hidden[0]} in `measures` too")


__all__ = ["EST", "LEVEL", "Summed", "columns_t", "placeholders_t", "refused", "stacked_t", "summed"]
