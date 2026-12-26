"""The rows behind one cell of an answer (drill-through), and the members of a dimension that explain a change of a
measure between `period` and the period before it.

Drill-through: the request and the cell's keys give the statement of the answer cut down to that cell, and instead of
aggregating the rows of the measure's fact it returns them, with the same conditions, life window, trim and shift: what
Power BI's "show records" and Cube's drill members (an ungrouped query over the measure's rows) give, in one statement.
The changes are a request of the engine itself: the measure now and `@shift`ed back, their difference and its share of
the whole's difference by the dimension, the largest differences first (Tableau Pulse's top contributors, Power BI's
"explain the increase"). See docs/design/drill-and-changes.md.
"""
from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .allowed import _day, _lit_t
from .builder import _Builder
from .caveats import caveat_notes
from .dialect import DialectLike, DuckDB
from .dialect import dialect as get_dialect
from .errors import Conflict, QueryError, UnknownDimension, _dimension_words, _suggest, dated
from .formula import FormulaError, parse_reference
from .model import ENTITY, IDENT, STATES, Model, ModelError, Unit, with_paths
from .model.joined import short
from .model.private import counts_private, entity_private
from .model.total_rows import told_apart
from .model.versions import tells_versions
from .notes import Note
from .request import OTHER, PER_ENTITY, SUBTOTAL, TOTAL, Compiled, Key, Query, key_of, parse, request_paths, with_anchor, with_formulas
from .resolve import Inst, Resolver, _show
from .sampling import prepared_sample
from .statement import _statement
from .statement_types import Drill, Scan, Trims

MAX_ROWS = 10_000           # the most rows behind a cell one call returns
UNITS: tuple[Unit, ...] = ("day", "week", "month", "quarter", "year")
CHANGE, SHARE, SIZE = "__change", "__share", "__size"     # the formulas of a request for changes, renamed in the answer
ADDITIVE_NODES = (exp.Add, exp.Sub, exp.Neg, exp.Paren, exp.Column, exp.Identifier)


def _c(name: str, table: str | None = None) -> exp.Column:
    """A column of the engine's own names (unquoted): r.__day, x.__entity."""
    return t.col(name, table, quoted=False)


def shown_t(b: Any, i: Inst) -> exp.Expr:
    """The value of a measure on a row, as the rows behind a cell show it: of a private column, 1 where the row has one."""
    x = b.m.measures[i.measure]
    value: exp.Expr = b.value_t(i)
    return t.case([(t.not_(t.is_null(value)), t.lit(1))]) if x.agg == "count_distinct" and counts_private(b.m, x) else value


@dataclass(frozen=True, slots=True)
class Cell:
    """What the statement of a request reads instead of its answer: the rows of `fact` behind one cell (statement.Drill)."""
    fact: str
    columns: tuple[str, ...]                 # dimensions shown on each row
    targets: tuple[Inst, ...]                # the base measures whose values each row shows
    names: tuple[str, ...]                   # the output columns: the entity, the date, the anchor, the columns, the values
    keep: tuple[bool, bool]                  # whether the entity and the anchor are shown
    where: tuple[tuple[int, exp.Expr], ...]  # (position in `by`, condition on the key's column r.k<j>)
    limit: int | None                        # None: every row, unordered (a difference's rows on one side read them all)

    def rows(self, b: _Builder, groups: dict[Scan, list[Inst]], trims: Trims, ctes: list[exp.CTE]) -> exp.Expr:
        found = [(s, ms) for s, ms in groups.items() if any(t in ms for t in self.targets)]
        if not found:
            raise Conflict(f"rows: {', '.join(map(_show, self.targets))} has no rows behind the cell: its fact has no link to a dimension it reads "
                           f"(the answer is empty there, with a note)")
        if len(found) > 1 or not all(t in found[0][1] for t in self.targets):
            raise Conflict(f"rows: the measures {', '.join(map(_show, self.targets))} are read from different rows; ask for the rows of each")
        s, _ = found[0]
        date = "__date0" if "__date0" in b.names.get(s.source.name, ()) else "__date"      # a shifted copy keeps the row's own date
        cols: list[exp.Expr] = [*(t.alias(e, f"k{j}", quoted=False) for j, e in s.keys),
                                t.alias(_c("__entity"), "__entity", quoted=False), t.alias(_c(date), "__day", quoted=False),
                                t.alias(_c("__anchor"), "__anchor", quoted=False),
                                *(t.alias(t.col(f"__d_{c}"), f"x{n}", quoted=False) for n, c in enumerate(self.columns)),
                                *(t.alias(shown_t(b, i), f"v{n}", quoted=False) for n, i in enumerate(self.targets))]
        unit = b.trim_key_t(s.trim[0]) if s.trim else _c("__entity")      # what the trim leaves out: the entity, or a value of its `per`
        if unit.name != "__entity":      # never aliased as __entity: ClickHouse reads an alias first
            cols.append(t.alias(unit, "__unit", quoted=False))
        src: exp.Expr = t.subquery(t.select(cols, s.source, where=t.and_(*s.conds) if s.conds else None), "r")
        carried = [*(f"k{j}" for j, _ in s.keys), "__entity", "__day", "__anchor", *(f"x{n}" for n in range(len(self.columns)))]
        values = [f"v{n}" for n in range(len(self.targets))]
        if s.trim:             # the entities the trim leaves out of the cell's group (a cap: their rows scaled to the threshold)
            js = [j for j, _ in s.keys if j in b.kept(trims.ranks[s.trim])]

            def on() -> exp.Expr:
                conds: list[exp.Expr] = []
                if js:
                    same = b.same_keys_t("x", "r", js)
                    assert same is not None
                    conds.append(same)
                conds.append(t.compare(_c("__entity", "x"), "=", _c("__entity" if unit.name == "__entity" else "__unit", "r")))
                return t.and_(*conds)
            joined = t.join(t.table(trims.names[s.trim], "x"), on(), "LEFT")
            if b.m.modifiers[s.trim[0]].kind == "cap":
                kept: list[exp.Expr] = [*(t.alias(_c(c, "r"), c, quoted=False) for c in carried),
                                        *(t.alias(t.times(_c(v, "r"), t.func("coalesce", _c("__f", "x"), t.lit(1))), v, quoted=False) for v in values)]
                src = t.subquery(t.select(kept, src, joins=[joined]), "r")
            else:
                kept = [t.alias(_c(c, "r"), c, quoted=False) for c in [*carried, *values]]
                src = t.subquery(t.select(kept, src, joins=[joined], where=t.is_null(_c("__hit", "x"))), "r")
        mine = {j for j, _ in s.keys}          # a key the measure is not broken down by (@total) does not cut its rows
        conds = [cond for j, cond in self.where if j in mine]       # a literal node: a value may hold braces
        shown: list[exp.Expr] = [*([_c("__entity", "r")] if self.keep[0] else []), _c("__day", "r"),
                                  *([_c("__anchor", "r")] if self.keep[1] else []),
                                  *(t.col(f"x{n}", "r", quoted=False) for n in range(len(self.columns))),
                                  *(t.col(v, "r", quoted=False) for v in values)]
        out = [t.alias(c, n) for c, n in zip(shown, self.names)]
        # the order chooses the rows a limit keeps; without one (a difference's rows, ordered as a whole) it would only cost
        order = [] if self.limit is None else [t.ordered(c) for c in [_c("__day", "r"), _c("__entity", "r"), *(t.col(v, "r", quoted=False) for v in values)]]
        tree = t.select(out, src, where=t.and_(*conds) if conds else None, order_by=order, limit=self.limit + 1 if self.limit is not None else None)
        return t.with_(tree, *b.mark_ctes_t(), *b.lookup_ctes_t(), *ctes)


@dated
def compile_rows(model: Model, query: Query | dict[str, Any], cell: dict[str, Any], measure: str | None = None,
                 columns: tuple[str, ...] | list[str] | None = None, limit: int = 100, tables: dict[str, str] | None = None,
                 dialect: DialectLike = None) -> Compiled:
    """The statement of the rows behind one cell of the request's answer: `cell` maps keys of `by` to the row's values (a
    row of `result.dicts()` will do: its measures and flags are read as such); a key of `by` it leaves out, or one its
    is_total flag marks, is added up, as in a total row. `measure`: a measure of the request (the first by default), a
    base measure or a formula whose base measures read the same rows. Each row: the entity, the date, the anchor (for a
    cohort measure), the dimensions in `columns` (the measure's `drill` list when there are none), and each base measure's
    value on it, what its aggregate adds up. At most `limit` rows, ordered by date and entity; the statement reads one
    more, so that a cut can be told."""
    q = query if isinstance(query, Query) else parse(model, query)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= MAX_ROWS:
        raise QueryError(f"rows: limit is a whole number from 1 to {MAX_ROWS}")
    return drill(model, q, cell, measure, columns, limit, tables, dialect).compiled


def _default_drill(model: Model, name: str) -> tuple[str, ...]:
    """The measure's `drill` list: its columns shown by default when a request gives none."""
    try:
        ref = parse_reference(name, frozenset(model.measures))
    except FormulaError:
        return ()
    x = model.measures.get(ref.name) if ref is not None else None
    return x.drill if x is not None else ()


@dataclass(frozen=True, slots=True)
class Drilled:
    """The rows behind a cell compiled, and what a caller reads of them: the fact, the base measures shown, and the
    names of the entity's column (None: not shown), the date's, the columns' and the values'."""
    compiled: Compiled
    fact: str
    targets: tuple[Inst, ...]
    entity: str | None
    date: str
    columns: tuple[str, ...]
    values: tuple[str, ...]
    additive: bool                           # every value adds up to the cell by a sum: a sum or a count (a nested sum of them)
    kind: str = "fact"                       # fact | window | state | funnel | nested


def drill(model: Model, q: Query, cell: dict[str, Any], measure: str | None, columns: tuple[str, ...] | list[str] | None, limit: int | None,
          tables: dict[str, str] | None, dialect: DialectLike) -> Drilled:
    """compile_rows for a parsed request; `limit` None: every row, unordered."""
    name = q.measures[0] if measure is None else measure
    if not isinstance(name, str):
        raise QueryError("rows: measure is a measure's name, with modifiers if any")
    model = with_anchor(with_formulas(request_paths(model, q), q.formulas), q.anchor)
    if columns is None:
        columns = _default_drill(model, name)
    if not isinstance(columns, (list, tuple)) or not all(isinstance(c, str) for c in columns) or len(set(columns)) != len(columns):
        raise QueryError("rows: columns is a list of distinct dimensions")
    cols = tuple(columns)
    try:
        model = with_paths(model, list(cols))
    except ModelError as e:          # a path through a role the model does not have: an unknown dimension
        raise UnknownDimension(f"rows: {e}") from e
    if q.as_of is None:
        q = replace(q, as_of=model.default_as_of())
    assert q.as_of is not None
    model = model.at(q.as_of)           # {as_of} in the model's conditions: this request's day, as in its answer
    by, where = _cell(model, q, cell, get_dialect(dialect))
    # a calendar is whole by what it cannot reach, as in the answer: by the keys that pick the cell (a total row adds the others up)
    r = Resolver(model, False, q.period, (by, q.reads()[1]))
    r.ref(name)
    targets = tuple(r.insts)
    kind, fact = _drilled(model, targets, name)
    caveats = caveat_notes(model, replace(q, measures=(name,), by=by, having=()), extra=cols)
    if kind == "nested":
        if cols:
            raise Conflict("rows: the rows of a nested measure are its inner groups; a column of the fact is not one value of a group: "
                           "leave `columns` out")
        d = get_dialect(dialect)
        sub = replace(q, measures=(name,), by=by, sort=None, limit=None, totals=False, subtotals=(), sets=(), having=(), fill=False, min_group=False,
                      guards=False, rank_guards=q.ranks_guarded, sort_groups=False)
        model, sub = prepared_sample(model, sub, tables or {}, d)
        cells = {k: cell[k] for k in by}
        names, plan = _nested_plan(model, sub, targets, cells, limit, q.guards)
        sql, notes, _ = _statement(model, sub, tables or {}, d, built={}, used=[], drill=plan)
        notes = [n for n in notes if n.code != "GUARD_OFF"]       # a guard inside empties a group's value; the measure's own is not read
        compiled = Compiled(d.finish(sql), tuple(names), (*notes, *caveats), (), q.as_of, q.period, q.cohort, q.snapshot, q.anchor, q.entity)
        return Drilled(compiled, "", targets, plan.entity, plan.date, (), (plan.value_out,), False, "nested")
    assert fact is not None
    for c in cols:
        _column(model, fact, c)
    f = model.facts[fact]
    ent = model.entity
    anchor = any(i.life for i in targets) or bool(q.cohort) or any(key_of(model, k).kind in ("cohort", "life", "stage") for k in by)
    date = short(f.date, cols, "date")
    hidden = entity_private(model)
    keep = (bool(f.entity) and not hidden, bool(ent and f.entity and anchor and ent.anchor != f.date))      # the entity table's own rows: the date is the anchor
    days = kind == "state"
    step_names: tuple[str, ...] = ()
    key_name: str | None = None
    if kind == "funnel":
        fn = model.funnels[model.measures[targets[0].measure].funnel[0]]      # type: ignore[index]
        step_names = tuple(s for s, _ in fn.steps)
        key_name = fn.per if fn.per != ENTITY and fn.per not in cols else None
    names = [*([short(f.entity, cols, "entity")] if keep[0] else []), date,
             *([ent.anchor if ent and ent.anchor and IDENT.fullmatch(ent.anchor) else "anchor"] if keep[1] else []), *(["days"] if days else []),
             *([key_name] if key_name else []), *cols, *step_names, *(_show(i) for i in targets)]
    if len(set(names)) != len(names):
        raise QueryError(f"rows: two columns of the rows would have the same name ({', '.join(names)}): leave a dimension out of `columns`")
    sub = replace(q, measures=(name,), by=by, sort=None, limit=None, totals=False, subtotals=(), sets=(), having=(), fill=False, min_group=False,
                  guards=False, rank_guards=q.ranks_guarded, sort_groups=False)
    d = get_dialect(dialect)
    cells = {k: cell[k] for k in by}
    if kind == "window":
        from .drill_window import WindowRows
        rows: Drill = WindowRows(fact, cols, targets, tuple(names), keep, cells, tuple(where), limit)
    elif kind == "state":
        from .drill_state import StateRows
        rows = StateRows(fact, cols, targets, tuple(names), keep, cells, tuple(where), limit)
    elif kind == "funnel":
        from .drill_funnel import FunnelRows
        rows = FunnelRows(fact, cols, targets, tuple(names), keep, cells, tuple(where), limit, step_names, key_name)
    else:
        rows = Cell(fact, cols, targets, tuple(names), keep, tuple(where), limit)
    model, sub = prepared_sample(model, sub, tables or {}, d)
    sql, notes, _ = _statement(model, sub, tables or {}, d, built={}, used=[], drill=rows)
    notes = [n for n in notes if n.code not in ("GUARD", "GUARD_OFF")]       # guards hide a value, never a row
    if (unsaid := _unsaid(model, targets, hidden and bool(f.entity))) is not None:
        notes.append(unsaid)
    compiled = Compiled(d.finish(sql), tuple(names), (*notes, *caveats), (), q.as_of, q.period, q.cohort, q.snapshot, q.anchor, q.entity)
    width = len(targets)
    additive = all((i.per[1] == "sum" if i.per else True) and model.measures[i.measure].agg in ("sum", "count") for i in targets)
    return Drilled(compiled, fact, targets, names[0] if keep[0] else None, date, cols, tuple(names[-width:]), additive, kind)


def _unsaid(model: Model, targets: tuple[Inst, ...], entity: bool) -> Note | None:
    """What of the rows is private, in words (`entity`: whose they are); a column by no name."""
    counted = [_show(i) for i in targets if (x := model.measures[i.measure]).agg == "count_distinct" and counts_private(model, x)]
    said = [*(["whose row each is"] if entity else []), *([f"the values {', '.join(counted)} counts (1: the row has one)"] if counted else [])]
    return Note("PRIVATE", f"not shown in these rows, being private in the model: {' and '.join(said)}") if said else None


def _drilled(model: Model, targets: tuple[Inst, ...], name: str) -> tuple[str, str | None]:
    """(the kind of rows behind a cell, the fact whose rows they are) of the targets, refused where the rows of a cell
    are not rows of one fact or a combination is not built yet."""
    kinds: set[str] = set()
    facts: set[str] = set()
    for i in targets:
        x = model.measures[i.measure]
        if x.nested:
            if i.over_dates:
                raise Conflict(f"rows: {_show(i)} is a nested measure with a window over dates; its inner groups of each row's window "
                               f"are not built yet")
            if i.own_days:
                raise Conflict(f"rows: {_show(i)} goes over days of a state moved by its shift; its inner groups are not built yet; ask for the rows without the shift")
            if i.anchor is not None:
                raise Conflict(f"rows: {_show(i)} is a nested measure of another anchor (@anchor), counted by an inner statement of that anchor; "
                               f"its rows are not built yet")
            kinds.add("nested")
            continue
        if x.funnel:
            if model.funnels[x.funnel[0]].time(i.measure) is not None:
                raise Conflict(f"rows: {_show(i)} is a funnel's time to convert, not a step: its rows are the keys' paths with their times; "
                               f"not built yet")
            kinds.add("funnel")
            facts.add(str(x.fact))
            continue
        if i.window:
            if x.on in STATES:
                raise Conflict(f"rows: {_show(i)} is a window over dates of a state (read: {x.on}); its rows would be the state's intervals on "
                               f"each day of the window, not built yet")
            if i.anchor is not None:
                raise Conflict(f"rows: {_show(i)} is a window over dates of another anchor (@anchor), counted by an inner statement; not built yet")
            kinds.add("window")
            facts.add(str(x.fact))
        elif x.on in STATES:
            if i.per is not None:
                raise Conflict(f"rows: {_show(i)} is a nested measure over a state (read: {x.on}); its groups are counted by an inner statement "
                               f"of the state's intervals, not built yet")
            if i.anchor is not None:
                raise Conflict(f"rows: {_show(i)} is a state of another anchor (@anchor), counted by an inner statement; not built yet")
            kinds.add("state")
            facts.add(str(x.fact))
        else:
            if i.anchor is not None:
                raise Conflict(f"rows: {_show(i)} is counted from another anchor (@anchor), an inner statement; its rows are not built yet")
            kinds.add("fact")
            facts.add(str(x.fact))
    if len(kinds) > 1:
        raise Conflict(f"rows: the measures {', '.join(map(_show, targets))} are read from different rows ({', '.join(sorted(kinds))}); "
                       f"ask for the rows of each")
    kind = kinds.pop()
    if kind == "funnel":
        ref = parse_reference(name, frozenset(model.measures))
        step = model.measures.get(ref.name) if ref is not None else None
        if ref is None or step is None or step.funnel is None or len(targets) != 1 or targets[0].measure != ref.name:
            raise Conflict(f"rows: {name} is a formula over a funnel's step: its rows are not the step's keys; ask for the step itself")
    if kind == "nested":
        ref = parse_reference(name, frozenset(model.measures))
        nested = model.measures.get(ref.name) if ref is not None else None
        if ref is None or nested is None or not nested.nested or len(targets) != 1 or targets[0].measure != ref.name:
            raise Conflict(f"rows: {name} is a formula over a nested measure: its rows are not the inner groups; ask for the nested measure itself")
        return kind, None
    if len(facts) != 1:
        raise Conflict(f"rows: {', '.join(map(_show, targets))} are measures of different facts ({', '.join(sorted(facts))}); ask for the rows of each")
    return kind, facts.pop()


def _nested_plan(model: Model, q: Query, targets: tuple[Inst, ...], cells: dict[str, Any],
                 limit: int | None, guards: bool) -> tuple[list[str], Any]:
    """The columns and the plan of the inner groups of a nested measure: one column per key of `per` (the entity key
    named as the entity table names it) and the inner formula's value."""
    from .drill_nested import NestedRows
    i = targets[0]
    x = model.measures[i.measure]
    ent = model.entity
    groups: list[tuple[str, str, str]] = []
    names: list[str] = []
    entity_out: str | None = None
    date_out = ""
    for per in x.pers:
        if per == ENTITY and entity_private(model):
            raise Conflict(f"rows: the rows of {_show(i)} are its values per entity, and who the entity is is private (`private` in the model)")
        if per == ENTITY:
            src, out = PER_ENTITY, (ent.key if ent is not None else "entity")
            entity_out = out
        else:
            src = out = per
            try:
                if key_of(model, per).kind in ("date", "cohort"):
                    date_out = out
            except QueryError:
                pass
        groups.append((src, src, out))
        names.append(out)
    value_out = str(x.of)
    names.append(value_out)
    if len(set(names)) != len(names):
        raise QueryError(f"rows: two columns of the inner groups would have the same name ({', '.join(names)})")
    plan = NestedRows("", (), targets, tuple(names), cells, limit, tuple(groups), value_out, value_out, entity_out, date_out, guards)
    return names, plan


def _column(model: Model, fact: str, name: str) -> None:
    """A dimension shown on each row: one value per row of the fact."""
    dim = model.dimensions.get(name)
    if dim is None:
        raise UnknownDimension(f"rows: unknown dimension {name!r} in columns", _suggest(name, _dimension_words(model, calendar=False)))
    f = model.facts[fact]
    if not model.reachable(f, dim):
        raise Conflict(f"rows: {fact} has no link to {name}")
    if model.many(f, dim):
        raise Conflict(f"rows: {name} has several values for a row of {fact} (through a bridge); ask for the rows with a cell by {name} instead")


def _cell(model: Model, q: Query, cell: dict[str, Any], d: DuckDB) -> tuple[tuple[str, ...], list[tuple[int, exp.Expr]]]:
    """The keys of `by` that pick the cell (the others are added up) and a condition on each."""
    if not isinstance(cell, dict):
        raise QueryError("rows: cell is a mapping of the keys of `by` to the row's values")
    if cell.get(OTHER):
        raise Conflict(f"rows: the row {OTHER} merges groups of the breakdown; ask without `others` (with \"min_group\": false) for their own rows")
    if q.shown and cell.get(TOTAL):
        raise Conflict(f"rows: the row {TOTAL} counts the rows shown alone; ask for the rows of one of them, or with \"totals\": true for every row's")
    known = {*q.by, *q.measures, TOTAL, OTHER, *(SUBTOTAL + k for k in q.by)}
    if odd := [k for k in cell if k not in known]:
        raise QueryError(f"rows: cell names {', '.join(map(repr, odd))}, not a key of `by` ({', '.join(q.by) or 'none'})")
    rolled = {k for k in q.by if cell.get(TOTAL) or cell.get(SUBTOTAL + k) or k not in cell}
    by = tuple(k for k in q.by if k not in rolled)
    return by, [(j, _condition(model, key_of(model, k), cell[k], _c(f"k{j}", "r"), d)) for j, k in enumerate(by)]


def _condition(model: Model, k: Key, v: Any, column: exp.Expr, d: DuckDB) -> exp.Expr:
    """A condition on the key's column (`r.k0 = 'DE'`), that keeps the rows of a key's value as the answer shows it
    (its JSON text too: a date as ISO text, the bin below the first edge as "-Infinity")."""
    if v is None:
        return t.is_null(column)
    match k.kind:
        case "date" | "cohort" | "own":
            try:
                day = v.date() if isinstance(v, dt.datetime) else v if isinstance(v, dt.date) else dt.date.fromisoformat(str(v))
            except ValueError as e:
                raise QueryError(f"rows: cell.{k.name} is a date, not {v!r}") from e
            return t.compare(column, "=", _lit_t(day))
        case "clock":
            try:
                at = v if isinstance(v, dt.datetime) else dt.datetime.fromisoformat(str(v))
            except ValueError as e:
                raise QueryError(f"rows: cell.{k.name} is a time (2026-03-01T09:00:00), not {v!r}") from e
            if at.tzinfo is not None:
                raise QueryError(f"rows: cell.{k.name} is a time on the clock on the wall, without a zone, as the answer shows it, not {v!r}")
            return t.compare(column, "=", d.wall_clock_t(at))
        case "life" | "axis" | "part":
            if isinstance(v, bool) or not isinstance(v, (int, float)) or (isinstance(v, float) and not math.isfinite(v)) or v != int(v):
                raise QueryError(f"rows: cell.{k.name} is a whole number, not {v!r}")
            return t.compare(column, "=", t.lit(int(v)))
        case "stage" | "entity":
            return t.compare(column, "=", _lit_t(str(v)))
        case "dimension":
            dim = model.dimensions[k.name]
            if dim.below and (v == "-Infinity" or (isinstance(v, float) and v == float("-inf"))):
                first = dim.first_edge
                return t.compare(column, "<", _lit_t(first))     # the bin below the first edge is minus infinity
            if not isinstance(v, (str, int, float, bool, dt.date)):
                raise QueryError(f"rows: cell.{k.name} is a value of the answer, not {v!r}")
            if dim.value_type == "date":           # a date of the answer as JSON has it: ISO text
                v = _day(f"rows: cell.{k.name}", v)
            return t.compare(column, "=", _lit_t(v.date() if isinstance(v, dt.datetime) else v))


@dated
def changes_request(model: Model, body: dict[str, Any], dimension: str, shift: Sequence[Any] | None = None,
                    limit: int = 10) -> tuple[dict[str, Any], tuple[int, Unit], bool]:
    """The request for the members of `dimension` that explain the change of the request's measure between its `period`
    and the same period `shift` (n, unit) back (by default the period just before, as long: as many whole months, else
    days): the measure in each, the change, and its share of the whole's change (only for a sum or a count, whose
    members' changes add up to the whole's), the largest changes first, at most `limit`, with the whole's row. Also the
    shift, and whether the measure adds up."""
    if not isinstance(body, dict):
        raise QueryError("changes: the request is a mapping")
    if extra := [k for k in ("by", "totals", "subtotals", "sort", "limit", "having", "sort_groups", "fill", "min_group", "candidates", "chart", "others") if k in body]:
        raise Conflict(f"changes: the request takes no {', '.join(extra)}: the dimension is the breakdown, ordered by the size of each member's change")
    if body.get("intervals") not in (None, False):
        raise Conflict("changes: the members' changes have no intervals yet: ask the request by the dimension with "
                       "`intervals` and `@delta(...)` for each member's change and its interval")
    q = parse(model, body)
    if len(q.measures) != 1:
        raise QueryError("changes: the request names one measure, the one whose change is explained")
    if q.period is None:
        raise QueryError("changes: the request needs `period`, the dates compared with the same span before (\"period\": \"last 1 month\")")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= 1000:
        raise QueryError("changes: limit is a whole number from 1 to 1000")
    m = q.measures[0]
    model = request_paths(model, {**body, "by": [dimension]})
    key = key_of(model, dimension)
    if key.kind not in ("dimension", "stage"):
        raise QueryError(f"changes: {dimension} is a calendar key, a step of life or a part of a date: the change is explained by a dimension's members (country, channel)")
    n, unit = _shift(q.period, shift)
    before = f"{m}@shift({n}, {unit})"
    adds = _additive(with_formulas(model, q.formulas), m, dimension, q.period)
    # under a trim or a cap by a quantile the change is @delta's: both periods cut at one threshold (SEMANTICS 6), the two values at their own
    delta = f"{m}@delta({n}, {unit})"
    change = delta if _one_threshold(with_formulas(model, q.formulas), delta, q.period) else f"{m} - {before}"
    formulas = {**dict(q.formulas), CHANGE: change, SIZE: f"abs({CHANGE})",
                **({SHARE: f"{CHANGE} / nullif({CHANGE}@total({dimension}), 0)"} if adds else {})}
    out = {**body, "measures": [m, before, CHANGE, *([SHARE] if adds else []), SIZE], "formulas": formulas, "by": [dimension],
           "period": [q.period[0].isoformat(), q.period[1].isoformat()], "totals": True, "sort": [SIZE, "desc"], "limit": limit, "min_group": False}
    return out, (n, unit), adds


def _shift(period: tuple[dt.date, dt.date], shift: Any, what: str = "change_by") -> tuple[int, Unit]:
    """The shift the period is compared with: given as [n, unit], or the period just before, as long (whole months: that
    many months; else days)."""
    if shift is not None:
        if (not isinstance(shift, (list, tuple)) or len(shift) != 2 or isinstance(shift[0], bool) or not isinstance(shift[0], int) or shift[0] == 0
                or shift[1] not in UNITS):
            raise QueryError(f"{what}: shift is [n, unit], n a whole number other than 0 (-1: one unit back), unit one of {', '.join(UNITS)}")
        unit: Unit = shift[1]
        return shift[0], unit
    first, last = period
    if first.day == 1 and (last + dt.timedelta(days=1)).day == 1:
        return -((last.year - first.year) * 12 + last.month - first.month + 1), "month"
    return -((last - first).days + 1), "day"


def _one_threshold(model: Model, ref: str, period: tuple[dt.date, dt.date] | None) -> bool:
    """Whether a comparison cuts its two sides at one threshold: a trim or a cap by a quantile on them (Inst.pool)."""
    r = Resolver(model, False, period)
    r.ref(ref)
    return any(i.pool or (i.trim is not None and i.trim[1].pool) for i in r.insts)


def _additive(model: Model, m: str, dimension: str, period: tuple[dt.date, dt.date] | None) -> bool:
    """Whether the members' changes of the measure add up to the whole's: a sum or a count, or sums and differences of
    them, not trimmed (outliers are ranked within each member) and not broken down through a bridge (a row in several
    members) nor by the versions of a record (each of them the whole again)."""
    r = Resolver(model, False, period)
    tree = r.ref(m)
    dim = model.dimensions.get(dimension)

    def adds(i: Inst) -> bool:
        x = model.measures[i.measure]
        many = dim is not None and x.fact is not None and (model.many(model.facts[x.fact], dim) or tells_versions(model, model.facts[x.fact], dimension)
                                                                or told_apart(model, model.facts[x.fact], dimension))
        return i.per is None and i.trim is None and x.agg in ("sum", "count") and not many
    return all(adds(i) for i in r.insts) and all(isinstance(node, ADDITIVE_NODES) for node in tree.walk())


def changes_note(m: str, shift: tuple[int, str], adds: bool) -> list[Note]:
    """What the answer of changes says besides its rows."""
    n, unit = shift
    notes = []
    if not adds:
        notes.append(Note("CHANGE_NOT_ADDITIVE", f"{m}: not a sum or a count over groups that split its rows, so the changes of the members do not add up to the change of the "
                                                 f"whole (the row {TOTAL}): no share is given"))
    notes.append(Note("CHANGE_COMPARED", f"{m} in `period` against {m}@shift({n}, {unit}), the same days {abs(n)} {unit}{'s' if abs(n) != 1 else ''} "
                                         f"{'back' if n < 0 else 'later'}; the members with the largest changes first"))
    return notes
