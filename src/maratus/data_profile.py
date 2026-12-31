"""The data profile: what the engine reads of the data in one explicit step, as dbt's tests run on their own schedule,
not inside the answers. An engine made with a connection reads it once, when it is made, and
keeps it as it keeps its model: an immutable value, never refreshed behind the caller's back. Data loaded again: make
a new engine, or read a new profile (`engine.read_profile()`) and give it to one (`Engine(..., profile=...)`); a server
reads it once at its start and gives it to every engine it makes.

How it is read, the metadata first and the data only where the metadata does not say (docs/design/data-profile.md):

1. the catalog (profile_catalog.py): the size of each table, the type of each column the model reads, the keys a
   constraint the database enforces makes unique, the distinct values its statistics count; never a pass over rows;
2. exact checks, in order of value per cost (the rows of the table read, from the catalog), until the budget
   (`seconds`, 1 by default) is spent: whether a table's key repeats (none to read where a constraint makes it unique),
   each fact's rows, rows without a date, rows without an entity and its last day with rows (one statement per
   fact), the rows whose entity the entity's table does not hold (a join: dbt's `relationships` on the entity), the values of each dimension that has few (at most MAX_VALUES; DuckDB's column statistics or PostgreSQL's
   say first when it has many), the days each fact has rows on (`days`: data_gaps.py's DATA_GAP), the least value of each sum whose `expr` is a plain expression of its fact's columns
   (`never_negative`: none below 0, so its interval stays at 0 or above; noise_range.py), and whether a fact of events
   with an entity whose sums or counts the model reads looks like a daily snapshot (`snapshots`: its (entity, day) pairs
   unique, and each entity with rows on most days from its first row to its last; profile_notes.py's SNAPSHOT_SUMMED).
   A check not run is
   `unchecked`, with why: an answer that depends on it says so.
   A check that the checks of its kind so far (rows read per second) say would end past the budget is not started.

Of a fact of intervals with a `to` or `last_day` end, the rows that end before they start and, with an entity, those that start while
an earlier row of their entity still holds; per join a dimension is read through, the rows of the fact, over all its
history, whose key finds no row of the joined table (the answer's own statement counts them over its rows where it can).
The metadata also holds what the database says of itself (profile_db.py): its collation, time zone and today.

With `full` (the command `profile`, run in the pipeline) there is no budget, and the costly check of rows repeated
whole runs too; each check's result is kept with the version of the tables it read (`done`), and a profile given as
`previous` lends its results for the tables whose version has not changed (profile_file.py writes it to a file).

Its parts (`Profile`): `keys`, `facts`, `values`, `sizes`, `types`, `intervals`, `overlaps`, `repeated`, `orphans`, `server`, `weights`,
`hierarchies`, `days`, `undated`, `early`, `version_rows`, `unordered`, `unchecked`; notes from them: profile_notes.py."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from functools import partial
from typing import Any, Literal

from .data_gaps import FactDays, days_sql, fact_days
from .derived import bare
from .dialect import dialect as get_dialect
from .dialect_days_bounds import of_days
from .formula import columns_in
from .hierarchy_checks import Fault, Faults, faults_sql, read_faults
from .join_types import NOT_COUNTED, Compared, Converted, column_types, conversions, joined_tables, repeats_sql
from .model import Dimension, Fact, Hierarchy, Hop, Model
from .model.own_columns import bare_name
from .model.sources import is_table_name
from .one_row import one_of_each, with_repeats
from .profile_catalog import database, planned_rows, read_catalog
from .profile_checks import (
    date_checks,
    early_checks,
    ends_early_sql,
    entity_overlaps_sql,
    fact_hops,
    last_end_columns,
    last_held,
    orphans_sql,
    owner_checks,
    repeated_sql,
)
from .profile_db import Server, read_server, table_version
from .repeated import keyed, proven
from .repeated_sums import RepeatedSum, columns_by, keys_of, per_key, sums_of
from .repeated_sums import candidates as summing
from .rows_differ import Differing, Lost, count, count_rows
from .table_stamps import stamps
from .totals_likely import Likely, candidates, judged, likely_sql, named
from .unordered import orders
from .version_rows import several_sql

# the tables a statement joins by their key are counted whatever the budget, up to these rows: the number of an answer must not hang on the speed of the
# machine. DuckDB counts 15.6 M keys in 0.2 s on 16 threads, 2 s on 2; a larger one nobody counted is read one row per key (one_row.py)
SURE_ROWS: dict[str, int] = {"duckdb": 20_000_000, "clickhouse": 20_000_000}
SURE_ROWS_ELSEWHERE = 2_000_000
MAX_VALUES = 200            # a dimension with at most this many values has them in the profile (dbt's accepted_values)
SECONDS = 1.0               # the budget of the exact checks, by default ("not 30 seconds")
UNKNOWN_ROWS = 10_000_000   # the cost of reading a table whose size the catalog does not give
Kind = Literal["keys", "joins", "rows", "entities", "values", "signs", "snapshots", "intervals", "overlaps", "orphans", "repeated", "weights", "hierarchies", "days", "versions", "dates", "totals", "sums", "early", "order"]
VALUE: dict[Kind, float] = {"keys": 4.0, "joins": 4.0, "rows": 3.0, "entities": 2.0, "values": 1.0, "signs": 1.0, "snapshots": 1.0,
                           "intervals": 1.0, "overlaps": 0.5, "orphans": 1.0, "repeated": 0.5, "weights": 2.0, "hierarchies": 3.0, "days": 1.0, "versions": 3.0, "dates": 1.0, "totals": 0.5, "sums": 0.1, "early": 0.1, "order": 0.5}    # what a check is worth, against the rows it reads
SNAPSHOT_DAYS = 0.9         # a fact looks like a daily snapshot when its entities have rows on at least this share of their days


@dataclass(frozen=True, slots=True)
class FactData:
    """What one pass over a fact's table found."""
    fact: str
    rows: int
    undated: int | None           # rows without a date; None: the fact has no date
    unowned: int | None           # rows without an entity; None: the fact has no entity
    last_day: dt.date | None      # the day of its latest row; None: no row has a date
    unknown: int | None = None    # rows whose entity the entity's table does not hold; None: not checked, or no such join
    last_held: dt.date | None = None    # of a fact of intervals, the last day a row of it holds, date.max while one is open; None: not one, or no row


@dataclass(frozen=True, slots=True)
class Unchecked:
    """A check the profile did not run, and why (the budget spent, the catalog only, the table could not be read)."""
    kind: Kind
    subject: str                  # the model table (keys), the fact (rows) or the dimension (values)
    why: str


@dataclass(frozen=True, slots=True)
class Done:
    """A check's result, for a later `profile` to take again: what was run (`id`: its kind, subjects and statement), the
    version of each table it read then, and the result as JSON."""
    id: str
    versions: tuple[str, ...]
    result: str


@dataclass(frozen=True, slots=True)
class Profile:
    """What was read of the data. A part that is None was not read at all; a check of a part not run is in `unchecked`:
    an answer that needs it says so in a note."""
    keys: tuple[tuple[str, int], ...] | None = None     # (model table, rows that repeat a value of its key) of every keyed table checked
    compared: tuple[Compared, ...] = ()                    # the columns whose values a join converts, the types of its sides differing, and how many become another's (join_types.py)
    differing: tuple[Differing, ...] = ()                  # of each table whose key repeats, the keys whose rows differ in a column the model reads (rows_differ.py)
    differing_rows: tuple[Lost, ...] = ()                  # (fact, table, column, its rows joined to a key whose rows differ in the column), over all history
    facts: tuple[FactData, ...] = ()
    values: tuple[tuple[str, tuple[str, ...]], ...] = ()   # (dimension, its values in the data) of each with few, text values only
    sizes: tuple[tuple[str, int], ...] = ()                # (model table, rows by the catalog)
    types: tuple[tuple[str, str, str], ...] = ()           # (model table, column, type by the catalog) of the tables the model reads
    enforced: tuple[str, ...] = ()                         # model tables whose key a constraint the database enforces makes unique
    unchecked: tuple[Unchecked, ...] = ()
    catalog: tuple[str, ...] = ()                          # the parts of the catalog not read, and why
    seconds: float = 0.0                                   # how long it took to read
    budget: float | None = None                            # the budget of the exact checks
    relations: tuple[tuple[str, str], ...] = ()            # (model table, the relation it was read from)
    dialect: str | None = None                             # the database it was read on (its kind, and its name: `database`)
    database: str | None = None
    never_negative: tuple[str, ...] = ()                   # the sums no value of which is below 0 in the data (their least value read)
    snapshots: tuple[tuple[str, float], ...] = ()          # (fact, the share of its entities' days it has a row on) of the facts that look like daily snapshots
    weights: tuple[tuple[str, int], ...] = ()              # (weighted bridge table, keys whose weights do not add up to 1 within 1e-6)

    intervals: tuple[tuple[str, int], ...] = ()            # (fact of intervals, rows that end before they start)
    overlaps: tuple[tuple[str, int], ...] = ()             # (fact of intervals, rows that start while an earlier row of their entity holds)
    repeated: tuple[tuple[str, int], ...] = ()             # (fact, rows that repeat another row whole): `full` only
    orphans: tuple[tuple[str, str, str, int], ...] = ()    # (fact, table joined, column, rows whose key finds no row of it), over all history
    hierarchies: Faults = ()                               # (hierarchy, what is wrong, how many nodes): a row per fault looked for (hierarchy_checks.py)
    # (entity of `entities`, fact, rows without it, rows with one its table does not hold; None: the table is the entity's or derived)
    owners: tuple[tuple[str, str, int, int | None], ...] = ()
    days: tuple[FactDays, ...] = ()                        # the days each fact has rows on, as the runs without one (data_gaps.py)
    early: tuple[tuple[str, str, int], ...] = ()           # (fact, an anchor's column of the model's own entity, the rows dated before their entity's day of it, or of an entity without one; of intervals, those that end before it)
    undated: tuple[tuple[str, int], ...] = ()              # (fact read by another of its dates, or on a table of groups; rows without the date it is read by)
    version_rows: tuple[tuple[str, int], ...] = ()         # (fact with `versions`, records with several rows in one version) (version_rows.py)
    totals: tuple[Likely, ...] = ()                        # values named as totals of the others that the model does not declare (totals_likely.py)
    repeated_sums: tuple[RepeatedSum, ...] = ()             # sums over a value that is one per key of several rows (repeated_sums.py)
    unordered: tuple[tuple[str, int], ...] = ()            # (an order of a fact's rows, the rows at one moment with another of its key) (unordered.py)
    server: Server = field(default_factory=Server)         # what the database says of itself
    stamps: tuple[tuple[str, str], ...] = ()               # (model table, what its catalog said before it was read): a load changes it (table_stamps.py)
    read_at: str = ""                                      # when it was read, UTC
    done: tuple[Done, ...] = ()                            # each check's result with the versions of its tables (profile_file.py)

    def orphaned(self, fact: str, table: str, column: str) -> int | None:
        """The fact's rows, over all history, whose `column` finds no row of `table`; None: not checked."""
        return next((n for f, t, c, n in self.orphans if (f, t, c) == (fact, table, column)), None)

    def owned(self, entity: str, fact: str) -> tuple[int, int | None] | None:
        """The fact's rows without one of `entities`, and with one its table does not hold; None: not checked."""
        return next(((n, u) for e, f, n, u in self.owners if (e, f) == (entity, fact)), None)

    def without_date(self, fact: str) -> int | None:
        """The rows of a fact without the date it is read by (one of its `dates`, a column of a table of groups); None: not checked."""
        return dict(self.undated).get(fact)

    def snapshot(self, fact: str) -> float | None:
        """The share of its entities' days a fact that looks like a daily snapshot has rows on; None for another fact."""
        return next((s for f, s in self.snapshots if f == fact), None)

    def repeats(self) -> dict[str, int] | None:
        """Model table -> rows that repeat a value of its key, of the tables checked; None when the keys were not read."""
        return None if self.keys is None else dict(self.keys)

    def unsure(self) -> set[str]:
        """The tables whose key the profile should have counted and did not."""
        return {u.subject for u in self.unchecked if u.kind == "keys"}

    def fact(self, name: str) -> FactData | None:
        return next((f for f in self.facts if f.fact == name), None)

    def days_of(self, name: str) -> FactDays | None:
        """The days a fact has rows on; None: not read, or a fact without a dated row."""
        return next((d for d in self.days if d.fact == name and not d.part), None)

    def parts_of(self, name: str) -> tuple[FactDays, ...]:
        """The days the parts of the union a fact is on have rows on, of those with a dated row."""
        return tuple(d for d in self.days if d.fact == name and d.part)

    def known(self) -> dict[str, tuple[str, ...]]:
        """Dimension -> its values in the data, for the dimensions that have few."""
        return dict(self.values)

    def skipped(self, kind: Kind, subject: str) -> Unchecked | None:
        return next((u for u in self.unchecked if u.kind == kind and u.subject == subject), None)


@dataclass(frozen=True, slots=True)
class _Check:
    kind: Kind
    subjects: tuple[str, ...]     # the tables (keys: every role of one table), the fact or the dimension
    rows: int                     # what it reads, by the catalog
    tables: tuple[str, ...]       # the model tables it reads: their versions decide whether a previous result still holds
    sql: str                      # its statement, by which a previous result is known to be of the same check
    run: Callable[[], Any]        # -> the result, as JSON data
    apply: Callable[[Any], None]  # the result into the profile
    sure: bool = False            # run whatever the budget: a join reads the key
    skipped: Callable[[], None] | None = None      # what the profile holds when it was not run

    @property
    def id(self) -> str:
        return hashlib.sha256(f"{self.kind}|{','.join(self.subjects)}|{self.sql}".encode()).hexdigest()[:32]

    @property
    def cost(self) -> float:
        return (self.rows + 1) / VALUE[self.kind]


def _of(model: Model, c: _Check) -> str:
    """The tables whose rows a check reads, where they are not its own alone: a table given by SQL has none of its own."""
    read = list(dict.fromkeys(x for t in c.tables for x in model.behind(t)))
    return "" if len(read) == 1 and read[0] in c.subjects else f" of {', '.join(read)}"


def _plain(rel: str) -> str | None:
    """The name a relation is looked up by in the catalog: a plain name only (one quoted part is that name)."""
    if len(rel) > 2 and rel.startswith('"') and rel.endswith('"') and '"' not in rel[1:-1]:
        return rel[1:-1].lower() if is_table_name(rel) else None
    return rel.lower() if rel.replace("_", "").isalnum() and not rel[:1].isdigit() else None


def _fact_sql(f: Fact, rel: str) -> str:
    """One pass over a fact's table: rows, rows without a date, without an entity, the day of the latest row."""
    t = f.table
    date = f.start(t) if f.date else None
    if (text := _month_text(f)) is not None:            # the date is made of a month written as text: once for each month, not for each row
        entity = f", count({t}.{f.entity}) AS __e" if f.entity else ""
        cols = [f"coalesce(sum({t}.__n), 0)", f"coalesce(sum(CASE WHEN {date} IS NULL THEN {t}.__n ELSE 0 END), 0)",
                f"coalesce(sum({t}.__n - {t}.__e), 0)" if f.entity else "CAST(NULL AS BIGINT)", f"CAST(max({date}) AS DATE)",
                *(last_end_columns(f, f"{t}.__n") if f.interval else [])]
        return f"SELECT {', '.join(cols)} FROM (SELECT {t}.{text} AS {text}, count(*) AS __n{entity} FROM {rel} AS {t} GROUP BY {t}.{text}) AS {t}"
    cols = ["count(*)", f"count(*) - count({date})" if date else "CAST(NULL AS BIGINT)",
            f"count(*) - count({t}.{f.entity})" if f.entity else "CAST(NULL AS BIGINT)",
            f"CAST(max({date}) AS DATE)" if date else "CAST(NULL AS DATE)", *(last_end_columns(f) if f.interval else [])]
    return f"SELECT {', '.join(cols)} FROM {rel} AS {t}"


def _month_text(f: Fact) -> str | None:
    """The one column of text that every date of the fact's rows is made of, as many values in it as days at most; None for any other fact."""
    dates = [x for x in (f.date, f.end if f.interval else None) if x]
    read = {c for x in dates for c in columns_in(x)}
    return next(iter(read)) if len(read) == 1 and not f.latest_end and all(of_days(x) for x in dates) else None


def _signed(model: Model, f: Fact) -> list[str]:
    """The sums of a fact whose least value is read (never_negative): a plain `expr` of the fact's columns, not marked
    by the model already (a value read through a dimension, `{rate}`, is not read here)."""
    return [x.name for x in model.measures.values() if x.base and x.fact == f.name and x.agg == "sum" and x.expr and "{" not in x.expr
            and not x.never_negative and x.date is None]


def _summed(model: Model, f: Fact) -> bool:
    """Whether a fact is checked for a daily snapshot: a fact of events with a date and an entity, not the entity's own
    table, whose sums or counts the model reads as flows (a stock says so already)."""
    return (bool(f.date) and bool(f.entity) and not f.interval and f.changes is None and f.of is None and (model.entity is None or f.table != model.entity.table)
            and any(x.base and x.fact == f.name and x.agg in ("sum", "count") and x.kind == "flow" and x.on is None for x in model.measures.values()))


def _snapshot_sql(f: Fact, rel: str) -> str:
    """Per entity, its rows, its days with rows, its first and last day; then over the entities: rows, (entity, day)
    pairs, and, of the entities with rows on two days or more, the days with rows and the days from the first to the last."""
    t = f.table
    return (f"WITH r AS (SELECT {t}.{f.entity} AS e, CAST({f.start(t)} AS DATE) AS d FROM {rel} AS {t} WHERE {t}.{f.entity} IS NOT NULL "
            f"AND {f.start(t)} IS NOT NULL), q AS (SELECT e, d, count(*) AS c FROM r GROUP BY e, d), "
            f"p AS (SELECT e, sum(c) AS n, count(*) AS k, min(d) AS lo, max(d) AS hi FROM q GROUP BY e) "
            f"SELECT sum(n), sum(k), sum(CASE WHEN k > 1 THEN k ELSE 0 END), sum(CASE WHEN k > 1 THEN date_diff('day', lo, hi) + 1 ELSE 0 END) FROM p")


def _looks_daily(rows: Any, pairs: Any, held: Any, span: Any) -> float | None:
    """The share of the days the entities with rows on several days have rows on, when the fact looks like a daily
    snapshot: no (entity, day) pair twice, most rows of such entities, and rows on at least SNAPSHOT_DAYS of their days."""
    n, k, h, s = (int(v or 0) for v in (rows, pairs, held, span))
    if n == 0 or n != k or h < n / 2 or s == 0 or h / s < SNAPSHOT_DAYS:
        return None
    return round(h / s, 4)


def _listed(model: Model, dim: Dimension) -> bool:
    """Whether a dimension's values are read into the profile: a plain column or expression of a table of the database."""
    if dim.measure or dim.over or dim.state or dim.take or dim.pick or dim.of_facts or dim.values or dim.bins or dim.value_type == "date":
        return False
    return dim.table not in model.bridges and not model.is_derived(dim.table) and (dim.table in model.tables or dim.table in {f.table for f in model.facts.values()}
                                                                                    or (model.entity is not None and dim.table == model.entity.table))


def _day(v: Any) -> dt.date | None:
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    return v if isinstance(v, dt.date) else dt.date.fromisoformat(str(v)[:10])


def _stats(rows: Callable[[str], Sequence[Any]], sql: str) -> int | None:
    """DuckDB's `stats()` of a column: its estimate of the distinct values, when it has one (none for a relation
    without statistics, or one that cannot give them)."""
    try:
        got = rows(sql)
    except Exception:  # noqa: BLE001 — no statistics: the values are read
        return None
    v = got[0][0] if got else None
    n = v.get("approx_unique") if isinstance(v, dict) else None
    return int(n) if isinstance(n, (int, float)) else None


def tables_read(model: Model, rel: Callable[[str], str]) -> tuple[dict[str, str], dict[str, str]]:
    """The relation of each model table read from the database, and the plain name the catalog knows it by."""
    tables = {t: rel(t) for t in {*model.tables, *(f.table for f in model.facts.values()), *([model.entity.table] if model.entity else [])}
              if not model.is_derived(t) and t not in model.hierarchies}

    def under(t: str) -> str:              # the table itself, under the sessions the engine makes of its rows
        with bare(t):
            return rel(t)
    return tables, {t: n for t, r in tables.items() if (n := _plain(under(t) if model.adds_to(t) else r)) is not None}


def _types(model: Model, names: Mapping[str, str], columns: Mapping[str, Mapping[str, str]]) -> dict[tuple[str, str], str]:
    """(table, column) -> its type by the catalog; a column a table's rows have through a join has the type it has there."""
    out = {(t, c): ty for t, n in names.items() for c, ty in columns.get(n, {}).items()}
    for t in names:
        for c, sql in model.columns_of(t):       # a column alone under another name
            if (ty := out.get((t, (bare_name(sql) or "").lower()))) is not None:
                out[t, c.lower()] = ty
    for t, joined in model.joined.items():
        for x in joined:
            if (ty := out.get((x.hops[-1].to, model.dimensions[x.dimension].expr.lower()))) is not None:
                out[t, x.name.lower()] = ty
    return out


def relations(model: Model, joined: Iterable[str], tables: Mapping[str, str]) -> dict[str, str]:
    """The relations of the tables of the database the joined ones are read from: their own, or those a table given by SQL is made from."""
    return {x: tables[x] for t in sorted(joined) for x in ([t] if model.inputs(t) is None else [t, *model.behind(t)]) if x in tables}


def sizes_now(model: Model, rel: Callable[[str], str], dialect: str, rows: Callable[[str], Sequence[Any]]) -> dict[str, int]:
    """Model table -> its rows by the catalog now (metadata only): a given profile is matched against them."""
    _, names = tables_read(model, rel)
    got = read_catalog(dialect, sorted(set(names.values())), rows).sizes or {}
    return {t: got[n] for t, n in names.items() if n in got}


def read_profile(model: Model, rel: Callable[[str], str], finish: Callable[[str], str], rows: Callable[[str], Sequence[Any]],
                 dialect: str = "duckdb", seconds: float | None = None, full: bool = False, previous: Profile | None = None) -> Profile:
    """The profile of the data a connection reads (`rows` runs a statement there): the catalog, then the exact checks
    within `seconds` (0: the catalog only; None: SECONDS, read at the call, so that the tests can widen it: a budget of
    one second spent on a loaded machine made eight tests fail, 21 Dec 2026). `full`: every check, without a budget, and
    the versions of the tables; `previous`: a profile whose results are taken where the versions are the same."""
    seconds = (math.inf if full else SECONDS) if seconds is None else seconds
    start = time.perf_counter()
    tables, names = tables_read(model, rel)
    read_at, joined = dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), joined_tables(model)
    stamped = stamps(dialect, relations(model, {*joined, *tables}, tables), rows)          # before the checks: a load beside them is seen
    cat = read_catalog(dialect, sorted(set(names.values())), rows)

    def size(t: str) -> int:
        return own_size(t) + sum(map(size, model.joined_to(t)))

    def own_size(t: str) -> int:
        if (tree := model.hierarchies.get(t)) is not None:       # what its relation is made from
            return size(tree.table) + (size(tree.closure) if tree.closure is not None else 0)
        if (made := model.inputs(t)) is not None:
            return sum(map(size, made))
        if (g := model.grouped(t)) is not None:
            return size(model.facts[g.of].table)
        n = cat.size(names[t]) if t in names else None
        if n is None and dialect == "duckdb" and t in joined:         # a file, a subquery: the rows its plan expects
            n = planned_rows(rel(t), rows)
        return UNKNOWN_ROWS if n is None else n
    most = SURE_ROWS.get(dialect, SURE_ROWS_ELSEWHERE)

    def sure(ts: Sequence[str]) -> bool:
        return not joined.isdisjoint(ts) and size(ts[0]) <= most
    keys: dict[str, int] = {}
    compared: list[Compared] = []
    enforced: list[str] = []
    facts: list[FactData] = []
    values: dict[str, tuple[str, ...]] = {}
    unknown: dict[str, int] = {}
    early: list[tuple[str, str, int]] = []
    signs: list[str] = []
    snaps: list[tuple[str, float]] = []
    weights: dict[str, int] = {}
    unchecked: list[Unchecked] = []
    checks: list[_Check] = []
    ended: list[tuple[str, int]] = []
    overlapped: list[tuple[str, int]] = []
    repeated: list[tuple[str, int]] = []
    orphans: list[tuple[str, str, str, int]] = []
    faults: list[tuple[str, Fault, int]] = []
    dated: list[FactDays] = []
    several: list[tuple[str, int]] = []
    undated: dict[str, int] = {}
    owners: list[tuple[str, str, int, int | None]] = []
    likely: list[Likely] = []
    per_keys: list[RepeatedSum] = []
    unordered: list[tuple[str, int]] = []

    def one(sql: str) -> Any:
        return rows(finish(sql))[0][0]

    def keyed_count(ts: list[str], n: int) -> None:
        keys.update(dict.fromkeys(ts, n))

    def number(sql: str) -> int:
        return int(one(sql) or 0)

    def daily(sql: str) -> float | None:
        return _looks_daily(*rows(finish(sql))[0])

    def counted(into: list[tuple[str, int]], name: str) -> Callable[[Any], None]:
        return lambda n: into.append((name, n))

    groups: dict[tuple[str, str], list[str]] = {}            # a table read once for all its roles
    for t, k in keyed(model):
        groups.setdefault((rel(t), k), []).append(t)
    for (r, k), ts in groups.items():
        if any(proven(model, t, k, rel) for t in ts):         # one row per key by its query: nothing to read
            keys.update(dict.fromkeys(ts, 0))
            continue
        if any(t in names and cat.unique(names[t], k) for t in ts):       # a constraint the database enforces: nothing to read
            keys.update(dict.fromkeys(ts, 0))
            enforced.extend(ts)
            continue
        sql = f"SELECT count({k}) - count(DISTINCT {k}) FROM {r}"
        checks.append(_Check("keys", tuple(ts), size(ts[0]), (ts[0],), sql, partial(number, sql),
                             partial(keyed_count, ts), sure=sure(ts)))
    listed_types = _types(model, names, cat.columns or {})
    differ = conversions(model, column_types(model, listed_types, rel, rows, dialect), dialect)
    alike: dict[tuple[str, str], list[Converted]] = {}                 # a column counted once for all the joins that convert it alike
    for x in differ:
        if x.table not in model.bridges or x.side is None:             # a bridge has several rows per key
            alike.setdefault((x.table, repeats_sql(x, rel)), []).append(x)
    for (t, sql), same in alike.items():

        def add_compared(n: int, same: list[Converted] = same) -> None:
            compared.extend(x.row(n) for x in same)
        checks.append(_Check("joins", (t,), size(t), (t,), sql, partial(number, sql), add_compared, sure([t]), partial(add_compared, NOT_COUNTED)))
    for t, w in model.bridge_weights.items():         # a key's weights as a join finds them
        bridged = next((c.sql.replace("__r.", "__b.") for c in differ if c.table == t), str(model.tables[t]))
        sql = (f"SELECT count(*) FROM (SELECT {bridged} AS __k, sum(CAST({w} AS DOUBLE)) AS __s, count(*) AS __c, count({w}) AS __n "
               f"FROM {rel(t)} AS __b GROUP BY {bridged}) AS __g WHERE __c <> __n OR abs(__s - 1) > 0.000001")
        checks.append(_Check("weights", (t,), size(t), (t,), sql, partial(number, sql), partial(weights.__setitem__, t)))
    for role, tree in model.hierarchies.items():
        sql = faults_sql(tree, rel, get_dialect(dialect))

        def look(sql: str = sql, tree: Hierarchy = tree) -> list[list[Any]]:
            return read_faults(tree, rows(finish(sql)))

        def add_faults(found: Any, role: str = role) -> None:
            faults.extend((role, f, n) for f, n in found)
        checks.append(_Check("hierarchies", (role,), size(role), tree.reads, sql, look, add_faults))
    for f in model.facts.values():
        if model.is_derived(f.table) or f.of is not None or (not f.date and not f.entity):     # a derived fact, or another date of a fact's rows
            continue
        t = rel(f.table)
        if f.versions is not None:
            sql = several_sql(f, t)
            checks.append(_Check("versions", (f.name,), size(f.table), (f.table,), sql, partial(number, sql), counted(several, f.name)))

        def read_fact(sql: str) -> list[Any]:
            n, undated, unowned, last, *ends = rows(finish(sql))[0]
            held = [str(d)] if ends and (d := last_held(*ends)) is not None else []
            return [int(n or 0), None if undated is None else int(undated), None if unowned is None else int(unowned),
                    None if last is None else str(_day(last)), *held]

        def add_fact(v: Any, name: str = f.name) -> None:
            facts.append(FactData(name, v[0], v[1], v[2], _day(v[3]), last_held=_day(v[4]) if len(v) > 4 else None))
        sql = _fact_sql(f, t)
        checks.append(_Check("rows", (f.name,), size(f.table), (f.table,), sql, partial(read_fact, sql), add_fact))
        if f.date and not f.interval:      # a row of a fact of intervals holds on the days between two starts: no gap
            sql = days_sql(f, t, u.column if (u := model.united(f.table)) is not None else None)

            def read_days(sql: str = sql) -> list[str | list[str]]:         # a day, or [day, the part of the union it is of]
                return [[str(_day(d)), str(part[0])] if part else str(_day(d)) for d, *part in rows(finish(sql))]

            def add_days(days: Any, name: str = f.name) -> None:
                by_part: dict[str, list[dt.date]] = {}
                for x in days:
                    d, *part = [x] if isinstance(x, str) else x
                    for p in ("", *part):
                        by_part.setdefault(p, []).append(dt.date.fromisoformat(d))
                dated.extend(found for p, of in by_part.items() if (found := fact_days(name, of, p)) is not None)
            checks.append(_Check("days", (f.name,), size(f.table), (f.table,), sql, read_days, add_days))
        if sums := _signed(model, f):
            sql = f"SELECT {', '.join(f'min({model.measures[x].expr})' for x in sums)} FROM {t} AS {f.table}"

            def least(sql: str = sql, sums: list[str] = sums) -> list[str]:
                return [x for x, v in zip(sums, rows(finish(sql))[0]) if v is None or v >= 0]
            checks.append(_Check("signs", (f.name,), size(f.table), (f.table,), sql, least, signs.extend))
        if _summed(model, f):
            sql = _snapshot_sql(f, t)

            def add_snapshot(share: Any, name: str = f.name) -> None:
                if share is not None:
                    snaps.append((name, share))
            checks.append(_Check("snapshots", (f.name,), size(f.table), (f.table,), sql,
                                 partial(daily, sql), add_snapshot))
        if f.interval and f.end and f.until in ("to", "last_day"):
            sql = ends_early_sql(f, t)
            checks.append(_Check("intervals", (f.name,), size(f.table), (f.table,), sql, partial(number, sql), counted(ended, f.name)))
            if f.entity:
                sql = entity_overlaps_sql(f, t)
                checks.append(_Check("overlaps", (f.name,), size(f.table), (f.table,), sql, partial(number, sql), counted(overlapped, f.name)))
        if full:
            sql = repeated_sql(t)
            checks.append(_Check("repeated", (f.name,), size(f.table), (f.table,), sql, partial(number, sql), counted(repeated, f.name)))
        ent = model.entity
        if ent is None or not f.entity or f.table == ent.table or model.is_derived(ent.table):
            continue
        sql = (f"SELECT count(*) FROM {t} AS {f.table} LEFT JOIN {rel(ent.table)} AS __e ON __e.{ent.key} = {f.table}.{f.entity} "
               f"WHERE {f.table}.{f.entity} IS NOT NULL AND __e.{ent.key} IS NULL")

        def add_unknown(n: Any, name: str = f.name) -> None:
            unknown[name] = n
        checks.append(_Check("entities", (f.name,), size(f.table) + size(ent.table), (f.table, ent.table), sql,
                             partial(number, sql), add_unknown))
    for f, anchors, read, sql in early_checks(model, rel):

        def count_early(sql: str = sql) -> list[int]:
            return [int(n or 0) for n in rows(finish(sql))[0]]

        def add_early(v: Any, name: str = f.name, anchors: tuple[str, ...] = anchors) -> None:
            early.extend(zip([name] * len(anchors), anchors, v, strict=True))
        checks.append(_Check("early", (f.name,), sum(map(size, read)), read, sql, count_early, add_early))
    for name_, f, read, sql in owner_checks(model, rel):

        def count_owners(sql: str = sql) -> list[Any]:
            n, u = rows(finish(sql))[0]
            return [int(n or 0), None if u is None else int(u)]

        def add_owners(v: Any, entity: str = name_, fact: str = f.name) -> None:
            owners.append((entity, fact, v[0], v[1]))
        checks.append(_Check("entities", (f"{name_}:{f.name}",), sum(map(size, read)), read, sql, count_owners, add_owners))
    for o in orders(model, rel):
        log = model.log_of(model.facts[o.fact]).table           # what the catalog counts, of a fact whose rows the engine makes
        checks.append(_Check("order", (o.subject,), size(log), (log,), o.sql, partial(number, o.sql), counted(unordered, o.subject)))
    for table, names_, log, sql in date_checks(model, rel):

        def count_undated(sql: str = sql) -> list[int]:
            return [int(n or 0) for n in rows(finish(sql))[0]]

        def add_undated(v: Any, names_: tuple[str, ...] = names_) -> None:
            undated.update(zip(names_, v, strict=True))
        checks.append(_Check("dates", names_, size(table), (log,), sql, count_undated, add_undated))
    for f, h in fact_hops(model):
        sql = orphans_sql(model, f, h, rel)
        way = model.route(f, h.to) or ()
        read = (f.table, *(y for x in way[:way.index(h) + 1] for y in (model.hierarchies[x.to].reads if x.to in model.hierarchies else (x.to,))))

        def add_orphans(n: Any, fact: str = f.name, hop: Hop = h) -> None:
            orphans.append((fact, hop.to, hop.column, n))
        checks.append(_Check("orphans", (f"{f.name}:{h.to}.{h.column}",), size(f.table) + size(h.to), read, sql,
                             partial(number, sql), add_orphans))
    for d in model.dimensions.values():
        if not _listed(model, d):
            continue
        few = cat.few(names[d.table], d.expr, MAX_VALUES) if d.table in names else None
        if few is False:                       # the database's statistics: many values, nothing to read
            continue
        r = f"{rel(d.table)} AS {d.table}"
        sql = f"SELECT v FROM (SELECT {d.own_sql} AS v FROM {r} GROUP BY {d.own_sql}) g LIMIT {MAX_VALUES + 1}"

        def read_values(d: Dimension = d, r: str = r, sql: str = sql) -> list[str] | None:
            if dialect == "duckdb" and (n := _stats(rows, f"SELECT stats({d.own_sql}) FROM {r} LIMIT 1")) is not None and n > 2 * MAX_VALUES:
                return None                    # DuckDB's column statistics: many values (its estimate may be off by some)
            got = rows(finish(sql))
            found = [v for (v,) in got if v is not None]
            return sorted(found) if len(got) <= MAX_VALUES and all(isinstance(v, str) for v in found) else None

        def add_values(v: Any, name: str = d.name) -> None:
            if v is not None:
                values[name] = tuple(v)
        checks.append(_Check("values", (d.name,), size(d.table), (d.table,), sql, read_values, add_values))

    for f, column, shown in candidates(model):
        if f.table in names and (cat.few(names[f.table], column, MAX_VALUES) is False or not cat.text(names[f.table], column)):
            continue
        sql = likely_sql(model, f, rel(f.table), column)

        def read_totals(sql: str = sql, shown: str = shown) -> list[Any]:
            if shown in values and not any(map(named, values[shown])):       # its values are read already
                return [None, None, None, 0, 0]
            name, total, others, more, days = rows(finish(sql))[0]
            return [name, None if total is None else float(total), None if others is None else float(others), int(more or 0), int(days or 0)]

        def add_totals(row: Any, f: Fact = f, column: str = column, shown: str = shown) -> None:
            if (x := judged(model, f, column, shown, row)) is not None:
                likely.append(x)
        checks.append(_Check("totals", (f"{f.name}.{column}",), size(f.table), (f.table,), sql, read_totals, add_totals))

    for f in summing(model):
        r, columns = rel(f.table), columns_by(cat.columns, names.get(f.table))
        tried = keys_of(model, f, columns)

        def read_sums(f: Fact = f, r: str = r, columns: tuple[str, ...] = columns) -> list[Any]:
            return [asdict(x) for x in per_key(model, f, r, columns, lambda sql: rows(finish(sql)))]

        def add_sums(got: list[Any]) -> None:
            per_keys.extend(RepeatedSum(**{**x, "measures": tuple(x["measures"])}) for x in got)
        if tried:
            checks.append(_Check("sums", (f.name,), size(f.table) * len(tried), (f.table,), f"{r}|{f.start(f.table)}|{tried}|{sums_of(model, f)}", read_sums, add_sums))

    sized = {t for t in names if cat.size(names[t]) is not None}
    sized |= {t for t in tables if model.inputs(t) is not None and set(model.behind(t)) <= sized}       # the subjects of checks whose rows the catalog counts
    listed = sized | {f.name for f in model.facts.values() if f.table in sized} | {d.name for d in model.dimensions.values() if d.table in sized}
    rate: dict[Kind, tuple[float, float]] = {}     # per kind of check, rows read and seconds: what a check of so many rows will take
    keep = full or previous is not None           # the versions of the tables are read for the next run to compare
    versions: dict[str, str | None] = {}

    def version(t: str) -> str | None:
        if t not in versions and (made := model.inputs(t)) is not None:       # a union, a query is as new as what it reads
            parts = [version(x) for x in made]
            versions[t] = None if None in parts else "|".join(map(str, parts))
        if t not in versions and t in names and (joined := model.joined_to(t)):       # as new as the tables its rows join
            parts = [table_version(dialect, names[t], rel(t), rows), *map(version, joined)]
            versions[t] = None if None in parts else "|".join(map(str, parts))
        if t not in versions:
            versions[t] = table_version(dialect, names[t], rel(t), rows) if t in names else None
        return versions[t]
    name = database(dialect, rows)
    mine = previous is not None and previous.dialect == dialect and previous.database == name      # versions are a database's own
    before = {d.id: d for d in previous.done} if previous is not None and mine else {}
    done_: list[Done] = []
    for c in sorted(checks, key=lambda c: (c.cost, c.kind, c.subjects)):
        now = tuple(v for t in c.tables if (v := version(t)) is not None) if keep else ()
        known = keep and len(now) == len(c.tables)
        if known and (old := before.get(c.id)) is not None and old.versions == now:
            c.apply(json.loads(old.result))
            done_.append(old)
            continue
        spent = time.perf_counter() - start
        done, took = rate.get(c.kind, (0.0, 0.0))
        expected = c.rows * took / done if done > 0 else 0.0
        if seconds <= 0 or not c.sure and (spent >= seconds or spent + expected > seconds):
            why = ("profile_seconds=0: the catalog only" if seconds <= 0 else
                   f"the budget of {seconds:g} s was spent" if spent >= seconds else
                   f"the catalog does not list it, so it may be missing or too large to read within the budget of {seconds:g} s"
                   if c.rows >= UNKNOWN_ROWS and not any(s in listed for s in c.subjects) else
                   f"the {c.rows:,} rows it reads{_of(model, c)} would take past the budget of {seconds:g} s")
            unchecked.extend(Unchecked(c.kind, s, why) for s in c.subjects)
            if c.skipped is not None:
                c.skipped()
            continue
        began = time.perf_counter()
        try:
            result = c.run()
            c.apply(result)
        except Exception as e:  # noqa: BLE001 — a table that cannot be read: not checked (the answer that reads it fails with the database's own error)
            if c.skipped is not None:
                c.skipped()
            unchecked.extend(Unchecked(c.kind, s, f"it could not be read: {str(e).splitlines()[0][:200] if str(e) else type(e).__name__}") for s in c.subjects)
            continue
        rate[c.kind] = (done + c.rows, took + time.perf_counter() - began)
        if known:
            done_.append(Done(c.id, now, json.dumps(result)))
    types = tuple(sorted((t, c, ty) for (t, c), ty in listed_types.items()))
    facts = [replace(f, unknown=unknown.get(f.fact)) for f in facts]
    repeating = with_repeats(model, keys, types, dialect, compared)        # nothing to count where no key repeats
    differ_in = count(repeating, rel, lambda sql: rows(finish(sql)), lambda t: size(t) <= most)

    def in_time(t: str) -> bool:          # by how long the checks of orphans took a row, which are such joins
        read, took = rate.get("orphans", rate.get("rows", (0.0, 0.0)))
        return time.perf_counter() - start + (size(t) * took / read if read else 0.0) <= seconds
    lost = count_rows(repeating, differ_in, rel, lambda sql: rows(finish(sql)), in_time)
    if repeating.repeats:
        orphans = _once_each(repeating, orphans, rel, number, in_time)
    return Profile(keys=tuple(sorted(keys.items())), compared=tuple(sorted(compared)), differing=tuple(differ_in), differing_rows=tuple(sorted(lost)), facts=tuple(sorted(facts, key=lambda f: f.fact)), values=tuple(sorted(values.items())),
                   sizes=tuple(sorted((t, size_) for t in tables if t in names and (size_ := cat.size(names[t])) is not None)), types=types,
                   enforced=tuple(sorted(enforced)), unchecked=tuple(unchecked), catalog=cat.unread,
                   seconds=time.perf_counter() - start, budget=None if math.isinf(seconds) else seconds, relations=tuple(sorted(tables.items())), dialect=dialect,
                   stamps=tuple(sorted(stamped.items())), read_at=read_at, database=name, never_negative=tuple(sorted(signs)), snapshots=tuple(sorted(snaps)),
                   intervals=tuple(sorted(ended)), overlaps=tuple(sorted(overlapped)), repeated=tuple(sorted(repeated)), orphans=tuple(sorted(orphans)), hierarchies=tuple(sorted(faults)),
                   days=tuple(sorted(dated, key=lambda d: (d.fact, d.part))), server=read_server(dialect, sorted(set(names.values())), rows), done=tuple(done_), version_rows=tuple(sorted(several)), undated=tuple(sorted(undated.items())), unordered=tuple(sorted(unordered)), early=tuple(sorted(early)), totals=tuple(sorted(likely, key=lambda x: (x.fact, x.column))), repeated_sums=tuple(sorted(per_keys, key=lambda x: (x.fact, x.measures))), weights=tuple(sorted(weights.items())), owners=tuple(sorted(owners, key=lambda x: x[:2])))


def _once_each(model: Model, orphans: Sequence[tuple[str, str, str, int]], rel: Callable[[str], str], number: Callable[[str], int],
               in_time: Callable[[str], bool]) -> list[tuple[str, str, str, int]]:
    """The orphans of each join, counted before a table on the way to it was found to repeat its key, and so once per copy: counted again as an answer reads that table, one
    row per key; left out where there is no time to."""
    hops = {(f.name, h.to, h.column): (f, h) for f, h in fact_hops(model)}
    out = []
    for name, table, column, n in orphans:
        f, h = hops[name, table, column]
        way = model.route(f, table) or ()
        if n and any(x.to in model.repeats for x in way[:way.index(h)]):
            if not in_time(f.table):
                continue
            n = number(orphans_sql(model, f, h, rel, lambda x: one_of_each(model, x, rel)))
        out.append((name, table, column, n))
    return out


def fitted(p: Profile, model: Model, rel: Callable[[str], str], dialect: str, database: str | None, sizes: dict[str, int] | None = None,
           loaded: Mapping[str, str] | None = None) -> Profile:
    """A profile given to an engine, for the tables as that engine reads them: what it holds of a table read from another
    relation, or of every table when it was read on another database, is dropped and named as not checked, so that an
    answer reading that table says so (KEYS_NOT_CHECKED, PROFILE_NOT_CHECKED) instead of trusting a check of other data.
    A table whose size by the catalog (`sizes`, read when the engine is made) is not the size the profile read is
    dropped too: data loaded since, or another database of the same names. A profile that does not say what it read
    (made by hand) is taken as it is. `loaded`: the tables written to since, each with why (table_stamps.changed): a key the database enforces is still
    unique there, one no statement joins by is as it was, and so is what the shape of a fact's rows says of a sum of them (a daily snapshot, a value per key, a total)."""
    if not p.relations:
        return p
    were = dict(p.relations)
    elsewhere = (p.dialect is not None and p.dialect != dialect) or (None not in (p.database, database) and p.database != database)
    then, now = dict(p.sizes), sizes or {}
    off = {t: (f"the data profile was read on {p.database or p.dialect}, and the engine reads {database or dialect}" if elsewhere else
               f"the data profile read {t} from {r}, and the engine reads {rel(t)}" if rel(t) != r else
               f"the data profile counted {then[t]:,} rows in {t} and the catalog counts {now[t]:,} now: data loaded since, or other data")
           for t, r in were.items() if elsewhere or rel(t) != r or (t in then and t in now and then[t] != now[t])}
    same = {t for t in were if t not in off} | {t for t, r in were.items() if not elsewhere and rel(t) == r}       # the types of its columns still are
    since = {t: why for t, why in (loaded or {}).items() if t not in off}
    off |= since
    if not off:
        return p
    joined, repeating = joined_tables(model), {t for t, n in p.keys or () if n}
    sure = {t for t in since if t in p.enforced or (t not in joined and t not in repeating)}
    off |= {t: off[x] for t in were if t not in off and model.inputs(t) is not None for x in model.behind(t) if x in off}
    off |= {t: off[x] for t in model.joined if t not in off for x in model.joined_to(t) if x in off}
    off |= {role: off[t] for role, h in model.hierarchies.items() for t in h.reads if t in off}
    facts = {f.name: off[f.table] for f in model.facts.values() if f.table in off}
    other = {f for f in facts if model.facts[f].table not in since}          # of other data, or other rows: nothing of them holds
    made = {f.name: off[t] for f in model.facts.values() if (t := model.log_of(f).table) in off}       # facts on tables the engine makes too
    added = {f for f in made if model.log_of(model.facts[f]).table in since}         # rows written to them undo no order that two rows lacked
    gone = {x.name for x in model.measures.values() if x.fact in facts}
    dims = {d.name for d in model.dimensions.values() if d.table in off}
    apart = {x[0]: off[t] for x in p.compared for t in (x[0], x[4]) if t in off}          # a join of two types, one side of it another table now
    return replace(p, keys=None if p.keys is None else tuple((t, n) for t, n in p.keys if t not in off or t in sure),
                   compared=tuple((*x[:-1], NOT_COUNTED) if x[0] in apart else x for x in p.compared),
                   differing=tuple(x for x in p.differing if x[0] not in off and x[0] not in apart),
                   differing_rows=tuple(x for x in p.differing_rows if x[0] not in facts and x[1] not in off and x[1] not in apart),
                   facts=tuple(f for f in p.facts if f.fact not in facts), days=tuple(d for d in p.days if d.fact not in facts), values=tuple(v for v in p.values if v[0] not in dims),
                   sizes=tuple(x for x in p.sizes if x[0] not in off), types=tuple(x for x in p.types if x[0] in same),
                   enforced=tuple(t for t in p.enforced if t not in off or t in sure), never_negative=tuple(x for x in p.never_negative if x not in gone),
                   snapshots=tuple(x for x in p.snapshots if x[0] not in other), owners=tuple(x for x in p.owners if x[1] not in facts),
                   intervals=tuple(x for x in p.intervals if x[0] not in facts), overlaps=tuple(x for x in p.overlaps if x[0] not in facts),
                   repeated=tuple(x for x in p.repeated if x[0] not in facts), version_rows=tuple(x for x in p.version_rows if x[0] not in facts),
                   undated=tuple(x for x in p.undated if x[0] not in made), unordered=tuple(x for x in p.unordered if x[0].split(":")[0] not in made or x[0].split(":")[0] in added), early=() if model.entity is None or model.entity.table in off else tuple(x for x in p.early if x[0] not in made), totals=tuple(x for x in p.totals if x.fact not in other), repeated_sums=tuple(x for x in p.repeated_sums if x.fact not in other),
                   orphans=tuple(x for x in p.orphans if x[0] not in facts and x[1] not in off), server=Server() if elsewhere else p.server, done=(),
                   weights=tuple(x for x in p.weights if x[0] not in off), hierarchies=tuple(x for x in p.hierarchies if x[0] not in off),
                   unchecked=(*(u for u in p.unchecked if not (u.subject in off if u.kind in ("keys", "joins", "weights", "hierarchies") else u.subject.split(":")[0] in made if u.kind in ("dates", "order") else u.subject in facts)),
                              *(Unchecked("keys", t, off[t]) for t, _ in keyed(model) if t in off and t not in sure),
                              *(Unchecked("joins", t, why) for t, why in apart.items()),
                              *(Unchecked("weights", t, off[t]) for t in model.bridge_weights if t in off),
                              *(Unchecked("hierarchies", t, off[t]) for t in model.hierarchies if t in off),
                              *(Unchecked("rows", f, why) for f, why in facts.items()),
                              *(Unchecked("dates", f, made[f]) for f, _ in p.undated if f in made),
                              *(Unchecked("order", x, made[x.split(":")[0]]) for x, _ in p.unordered if x.split(":")[0] in made),
                              *(Unchecked("versions", f, why) for f, why in facts.items() if model.facts[f].versions is not None)))


def describe(p: Profile) -> str:
    """The profile in a few lines, for a person (the command line, a log)."""
    out = [f"read in {p.seconds:.3f} s" + (f" (budget {p.budget:g} s)" if p.budget is not None else "")]
    if p.keys is not None:
        out.append("keys: " + (", ".join(f"{t} {'unique' if not n else f'{n:,} repeated'}" + (" (a constraint)" if t in p.enforced else "")
                                           for t, n in p.keys) or "none checked"))
    out += [f"{t}.{c}: {n:,} {'value is' if n == 1 else 'values are'} another's as a join compares them, converted to {to}" for t, c, to, _, _, _, n in p.compared if n > 0]
    for f in p.facts:
        bits = ([f"{f.rows:,} rows"] + ([f"{f.undated:,} without a date"] if f.undated else []) + ([f"{f.unowned:,} without an entity"] if f.unowned else [])
                + ([f"{f.unknown:,} of an entity its table does not hold"] if f.unknown else []))
        out.append(f"{f.fact}: " + ", ".join(bits) + (f", the last day {f.last_day}" if f.last_day else ""))
    out += [f"{f}: {n:,} rows without one of {e}" + (f", {u:,} of one its table does not hold" if u else "") for e, f, n, u in p.owners if n or u]
    out += [f"{d.fact}{f', part {d.part}' if d.part else ''}: rows on {d.share:.0%} of the days from {d.first} to {d.last}" for d in p.days if d.gaps]
    out += [f"{d}: {len(v)} values" for d, v in p.values]
    out += [f"never negative: {', '.join(p.never_negative)}"] if p.never_negative else []
    out += [f"looks like a daily snapshot: {f} (rows on {s:.0%} of its entities' days)" for f, s in p.snapshots]
    out += [f"{f}: {n:,} rows end before they start" for f, n in p.intervals if n]
    out += [f"{f}: {n:,} rows start while an earlier row of their entity still holds" for f, n in p.overlaps if n]
    out += [f"{f}: {n:,} without the date it is read by" for f, n in p.undated if n]
    out += [f"{f}: {n:,} before the {a} of their entity" for f, a, n in p.early if n]
    out += [f"{f}: {n:,} records have several rows in one version" for f, n in p.version_rows if n]
    out += [f"{f}: {n:,} rows repeat another row whole" for f, n in p.repeated if n]
    out += [f"{x.split(':')[0]}: {n:,} rows at one moment that nothing orders (read by {x.split(':')[1]})" for x, n in p.unordered if n]
    out += [f"{f}: {n:,} rows have a {c} with no row of {t}" for f, t, c, n in p.orphans if n]
    out += [f"{x.fact}: {x.said}, and the model does not declare it (stored_totals)" for x in p.totals]
    out += [f"{x.fact}: {x.said}" for x in p.repeated_sums]
    if p.server.ignores_case:
        out.append(f"the database compares text without its case ({p.server.ignores_case})")
    out += [f"{t}.{c} compares text without its case" for t, c in p.server.columns_ignoring_case]
    if p.server.zone:
        out.append(f"the database's time zone: {p.server.zone}" + (f", its today {p.server.days_ahead:+d} days from the engine's" if p.server.days_ahead else ""))
    out += [f"weights: {t} " + ("all 1" if not n else f"{n:,} {'key does' if n == 1 else 'keys do'} not add up to 1 (within 1e-6)")
            for t, n in p.weights]
    out += [f"{role}: " + (", ".join(f"{f} {n:,}" for r, f, n in p.hierarchies if r == role and n) or "a tree") for role in dict.fromkeys(r for r, _, _ in p.hierarchies)]
    out += [f"not checked: {u.kind} of {u.subject} ({u.why})" for u in p.unchecked]
    out += [f"catalog: {c}" for c in p.catalog]
    return "\n".join(out)
