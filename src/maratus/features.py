"""Point-in-time features for machine learning: a request answered as of each date of a list, with no leakage
(docs/design/features.md).

A feature request is a request of the engine plus a list of dates. Each date is the request's `as_of`, and every fact
is read up to it, as in any request (SEMANTICS section 2: the rows dated after `as_of` are not read by any measure;
with its own date: a refund on the day of the refund). The answers of the dates are stacked with UNION ALL into one
statement, the date a key of the rows (`as_of`); those of plain sums and counts come from one scan of each fact instead
(features_scan.py), the same rows. One row per entity (the request's `by`, the entity's key when it gives none) and
date, the measures as columns, for gradient boosting.

A series is a request broken down by one calendar key, read the same way up to its `as_of`, in the long format a
forecasting model (Chronos, AutoGluon) reads: `item_id` (the other keys of `by`), `timestamp` (the calendar key), and
the measures, the target and its covariates.

A spine (Feast's entity dataframe) gives each entity its own date instead of one list for every entity: the day of its
label. Each row of the spine is answered as of the day before its date (the rows of the label's day are not read: Feast
reads the feature rows at or before the entity row's timestamp, and a date is its midnight), one answer per distinct
date, stacked, each joined to the spine's entities of that date (features_spine.py, which also takes a spine of another
key, and gives a key without rows in the answer its measures over no rows).

Not leakage-proof by construction, and said so in the design note: a column written after the row's date (an order's
status, an end date read in a measure's expression), a dimension table read as it is now (a customer's country). A
DuckLake snapshot per date reads every table as it was. A shift forward and a value of the entity's next row
(`next`) read no row after the date, as every measure.
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .compiler import compile_query, parse
from .dates import _next_start, _start
from .dialect import DialectLike, DuckDB
from .dialect import dialect as get_dialect
from .errors import Conflict, QueryError, dated
from .model import Calendar, DateSteps, Dimension, Model
from .model.joined import JOINED
from .model.private import entity_private
from .notes import LeftOut, Note
from .request import WHOLE, Query, RollupUse, key_of, request_paths, values_only, with_entity
from .sqltree import duckdb_text

AS_OF = "as_of"                 # the key column of the date each row is as of
SPINE_DATE = "spine_date"       # a spine's own date (the label's day), in front of as_of, the day before it
MAX_SPINE = 10_000              # (entity, date) pairs written into one statement; a longer spine is a table (SpineTable)
ITEM, TIME = "item_id", "timestamp"     # the columns of a series, as Chronos and AutoGluon name them by default
ALL_ITEMS = "all"               # the item of a series without keys besides its calendar key
EMPTY_ITEM = "—"                # an empty key in an item's name, as the answer's text shows it
MAX_DATES = 120                 # dates of one statement: most requests are an answer per date, stacked (docs/design/features.md)
STACKED = ("totals", "subtotals", "sort", "sort_groups", "limit", "candidates", "chart", "others")    # keys a table of features has no use for
CATALOG = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
TABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){0,2}")


@dataclass(frozen=True, slots=True)
class Features:
    """The statement of a feature table: one row per key of `by` and date, `as_of` the first column."""
    sql: str
    columns: tuple[str, ...]
    keys: tuple[str, ...]               # as_of, then the request's `by`
    notes: tuple[Note, ...]
    dates: tuple[dt.date, ...]
    by: tuple[str, ...]                 # the request's `by` (the entity's key when it gave none)
    rollups: tuple[RollupUse, ...] = ()     # each date's measures and the rollups that hold them: read (up to the date) or not, and why
    held: str = ""                      # over a spine: where its keys' values are held (the entity table), as SPINE_LEFT_OUT names it
    unfilled: tuple[str, ...] = ()      # over a spine: the measures empty where the answer has no row of a key (no value over no rows)
    one_scan: bool = False              # the dates are a key of one scan of each fact (features_scan.py), not answers stacked


@dataclass(frozen=True, slots=True)
class Series:
    """The statement of a request read up to its as_of, and how its rows become series: the calendar key, the keys
    that name an item, the first period left out (the one as_of cuts through, else the day after as_of)."""
    sql: str
    columns: tuple[str, ...]
    keys: tuple[str, ...]
    notes: tuple[Note, ...]
    as_of: dt.date
    period: tuple[dt.date, dt.date] | None
    cohort: tuple[dt.date, dt.date] | None
    time: str                           # the calendar key of `by`
    items: tuple[str, ...]              # the other keys of `by`
    cut: dt.date                        # rows of this period start or later are left out


@dataclass(frozen=True, slots=True)
class SpineTable:
    """A spine kept in a table of the database (Feast's entity dataframe given as a query in the warehouse): one row per
    entity and date, `key` the entity's key, `date` the day of its label (a DATE, or a TIMESTAMP read as its day). Given
    by the caller in Python, as `tables` is, never in a request: the names are checked to be plain identifiers."""
    table: str
    key: str
    date: str

    def __post_init__(self) -> None:
        for what, name in (("table", self.table), ("key", self.key), ("date", self.date)):
            if not isinstance(name, str) or not (TABLE_NAME if what == "table" else CATALOG).fullmatch(name):
                raise QueryError(f"spine: {what} {name!r} is not a plain name (letters, digits, _; a table may have a schema in front)")

    def dates_sql(self, dialect: DialectLike = None) -> str:
        """The statement, in the database's SQL, of the spine's days (its date column truncated to the day) and the
        number of distinct keys of each: the dates of compile_spine, and the rows the feature table should have."""
        d = get_dialect(dialect)
        return d.finish(self.dates_t(d))

    def dates_t(self, d: DuckDB) -> exp.Expr:
        """dates_sql() as a tree (sqltree.py), for the dialect d."""
        def day() -> exp.Expr:
            return d.trunc_t("day", _c(self.date, "t"))
        tree = t.select([t.alias(day(), "d", quoted=False), t.alias(t.agg("count", _c(self.key, "t"), distinct=True), "n", quoted=False)],
                        t.relation(f"{self.table} AS t"),
                        where=t.and_(t.not_(t.is_null(_c(self.key, "t"))), t.not_(t.is_null(_c(self.date, "t")))),
                        group_by=[day()])
        return tree

    def on(self, day: dt.date) -> str:
        """The spine's keys of a day, as a subquery: a date column, or a timestamp anywhere within the day."""
        return duckdb_text(self.on_t(day))

    def on_t(self, day: dt.date) -> exp.Select:
        """The subquery of on(), a tree (sqltree.py)."""
        after = day + dt.timedelta(days=1)
        return t.select([_c(self.key, "t")], t.relation(f"{self.table} AS t"),
                        where=t.and_(t.compare(_c(self.date, "t"), ">=", t.lit(day)), t.compare(_c(self.date, "t"), "<", t.lit(after))))


def _c(name: str, table: str | None = None) -> exp.Column:
    """A plain column of an unquoted name, maybe of a plain table: t.cid."""
    return t.col(name, table, quoted=False)


Spine = Sequence[Sequence[Any]] | SpineTable     # (key, date) pairs, or a table of them


def spine_pairs(spine: Any) -> dict[dt.date, list[Any]]:
    """The spine's distinct keys per date, from (key, date) pairs: a key a whole number or a text, a date a date, a
    datetime (its day) or an ISO text; at least one pair, at most MAX_SPINE; a pair given twice is one row."""
    if isinstance(spine, (str, bytes, Mapping)) or not isinstance(spine, Sequence) or not spine:
        raise QueryError("spine: expected (key, date) pairs, the entity and the day of its label: [[42, \"2026-03-05\"], ...]")
    if len(spine) > MAX_SPINE:
        raise QueryError(f"spine: at most {MAX_SPINE} pairs written into one statement; a longer spine is a table of the database (SpineTable)")
    out: dict[dt.date, set[Any]] = {}
    for pair in spine:
        if isinstance(pair, (str, bytes)) or not isinstance(pair, Sequence) or len(pair) != 2:
            raise QueryError(f"spine: expected a pair (key, date), got {pair!r}")
        key, day = pair
        if isinstance(key, bool) or not isinstance(key, (int, str)):
            raise QueryError(f"spine: a key is a whole number or a text, as the entity's key is, got {key!r}")
        out.setdefault(_day(day), set()).add(key)
    return {d: sorted(ks, key=lambda k: (isinstance(k, str), k)) for d, ks in sorted(out.items())}


def spine_notes(f: Features, spine: Spine, pairs: int, rows: int) -> tuple[Note, ...]:
    """The notes of a feature table over a spine of `pairs` (key, day) pairs that gave `rows` rows: its own (SPINE among
    them), and how many pairs have a key its table does not hold."""
    where = f"{f.held} ({spine.table}'s keys in {spine.key})" if isinstance(spine, SpineTable) else f.held
    return (*f.notes, *((Note("SPINE_LEFT_OUT", f"{pairs - rows} of the spine's {pairs} ({'entity' if f.held == 'the entity table' else 'key'}, date) "
                                                f"pairs have a key {where} does not hold: no row for them"),) if rows < pairs else ()))


def spine_size(spine: Spine) -> int:
    """The distinct (entity, day) pairs of a list of pairs."""
    return sum(len(ks) for ks in spine_pairs(spine).values())


def spine_given(spine: Spine) -> Any:
    """The spine as the request of a Result records it: the table's names, or the pairs with ISO dates."""
    if isinstance(spine, SpineTable):
        return {"table": spine.table, "key": spine.key, "date": spine.date}
    return [[k, _day(d).isoformat()] for k, d in spine]


def _day(v: Any) -> dt.date:
    """A spine's date: a date, a datetime (its day) or an ISO text."""
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    try:
        return dt.datetime.fromisoformat(str(v)).date()
    except ValueError as e:
        raise QueryError(f"spine: expected a date (2026-03-05), got {v!r}") from e


def feature_dates(dates: Any) -> tuple[dt.date, ...]:
    """The dates of a feature request: a list of dates (or ISO texts), at least one, at most MAX_DATES; sorted, once each."""
    if isinstance(dates, (str, dt.date)) or not isinstance(dates, Sequence) or not dates:
        raise QueryError("dates: expected a list of dates, the days the features are computed as of")
    try:
        days = sorted({d if isinstance(d, dt.date) else dt.date.fromisoformat(str(d)) for d in dates})
    except ValueError as e:
        raise QueryError(f"dates: expected dates (2026-03-31), got {list(dates)!r}") from e
    if len(days) > MAX_DATES:
        raise QueryError(f"dates: at most {MAX_DATES} in one statement (each is an answer of its own, stacked); "
                         f"ask for fewer (weeks or months instead of days), or in several calls")
    return tuple(d.date() if isinstance(d, dt.datetime) else d for d in days)


def entity_key(model: Model) -> tuple[Model, str]:
    """The model with a dimension of the entity's key, and its name: a dimension of the model on the entity's table whose
    expression is the key, else one named after the key column (customer_id), added for this request."""
    ent = model.entity
    if ent is None:
        raise QueryError("by: the model has no entity, so no key to compute features per; give `by`")
    if entity_private(model):
        raise Conflict("by: a row per entity is named by its key, which is private (`private` in the model); give `by`, or a key that says nothing of the person (a number) upstream")
    for name, d in model.dimensions.items():
        if d.table == ent.table and d.expr.strip() == ent.key and not (d.measure or d.state or d.of_facts or d.bins):
            return model, name
    # the key of groups by a value through a join has the name of its dimension (persons, of the orders by {person}): the same values, by the entity's own row
    if ent.key in model.dimensions and ((g := model.grouped(ent.table)) is None or g.read != (f"{JOINED}{ent.key}",)):
        raise QueryError(f"by: the dimension {ent.key} is not the entity's key {ent.table}.{ent.key}; give `by`")
    return replace(model, dimensions={**model.dimensions, ent.key: Dimension(ent.key, ent.table, ent.key)}), ent.key


def step_dates(steps: DateSteps, as_of: dt.date, cal: Calendar) -> tuple[dt.date, ...]:
    """The last `steps.last` days that end a period of `steps.every` on or before as_of, oldest first (a saved feature
    request's dates that move with the data: {every: month, last: 12} as of 15 March 2026 is 31 March 2025 .. 28 February)."""
    end = as_of if _next_start(as_of, steps.every, cal) - dt.timedelta(days=1) == as_of else _start(steps.every, as_of, cal) - dt.timedelta(days=1)
    out = [end]
    while len(out) < steps.last:
        out.append(_start(steps.every, out[-1], cal) - dt.timedelta(days=1))
    return tuple(reversed(out))


@dated
def compile_features(model: Model, request: Mapping[str, Any], dates: Any = None, tables: dict[str, str] | None = None, dialect: DialectLike = None,
                     snapshots: Mapping[Any, int] | None = None, spine: Spine | None = None, rollups: Mapping[str, dt.date | None] | None = None,
                     one_scan: bool = True) -> Features:
    """One statement: the request as of each date, every fact read up to it, stacked, the date the first key. `by`
    absent: the entity's key. `snapshots`: date -> the DuckLake snapshot its answer reads (lake_snapshots()). `spine`:
    instead of `dates`, (key, date) pairs or a SpineTable (then `dates` are its dates, which the engine reads first):
    each entity as of the day before its own date (compile_spine). Where every measure can be, the dates are read as a
    key of one scan of each fact, the same rows (features_scan.py); `one_scan` false: the answers stacked, whatever the measures."""
    if not isinstance(request, Mapping):
        raise QueryError("a feature request is a mapping, as a request is")
    model = with_entity(model, request.get("entity"))
    if spine is not None:
        from .features_spine import compile_spine  # it reads this module's pieces: imported when used
        return compile_spine(model, request, spine, dates, tables, dialect, snapshots, rollups, one_scan)
    if dates is None:
        raise QueryError("dates: expected a list of dates, the days the features are computed as of (or a spine)")
    days = feature_dates(dates)
    _refuse_keys(request)
    picked = _snapshots(snapshots, days)
    body = dict(request)
    if "by" not in body:
        model, key = entity_key(model)
        body["by"] = [key]
    body.setdefault("min_group", False)          # one row per entity: a guard of a breakdown's small groups would merge them all
    own = _entity_rows(model, body["by"])        # by the entity's key: its rows are entities (SEMANTICS section 13)
    d = get_dialect(dialect)
    each = d.inside()       # each answer in DuckDB's SQL, the stack translated once (stacks_finished)
    parts: list[exp.Expr] = []
    asked: list[Query] = []
    notes: list[Note] = []
    used: list[RollupUse] = []
    columns: tuple[str, ...] = ()
    keys: tuple[str, ...] = ()
    for day in days:
        q = point_in_time(model, {**body, AS_OF: day.isoformat(), **({"snapshot": picked[day]} if day in picked else {})})
        q = replace(q, entity_rows=own) if own is not None else q
        if AS_OF in q.by:
            raise QueryError(f"by: {AS_OF} is the key of the date of a feature table; a dimension of that name cannot be a key next to it")
        asked.append(values_only(q, exact=False))
        c = compile_query(model, asked[-1], tables, each, rollups if rollups is None or isinstance(rollups, dict) else dict(rollups))   # a rollup's days cut by the date
        used += [u for u in c.rollups if u not in used]
        columns, keys = (AS_OF, *c.columns), (AS_OF, *c.keys)
        notes += [n for n in _noted(c.notes) if n not in notes]
        if own is None:
            parts.append(t.select([t.alias(t.cast(t.lit(day.isoformat()), "DATE"), AS_OF), t.star("s")], t.subquery(t.piece(c.sql), "s")))
        else:
            from .features_spine import entity_part  # it reads this module's pieces: imported when used
            parts.append(entity_part(model, q, c.sql, c.columns, own, (tables or {}), each, picked.get(day)))
    if one_scan and not picked and not any(u.verdict == "read" for u in used):
        from .features_scan import scanned  # imported when used, as features_spine is
        if (scan := scanned(model, asked, (AS_OF,), tables or {}, d)) is not None:
            return Features(d.finish(scan), columns, keys, stacked_notes(notes), days, tuple(body["by"]), tuple(used), one_scan=True)
    if d.stacks_finished:
        order = [t.ordered(t.lit(j + 1)) for j in range(len(keys))]
        tree = t.select([t.star()], t.subquery(t.union_all(parts), "f"), order_by=order)
    else:           # by the keys' names: the dialect puts their empty values last, as DuckDB does, which it cannot by position
        tree = t.select([t.star()], t.subquery(t.union_all(parts), "f"), order_by=[t.ordered(t.col(k)) for k in keys])
    return Features(d.around(tree), columns, keys, stacked_notes(notes), days, tuple(body["by"]), tuple(used))


def _entity_rows(model: Model, by: Sequence[Any]) -> str | None:
    """The entity's key when `by` is it alone (the default of a feature request): the rows of the answer are entities,
    and a measure is empty for one it leaves out (SEMANTICS section 13); else None."""
    if model.entity is None or len(by) != 1:
        return None
    try:
        _, name = entity_key(model)
    except QueryError:
        return None
    return name if by[0] == name else None


def _refuse_keys(request: Mapping[str, Any]) -> None:
    """The keys of a request a feature table has no use for, or that its dates replace: refused, with the reason."""
    if given := [k for k in (*STACKED, AS_OF, "snapshot", "known_as_of", "sample", "intervals") if k in request]:
        raise QueryError(f"{given[0]}: " + ("the dates are the as_of of a feature request" if given[0] == AS_OF else
                                            "a feature table reads each date's rows as they are now; the rows known by each date are "
                                            "a DuckLake snapshot per date (`snapshots`, `lake`)" if given[0] == "known_as_of" else
                                            "a feature is an entity's own value, no draw of entities: no interval" if given[0] == "intervals" else
                                            "a snapshot per date is given in `snapshots`" if given[0] == "snapshot" else
                                            "a sample divides each entity's own values by its fraction: to train on a part of the "
                                            "entities, filter them" if given[0] == "sample" else
                                            "a table of features has a row per key and date: no total rows, order or limit"))


def point_in_time(model: Model, body: dict[str, Any]) -> Query:
    """The request (with its as_of) parsed, every fact read up to as_of: rows dated after it are not read, whatever the
    measure (a shift forward shows the later days known by then, a value of the entity's next row is empty until that row
    is there: SEMANTICS section 2; refused here until 22 Dec 2026)."""
    q = parse(model, body)
    if q.as_of is None:             # as a request without as_of: the last complete day (what `parse` counted a relative period from)
        q = replace(q, as_of=model.default_as_of())
    return q


def _snapshots(snapshots: Mapping[Any, int] | None, days: tuple[dt.date, ...]) -> dict[dt.date, int]:
    """date -> snapshot, every date of the request named (a date without one would read the tables as they are now)."""
    if snapshots is None:
        return {}
    try:
        picked = {k if isinstance(k, dt.date) else dt.date.fromisoformat(str(k)): v for k, v in snapshots.items()}
    except ValueError as e:
        raise QueryError("snapshots: expected a mapping of date -> the number of a DuckLake snapshot") from e
    if missing := [d.isoformat() for d in days if d not in picked]:
        raise QueryError(f"snapshots: no snapshot for {', '.join(missing)}: every date reads the tables as they were on it, or none does")
    return picked


def lake_snapshots(rows: Callable[[str], list[Any]], catalog: str, dates: Any) -> dict[dt.date, int]:
    """date -> the last snapshot of the DuckLake catalog made before the midnight after the date (in the session's time
    zone): the tables as they were known at the end of that day. Refused for a date before the catalog's first snapshot."""
    if not CATALOG.fullmatch(catalog):
        raise QueryError(f"catalog: expected the name the DuckLake catalog is attached as, got {catalog!r}")
    out = {}
    for day in feature_dates(dates):
        end = (day + dt.timedelta(days=1)).isoformat()
        latest = t.select([t.agg("max", _c("snapshot_id"))], t.relation(f"{catalog}.snapshots()"),
                          where=t.compare(_c("snapshot_time"), "<", t.cast(t.lit(end), "TIMESTAMPTZ")))
        got = rows(duckdb_text(latest))
        if not got or got[0][0] is None:
            raise QueryError(f"dates: {day.isoformat()} is before the first snapshot of {catalog}: the tables were not known then")
        out[day] = int(got[0][0])
    return out


@dated
def compile_series(model: Model, request: Mapping[str, Any], tables: dict[str, str] | None = None, dialect: DialectLike = None) -> Series:
    """The request read up to its as_of (every fact cut there, as a feature), broken down by one calendar key: the
    statement, and how its rows become series (series_rows)."""
    if not isinstance(request, Mapping):
        raise QueryError("a series request is a mapping, as a request is")
    if given := [k for k in STACKED if k in request]:
        raise QueryError(f"{given[0]}: a series has a row per item and period: no total rows, order or limit")
    q = point_in_time(model, dict(request))
    assert q.as_of is not None
    keys = [key_of(request_paths(model, q), n) for n in q.by]
    if clock := [k.name for k in keys if k.kind == "clock"]:
        raise QueryError(f"by: a series is cut by days, its last whole period too: a series by {clock[0]} is not built (day, week, month, ...)")
    times = [k for k in keys if k.kind == "date"]
    if len(times) != 1:
        raise QueryError(f"by: a series goes along one calendar key (day, week, month, ...), {len(times)} given")
    time = times[0]
    end = _next_start(q.as_of, time.grain, model.calendar)
    cut = q.as_of + dt.timedelta(days=1) if end == q.as_of + dt.timedelta(days=1) else _start(time.grain, q.as_of, model.calendar)
    c = compile_query(model, replace(values_only(q, exact=False), whole=True), tables, dialect)     # with the column that says which rows are whole
    return Series(c.sql, c.columns, c.keys, _noted(c.notes), q.as_of, q.period, q.cohort, time.name,
                  tuple(k.name for k in keys if k is not time), cut)


def series_rows(s: Series, rows: Sequence[Sequence[Any]]) -> tuple[tuple[str, ...], tuple[tuple[Any, ...], ...], tuple[Note, ...]]:
    """The answer's rows as series, (columns, rows, notes): item_id, timestamp, the measures; each item's rows in the order
    of time, from its first period with a value other than 0 or empty (before it the entity had nothing to show:
    `fill`'s zeros, not observations). A row without a date, and a row where a measure is not whole (the period that
    as_of, the end of `period` or a fact's last day of data cuts through, a period that starts before `period`, cohorts
    that have not lived a life window: the statement's column WHOLE says so), are left out, with a note."""
    t, whole = s.columns.index(s.time), s.columns.index(WHOLE)
    at = [s.columns.index(k) for k in s.items]
    measures = [j for j, c in enumerate(s.columns) if c not in s.keys and c != WHOLE]
    items: dict[str, list[tuple[Any, ...]]] = {}
    undated, partial = 0, set[dt.date]()
    for r in rows:
        day = r[t]
        if day is None:
            undated += 1
            continue
        day = day.date() if isinstance(day, dt.datetime) else day
        if day >= s.cut or not r[whole]:   # a part of a period, or one after as_of (nothing known there yet: empty)
            if day <= s.as_of:
                partial.add(day)
            continue
        name = "/".join(EMPTY_ITEM if r[j] is None else str(r[j]) for j in at) if at else ALL_ITEMS
        items.setdefault(name, []).append((day, *(r[j] for j in measures)))
    out = []
    for name in sorted(items):
        series = sorted(items[name], key=lambda x: x[0])
        first = next((k for k, x in enumerate(series) if any(v not in (None, 0) for v in x[1:])), len(series))
        out += [(name, *x) for x in series[first:]]
    notes = list(s.notes)
    if partial:
        days = sorted(partial)
        named = ", ".join(d.isoformat() for d in days[:3]) + (f" and {len(days) - 3} more" if len(days) > 3 else "")
        notes.append(Note("SERIES_CUT", f"{s.time} {named}: left out, a measure is not whole there: as_of ({s.as_of.isoformat()}), the end or the "
                                        f"start of `period` or a fact's last day of data cuts through the period, or its cohorts have not lived a "
                                        f"life window; a part of a period reads as a drop"))
    if undated:
        notes.append(Note("SERIES_CUT", f"{undated} row{'s' if undated > 1 else ''} without a {s.time} (rows of facts without a date): "
                                        f"no place in a series, left out"))
    return (ITEM, TIME, *(s.columns[j] for j in measures)), tuple(out), tuple(notes)


STATE_DAY_TEXT = re.compile(r"(?P<head>.*, read on one day, )(?P<when>at the end of|at \d\d:\d\d on) (?P<day>\d{4}-\d{2}-\d{2})(?P<tail>.*)", re.DOTALL)


def stacked_notes(notes: Sequence[Note]) -> tuple[Note, ...]:
    """The notes of the answers of several dates, stacked: STATE_DAY once for every date that reads the same states on
    one day, listing the days (each date's answer names its own; 5 dates gave 5 notes alike), where the first one was."""
    days: dict[tuple[str, str, str], list[str]] = {}
    for n in notes:
        if n.code == "STATE_DAY" and (m := STATE_DAY_TEXT.fullmatch(n)):
            days.setdefault((m["head"], m["when"], m["tail"]), []).append(m["day"])
    out: list[Note] = []
    for n in notes:
        m = STATE_DAY_TEXT.fullmatch(n) if n.code == "STATE_DAY" else None
        if m is None:
            out.append(n)
        elif (read := days.pop((m["head"], m["when"], m["tail"]), None)) is not None:
            out.append(n if len(read) == 1 else Note("STATE_DAY", f"{m['head']}{m['when']} one day per date of the table: {', '.join(read)}{m['tail']}"))
    return tuple(out)


def _noted(notes: Sequence[str]) -> tuple[Note, ...]:
    """The notes of a compiled statement, each with its code (every note the compiler writes is a Note); without who is too young for a life window (LeftOut): of a
    table as of many dates it would be a note for each."""
    out = tuple(n for n in notes if isinstance(n, Note))
    assert len(out) == len(notes), notes
    return tuple(n for n in out if not isinstance(n, LeftOut))

