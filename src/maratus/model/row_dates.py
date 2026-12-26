"""The moments of a fact's rows as a model writes them: `date`, `dates`, `time` and `from` are a column, or SQL over the
fact's table (`date: coalesce(resolved_at, updated_at)`), as a time dimension of MetricFlow, Cube and LookML is, or a
{dimension} of a table its rows join (`date: "{order_date}"`, model/joined.py). SQL is read where the column was
(Fact.start, Fact.moment); docs/design/moments.md, decision 8."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from ..formula import FormulaError, qualify
from .joined import through
from .keys import _ident, _mapping
from .objects import Fact, ModelError
from .tables import _own_table


def moment_sql(what: str, value: Any, table: str, meaning: str) -> str:
    """A column, or SQL over the columns of `table` and the {dimensions} of the tables its rows join, that gives a moment of each row."""
    if not isinstance(value, str) or not value.strip():
        raise ModelError(f"{what}: a column or an SQL expression over {table} ({meaning}), got {value!r}")
    text = value.strip()
    try:
        text = through(text)
        qualify(text, table)
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    _own_table(text, table, what, "read it through a {dimension} of that table")
    return text


def date_of(name: str, v: Mapping[str, Any], table: str, interval: bool) -> str:
    """The date of the fact's rows: `from` of a fact of intervals, else `date`; "" for a fact without one."""
    if interval:
        return moment_sql(f"fact {name}: from", v["from"], table, "the moment a row starts holding")
    return "" if v.get("date") is None else moment_sql(f"fact {name}: date", v["date"], table, "the date of a row")


def time_of(name: str, v: Mapping[str, Any], table: str) -> str | None:
    return None if v.get("time") is None else moment_sql(f"fact {name}: time", v["time"], table, "the time of a row")


def dates_of(name: str, v: Mapping[str, Any], table: str, interval: bool) -> tuple[tuple[str, str], ...]:
    """A fact's `dates`: other dates of its rows (name -> column or SQL) that a measure may follow instead of `date` (the
    date of a refund next to the date of the order: DAX's inactive relationship that USERELATIONSHIP turns on)."""
    if v.get("dates") is None:
        return ()
    if interval:
        raise ModelError(f"fact {name}: dates: a fact of intervals holds from `from`; other dates of its rows are not built")
    out = tuple((_ident(d, f"fact {name}: dates"), moment_sql(f"fact {name}: dates: {d}", c, table, "another date of a row"))
                for d, c in _mapping(v["dates"], f"fact {name}: dates").items())
    own = through(str(v.get("date")).strip())
    if same := next((d for d, c in out if c == own), None):
        raise ModelError(f"fact {name}: dates: {same} is the fact's own date")
    return out


def dated(facts: Mapping[str, Fact]) -> dict[str, Fact]:
    """For every other date of a fact, the fact dated by it, under the name fact__date: the same rows, table and joins,
    read by the measures that follow that date. They are no facts of the model's own (`of`): a measure names the fact
    and its `date`."""
    out: dict[str, Fact] = {}
    for f in facts.values():
        for d, moment in f.dates:
            name = f"{f.name}__{d}"
            if name in facts:
                raise ModelError(f"fact {f.name}: dates: {d}: the fact {name} exists; the fact read by its date {d} takes that name")
            out[name] = replace(f, name=name, date=moment, time=None, dates=(), of=f.name, order_by=(f.date, *([f.time] if f.time else [])))
    return out
