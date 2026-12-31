"""The inner statements of a statement: the model's small groups (min_group) and the groups of a nested measure."""
from __future__ import annotations

import datetime as dt
from dataclasses import replace
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .builder.clock import of_instants
from .builder.lookups import _adds
from .builder.sql import agg_t
from .calc_words import _calc
from .calcs_along import dated
from .dates import splits
from .dialect import DuckDB
from .each import started
from .errors import Conflict
from .formula import build as build_formula
from .formula import parse_formula, parse_reference
from .model import ENTITY, Measure, Model, cohort_grain
from .model.splits import CANCELLED, SIZE
from .moved_groups import row_keys_t, unmoved
from .notes import Note
from .request import PER_ENTITY, PER_GRAIN, PER_OWN, Query, RollupUse, inner_key
from .resolve import Inst, Resolver, _Ctx, _show, context
from .statement_ctes import SharedRows, _empty_part
from .zero_groups import groups_note


def _small(model: Model, q: Query, tables: dict[str, str], dialect: DuckDB, built: dict[str, dt.date | None] | None = None,
           used: list[RollupUse] | None = None, shared: SharedRows | None = None) -> exp.CTE:
    """CTE `small`: the keys of the rows of the breakdown where the model's min_group fails (or cannot be told); `shared`:
    the fact rows it reads alike with the answer's statement (SharedRows)."""
    from .statement import _statement  # the statement these are parts of: imported when used
    f = parse_formula(str(model.min_group), frozenset(model.measures))
    refs = list(dict.fromkeys(r.name + "".join(f"@{m}" for m in r.mods) for r in f.refs))
    mine: list[RollupUse] = []
    # under a sample, the condition reads the sample's values as they are (an inner statement's), as a guard does
    first, _, _ = _statement(model, replace(q, measures=tuple(refs), sort=None, limit=None, totals=False, min_group=False, having=()), tables, dialect,
                             built=built, used=mine, info=None if q.sample is None else {}, shared=shared)
    if used is not None:
        used.extend(replace(u, rows="the model's minimum group") for u in mine)
    texts = [r.name + "".join(f"@{m}" for m in r.mods) for r in f.refs]
    # a sum's value rounded as a dimension from a measure is (_adds): `small` is read by each part, computed again on Trino
    # and ClickHouse, and a group at the threshold must be small in all of them or in none
    cols: list[exp.Expr] = [dialect.steady_t(t.col(m)) if _adds(model, m) else t.col(m) for m in texts]
    keys = [t.alias(t.col(n, "s"), f"k{j}", quoted=False) for j, n in enumerate(q.by)]
    return t.cte("small", t.select([*keys, t.alias(t.lit(1), "__small", quoted=False)], t.subquery(first, "s"),
                                   where=t.not_(t.func("coalesce", build_formula(f, cols), t.lit(False)))))


def _groups_query(model: Model, q: Query, b: _Builder, i: Inst, x: Measure, of: str, other: tuple[int, tuple[int, ...], bool] | None,
                  frame: tuple[str, tuple[int, ...]] | None) -> tuple[Query, _Ctx, list[str], list[str]]:
    """(the inner statement's request, the context `of` is counted in there, the keys of `per`, those of them added to the
    kept keys) of a nested measure `x` over `of`, as the instance `i` of it is counted (_nest_part)."""
    js = b.kept(i)
    keys = [q.by[j] for j in js if not (i.own_days and b.by[j].kind == "date")]       # those are told by the day, once it is moved
    ends = [keys[j] for j in frame[1]] if frame else []         # the answer's periods the windows end in: not groups
    pers = [PER_ENTITY if per == ENTITY else PER_OWN + per if i.shift and not i.own_days and model.calendar.unit(per) and splits(per, i.shift) else PER_GRAIN + per if per in ends else per
            for per in x.pers]
    added = [per for per in pers if per not in keys]
    held = [j for j in (other[1] if other else ()) if q.by[j] in pers]
    inner = replace(q, measures=(of, SIZE) if x.split else (of,), by=(*keys, *added), filters=tuple(b.filters(i)), on_axes=tuple(b.on_axes(i)), on_parts=tuple(b.on_parts(i)), filter_trees=tuple(w for _, w in b.filter_trees(i)), sort=None, limit=None,
                    totals=False, subtotals=(), sets=(), fill=False, min_group=False, kept=q.kept if other else None, of_shown=q.of_shown and other is not None, merging=None, having=(), formulas=(), per=(*q.per, *added),
                    left_out=False, other=(other[0], tuple(j for j in other[1] if j not in held), other[2]) if other else None, frame=frame,
                    cells=tuple(k.name for k in b.left_cohorts(js)),
                    mature=tuple(dict.fromkeys((*(k for k in q.mature if k in keys), *(per for per in pers if cohort_grain(per))))))
    # the kept keys are the inner statement's keys, `per` is added to them: @total and @by of the instance are done
    ctx = replace(context(i, x.pers), whole=(), keep=None, split=x.name if x.split else None)
    if i.own_days:
        inner = unmoved(b, i, inner)
    return inner, ctx, pers, added


def _anchor_query(q: Query, b: _Builder, i: Inst, frame: tuple[str, tuple[int, ...]] | None) -> tuple[str, Query]:
    """(the measure, the inner statement's request) of an instance of another anchor: the request, its kept keys and
    filters, under that anchor (_nest_part)."""
    js = b.kept(i)
    keys = [q.by[j] for j in js]
    name = i.per[0] if i.per else i.measure       # a nested measure over a base measure: the nested measure, counted there
    return name, replace(q, measures=(name,), by=tuple(keys), filters=tuple(b.filters(i)), on_axes=tuple(b.on_axes(i)), on_parts=tuple(b.on_parts(i)),
                         filter_trees=tuple(w for _, w in b.filter_trees(i)), sort=None, limit=None, totals=False, subtotals=(), sets=(),
                         # not filled: its windows end on the rows of the answer (`frame`), those `fill` and a forecast add too
                         fill=False, min_group=False, kept=None, of_shown=False, merging=None, having=(), formulas=(), anchor=i.anchor, left_out=False, other=None, frame=frame,
                         cells=tuple(k.name for k in b.left_cohorts(js)),     # the cohort keys left out (@total(cohort_month)): its rows are judged by them
                         mature=tuple(k for k in q.mature if k in keys))      # the cohorts of a nested measure around this one, where it keeps them


def counts_instants(model: Model, q: Query, tables: dict[str, str], dialect: DuckDB, b: _Builder, i: Inst) -> bool:
    """Whether the instance counts rows at instants, whose clock skips an hour in spring (clock.py): not one that is empty
    (SEMANTICS section 7). One counted by an inner statement: whether a measure under it does there, broken down by its
    `per` too, as section 7 tells which of them are empty."""
    if not b.nest(i):
        return of_instants(b.fact(i)) and not b.missing(i)[1]
    if not any(of_instants(f) for f in b.facts_of(i)):
        return False
    if i.anchor is not None:
        (name, inner), ctx, model = _anchor_query(q, b, i, None), context(i), started(model, i.anchor)
    else:
        x = model.measures[i.measure]
        name = str(x.of)
        inner, ctx, _, _ = _groups_query(model, q, b, i, x, name, None, None)
    r = Resolver(model, inner.guards, inner.period, inner.reads())
    r.ref(name, ctx)
    under = _Builder(model, inner, tables, dialect)
    return any(counts_instants(model, inner, tables, dialect, under, j) for j in r.insts)


def _asks_for_no_rows(model: Model, inner: Query, tables: dict[str, str], dialect: DuckDB, x: Measure, ctx: _Ctx) -> list[Note]:
    """The note of a nested measure whose formula asks for the groups that have no rows (zero_groups.py)."""
    r = Resolver(model, inner.guards, inner.period, inner.reads())
    formula = r.ref(str(x.of), ctx)
    from .statement import lifts_period  # the statement these are parts of: imported when used
    b = _Builder(model, inner, tables, dialect)
    b.lifted = lifts_period(b, r.insts, ctx)
    note = groups_note(model, b, x, formula, r.insts)
    return [] if note is None else [note]


def _nest_part(model: Model, q: Query, tables: dict[str, str], dialect: DuckDB, b: _Builder, i: Inst, p: str, alias: str,
               other: tuple[int, tuple[int, ...], bool] | None = None, frame: tuple[str, tuple[int, ...]] | None = None,
               per_entity: bool = False, shared: SharedRows | None = None, named: bool = False,
               detail: bool = False) -> tuple[list[exp.CTE], list[int], list[Note], exp.Expr | None]:
    """(CTEs, positions of `by` it is broken down by, notes, the FROM item of its entities' values or None) of an
    instance counted by an inner statement: a nested measure
    over a formula, per a calendar grain or per several keys: the inner statement counts `of` in the instance's context
    broken down by the kept keys and by `per` (the entity, dimensions, calendar grains); then `agg` over the groups'
    non-empty values, the groups without a value of every key of `per` left out. A measure of another anchor: the inner
    statement is the request (its kept keys and filters) under that anchor, its rows the part's rows.
    `other` (Query.other): the answer merges its small groups, and the inner statement merges theirs the same way: the
    groups of the row is_other are the values of `per` over all its small groups, the part has the column ko. A key
    of the answer that is a key of `per` too keeps its values inside (each small country a group), emptied here.
    `frame` (Query.frame): the measure has a window over dates, on it or in its formula: the windows under it end on the
    answer's rows, and a period of `per` that is a key of those rows too is a key of its own inside (PER_GRAIN): the
    days of the window ending on the row's day.
    A period of `per` that the shift of the measure would cut or merge is that of the rows' dates before it (PER_OWN).
    `per_entity` (`intervals`): of a nested measure per entity, the inner statement is a CTE of its own, which the part
    and the FROM item of each entity's value (k0 ..., __entity, "v<alias>") both read. `shared`: the fact rows it
    reads alike with the answer's statement (SharedRows; not under another anchor, whose rows are its own). `named`: the
    inner statement a CTE of its own, `{p}_n`, read by the groups' noise too (statement_groups.py)."""
    from .statement import _statement  # the statement these are parts of: imported when used
    if i.stratum is not None:       # its rows those of one stratum of the sample
        q = replace(q, sampling=replace(q.sampling, stratum=i.stratum))
    js = b.kept(i)
    if i.anchor is not None:
        name, inner = _anchor_query(q, b, i, frame)
        sql, notes, empty = _statement(started(model, i.anchor), inner, tables, dialect, ctx=context(i), info={}, keyed=True)
        if empty:
            return [_empty_part(model, b, p, js, alias)], js, notes, None
        cols = [*(_key(t.col(q.by[j], "s"), j) for j in js), t.alias(t.col(name, "s"), alias), t.alias(t.lit(1), "__h", quoted=False)]
        return [t.cte(p, t.select(cols, t.subquery(sql, "s")))], js, notes, None
    x = model.measures[i.measure]
    _along_per(model, x, [q.by[j] for j in js])
    inner, ctx, pers, _ = _groups_query(model, q, b, i, x, str(x.of), other, frame)
    held = [j for j in (other[1] if other else ()) if q.by[j] in pers]
    if i.own_days and _holds(model, str(x.of), "current_streak"):
        raise Conflict(f"{_show(i)}: its groups are the days before the shift, and current_streak(...) ends at the last day known now, not at the shifted one; "
                       f"not built: ask for the current run without the shift, or with an earlier `as_of`")
    if i.own_days and other is not None:
        raise Conflict(f"{_show(i)}: goes over days of a state, or of windows, moved by its shift; not built where small groups are merged (\"min_group\": false, or without `others`)")
    if inner.period and inner.period[0] > inner.period[1]:      # the shift finds no day for the days of `period` (30 and 31 March, a month back)
        return [_empty_part(model, b, p, js, alias)], js, [], None
    told: dict[str, Any] = {}
    sql, notes, empty = _statement(model, inner, tables, dialect, ctx=ctx, info=told, scaled=b.scaled_inside(i),
                                   shared=shared)
    if empty:
        return [_empty_part(model, b, p, js, alias, other is not None)], js, notes, None
    notes = [*notes, *_asks_for_no_rows(model, inner, tables, dialect, x, ctx)]
    if detail:              # the inner groups themselves (drill_nested.py): one row per group, with the inner value
        return [t.cte(f"{p}_n", sql)], js, notes, None
    v = t.col(str(x.of), "s")
    ko = [] if other is None else [t.col("__ko", "s")]
    key: dict[int, exp.Expr] = {j: t.case([(t.compare(t.col("__ko", "s"), "=", t.lit(0)), t.col(q.by[j], "s"))]) if j in held else t.col(q.by[j], "s") for j in js if not (i.own_days and b.by[j].kind == "date")}
    # the parts of a change add up to it only with the rows without a value of `per`, a group of their own
    # ... and a calendar key of rows that all have a date has a value: not asked, as DuckDB would ask it of the month of each row
    asked = [per for per in pers if not (told.get("dated") and inner_key(model, per).kind == "date")]
    grouped: exp.Expr | None = None if x.split or not asked else t.and_(*(t.not_(t.is_null(t.col(per, "s"))) for per in asked))
    if i.own_days:
        moved, known = row_keys_t(b, i, js, t.col("day", "s"))
        key, grouped = {j: {**key, **moved}[j] for j in js}, known if grouped is None else t.and_(grouped, known)
    cols = [*(_key(key[j], j) for j in js), *(t.alias(c, "ko", quoted=False) for c in ko), t.alias(_cancelled(v) if x.split else agg_t(str(x.agg), v, dialect, b.sketches_of(i)), alias),
            t.alias(t.agg("count"), "__h", quoted=False)]
    group = [*key.values(), *ko] if js else []
    if per_entity and not named and PER_ENTITY not in pers and other is None:      # per another dimension: each entity's share of the groups' values
        part = t.cte(p, t.select(cols, t.table(f"{p}_n", "s"), where=grouped, group_by=group))
        values = _group_shares(model, q, tables, dialect, i, p, alias, replace(inner, by=(*inner.by, PER_ENTITY), per=(*inner.per, PER_ENTITY)), ctx,
                               js, grouped, shared)
        return [t.cte(f"{p}_n", sql), part], js, notes, values
    if named:
        return [t.cte(f"{p}_n", sql), t.cte(p, t.select(cols, t.table(f"{p}_n", "s"), where=grouped, group_by=group))], js, notes, None
    if not (per_entity and pers == [PER_ENTITY] and other is None):
        return [t.cte(p, t.select(cols, t.subquery(sql, "s"), where=grouped, group_by=group))], js, notes, None
    own = [*(_key(key[j], j) for j in js), t.alias(t.col(PER_ENTITY, "s"), "__entity", quoted=False), t.alias(v, f"v{alias}")]
    return ([t.cte(f"{p}_n", sql), t.cte(p, t.select(cols, t.table(f"{p}_n", "s"), where=grouped, group_by=group))], js, notes,
            t.subquery(t.select(own, t.table(f"{p}_n", "s"), where=grouped), "r"))


def _cancelled(v: exp.Expr) -> exp.Expr:
    """The parts of a change added up, 0 where they cancel: the rest of doubles added up is not 0, and a share of it is any number."""
    total = t.agg("sum", v)
    left = t.compare(t.func("abs", total), "<=", t.times(t.lit(CANCELLED), t.agg("sum", t.col(SIZE, "s"))))
    return t.case([(left, t.lit(0.0))], t.fresh(total))


def _key(x: exp.Expr, j: int) -> exp.Alias:
    """A key of the part, as its column k<j>."""
    return t.alias(x, f"k{j}", quoted=False)


def _group_shares(model: Model, q: Query, tables: dict[str, str], dialect: DuckDB, i: Inst, p: str, alias: str, by_entity: Query, ctx: _Ctx,
                  js: list[int], grouped: exp.Expr | None, shared: SharedRows | None) -> exp.Expr | None:
    """The FROM item of each entity's share of the groups' values of a nested measure per another dimension (`intervals`:
    a sum or an average of the groups' totals, noise.grouped_total): an inner statement broken down by the entity too
    (`by_entity`) gives each entity's value in each group; for an average, divided by the number of groups with a value in
    the row, read from the part's inner statement (`{p}_n`). One row per (keys, group, entity), k0 ..., __entity,
    "v<alias>", or None when there are none. The rows without an entity of a group are one unit (the inner statement adds
    them up)."""
    from .statement import _statement  # the statement these are parts of: imported when used
    x = model.measures[i.measure]
    sql, _, empty = _statement(model, by_entity, tables, dialect, ctx=ctx, info={}, shared=shared)
    if empty:
        return None
    v = t.col(str(x.of), "s")
    keys = [t.col(q.by[j], "s") for j in js]
    counted = t.subquery(t.select([*(_key(k, j) for k, j in zip(keys, js)), t.alias(t.agg("count", v), "__g", quoted=False)], t.table(f"{p}_n", "s"),
                                  where=grouped, group_by=keys), "gk")
    share: exp.Expr = t.cast(v, "DOUBLE")
    if x.agg == "avg":
        share = t.div(share, t.func("nullif", t.cast(t.col("__g", "gk", quoted=False), "DOUBLE"), t.lit(0)))
    cols = [*(_key(k, j) for k, j in zip(keys, js)), t.alias(t.col(PER_ENTITY, "s"), "__entity", quoted=False), t.alias(share, f"v{alias}")]
    join = (t.join(counted, t.and_(*(dialect.same_t(k, t.col(f"k{j}", "gk", quoted=False)) for k, j in zip(keys, js))), "INNER") if keys
            else t.join(counted, how="CROSS"))
    return t.subquery(t.select(cols, t.subquery(sql, "s"), joins=[join], where=grouped), "r")


def _along_per(model: Model, x: Measure, keys: list[str]) -> None:
    """Refuses a nested measure per a step of life (or an axis) over a formula that goes along the rows (running, payback,
    ...) in a breakdown by another step or axis that the step of `per` does not tell: the inner statement's calculations would go along
    the answer's, not `per` (`payback_month` per life_month by life_week). By a longer step (the quarter of those months) it is a label of the group."""
    if x.of is None or not _along_rows(model, str(x.of)):
        return
    steps = [k for k in x.pers if k not in (ENTITY,) and not cohort_grain(k) and inner_key(model, k).kind in ("life", "axis")]
    other = [k for k in keys if k not in steps and inner_key(model, k).kind in ("life", "axis")]
    laid = [inner_key(model, k) for k in dict.fromkeys([*keys, *(k for k in x.pers if k != ENTITY)])]
    at = [laid[j].name for j in dated(laid, model.calendar)]
    if steps and other and not set(at) <= set(steps):
        raise Conflict(f"{x.name} is counted per {steps[0]} over {x.of}, which goes along the rows of {steps[0]} (running, payback, ...): "
                       f"by {other[0]} as well, " + (f"it would go along {at[0]}" if len(at) == 1 else f"{' and '.join(at)} cut each other") +
                       f"; leave {other[0]} out of `by`")


def _along_rows(model: Model, ref: str) -> bool:
    """Does the measure a reference names hold a calculation along the rows (running, first, payback, ...), in its formula
    or a formula under it?"""
    r = parse_reference(ref, frozenset(model.measures))
    x = model.measures.get(r.name) if r else None
    if x is None or x.agg is not None or not x.expr:
        return False
    f = parse_formula(x.expr, frozenset(model.measures))
    return any(_calc(n) for n in f.tree.walk()) or any(_along_rows(model, s.name) for s in f.refs)


def _holds(model: Model, ref: str, word: str) -> bool:
    """Whether the measure a reference names calls the word in its formula, or in a formula under it."""
    r = parse_reference(ref, frozenset(model.measures))
    x = model.measures.get(r.name) if r else None
    if x is None or x.agg is not None or not x.expr:
        return False
    f = parse_formula(x.expr, frozenset(model.measures))
    return any(n.name.lower() == word for n in f.tree.find_all(exp.Anonymous)) or any(_holds(model, s.name, word) for s in f.refs)


def _other_anchor(r: Resolver, i: Inst) -> bool:
    """Whether the instance, or a measure under it (a nested measure's `of`), counts its lives from another anchor: an
    inner statement of its own, a request under that anchor, which the answer's small groups are not merged in."""
    if i.anchor is not None or not r.model.measures[i.measure].nested:
        return i.anchor is not None
    _, under = r.inner(i)
    return any(_other_anchor(under, j) for j in under.insts)


def _frame(b: _Builder, i: Inst, rows: str, name: str) -> tuple[list[exp.CTE], tuple[str, tuple[int, ...]]]:
    """(the CTE to add, if any, and Query.frame) for the inner statement of a nested measure with a window over dates: the
    calendar keys of the answer's rows its windows end on, at the positions that statement has them. `rows`: where they
    are read, g in the answer's own statement, else the frame this statement was given (as it is when nothing moves)."""
    js = b.kept(i)
    have = range(len(b.by)) if b.q.frame is None else b.q.frame[1]
    cal = [j for j in js if b.by[j].kind == "date" and j in have]
    at = tuple(js.index(j) for j in cal)
    if not cal:
        return [], ("", ())
    if b.q.frame is not None and list(at) == cal:
        return [], (rows, at)
    return [t.cte(name, t.select([_key(t.col(f"k{j}", rows, quoted=False), n) for j, n in zip(cal, at)], t.table(rows), distinct=True))], (name, at)
