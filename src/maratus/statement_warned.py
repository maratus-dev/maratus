"""What a statement counts for the notes of warned.py, once its parts are written: sub-selects that read the parts' CTEs, for the statement
`run` sends (probe.py). Not in a sample (its counts are the sample's), an experiment, a merge of small groups, nor where the database plans a CTE
again at each read (`counts_orphans`)."""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from fractions import Fraction
from typing import TYPE_CHECKING, Literal

from sqlglot import exp

from . import sqltree as t
from .errors import QueryError
from .formula import parse_reference
from .model import Model
from .model.counters import counters_read, falls_of
from .model.experiments import names as names_of
from .resolve import Inst, _show
from .sketches import quantile_at
from .statement_inner import _groups_query
from .statement_missing import coded, codes_said, with_value
from .statement_types import reads_cte
from .totals import _marks
from .warned import BEYOND, Alone, Counting, Crossed, End, Fell, LeftUnits, NotRanked, Skipped, Summed, Tied, Warned, names

MOST_KEYS = 12           # a breakdown by more keys names no group

if TYPE_CHECKING:
    from .statement_parts import Parts
    from .statement_types import Scan


def _counts(parts: Parts) -> bool:
    """Whether the statement counts anything for these notes."""
    q = parts.q
    return parts.tally is not None and parts.b.d.counts_orphans and q.sample is None and parts.model.trial is None and not parts.merge and not q.influence


def count_warnings(parts: Parts) -> None:
    """Adds to the statement's `hoisted.warned` what its notes need counted."""
    if parts.model.trial is not None:
        _left_units(parts, parts.model.trial.name)
        return
    codes = codes_said(parts)
    if parts.tally is None or not _counts(parts):
        return
    warned = parts.tally.warned
    _skipped(parts, warned)
    if not parts.q.approximate:
        _summed_distinct(parts, warned)
    _tied(parts, warned)
    for i in parts.insts:
        _alone(parts, i, warned)
        _fell(parts, i, warned)
        _crossed(parts, i, warned)
    for what, part, key in codes:
        _counting(warned, what, with_value(key), t.table(part), where=_fine(parts))
    _not_ranked(parts, warned)


def _not_ranked(parts: Parts, warned: list[Counting]) -> None:
    """NOT_RANKED: of the rows the trimmed parts read, those without what the trim ranks. Only where every measure of the note reads the fact's
    rows as they are, and not of a fact without a guest by the data profile: the count is one more read of the rows."""
    b = parts.b
    for (mod, fact), said in b.not_ranked.items():
        if parts.model.modifiers[mod].per is None and parts.model.facts[fact].guests == 0:       # the profile's word is enough
            continue
        scans = [(s, members) for s, members in parts.trimmed if s.trim and (s.trim[0], b.fact(members[0]).name) == (mod, fact)]
        asked = {i for i in parts.insts if i.trim and not b.nest(i) and (i.trim[0], b.fact(i).name) == (mod, fact)}       # a nested one reads no fact itself
        if not scans or asked != {i for _, members in scans for i in members} or not all(reads_cte(s.source, f"f_{s.fact}") for s, _ in scans):
            continue
        empty, ranked = t.is_null(b.trim_key_t(mod)), t.not_(t.is_null(b.trim_key_t(mod)))
        each = [t.select([t.alias(t.agg("count"), "n", quoted=False)], s.source, where=t.and_(*(c for c in s.conds if c != ranked), t.fresh(empty))) for s, _ in scans]
        _counting(warned, NotRanked(str(said), parts.hoisted is not None), [t.agg("sum", t.col("n", "u", quoted=False))], t.subquery(t.union_all(each), "u"))


def _left_units(parts: Parts, experiment: str) -> None:
    """VARIANTS_MIXED and UNITS_UNKNOWN, read from the part of one row that counts those units for the answer's rows: on every database, since an answer without
    rows would tell nobody where they went."""
    if parts.hoisted is None or parts.q.sample is not None or parts.q.influence:
        return
    whys: tuple[Literal["mixed", "unknown"], ...] = ("mixed", "unknown")
    for why in whys:
        for part, members in [*((p.name, p.members) for p in parts.parts), *((p.name, p.members) for p in parts.lookups)]:
            for i in (i for i in members if i.measure == names_of(experiment)[why]):
                _counting(parts.hoisted.warned, LeftUnits(experiment, why), [t.agg("max", t.col(parts.insts[i]))], t.table(part))


def _fine(parts: Parts) -> exp.Expr | None:
    """The rows of a part that are of the breakdown, where the part has the total rows in it (`one_scan`)."""
    marks = sorted({j for _, ks in _marks(parts.q) for j in ks}) if parts.one_scan else []
    return t.and_(*(t.compare(t.col(f"t{j}", quoted=False), "=", t.lit(0)) for j in marks)) if marks else None


def limit_tied(parts: Parts, rows: exp.Select, order: Sequence[exp.Ordered], merge: bool) -> None:
    """TIED_AT_CUT of `limit` in an answer with total rows, which cuts the breakdown inside it (`rows`, cut here BEYOND rows later): the rows of the breakdown ranked by `sort`
    alone. Without total rows the statement `run` sends reads it off the answer's own rows (probe.py)."""
    from .probe import LIMITED, limit_tie, tied_rows  # its module imports the request and the statement's types: imported when used
    if parts.tally is None or parts.hoisted is not None or parts.tally.aside or not _counts(parts) or (what := limit_tie(parts.model, parts.q, ())) is None:
        return
    rows.set("limit", exp.Limit(expression=t.lit(what.limit + BEYOND)))
    ranked = t.select([t.alias(t.window(t.func("row_number"), order=[o.copy() for o in order]), "__r", quoted=False),
                       *tied_rows(what, [o.copy() for o in order[:len(what.sort) + int(merge)]], merge)], t.subquery(rows, "a"))
    last = [t.agg("max", t.case([(t.compare(t.col("__r", quoted=False), "=", t.lit(what.limit)), t.col(c, quoted=False))])) for c in LIMITED]
    _counting(parts.tally.warned, what, last, t.subquery(ranked, "z"))


def _skipped(parts: Parts, warned: list[Counting]) -> None:
    """EMPTY_SKIPPED: the rows of each part an average reads and those with a value, in all, and in the group with the smallest share of them. A part with
    the total rows in it (`one_scan`) is read by its finest rows."""
    q = parts.q
    for part, i, js in parts.valued:
        keys = tuple(q.by[j] for j in js) if len(js) <= MOST_KEYS else ()
        what = Skipped(_show(i), str(parts.model.measures[i.measure].agg).replace("_", " "), parts.b.fact(i).name, coded(parts.model, i.measure), keys)

        def rows() -> exp.Expr:
            return t.col("__h", quoted=False)

        def valued(i: Inst = i) -> exp.Expr:
            return t.col(valued_name(parts.insts[i]))
        where = _fine(parts)
        named = names(len(warned), what)
        half = t.case([(t.and_(t.compare(valued(), ">", t.lit(0)), t.compare(t.times(valued(), t.lit(2)), "<", rows())), t.lit(1))], t.lit(0))
        sums = [t.agg("sum", rows()), t.agg("sum", valued()), *([t.agg("sum", t.case([(t.compare(valued(), ">", t.lit(0)), t.lit(1))], t.lit(0))), t.agg("sum", half)] if keys else [])]
        whole = t.select([t.alias(x, n) for x, n in zip(sums, named, strict=False)], t.table(part), where=where)
        if not keys:
            warned.append(Counting(whole, what))
            continue
        order = [t.ordered(t.div(t.cast(valued(), "DOUBLE"), rows())), t.ordered(rows(), desc=True), *(t.ordered(t.col(f"k{j}", quoted=False)) for j in js)]
        own = [rows(), valued(), *(t.col(f"k{j}", quoted=False) for j in js)]
        ranked = t.select([*(t.alias(x, n) for x, n in zip(own, named[4:], strict=True)), t.alias(t.window(t.func("row_number"), order=order), "__r", quoted=False)],
                          t.table(part), where=t.and_(*([fine] if (fine := _fine(parts)) is not None else []), t.compare(valued(), ">", t.lit(0))))
        least = t.join(t.subquery(ranked, "g"), t.compare(t.col("__r", "g", quoted=False), "=", t.lit(1)), "LEFT")
        warned.append(Counting(t.select([*(t.col(n, "a") for n in named[:4]), *(t.col(n, "g") for n in named[4:])], t.subquery(whole, "a"), joins=[least]), what))


def _tied(parts: Parts, warned: list[Counting]) -> None:
    """TIED_AT_CUT: the units of one score on both sides of each trim's cut, read from the scores it ranks. A cap brings equal scores to one
    value, and a threshold pooled over the two sides of a comparison is no rank of either: not counted."""
    b, trims, model = parts.b, parts.trims, parts.model
    for trim, name in trims.names.items():
        mod = model.modifiers[trim[0]]
        if mod.kind == "cap" or trim in trims.scored or trims.partner(trim) is not None or (trim[1].window and name not in parts.made):
            continue
        units = f"values of {mod.per}" if mod.per is not None else model.entity.table if model.entity else "entities"
        keys = [f"k{j}" for j in b.kept(trims.ranks[trim])]
        ends: list[tuple[End, float | None]] = [("drop_largest", mod.drop_largest), ("drop_above", mod.drop_above), ("drop_below", mod.drop_below)]
        for end, at in ends:
            if at is not None:
                warned.append(_ties(len(warned), name, keys, Tied(mod.name, str(mod.measure), units, end, str(at))))


def _ties(j: int, name: str, keys: Sequence[str], what: Tied) -> Counting:
    """The units of the trim `name` numbered by their score within each group (__r; of n, __m): the cut lies after the unit of one number, the
    last on its lower side (`drop_largest`: the last left out), and falls into a tie when the scores equal to that unit's go on past it. A quantile q = a / d
    lies at the position q (n - 1) from 0, so the unit is found in whole numbers: a product in floats may miss it by one."""
    def c(n: str) -> exp.Column:
        return t.col(n, quoted=False)

    def within() -> list[exp.Expr]:
        return [c(k) for k in keys]
    down = what.end == "drop_largest"
    ranked = t.select([t.alias(t.window(t.func("row_number"), partition=within(), order=[t.ordered(c("__s"), down)]), "__r", quoted=False),
                       t.alias(t.window(t.func("rank"), partition=within(), order=[t.ordered(c("__s"), down)]), "__k", quoted=False),
                       t.alias(t.window(t.agg("count"), partition=[*within(), c("__s")]), "__t", quoted=False),
                       t.alias(t.window(t.agg("count"), partition=within()), "__m", quoted=False)], t.table(f"{name}s"))
    if down:
        cut: exp.Expr = t.compare(c("__r"), "=", t.lit(int(what.at)))
    else:
        q = Fraction(what.at)
        before, upto = t.times(t.paren(t.minus(c("__r"), t.lit(1))), t.lit(q.denominator)), t.times(c("__r"), t.lit(q.denominator))
        place = [t.times(t.paren(t.minus(c("__m"), t.lit(1))), t.lit(q.numerator)) for _ in range(2)]
        cut = (t.and_(t.compare(before, "<=", place[0]), t.compare(place[1], "<", upto)) if what.end == "drop_above"
               else t.and_(t.compare(before, "<", place[0]), t.compare(place[1], "<=", upto)))
    past = t.minus(t.minus(t.plus(c("__k"), c("__t")), t.lit(1)), c("__r"))          # the equal scores after the unit
    upto_it = t.plus(t.minus(c("__r"), c("__k")), t.lit(1))                            # ... and up to it, itself among them

    def summed(x: exp.Expr) -> exp.Expr:
        return t.agg("sum", t.case([(t.and_(t.once(cut), t.compare(t.once(past), ">", t.lit(0))), x)], t.lit(0)))
    columns = [summed(t.lit(1)), summed(c("__t")), summed(t.once(past) if what.end == "drop_above" else upto_it), t.agg("sum", t.case([(t.compare(c("__r"), "=", t.lit(1)), t.lit(1))], t.lit(0)))]
    return Counting(t.select([t.alias(x, n) for x, n in zip(columns, names(j, what), strict=True)], t.subquery(ranked, "z")), what)


def _alone(parts: Parts, i: Inst, warned: list[Counting]) -> None:
    """VERSION_ALONE: of the records whose last version an instance of the version before the last would count, those that have no other. Not
    where its rows are met through a bridge, ranked by a trim or read on the days of a window: they are counted there otherwise."""
    b = parts.b
    if i.version != "previous" or b.nest(i) or b.missing(i)[1] or i.trim or i.window or (v := b.fact(i).versions) is None:
        return
    if (alone := b.version_alone(i)) is None or b.origin(i) not in b.names or b.source(i) != b.origin(i):
        return
    last = replace(i, version=None if v.default == "last" else "last")
    one = t.agg("max", t.case([(t.compare(t.column(alone), "=", t.lit(1)), t.lit(1))], t.lit(0)))
    records = t.select([t.alias(one, "__one", quoted=False)], t.table(b.source(i)), where=t.and_(*b.conds_t(last)), group_by=[t.column(c) for c in b.record_columns(v)])
    _counting(warned, Alone(_show(i), _show(last)), [t.agg("count"), t.agg("sum", t.col("__one", "r", quoted=False))], t.subquery(records, "r"))


def _fell(parts: Parts, i: Inst, warned: list[Counting]) -> None:
    """COUNTER_FELL: of the readings of a counter among the rows of an instance, those below the one known before. Not where `_alone` does not count, nor
    of an instance another statement reads the rows of (one of another anchor)."""
    b, x = parts.b, parts.model.measures[i.measure]
    if not x.base or not (read := list(counters_read(b.fact(i), x.expr, x.where))) or i in b.rolled or b.missing(i)[1] or i.trim or i.window:
        return
    if b.origin(i) not in b.names or b.source(i) != b.origin(i):
        return
    for c in read:
        fell = t.compare(t.column(c.fell), "=", t.lit(1))
        compared = t.or_(t.fresh(fell), t.not_(t.is_null(t.column(c.name))))
        columns = [t.agg("sum", t.case([(cond, t.lit(1))], t.lit(0))) for cond in (compared, fell)]
        what = Fell(_show(i), c.of, c.reset, falls_of(c.name))
        named = [t.alias(v, n) for v, n in zip(columns, names(len(warned), what), strict=True)]
        conds = b.conds_t(i)
        warned.append(Counting(t.select(named, t.table(b.source(i)), where=t.and_(*conds) if conds else None), what))


def _crossed(parts: Parts, i: Inst, warned: list[Counting]) -> None:
    """COUNTER_GAP: the readings of a counter's growth whose reading before is from before the eve of the row's period (of the request, or a calendar key of `by`), so that a whole
    day of what they add lies before it, and the keys whose last reading in the request's period is before its last day. Where `_fell` counts."""
    b, x = parts.b, parts.model.measures[i.measure]
    if not x.base or i in b.rolled or b.missing(i)[1] or b.origin(i) not in b.names or b.source(i) != b.origin(i) or not b.gap_columns(i):
        return
    d, (lo, hi), keys = b.d, b.days_counted(i), [parts.q.by[j] for j in b.kept(i) if b.by[j].kind == "date"]
    f, conds = b.fact(i), b.conds_t(i)
    for c in counters_read(f, x.expr, x.where):
        grew = t.not_(t.is_null(t.column(c.name)))
        starts = [*([d.date_t(lo)] if lo else []), *b.starts_t(i)]
        gap = t.and_(t.fresh(grew), t.or_(*(t.compare(d.as_date_t(t.column(c.since)), "<", d.shift_t(s, -1, "day")) for s in starts)))
        columns = [t.agg("sum", t.case([(grew, t.lit(1))], t.lit(0))), t.agg("sum", t.case([(gap, t.lit(1))], t.lit(0))), t.agg("sum", t.case([(t.fresh(gap), t.column(c.name))])), t.lit(0)]
        if lo is not None and hi is not None and hi < b.as_of:         # the period is over: the counters by their last reading in it with a growth known
            each = t.select([t.alias(t.agg("max", t.column("__date")), "__last", quoted=False)], t.table(b.source(i)), where=t.and_(*(t.fresh(y) for y in conds), t.fresh(grew)),
                            group_by=[t.column(k) for k in f.sequence])
            columns[3] = t.scalar(t.select([t.agg("count")], t.subquery(each, "z"), where=t.compare(t.col("__last", "z", quoted=False), "<", d.date_t(hi))))
        what = Crossed(_show(i), c.of, " and ".join(f.sequence), "the period" if not keys else f"its {keys[0]}" if len(keys) == 1 else "a period of its row", str(hi))
        named = [t.alias(v, n) for v, n in zip(columns, names(len(warned), what), strict=True)]
        warned.append(Counting(t.select(named, t.table(b.source(i)), where=t.and_(*(t.fresh(y) for y in conds)) if conds else None), what))


def valued_name(alias: str) -> str:
    """The column of a part with the number of its rows that have a value of the instance `alias`."""
    return f"__n{alias}"


def counts_rows(parts: Parts, s: Scan, i: Inst) -> bool:
    """Whether the rows of the part are the fact's, counted for these notes: not groups, a funnel's starts, nor rows of a rollup, a state or a bridge."""
    b = parts.b
    return not (not _counts(parts) or s.per is not None or s.funnel or s.entity_level or i in b.rolled or b.state(i) or b.bridged_keys(i))


def skips_empties(parts: Parts, s: Scan, i: Inst) -> bool:
    """Whether the rows without a value of the instance are counted in its part (EMPTY_SKIPPED): an average, a median or a quantile of the rows of
    a scan. Not of a column the model says is never empty (`not_null`), nor where the measure's own CASE without ELSE leaves the rows out, as a `where`.
    Any measure whose value reads codes of missing answers."""
    b, x = parts.b, parts.model.measures[i.measure]
    if not counts_rows(parts, s, i) or not x.expr:
        return False
    chosen = re.search(r"\bcase\b", x.expr, re.IGNORECASE) and not re.search(r"\belse\b(?!\s+null\b)", x.expr, re.IGNORECASE)
    return bool(coded(parts.model, i.measure)) or (x.agg == "avg" or quantile_at(x.agg) is not None) and x.expr not in b.fact(i).not_null and not chosen


def _counting(warned: list[Counting], what: Warned, columns: Sequence[exp.Expr], source: exp.Expr, joins: Sequence[exp.Join] = (), where: exp.Expr | None = None) -> None:
    named = [t.alias(c, n) for c, n in zip(columns, names(len(warned), what), strict=True)]
    warned.append(Counting(t.select(named, source, where=where, joins=list(joins)), what))


def _distinct_under(model: Model, i: Inst) -> str | None:
    """The distinct count a nested sum adds up over its groups, as a reference counted in the instance's context; None for any other instance."""
    if i.per is None or i.per[1] != "sum":
        return None
    x = model.measures[i.measure]
    if not x.nested:
        return i.measure if x.agg == "count_distinct" else None
    r = parse_reference(str(x.of), frozenset(model.measures))
    return str(x.of) if r is not None and not r.mods and model.measures[r.name].agg == "count_distinct" else None


def _summed_distinct(parts: Parts, warned: list[Counting]) -> None:
    """DISTINCT_SUMMED: the part of each nested sum of a distinct count beside that count in the same rows, a statement of its own."""
    from .statement import _statement  # the statement this is a part of: imported when used
    b, q, model = parts.b, parts.q, parts.model
    for name, members in [*((p.name, p.members) for p in parts.parts), *((p.name, p.members) for p in parts.lookups)]:
        for i in members:
            if i.per is None or (of := _distinct_under(model, i)) is None or i.over_dates or i.own_days or i.anchor is not None:
                continue
            x = model.measures[i.per[0]]
            inner, ctx, pers, added = _groups_query(model, q, b, i, x, of, None, None)
            if len(added) < len(pers):       # broken down by its own groups: each row is one of them
                continue
            keys = inner.by[:len(inner.by) - len(added)]
            try:
                sql, _, empty = _statement(model, replace(inner, by=keys, per=q.per, mature=tuple(k for k in q.mature if k in keys)), parts.tables, parts.dialect, ctx=ctx, info={})
            except QueryError:       # the measure alone is refused by these keys: the answer stands without the note
                continue
            if empty:
                continue
            ours = t.subquery(t.select([t.alias(t.agg("sum", t.col(parts.insts[i])), "__a", quoted=False)], t.table(name)), "a")
            itself = t.subquery(t.select([t.alias(t.agg("sum", t.col(of, "s")), "__b", quoted=False)], t.subquery(sql, "s")), "b")
            _counting(warned, Summed(x.name, of, x.pers, bool(keys)), [t.col("__a", "a", quoted=False), t.col("__b", "b", quoted=False)], ours, [t.join(itself, how="CROSS")])
