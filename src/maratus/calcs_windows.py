"""The calculations of a formula (running, first, previous, next, rank, payback, average, forecast, ...) as window functions over the
answer's rows."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import replace
from typing import assert_never

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .builder.sql import count_to_t
from .calc_words import ALONG_WORDS, CalcCall, _calc
from .calcs_additive import not_additive
from .calcs_along import NAMED, cut, dated, inside, laid_out, part_note, series, together
from .calcs_anomaly import Medians, anomaly_note, anomaly_sql_t
from .calcs_auto import auto_call_t
from .calcs_backtest import Held, backtest_call_t
from .calcs_elapsed import elapsed_t
from .calcs_forecast import date_along, forecast_note, forecast_sql_t, season
from .calcs_held import Pick
from .calcs_shrunk import Shrunk, shrunk_sql_t
from .calcs_smooth import Run
from .calcs_streak import READS, period_note, refused, streak_sql_t
from .dates import _start
from .errors import Conflict
from .notes import Note
from .resolve import Inst
from .stocks import stock_added
from .survival import Chains, chain_axes, refused_inside, steps_cut
from .survival_axis import refused_along


def _windows(e: exp.Expr, b: _Builder, keys: list[str], merge: bool, whole: str, hidden: list[exp.Expr], insts: dict[Inst, str],
             pay: str = "DOUBLE", medians: list[Medians] | None = None, chains: Chains | None = None, pre: list[exp.Expr] | None = None,
             zones: list[exp.Expr] | None = None, shrunks: list[Shrunk] | None = None, runs: list[Run] | None = None,
             backs: Held | None = None, also: tuple[str, ...] = ()) -> exp.Expr:
    """The calculations of an expression as window functions over the rows of the answer. running, first, previous, next
    and payback go along the step of life of `by` wherever it stands (a cohort's life: `by: [cohort_month, life_month]`
    goes along the months of life of each cohort; the finest of several), else along the finest key of the date, else of the cohort's (calcs_along.py), separately for each
    value of the other keys but its labels (its quarter, its year), or of the keys they name (`running(revenue, category)`: restarting on each category, along the date
    and then the other keys); previous(x, n) and next(x, n) read n rows away. rank ranks the rows of each value of that
    key (of the whole answer without one, or when it says every other key, as a month its quarter: a rank within it would be 1 in every row), or within
    the keys it names (`rank(margin, category)`), or over every row (`rank(margin, all)`), the largest first.
    payback(x, target) is the first value of that key at which the running x reaches the target of its row: the running
    sum and the target are columns of a step before (`hidden`, as `__pb<n>r` and `__pb<n>t`), since a window cannot read
    another. The subtotal rows of a dimension (`whole` with a `by`) are computed among the rows of their level, a rank
    without that dimension (among its other values); the totals row ranks among itself (1) and has no other calculation;
    the merged row of small groups has none (`pay`: the type payback has in the rows, a date or a number of days, for the
    empty one there: a total row is stacked under them). rank(x, ..., all_levels) is ranked once the rows of every level
    are stacked (totals.py): here, in a request with total rows, it is the value it ranks by. complete(x) is true in a
    row whose cohorts have all lived x's life windows (its instances, `insts`), in the totals row too; average(x, w) is
    the average of x over the rows with the same other keys as this one but its cohort keys (the triangle's bottom row of
    Amplitude and Mixpanel), weighted by w, counting only the rows where x and w have values and x is complete.
    survival(x, n) and projected(x) go along the step of life over the cohorts of the cohort key (survival.py: `chains`
    collects them, computed by CTEs over the answer's rows); in an answer with rows of cells not lived (`chains.est`),
    every other calculation is empty there. forecast, zscore and anomaly read only the rows where x is whole (every day
    the row counts is known: builder/observed.py): the columns that say so are computed a step before the windows
    (`pre`), and `zones` gets where each forecast is an estimate (the column is_forecast); `runs` the forecasts that run
    the smoothing over their series (calcs_smooth.py: CTEs the statement adds, their last state joined to the rows).
    `also`: columns that tell apart copies of the answer's rows (the bootstrap's replicate), each copy's windows its own."""
    pre = [] if pre is None else pre
    zones = [] if zones is None else zones
    runs = [] if runs is None else runs
    backs = Held() if backs is None else backs
    level = bool(whole) and bool(b.by) and not b.q.of_shown      # the totals row over the rows shown is one row, as that of every row
    by, cal = laid_out(b.by, b.m.calendar), b.m.calendar        # the keys, then the periods they tell together, as columns of their own (named_columns)
    cols = [*keys, *(f"{NAMED}{n}" for n in range(len(by) - len(keys)))]
    places = dated(by, cal)          # one, or several that cut each other (a rank goes within all of them)
    at = places[0] if places else None
    along = cols[at] if at is not None else None
    line = [keys[j] for j in series(by, at, cal) if j < len(keys)] if at is not None else []         # the keys whose values are series of their own
    named = {key.name: k for k, key in zip(keys, b.by)}
    ko = [*(["ko"] if merge else []), *also]
    stacked = bool(whole or b.q.totals or b.q.subtotals or b.q.sets)          # total rows are stacked under the rows of the breakdown

    def part(ks: list[str]) -> list[exp.Expr]:
        """The keys of a PARTITION BY."""
        return [t.col(k, quoted=False) for k in ks]

    def keys_named(c: CalcCall) -> list[str]:
        """The keys a calculation names, refused when not in `by` (a total row's statement has fewer: those it has)."""
        assert c.within is not None
        if not whole and (missing := [n for n in c.within if n not in named]):
            raise Conflict(f"{c.kind}(..., {missing[0]}): {missing[0]} is not a key of `by` ({', '.join(named) or 'none'}): a {c.kind} goes "
                           f"over the rows of the answer within keys of its breakdown")
        return [named[n] for n in dict.fromkeys(c.within) if n in named]

    def within(c: CalcCall) -> list[str]:
        """The keys a rank ranks within: the date or step it goes along (none, or no other key beside it but those it tells: every row), or
        the keys it names (`all`: none); in the subtotal rows of a dimension, not that one (nor the ones they add up): they rank among its other values."""
        framed = list(b.q.frame[1]) if b.q.frame is not None else []        # under a window over dates: the row the window ends in, not the groups' own periods
        here = framed or places
        alone = all(j in here or (not framed and any(j not in series(by, a, cal) for a in here)) for j in range(len(keys)))       # a rank within them would be 1 in every row
        ks = ([] if alone else [cols[j] for j in here]) if c.within is None else keys_named(c)
        if level:
            told = {cols[len(keys) + n] for n, x in enumerate(together(b.by, cal)) if len(keys) - 1 in x.of}
            ks = [k for k in ks if k != keys[-1] and k not in told]
        return [*ks, *ko]

    def restart(c: CalcCall) -> tuple[list[exp.Expr], list[exp.Ordered]]:
        """(PARTITION BY ..., ORDER BY ...) of a calculation along `along`: every other key, or the keys it names, the rows
        of one of their values in the order of `along`, then of the other keys in the order of `by`."""
        if c.within is None:
            return part(line + ko), [t.ordered(t.col(str(along), quoted=False))]
        ks = keys_named(c)
        assert at is not None
        if along in ks:
            raise Conflict(f"{c.kind}(..., {by[at].name}): it goes along {by[at].name}; name the keys "
                           f"it restarts on, which are the other keys of `by`")
        return part(ks + ko), [t.ordered(t.col(k, quoted=False)) for k in [str(along), *(k for k in keys if k != along and k not in ks)]]

    est = chains.est if chains else None

    def wrap(x: exp.Expr) -> exp.Expr:
        if est is not None:     # a row of a cell not lived has only projections
            x = t.case([(t.not_(t.paren(est)), x)])
        return t.paren(t.case([(t.compare(t.col("ko", quoted=False), "=", t.lit(0)), x)]) if merge else x)

    alias = {a: i for i, a in insts.items()}

    def read(x: exp.Expr) -> list[Inst]:
        return list(dict.fromkeys(alias[c.name] for c in x.find_all(exp.Column) if not c.table and c.name in alias))

    def complete(x: exp.Expr) -> exp.Expr:
        """Whether every cohort of the row has lived the life windows of the instances x reads."""
        return t.and_(*(dict.fromkeys(b.complete_t(i) for i in read(x) if i.life) or [t.lit(True)]))

    def observed(x: exp.Expr) -> exp.Expr:
        return whole_rows(b, [x], insts, at)

    def one_way(word: str) -> bool:
        """Whether the calculation has one key to go along: refused with the reason where it has not, empty with a note in a subtotal level where the
        rows of the breakdown have one. Says that a part of a date in `by` makes series of its own."""
        why = cut(by, cal, word) or inside(b, word)
        if why is not None and level and word != "payback":
            b.notes.append(Note("CALC_NOT_IN_TOTALS", f"{why}: empty in the subtotal rows by {', '.join(key.name for key in b.by)}"))
            return False
        if why is not None:
            raise Conflict(why)
        assert at is not None
        if (said := part_note(by, at, cal, word)) is not None and str(said) not in map(str, b.notes):
            b.notes.append(said)
        return True

    def added(c: CalcCall) -> None:
        """The note that running or payback adds up values that do not add up along the rows."""
        used = read(c.x)
        told = frozenset[int]() if at is None else frozenset({at}) if at < len(keys) else together(b.by, cal)[at - len(keys)].of
        still = {insts[i] for i in used if at is not None and not told <= set(b.kept(i))}      # what that key does not break down is constant along it
        said = not_additive(b, c.kind, c.x, {i: insts[i] for i in used}, still)
        if said is not None and not any(n.code == said.code and str(n) == str(said) for n in b.notes if isinstance(n, Note)):
            b.notes.append(said)

    def ranked(x: exp.Expr, partition: list[exp.Expr]) -> exp.Expr:
        """The rank of x, the largest first, among the rows of the partition with a value."""
        return t.case([(t.not_(t.is_null(x)), t.window(t.func("rank"), partition, [t.ordered(x, desc=True)]))])

    def put(node: exp.Expr) -> exp.Expr:
        c = _calc(node)
        if c is None:
            return node
        if c.kind == "complete":            # a flag of the row's own keys: in the totals row too
            return wrap(t.paren(complete(c.x)))
        if c.kind == "elapsed":             # a share of the row's own calendar period: in a row without its key, empty
            assert c.within is not None
            if c.within[0] not in named:
                if whole:
                    b.notes.append(Note("CALC_NOT_IN_TOTALS", f"elapsed(...) reads the period of a row's {c.within[0]}: empty in {whole}"))
                    return exp.cast(exp.Null(), "DOUBLE")
                raise Conflict(f"elapsed(..., {c.within[0]}): {c.within[0]} is not a key of `by` ({', '.join(named) or 'none'}): elapsed reads the "
                               f"share of a row's calendar period gone by as_of")
            plans = list(dict.fromkeys(f.name for i in insts if b.ahead(i) for f in b.facts_of(i) if f.ahead))
            return wrap(elapsed_t(c, b, named[c.within[0]], keys.index(named[c.within[0]]), plans))
        flag = c.anomaly is not None and c.anomaly.flag        # anomaly(x, n, k): true or false
        empty = exp.cast(exp.Null(), pay if c.kind == "payback" else "BOOLEAN" if flag else "INTEGER" if c.kind == "streak" else "DOUBLE")
        v: exp.Expr = c.x
        if c.kind == "projected" and whole:      # a total row's: the sum of the cells under it, once the levels are stacked (projected_totals.py)
            return empty
        if c.kind in ("running", "first", "previous", "next", "rank") and any((inner := _calc(n)) is not None and inner.kind != "complete" for n in c.x.walk()):
            raise Conflict(f"{c.kind}(x): x holds a calculation over the rows of its own, and one such calculation does not read another; make x a nested measure of the "
                           f"model per the key it goes along ({{agg: max, of: x, per: month}}), or ask for x and go over the answer's rows")
        if c.kind == "rank" and c.levels and stacked:
            return exp.Paren(this=c.x.copy())
        if c.kind == "shrunk":
            return shrink(c, empty)
        if whole and not level:
            if c.kind == "rank":            # the totals row among the rows of its level: itself
                return t.paren(ranked(v, []))
            b.notes.append(Note("CALC_NOT_IN_TOTALS", f"{ALONG_WORDS} go along the rows of the breakdown: empty in {whole}"))
            return empty
        if c.kind == "average":
            return average(c, empty)
        if c.kind in ("survival", "projected"):
            return chain(c, empty)
        if c.kind == "streak":
            return streak(c, node.meta.get(READS, ()))
        word = {"score": "zscore", "flag": "anomaly", "low": "expected_low", "high": "expected_high"}.get(c.anomaly.kind, c.anomaly.kind) if c.anomaly is not None else c.kind
        if c.kind != "rank" and along is None:
            if level:
                b.notes.append(Note("CALC_NOT_IN_TOTALS", f"{word}(...) goes along a date, a cohort, a step of life or an axis: empty in the subtotal "
                                    f"rows by {b.by[-1].name}, which have none"))
                return empty
            raise Conflict(f"{word}(...) goes along a date, a cohort, a step of life or an axis of `by` (month, cohort_month, life_week), and `by` has none")
        if c.kind != "rank" and not one_way(word):
            return empty
        if level and c.kind in ("forecast", "backtest") and at is not None and by[at].kind != "date":
            b.notes.append(Note("CALC_NOT_IN_TOTALS", f"{c.kind}(...) goes along a date of the rows: empty in the subtotal rows by {', '.join(key.name for key in b.by)}, "
                                f"which have none"))
            return empty
        if c.kind in ("running", "payback") and at is not None and by[at].kind != "cohort" and (why := stock_added(b, read(c.x), by[at].name)):
            raise Conflict(f"{c.kind}(...): {why}")
        match c.kind:
            case "payback":
                assert c.target is not None
                if any(_calc(n) for n in c.x.walk()):
                    raise Conflict("payback(x, target): x is added up along the rows itself; it may not hold running, first, rank, previous, next or payback")
                assert along is not None and at is not None          # refused above without one
                key = by[at]
                if level and pay != ("INTEGER" if key.kind in ("life", "axis") else "DATE"):    # one column, one type
                    b.notes.append(Note("CALC_NOT_IN_TOTALS", f"payback(...) goes along the step of life or the axis of `by`: empty in the subtotal "
                                        f"rows by {b.by[-1].name}, which have none (there it would give a {key.grain}, not a step)"))
                    return empty
                n = len(hidden) // 2
                others, order = restart(c)
                added(c)
                hidden.append(t.alias(t.window(t.agg("sum", v), others, order, "running"), f"__pb{n}r", quoted=False))
                hidden.append(t.alias(c.target.transform(put), f"__pb{n}t", quoted=False))
                reached = t.compare(t.col(f"__pb{n}r", quoted=False), ">=", t.col(f"__pb{n}t", quoted=False))
                return wrap(t.window(t.agg("min", t.case([(reached, t.col(along, quoted=False))])), others))
            case "running":
                others, order = restart(c)
                added(c)
                return wrap(t.window(t.agg("sum", v), others, order, "running"))
            case "first":
                others, order = restart(c)
                return wrap(t.framed(t.func("first_value", v), others, order, ("UNBOUNDED", "PRECEDING", "UNBOUNDED", "FOLLOWING")))
            case "previous" | "next":       # the value of the row n before (after) it; none: empty (max over no rows, NULL everywhere)
                others, order = restart(c)
                side: t.Side = "PRECEDING" if c.kind == "previous" else "FOLLOWING"
                return wrap(t.framed(t.agg("max", v), others, order, (c.steps, side, c.steps, side)))
            case "rank":
                return wrap(ranked(v, part(within(c))))
            case "forecast":
                assert c.forecast is not None
                if any(_calc(n) for n in c.x.walk()) or merge:
                    raise Conflict("forecast(x, ...): x is a measure or a formula of measures, without running, first, rank, previous, next, "
                                   "payback, forecast, zscore, anomaly, survival or projected" if not merge else f"forecast(...) adds rows to every series: ask without {b.merger}")
                others, _ = restart(c)
                key = by[date_along(by, cal)]
                first, day = b.first_open_t(read(c.x), key.grain)
                assert b.q.period is not None and along is not None      # a forecast is refused without them (calcs_forecast.extend)
                bound = _start(key.grain, b.ends_with(read(c.x)) + dt.timedelta(days=1), b.m.calendar)   # as_of's: a series cut earlier is empty
                if c.forecast.method == "auto":      # the method chosen for each series by a backtest (calcs_auto.py)
                    sql, filled, said = auto_call_t(c.forecast, key, str(along), first, day, observed(c.x), v, others, pre, hidden, backs, b.q.period, bound,
                                                    b.m.calendar, b.d, runs, tuple(line))
                    zones.extend([] if filled is None else [filled])
                    b.notes.append(said)
                    return wrap(sql)
                m = season(c.forecast, key, b.q.period, bound, b.m.calendar)
                sql, zone = forecast_sql_t(c.forecast, str(along), first, observed(c.x), v, others, pre, hidden,
                                           runs=runs, others=(*line, *also), season=m, seasons=backs.seasons)
                if c.forecast.found:             # the column that shows the length found
                    backs.picks.append(Pick("season", backs.seasons[-1].shown()))
                zones.append(zone)
                b.notes.append(forecast_note(c.forecast, key, day, b.m.calendar, m))
                return wrap(sql)
            case "backtest":
                assert c.backtest is not None
                if any(_calc(n) for n in c.x.walk()) or merge:
                    raise Conflict("backtest_mae(x, ...): x is a measure or a formula of measures, without calculations over the rows" if not merge else
                                   f"backtest_mae(...) goes along each series: ask without {b.merger}")
                others, _ = restart(c)
                key = by[date_along(by, cal)]
                first, day = b.first_open_t(read(c.x), key.grain)
                assert b.q.period is not None and along is not None      # refused without them (calcs_forecast.extend)
                bound = _start(key.grain, b.ends_with(read(c.x)) + dt.timedelta(days=1), b.m.calendar)
                sql, said = backtest_call_t(c.backtest, key, str(along), first, day, observed(c.x), v, others, pre, hidden, backs, runs,
                                            (*line, *also), b.q.period, bound, b.m.calendar, b.d)
                b.notes.append(said)
                return wrap(sql)
            case "anomaly":
                assert c.anomaly is not None and along is not None and at is not None
                if any(_calc(n) for n in c.x.walk()) or merge:
                    raise Conflict("zscore(x, ...), anomaly(x, ...): x is a measure or a formula of measures, without running, first, rank, previous, "
                                   "next, payback, forecast, zscore, survival or projected" if not merge else f"zscore(...) and anomaly(...) go along each series: ask "
                                   f"without {b.merger}")
                others, _ = restart(c)
                if fit := _whole_conds(b, [c.x], insts, at):      # a row whose value is a part of its period is not scored, nor read by a score
                    pre.append(t.alias(t.case([(t.and_(*fit), v)]), f"__ob{len(pre)}", quoted=False))
                    v = t.col(f"__ob{len(pre) - 1}", quoted=False)
                b.notes.append(anomaly_note(c.anomaly, by[at].name))
                return wrap(anomaly_sql_t(c.anomaly, v, others, along, [*line, *also], hidden,
                                          medians if medians is not None else [], b.d, count_to_t(len(str(c.anomaly.window)))))
            case "average" | "complete" | "survival" | "projected" | "shrunk" | "elapsed" | "streak":
                raise AssertionError(c.kind)       # put() computes them above
            case _:
                assert_never(c.kind)

    def average(c: CalcCall, empty: exp.Expr) -> exp.Expr:
        """x averaged over the cohorts: the rows with this row's other keys, those of every cohort_ key of `by` dropped (of
        every calendar key when `by` has no cohort_ key), weighted by w, where x and w have values and x's cohorts have all
        lived its life windows. By cohort_month and cohort_week at once, the average goes over both keys."""
        cohort = next((kinds for kinds in (("cohort",), ("date",)) if any(key.kind in kinds for key in b.by)), None)
        if any(key.kind == "clock" for key in b.by):
            raise Conflict("average(...) goes over the cohorts of a cohort or calendar key: by hour or minute it is not built (each is of one day)")
        if cohort is None:
            if level:
                b.notes.append(Note("CALC_NOT_IN_TOTALS", f"average(...) goes over the cohorts of a cohort or calendar key: empty in the subtotal "
                                    f"rows by {b.by[-1].name}, which have none"))
                return empty
            raise Conflict("average(...) goes over the cohorts of a cohort or calendar key of `by` (cohort_month, month), and `by` has none")
        v = c.x.transform(put)
        w = c.target.transform(put) if c.target is not None else None
        ok = t.and_(*(t.not_(t.is_null(t.paren(x))) for x in (v, w) if x is not None), complete(c.x))
        over = [i for i, key in enumerate(by) if key.kind in cohort or (key.kind == "clock" and "date" in cohort)]         # and the labels they tell (a month its number in the year) with them
        others = part([k for i, k in enumerate(keys) if i not in over and all(i in series(by, o, cal) for o in over)] + ko)
        if w is None:
            return wrap(t.window(t.agg("avg", t.case([(ok, v)])), others))
        weights = t.window(t.agg("sum", t.case([(ok, w)])), others)
        return wrap(t.div(t.window(t.agg("sum", t.case([(ok, t.times(t.paren(v), t.paren(w)))])), others), t.func("nullif", weights, t.lit(0))))

    def shrink(c: CalcCall, empty: exp.Expr) -> exp.Expr:
        """shrunk(x, n) among the rows of the same date (the key a rank goes within; `by` without another key: every row),
        or of the same values of the keys it names (calcs_shrunk.py)."""
        assert c.target is not None
        if whole and not level:
            b.notes.append(Note("CALC_NOT_IN_TOTALS", f"shrunk(...) pulls a row's rate towards the rates of the rows beside it: empty in {whole}"))
            return empty
        if any(_calc(n) for x in (c.x, c.target) for n in x.walk()):
            raise Conflict("shrunk(x, n): x and n are measures or formulas of measures, without a calculation over the rows")
        ks = within(c)
        k, x, n = len(hidden), t.fresh(c.x), t.fresh(c.target)
        value = wrap(shrunk_sql_t(x, n, part(ks), hidden))
        if shrunks is not None:         # `intervals`: its credible interval reads the same sums (credible.py)
            shrunks.append(Shrunk(k, x, n, value))
        return value

    def streak(c: CalcCall, used: Sequence[Inst]) -> exp.Expr:
        """streak(c), current_streak(c): the run of whole periods in which the condition holds (calcs_streak.py)."""
        word = "current_streak" if c.current else "streak"
        refused(c, word)
        if (j := at) is None or by[j].kind == "clock":
            if level:
                b.notes.append(Note("CALC_NOT_IN_TOTALS", f"{word}(...) goes along a date, a cohort or a step of life: empty in the subtotal rows by "
                                    f"{b.by[-1].name}, which have none"))
                return exp.cast(exp.Null(), "INTEGER")
            raise Conflict(f"{word}(...) goes along a date, a cohort or a step of life of `by` (month, cohort_month, life_week), and `by` has none"
                           + (" (by hour or minute it is not built)" if any(key.kind == "clock" for key in b.by) else ""))
        if not one_way(word):
            return exp.cast(exp.Null(), "INTEGER")
        if c.current and by[j].kind != "date":
            raise Conflict(f"{word}(...) is the run that the last whole period ends: it goes along a date of the rows (month, week, day), and `by` has {by[j].name}")
        lived = b.cell_lived_t([t.col(k, quoted=False) for k in keys]) if b.curve_axis is not None else []
        if (said := period_note(b, by[j], word, used)) is not None and str(said) not in map(str, b.notes):
            b.notes.append(said)
        return wrap(streak_sql_t(c, b, by, cols, j, c.x.transform(put), [*dict.fromkeys(w for i in used for w in b.whole_t(i, j)), *lived], used, [*ko], pre, hidden))

    def chain(c: CalcCall, empty: exp.Expr) -> exp.Expr:
        """survival(x, n) or projected(x): along the step of life of `by`, over the cohorts of its cohort key."""
        axes = chain_axes(keys, b.by, b.m.calendar) if not level or b.curve_axis is not None or any(key.kind == "life" for key in b.by) else None
        if axes is None:
            if level:
                b.notes.append(Note("CALC_NOT_IN_TOTALS", f"{c.kind}(...) goes along a step of life over the cohorts of a cohort key: empty in the "
                                    f"subtotal rows by {b.by[-1].name}, which have no such keys"))
                return empty
            raise Conflict(f"{c.kind}(...) goes along a step of life (life_month), or a key of an axis, over the cohorts of a cohort key (cohort_month): "
                           f"`by` needs both")
        if why := steps_cut(b.by, b.m.calendar, c.kind):
            if not level:
                raise Conflict(why)
            b.notes.append(Note("CALC_NOT_IN_TOTALS", f"{why}: empty in the subtotal rows by {', '.join(key.name for key in b.by)}"))
            return empty
        assert chains is not None
        axes = replace(axes, others=(*axes.others, *also))
        refused_inside(c)
        start = c.target.transform(put) if c.target is not None else None
        lived = b.cell_lived_t([t.col(k, quoted=False) for k in keys]) if b.curve_axis is not None else []        # along an axis a row may be of a step only a part of its cohort has lived
        refused_along(b, c.kind, [*read(c.x), *(read(c.target) if c.target is not None else [])])
        known = t.and_(*([t.not_(t.paren(est))] if est is not None else []), *lived, complete(c.x))
        return chains.add("survival" if c.kind == "survival" else "projected", axes, c.x.transform(put), start, known,
                          c.band, c.level, c.tail)
    _whole_formula(e)
    return e.transform(put)


def whole_rows(b: _Builder, exprs: list[exp.Expr], insts: dict[Inst, str], only: int | None = None) -> exp.Expr:
    """Over an answer row's keys: whether these expressions are whole in the row: every instance they read counts
    only days that are known, and all the days of the row (builder/observed.py). TRUE when every row is. `only`: of the periods
    of one key of `by`."""
    return t.and_(*(_whole_conds(b, exprs, insts, only) or [t.lit(True)]))


def _whole_conds(b: _Builder, exprs: list[exp.Expr], insts: dict[Inst, str], only: int | None = None) -> list[exp.Expr]:
    """The conditions of whole_rows; none when every row is whole. `only`: of the periods of one key of `by` (whole_t)."""
    alias = {a: i for i, a in insts.items()}
    read = dict.fromkeys(alias[c.name] for e in exprs for c in e.find_all(exp.Column) if not c.table and c.name in alias)
    return list(dict.fromkeys(c for i in read for c in b.whole_t(i, only)))


def _whole_formula(e: exp.Expr) -> None:
    """rank(x, ..., all_levels) is ranked after the rows of every level are stacked: it is the whole formula, not a part of one."""
    top = e
    while isinstance(top, exp.Paren):
        top = top.this
    if any(c.levels for n in e.walk() if (c := _calc(n)) is not None and n is not top):
        raise Conflict("rank(..., all_levels) ranks the rows of every level once they are stacked: it is a formula of its own "
                       "(rk: \"rank(sales, category, all_levels)\"), not a part of another")
