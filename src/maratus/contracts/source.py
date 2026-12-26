"""What the contracts read through: the model on a database (its tables, its SQL, a way to run a statement), the days
checked, and the SQL pieces the checks of the data share (a fact's rows in the days checked, the rows whose way to a
table reaches a set of its keys, a fact's table read as a subquery of some of its rows)."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from ..allowed import _lit
from ..compiler import Compiled, compile_query
from ..derived import relation
from ..dialect import DuckDB
from ..formula import qualify, reads_as_of
from ..model import Fact, Hop, Measure, Model
from ..model.sources import relation as physical_relation
from ..request import Query
from ..sqltree import duckdb_text

ROWS = "__f"             # the alias of a fact's table in the SQL of the checks


@dataclass(frozen=True, slots=True)
class Bound:
    """The days checked: from `first` (none: from the start of the data) to `last` (the end of `period`, not after as_of)."""
    first: dt.date | None
    last: dt.date
    as_of: dt.date
    period: tuple[dt.date, dt.date] | None

    def request(self) -> dict[str, Any]:
        """The keys every request of the checks takes: the period (when one is given) and as_of."""
        return {**({"period": [self.period[0].isoformat(), self.period[1].isoformat()]} if self.period else {}), "as_of": self.as_of.isoformat()}

    def holds(self, day: Any) -> bool:
        d = day.date() if isinstance(day, dt.datetime) else day
        return isinstance(d, dt.date) and (self.first is None or d >= self.first) and d <= self.last

    def where(self, f: Fact, alias: str = ROWS) -> str:
        """The rows of the fact dated in the days checked (a fact of intervals: every row, its days are many)."""
        if f.interval:
            return "1 = 1"
        day = f"CAST({f.start(alias)} AS DATE)"
        return f"{day} <= {_lit(self.last)}" + (f" AND {day} >= {_lit(self.first)}" if self.first else "")


@dataclass(frozen=True, slots=True)
class Run:
    """One run of the contracts: where, which days, which measures (None: all), how many cells and rows to show, today,
    and the moment it started (UTC: the age of a fact's latest row)."""
    src: Source
    bound: Bound
    measures: frozenset[str] | None
    shown: int
    today: dt.date
    memo: dict[Any, Any]                # parts of a cause already counted (a fan-out by a dimension), shared by the contracts
    now: dt.datetime                    # the moment the run started, in UTC

    def chosen(self, m: str) -> bool:
        return self.measures is None or m in self.measures


@dataclass(frozen=True, slots=True)
class Source:
    """The model on a database: `run` runs a statement in its SQL, `built` the rollups the engine's answers read."""
    model: Model
    tables: dict[str, str]
    dialect: DuckDB
    run: Callable[[str], Sequence[Any]]
    built: dict[str, Any] | None

    def rel(self, table: str) -> str:
        """What stands in FROM for a model table (a role reads its table; a fact of changes' table is derived)."""
        if (derived := relation(self.model, table, self.rel, self.dialect, self.tables)) is not None:
            return derived
        return physical_relation(self.model, table, self.tables)

    def sql(self, text: str) -> list[tuple[Any, ...]]:
        """The rows of a statement written in DuckDB's SQL."""
        return [tuple(r) for r in self.run(self.dialect.finish(text))]

    def compile(self, request: dict[str, Any], model: Model | None = None, tables: dict[str, str] | None = None) -> Compiled:
        """A request read from the rows (never from a rollup: one built before late rows came would hide them), over
        another model (this one with a measure added) or with some tables read as subqueries."""
        return compile_query(model or self.model, request, {**self.tables, **(tables or {})}, self.dialect, {})

    def ask(self, request: dict[str, Any], model: Model | None = None, tables: dict[str, str] | None = None) -> list[tuple[Any, ...]]:
        return [tuple(r) for r in self.run(self.compile(request, model, tables).sql)]

    def answer(self, request: dict[str, Any] | Query) -> Compiled:
        """A request as the engine answers it (with the rollups it reads): the invariants'."""
        return compile_query(self.model, request, self.tables, self.dialect, self.built)

    def subset(self, f: Fact, condition: str) -> dict[str, str]:
        """`tables` that read the fact's table as its rows meeting the condition (on the alias ROWS)."""
        return {f.table: f"(SELECT {ROWS}.* FROM {self.rel(f.table)} AS {ROWS} WHERE {condition})"}

    def copies(self, f: Fact, key: str) -> dict[str, str]:
        """`tables` that read the fact's table as the copies of each key beyond the first (by the fact's date)."""
        ranked = (f"SELECT {ROWS}.*, row_number() OVER (PARTITION BY {ROWS}.{key} ORDER BY {f.start(ROWS)}) AS __copy "
                  f"FROM {self.rel(f.table)} AS {ROWS}")
        return {f.table: f"(SELECT __c.* FROM ({ranked}) AS __c WHERE __c.__copy > 1 AND __c.{key} IS NOT NULL)"}

    def reaching(self, hops: Sequence[Hop], keys: str) -> str:
        """The condition on a fact's row (ROWS) that its way along the hops reaches a key of the last table among `keys`
        (a SELECT of one column); each table on the way read by its own key, so a row is never multiplied."""
        inner = keys
        for j in range(len(hops) - 1, 0, -1):
            before, h = hops[j - 1], hops[j]
            inner = f"SELECT __t{j}.{before.key} FROM {self.rel(before.to)} AS __t{j} WHERE __t{j}.{h.column} IN ({inner})"
        return f"{ROWS}.{hops[0].column} IN ({inner})"

    def repeated(self, h: Hop) -> str:
        """A SELECT of the keys of the hop's table that more than one row has."""
        return f"SELECT __r.{h.key} FROM {self.rel(h.to)} AS __r WHERE __r.{h.key} IS NOT NULL GROUP BY __r.{h.key} HAVING count(*) > 1"

    def missing(self, hops: Sequence[Hop]) -> str:
        """The condition on a fact's row that its way reaches the table before the last hop's (or starts at the fact) and
        that its column there finds no row of the last table: the row is in the empty group of the last table's dimensions."""
        last = hops[-1]
        found = f"SELECT __k.{last.key} FROM {self.rel(last.to)} AS __k WHERE __k.{last.key} IS NOT NULL"
        if len(hops) == 1:
            return f"{ROWS}.{last.column} IS NOT NULL AND {ROWS}.{last.column} NOT IN ({found})"
        before = hops[-2]
        n = len(hops) - 1
        inner = (f"SELECT __t{n}.{before.key} FROM {self.rel(before.to)} AS __t{n} WHERE __t{n}.{last.column} IS NOT NULL "
                 f"AND __t{n}.{last.column} NOT IN ({found})")
        return self.reaching(hops[:-1], inner)


def loaded(f: Fact, alias: str = ROWS) -> str:
    """The time a row of the fact was loaded (`loaded_at`), on the row `alias`."""
    assert f.loaded_at is not None
    return f"({qualify(f.loaded_at, alias)})"


def loaded_after(f: Fact, moment: dt.datetime, d: DuckDB, alias: str = ROWS) -> str:
    """The condition that a row of the fact was loaded after the moment (to the second: a row loaded within the second
    the moment falls in counts as after it): `loaded_at` is a time in UTC without a zone (dbt's convention), compared
    with that wall clock, or an instant (a column of `zoned`), compared with the instant; each database writes the
    literal its own way (the dialect's wall_clock_t, instant_t)."""
    at = (moment.astimezone(dt.UTC) if moment.tzinfo else moment.replace(tzinfo=dt.UTC)).replace(microsecond=0)
    return f"{loaded(f, alias)} >= {duckdb_text(d.instant_t(at) if f.loaded_at in f.instants else d.wall_clock_t(at))}"


def utc(v: Any) -> dt.datetime | None:
    """A value read from `loaded_at` as a moment in UTC (a time without a zone is one in UTC, dbt's convention)."""
    if isinstance(v, dt.datetime):
        return v.astimezone(dt.UTC) if v.tzinfo else v.replace(tzinfo=dt.UTC)
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day, tzinfo=dt.UTC)
    if isinstance(v, str) and v:
        return utc(dt.datetime.fromisoformat(v))
    return None


def adds(model: Model, m: Measure, fact: Fact, states: bool = False) -> bool:
    """A measure whose cells add up over the rows of the fact's table (a sum or a count of its rows, or of the same rows
    dated by another of their dates), the parts of a cause are given for; `states`: a state's too (by a dimension, not
    by day: a row of intervals holds on many days)."""
    of = model.facts[str(m.fact)] if m.base else None
    return (of is not None and of.table == fact.table and (states or not of.interval) and m.agg in ("sum", "count") and m.funnel is None
            and (states or m.on is None) and not reads_as_of(m.where) and not reads_as_of(m.expr))


def unaffected_note(model: Model, fact: Fact, chosen: set[str] | None) -> str | None:
    """What is said of the fact's other measures, when some count rows of it twice."""
    others = [m.name for m in model.measures.values() if m.base and m.funnel is None and (chosen is None or m.name in chosen)
              and model.facts[str(m.fact)].table == fact.table and not adds(model, m, fact)]
    same = [n for n in others if model.measures[n].agg in ("count_distinct", "min", "max")]
    rest = [n for n in others if n not in same]
    parts = ([f"{', '.join(same)}: a row counted again changes no distinct count, minimum or maximum"] if same else [])
    parts += [f"{', '.join(rest)}: changed by an amount not given here (not a sum or a count of the rows)"] if rest else []
    return "; ".join(parts) or None
