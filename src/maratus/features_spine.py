"""A feature table over a spine of (key, date) pairs, Feast's entity dataframe: each key as of the day before its own date
(docs/design/features.md, "A spine").

A row per pair whose key its table holds: the request as of the day before the pair's date (`point_in_time`: every fact
read up to that day), one answer per distinct date, stacked, each joined to the keys of that date. The key is the
entity's (the default) or the one dimension `by` names (a product): a plain dimension whose values a table of the model
holds; a calendar key, a step of life, a stage, an axis key, a dimension from a measure, of a state or of facts are
refused, with the reason.

The spine's keys of a day are rows of that day's answer (`Query.spine_keys`: the statement adds them, as `fill` adds
the periods of `period`), so every measure has its own value for each, as DAX evaluates each measure for each row of the
axis (SEMANTICS section 13). A key the measures that make rows have no row of (no rows of their facts up to the day):
0 for a sum, a count or a distinct count, the formula over those for a derived measure (a ratio of two zeros is empty),
empty for any other aggregate; a measure that gives values without making rows (`@ignore` of a
filter, `@total`, `@by` without the key) what it reads for the key, as in any row. Empty in such a row: a calculation over
the answer's rows. For the entity's key, in every row whichever measure made it (`Query.entity_rows`; 20 Dec 2026: the
rules held only in the rows the spine added, so a value hung on the request's other measures): empty until the entity
is one (its anchor on or before the day, and old enough for the measure's life windows, by the facts' last days of
data), as a dimension from a measure, and empty for an entity a base measure leaves out (an outlier of a trim, ranked
among every entity of the day; a condition on the entity's own dimensions). `"fill": false`: no rows added, empty
wherever the answer has no row (Feast's NULL).
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .allowed import _lit_t
from .builder.grains import grain_mark_t
from .builder.lookups import _lived_by
from .builder.samples import _bases
from .builder.sql import most_t
from .calc_words import _calc
from .compiler import _prepared, compile_query
from .derived import standing
from .derived_groups import grouping
from .dialect import DialectLike, DuckDB
from .dialect import dialect as get_dialect
from .errors import Conflict, QueryError
from .features import (
    AS_OF,
    MAX_DATES,
    SPINE_DATE,
    Features,
    Spine,
    SpineTable,
    _noted,
    _refuse_keys,
    _snapshots,
    feature_dates,
    point_in_time,
    spine_pairs,
    stacked_notes,
)
from .features import entity_key as _entity_key
from .groups_read import keep_read_columns
from .model import Dimension, Fact, Model
from .notes import Note
from .one_row import by_key
from .request import ADDED, Query, RollupUse, SpineKeys, key_of
from .resolve import Resolver

Flags = list[tuple[exp.Expr, str]]


@dataclass(frozen=True, slots=True)
class SpineKey:
    """The key of a spine's rows: the entity's key (by default), or the one dimension `by` names; its values are those
    its table holds."""
    name: str
    dim: Dimension
    entity: bool

    @property
    def held(self) -> str:
        """Where the key's values are held, as a note names it."""
        return "the entity table" if self.entity else f"the table {self.dim.table} (the values of {self.name})"


def spine_key(model: Model, by: Any) -> tuple[Model, SpineKey]:
    """The model (with a dimension of the entity's key, when it had none) and the key of the spine's rows: the entity's
    key when `by` is absent, else the one key `by` names, refused unless it is a plain dimension a table holds the values
    of."""
    if by is None:
        if model.entity is None:
            raise QueryError('spine: the model has no entity; name the key of the spine\'s rows in `by`, one dimension: ["product"]')
        model, name = _entity_key(model)
        return model, SpineKey(name, model.dimensions[name], True)
    if not isinstance(by, (list, tuple)) or len(by) != 1 or not isinstance(by[0], str):
        raise QueryError('by: a spine\'s rows have one key, the entity\'s (by default) or one dimension whose values the spine holds: ["product"]')
    name = by[0]
    own = _own_key(model)
    if own is not None and own[1] == name:
        return own[0], SpineKey(name, own[0].dimensions[name], True)
    kind = key_of(model, name).kind
    if kind != "dimension":
        raise QueryError(f"by: {name} is " + {
            "date": "a calendar key: a spine's date is each row's own, a key of `by` is a value a table holds",
            "clock": "a calendar key: a spine's date is each row's own, a key of `by` is a value a table holds",
            "cohort": "a calendar key of the cohort date: a spine's date is each row's own, a key of `by` is a value a table holds",
            "life": "a step of life, counted from each entity's anchor: not a value a table holds",
            "stage": "a stage (new or returning), which changes with the day: not a value a table holds",
            "axis": "a key of a time axis, counted from a date of each entity: not a value a table holds",
        }.get(kind, "not a dimension a table holds the values of"))
    dim = model.dimensions[name]
    if dim.measure:
        raise QueryError(f"by: {name} is a dimension from a measure ({dim.measure}): its value changes with the day it is read as of, "
                         f"not a key a table holds")
    if dim.state:
        raise QueryError(f"by: {name} is a dimension of a state: the value in force changes with the time, not a key a table holds")
    if dim.of_facts:
        raise QueryError(f"by: {name} is a dimension of facts: no table of its own holds its values")
    if dim.value_type == "date":
        raise QueryError(f"by: {name} holds dates; a spine's key is a whole number or a text, its date the day of the label")
    return model, SpineKey(name, dim, False)


def _own_key(model: Model) -> tuple[Model, str] | None:
    """entity_key's answer, or None where the model has no entity or a dimension named like the key is another one."""
    try:
        return _entity_key(model) if model.entity is not None else None
    except QueryError:
        return None


def compile_spine(model: Model, request: Mapping[str, Any], spine: Spine, dates: Any = None, tables: dict[str, str] | None = None,
                  dialect: DialectLike = None, snapshots: Mapping[Any, int] | None = None, rollups: Mapping[str, dt.date | None] | None = None,
                  one_scan: bool = True) -> Features:
    """One statement: each (key, date) of the spine with the request's features as of the day before its date (Feast's
    point-in-time join: nothing of the label's day is read), every fact read up to that day. One answer per distinct date
    of the spine (as compile_features stacks them), each joined to the spine's keys of that date that their table holds:
    a row per such pair, `spine_date` and `as_of` (the day before) in front, the key, the measures; the keys are rows of
    the answer, which adds those no measure has rows of (module docstring). `by`: absent (the entity's key) or one
    dimension. A SpineTable is read by the database (`dates`: its dates, as SpineTable.dates_sql finds them); pairs are
    written into the statement. `snapshots`: keyed by the days read (as_of), as lake_snapshots() gives them. `one_scan`: as
    compile_features takes it."""
    _refuse_keys(request)
    if request.get("having"):
        raise QueryError("having: a spine has a row per pair, each key's own values: no rows left out (filter the table of features after)")
    if request.get("min_group"):
        raise QueryError("min_group: a spine reads each key's own values: no small groups merged")
    if isinstance(spine, SpineTable):
        if dates is None:
            raise QueryError("spine: a table's dates are read from it first (engine.features does), then given as `dates`")
        keyed: dict[dt.date, list[Any]] | None = None
        days = feature_dates(dates)
    else:
        if dates is not None:
            raise QueryError("spine: each pair has its own date; give `dates` or a spine, not both")
        keyed = spine_pairs(spine)
        days = tuple(keyed)
        if len(days) > MAX_DATES:
            raise QueryError(f"spine: {len(days)} distinct dates, at most {MAX_DATES} in one statement (each is an answer of its own, stacked); "
                             f"split the spine by its dates into several calls")
    model, key = spine_key(model, request.get("by"))
    if key.name in (SPINE_DATE, AS_OF):
        raise QueryError(f"by: {key.name} is a column of a spine's feature table; the key cannot have that name")
    reads = {d: d - dt.timedelta(days=1) for d in days}           # the day each spine date is answered as of
    picked = _snapshots(snapshots, tuple(reads.values()))
    body = {**request, "by": [key.name], "min_group": False}
    d = get_dialect(dialect)
    each = d.inside()
    parts: list[exp.Expr] = []
    asked: list[Query] = []
    held_on: list[exp.Expr] = []           # each date's keys that their table holds, with the date's number
    notes: list[Note] = []
    used: list[RollupUse] = []
    columns: tuple[str, ...] = ()
    unfilled: list[str] = []
    fill = True
    for day, as_of in reads.items():
        q = point_in_time(model, {**body, AS_OF: as_of.isoformat(), **({"snapshot": picked[as_of]} if as_of in picked else {})})
        fill = q.fill
        if q.fill_values:
            raise Conflict("fill: the rows of a feature table over a spine are the keys of the spine, so no declared values are added: true or false")

        def rel(table: str, at: dt.date = as_of) -> str:
            return standing(model.at(at), table, tables, each, lambda x: each.at_version(x, picked[at]) if at in picked else x)
        own = key.dim.own_sql

        def which(day: dt.date = day, own: str = own) -> exp.Expr:
            if keyed is not None:
                return each.one_of_t(t.piece(own), [_lit_t(k) for k in keyed[day]])
            assert isinstance(spine, SpineTable)
            return exp.In(this=t.piece(own), query=exp.Subquery(this=spine.on_t(day)))

        def held(cols: list[exp.Expr], day: dt.date = day, own: str = own) -> exp.Select:
            """The spine's keys of the day that their table holds, as a SELECT of the columns given."""
            return _cut(lambda: t.select(cols, t.relation(f"{by_key(model, key.dim.table, rel(key.dim.table))} AS {key.dim.table}"), where=which(day, own), distinct=True))
        if fill:                 # rows of the day's answer: each measure has its own value for them
            q = replace(q, spine_keys=SpineKeys(held([t.alias(t.piece(own), "k0", quoted=False)])))
        if key.entity:           # every row an entity's: trims rank every entity together, one left out is empty
            q = replace(q, entity_rows=key.name)
        asked.append(q)
        if keyed is not None:
            held_on.append(held([t.alias(t.piece(own), "k0", quoted=False), t.alias(t.lit(len(asked)), "__i", quoted=False)]))
        c = compile_query(model, q, tables, each, dict(rollups) if rollups is not None else None)
        used += [u for u in c.rollups if u not in used]
        columns = (SPINE_DATE, AS_OF, *c.columns)
        notes += [n for n in _noted(c.notes) if n not in notes]
        pm, pq, _, _, _ = _prepared(model, q, each)      # the request's model (its formulas, anchor) and query, as the statement's
        empty = unfilled_measures(pm, pq) if fill else ()
        unfilled += [m for m in empty if m not in unfilled]
        flags: Flags = []      # (a condition on the key's row, its flag read once per key: __f0, ...)
        # a name longer than the database allows is cut in the day's finished statement: read, and shown, by the name it has there
        cells: dict[str, exp.Expr] = {col: t.col(each.named(col), "s") for col in c.columns if col != key.name}
        for col in pq.measures:
            cells[col] = _in_row(cells[col], col in empty, _lived(pm, pq, col, key.entity, each, rel), flags)
        entities = each.finish(held(_with_flags(own, flags)))
        part_cols: list[exp.Expr] = [t.alias(t.cast(t.lit(day.isoformat()), "DATE"), SPINE_DATE),
                                     t.alias(t.cast(t.lit(as_of.isoformat()), "DATE"), AS_OF),
                                     t.alias(t.col("k", "e", quoted=False), key.name),
                                     *(t.alias(v, each.named(col)) for col, v in cells.items())]
        parts.append(t.select(part_cols, t.subquery(t.piece(entities), "e"),
                              joins=[t.join(t.subquery(t.piece(c.sql), "s"),
                                            on=t.compare(t.col(each.named(key.name), "s"), "=", t.col("k", "e", quoted=False)), how="LEFT")]))
    keys = (SPINE_DATE, AS_OF, key.name)
    notes.insert(0, Note("SPINE", _spine_note(key, fill, unfilled)))
    if one_scan and not picked and not any(u.verdict == "read" for u in used):
        from .features_scan import SpineRows, scanned  # imported when used, as this module is
        spined = SpineRows(t.union_all(held_on) if held_on else _table_keys(model, key, spine, tables, d), days, fill)
        if (scan := scanned(model, asked, (SPINE_DATE, AS_OF), tables or {}, d, spined)) is not None:
            return Features(d.finish(scan), columns, keys, stacked_notes(notes), days, (key.name,), tuple(used), key.held, tuple(unfilled), one_scan=True)
    if d.stacks_finished:
        tree = t.select([t.star()], t.subquery(t.union_all(parts), "f"), order_by=[t.ordered(t.lit(1)), t.ordered(t.lit(3))])
    else:
        tree = t.select([t.star()], t.subquery(t.union_all(parts), "f"), order_by=[t.ordered(t.col(SPINE_DATE)), t.ordered(t.col(key.name))])
    return Features(d.joined_outside(d.around(tree)), columns, keys, stacked_notes(notes), days, (key.name,), tuple(used), key.held, tuple(unfilled))


def _table_keys(model: Model, key: SpineKey, spine: Spine, tables: dict[str, str] | None, d: DuckDB) -> exp.Select:
    """SELECT of a spine table's keys that their own table holds (k0), each with the number of its date (`__i` of features_scan's
    CTE of the dates)."""
    assert isinstance(spine, SpineTable)
    table = key.dim.table
    day = d.as_date_t(t.col(spine.date, "__sp", quoted=False))
    return _cut(lambda: t.select([t.alias(t.piece(key.dim.own_sql), "k0", quoted=False), t.alias(t.col("__i", "d", quoted=False), "__i", quoted=False)],
                    t.relation(f"{by_key(model, table, standing(model, table, tables, d))} AS {table}"), distinct=True, joins=[
                        t.join(t.relation(f"{spine.table} AS __sp"), t.compare(t.col(spine.key, "__sp", quoted=False), "=", t.piece(key.dim.own_sql))),
                        t.join(t.table("__dates", "d"), t.compare(day, "=", t.col("__spine", "d", quoted=False)))]))


def _spine_note(key: SpineKey, fill: bool, unfilled: list[str]) -> str:
    """What a feature table over a spine reads, and what a measure is where the answer has no row of the key."""
    read = "each row is as of the day before its spine_date (as_of): nothing of the label's day is read; "
    if not fill:
        return read + f'a measure is empty where the answer has no row of the {key.name} up to that day ("fill": false)'
    out = (read + f"each {key.name} of the spine is a row of that day's answer: where the measures have no rows of it (none of their facts "
           f"up to that day), a sum or a count is 0 and a derived measure its formula over those (a ratio of two zeros empty), any other "
           f"aggregate empty; a measure that reads other rows for it (a window over dates, a filter ignored) has what it reads")
    if key.entity:
        out += ("; in every row, whatever rows the other measures make: empty while the entity's anchor is after as_of, or it is too young "
                "for a life window of the measure, or a base measure leaves it out (an outlier of a trim, ranked among every entity of "
                "the day; a condition on its own dimensions)")
    if unfilled:
        out += f"; {', '.join(unfilled)}: empty there, a calculation over the answer's rows, not a value of the {key.name}'s own rows"
    return out


def _with_flags(own: str, flags: Flags) -> list[exp.Expr]:
    """The columns of the keys' own table: the key (SQL) as k, and each condition on its row as 1 or 0."""
    return [t.alias(t.piece(own), "k", quoted=False), *(t.alias(t.case([(cond, t.lit(1))], t.lit(0)), flag) for cond, flag in flags)]


def _in_row(value: exp.Expr, unfilled: bool, lived: exp.Expr | None, flags: Flags) -> exp.Expr:
    """A measure's column of the day's answer: in a row the spine's keys added, empty for a measure without a value of
    the key's own (`unfilled`); in every row, empty for an entity that is not one yet for the measure (`lived`: the
    condition on its row), whatever rows the other measures make (as a dimension from a measure: SEMANTICS section 13)."""
    conds = [*([t.compare(t.col(ADDED, "s"), "=", t.lit(0))] if unfilled else []),
             *([t.compare(t.col(_flag(flags, lived), "e"), "=", t.lit(1))] if lived is not None else [])]
    return t.case([(t.and_(*conds), value)]) if conds else value


def entity_part(model: Model, q: Query, sql: str, columns: tuple[str, ...], key: str, tables: dict[str, str], d: DuckDB,
                snapshot: int | None) -> exp.Select:
    """A feature table's answer of one date by the entity's key (compile_features, `q` the date's request, `sql` its
    statement): `as_of` in front, then its columns, a measure empty in the row of an entity that is not one yet for it
    (its anchor after as_of, too young for a life window: _lived), as over a spine, whatever rows the other measures
    make. A row without an entity keeps its values."""
    pm, pq, _, _, _ = _prepared(model, q, d)

    def rel(table: str) -> str:
        return standing(pm, table, tables, d, lambda x: d.at_version(x, snapshot) if snapshot is not None else x)

    def k() -> exp.Column:
        return t.col(d.named(key), "s")
    flags: Flags = []
    cells: dict[str, exp.Expr] = {col: t.col(d.named(col), "s") for col in columns}
    for col in pq.measures:
        if (lived := _lived(pm, pq, col, True, d, rel)) is not None:
            cells[col] = t.case([(t.or_(t.is_null(k()), t.compare(t.col(_flag(flags, lived), "e"), "=", t.lit(1))), cells[col])])
    cols = [t.alias(t.cast(t.lit(pq.as_of.isoformat() if pq.as_of else ""), "DATE"), AS_OF), *(t.alias(v, d.named(col)) for col, v in cells.items())]
    if not flags:
        return t.select(cols, t.subquery(t.piece(sql), "s"))
    ent = pm.entity
    assert ent is not None
    entities = d.finish(_cut(lambda: t.select(_with_flags(f"{ent.table}.{ent.key}", flags), t.relation(f"{by_key(pm, ent.table, rel(ent.table))} AS {ent.table}"), distinct=True)))
    return t.select(cols, t.subquery(t.piece(sql), "s"),
                    joins=[t.join(t.subquery(t.piece(entities), "e"), on=t.compare(t.col("k", "e", quoted=False), "=", k()), how="LEFT")])


def _cut(write: Callable[[], exp.Select]) -> exp.Select:
    """A SELECT of the keys' own table; a table of groups in it computes the columns it reads."""
    with grouping() as found:
        out = write()
    keep_read_columns([out], found)
    return out


def _flag(flags: Flags, cond: exp.Expr) -> str:
    """The column of the key's row that holds a condition on it (1 or 0), one per condition however many measures read it."""
    for known, name in flags:
        if known == cond:
            return name
    name = f"__f{len(flags)}"
    flags.append((cond, name))
    return name


def unfilled_measures(model: Model, q: Query) -> tuple[str, ...]:
    """The measures that are empty in a row the spine's keys added, having no value of the key's own there: a calculation
    over the answer's rows (a rank, a running sum: the rows it runs over are the answer's). An instance not broken down
    by the key (`@total`, `@by` without it, a fact with `unlinked: whole`) has its value there as in any row (20 Dec 2026:
    empty before, so that its column hung on whether another measure made the row). `model` and `q` as the statement has
    them (compiler._prepared)."""
    r = Resolver(model, q.guards, q.period, q.reads())
    return tuple(name for name in q.measures if any(_calc(node) is not None for node in r.ref(name).walk()))


def _lived(model: Model, q: Query, measure: str, entity: bool, d: DuckDB, rel: Callable[[str], str]) -> exp.Expr | None:
    """SQL over the entity table's row: whether the entity has a value of the measure as of q's as_of, as a dimension
    from a measure has one (lookups.per_entity_any): its anchor on or before the last day its facts are known on, as many
    days before it as its longest life window needs lived. None for a key that is not the entity's (`entity` false).
    `model` and `q` as the statement has them (compiler._prepared)."""
    if not entity:
        return None
    assert q.as_of is not None and model.entity is not None
    facts = [model.facts[str(x.fact)] for x in _bases(model, measure)]
    table = model.entity.table
    if model.entity.anchor is None:            # no life: every entity its table holds is one on any day
        return t.not_(t.is_null(t.piece(f"{table}.{model.entity.key}")))
    return t.and_(*(t.compare(d.as_date_t(t.piece(f"{table}.{column}")),
                              "<=", _known(model, facts, q.as_of - dt.timedelta(days=last), last, d, rel))
                    for column, last in _lived_by(model, measure, q.period).items()))


def _known(model: Model, facts: list[Fact], day: dt.date, back: int, d: DuckDB, rel: Callable[[str], str]) -> exp.Expr:
    """SQL: the last day the facts are all known on, not after `day`: the earliest of their last days of data (a fact's
    `watermark`) `back` days back, as the statement's known_among, the watermarks read in place."""
    def lit() -> exp.Expr:
        return d.date_t(day)

    def coalesced(f: Fact) -> exp.Expr:
        mark_ = t.cast(t.piece(str(f.watermark)), "DATE") if f.grain is None else grain_mark_t(d, f, day + dt.timedelta(days=back), model.calendar)
        select = t.select([t.alias(mark_, "__wm", quoted=False)],
                          t.relation(f"{rel(model.marked(f))} AS {model.marked(f)}") if f.watermark is not None else None)
        mark = exp.Subquery(this=select)
        return t.func("coalesce", d.shift_t(mark, -back, "day") if back else mark, lit())

    once = {f.name: f for f in facts}
    marks = [coalesced(f) for f in once.values() if f.bounded]
    return most_t("least", [lit(), *marks])
