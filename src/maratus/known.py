"""Answers as known at a moment (bitemporal answers): `known_as_of` in a request reads each fact's rows loaded by that
moment, by the fact's `loaded_at`, next to `as_of`, which cuts the rows by their own days (SEMANTICS section 2).

`as_of` is valid time, the days the rows are about; `known_as_of` is system time, when the rows came into the data
(Kulkarni and Michels 2012, SQL:2011's `FOR SYSTEM_TIME AS OF`). A row whose `loaded_at` is at or before the moment is
known (SQL:2011: a row whose system-time period starts at or before the moment); a later one is not read. The cut is
made where a table is read: the statement reads the fact's table as a subquery of its rows known then (contracts read a
fact's late rows the same way), so every part of the statement (a watermark, a dimension from a measure, an inner
statement) reads the same rows, and no rollup is read (one built later holds the late rows).

As in SQL:2011, where `AS OF` is written on a system-versioned table and a table without system time is read as it is,
a fact without `loaded_at` is read whole: the answer's note KNOWN_AS_OF names it. A dimension's table is read as it is
now: a value rewritten since (a customer's country) is today's in both readings.
"""
from __future__ import annotations

import datetime as dt
import zoneinfo
from collections.abc import Iterable, Mapping
from typing import Any

from .derived import bare, standing
from .dialect import DuckDB
from .errors import Conflict, QueryError
from .formula import qualify
from .model import Fact, Model
from .model.zones import UTC
from .notes import Note
from .sqltree import duckdb_text

KNOWN = "known_as_of"
ALIAS = "__known"            # the alias of a fact's table inside the subquery of its rows known then


def parse_known(model: Model, body: Mapping[str, Any], zone: str | None) -> tuple[dt.datetime, dt.date] | None:
    """`known_as_of` of a request: the moment (an aware datetime in UTC) and the day the request is as of when it gives
    no `as_of` (that moment's day in the request's zone, less the model's as_of_lag: the request as it was asked then).
    A moment without an offset is a wall-clock time in the request's zone (`timezone`, else the model's, else UTC); a
    date alone is the end of that day there (the rows loaded by the midnight after it, as lake_snapshots reads a date)."""
    value = body.get(KNOWN)
    if value is None:
        return None
    tz = dt.UTC if (zone or UTC) == UTC else zoneinfo.ZoneInfo(str(zone))
    if isinstance(value, dt.datetime):
        moment, day = value, None
    elif isinstance(value, dt.date):
        moment, day = None, value
    elif isinstance(value, str):
        text = value.strip()
        try:
            if len(text) == 10:
                moment, day = None, dt.date.fromisoformat(text)
            else:
                moment, day = dt.datetime.fromisoformat(text), None
        except ValueError as e:
            raise QueryError(f"known_as_of: expected a moment, an ISO date and time (\"2026-04-02T09:30\", \"2026-04-02T09:30:00+02:00\") "
                             f"or a date (the end of that day), got {value!r}") from e
    else:
        raise QueryError(f"known_as_of: expected a moment, an ISO date and time or a date, got {value!r}")
    if day is not None:
        start = dt.datetime(day.year, day.month, day.day, tzinfo=tz) + dt.timedelta(days=1)
        return start.astimezone(dt.UTC), day - dt.timedelta(days=model.as_of_lag)
    assert moment is not None
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=tz)
    return aware.astimezone(dt.UTC), aware.astimezone(tz).date() - dt.timedelta(days=model.as_of_lag)


def shown(moment: dt.datetime) -> str:
    """A moment in words, in UTC: 2026-04-02 09:30:00 UTC."""
    return f"{moment.astimezone(dt.UTC):%Y-%m-%d %H:%M:%S} UTC"


def known_tables(model: Model, moment: dt.datetime, tables: Mapping[str, str], d: DuckDB, snapshot: int | None = None,
                 late: bool = False) -> dict[str, str]:
    """`tables` with each table of a fact with `loaded_at` read as its rows loaded by the moment (a row without a time it
    was loaded counts as loaded before any moment, as the contracts read it: not late); `late`: its rows loaded after
    it instead. A role of such a table reads the same rows, cut too; a fact of changes is derived from its source's rows,
    cut there. In the model of an experiment's request, its exposures table with `loaded_at` is cut the same way."""
    if snapshot is not None:
        raise Conflict("known_as_of: `snapshot` reads every table as a DuckLake catalog kept it, `known_as_of` the rows loaded by a "
                       "moment: give one of them")
    out = dict(tables)
    for physical, f in cut_tables(model).items():
        assert f.loaded_at is not None
        cond = _known_loaded(f.loaded_at, f.instants, moment, d)
        cond = f"NOT {cond}" if late else cond
        for name in [physical, *(t for t in tables if t != physical and model.source(t) == physical)]:
            with bare(name):             # the sessions of a fact's rows are made of the rows known by then
                rel = standing(model, name, tables, d)
            out[name] = f"(SELECT {ALIAS}.* FROM {rel} AS {ALIAS} WHERE {cond})"
    x = model.trial
    if x is not None and x.loaded_at is not None:
        physical = model.source(x.table)
        zoned = model.zoned.get(x.table, model.zoned.get(physical, frozenset()))
        cond = _known_loaded(x.loaded_at, zoned, moment, d)
        cond = f"NOT {cond}" if late else cond
        for name in [physical, *(t for t in tables if t != physical and model.source(t) == physical)]:
            with bare(name):             # the sessions of a fact's rows are made of the rows known by then
                rel = standing(model, name, tables, d)
            out[name] = f"(SELECT {ALIAS}.* FROM {rel} AS {ALIAS} WHERE {cond})"
    return out


def cut_tables(model: Model) -> dict[str, Fact]:
    """The physical tables `known_as_of` cuts, each with its fact that has `loaded_at`; two facts of one table that read
    their load time otherwise are refused, with the fix."""
    out: dict[str, Fact] = {}
    for f in model.facts.values():
        if f.loaded_at is None or f.changes is not None:     # a fact of changes (of groups: never one here) is cut through its source's table
            continue
        physical = model.source(f.table)
        if (other := out.get(physical)) is not None and other.loaded_at != f.loaded_at:
            raise Conflict(f"known_as_of: facts {other.name} and {f.name} read the table {physical} and its load time two ways "
                           f"({other.loaded_at!r} and {f.loaded_at!r}): give them one `loaded_at`")
        out.setdefault(physical, f)
    return out


def _known_loaded(loaded_at: str, zoned: Iterable[str] | frozenset[str], moment: dt.datetime, d: DuckDB) -> str:
    """The condition that a row (ALIAS) was loaded by the moment, for a `loaded_at` expression: a time in UTC without a
    zone (dbt's convention), compared with that wall clock, or an instant (a column of `zoned`), compared with the instant;
    each database writes the literal its own way (the dialect's wall_clock_t, instant_t)."""
    at = moment.astimezone(dt.UTC)
    loaded = f"({qualify(loaded_at, ALIAS)})"
    literal = duckdb_text(d.instant_t(at) if loaded_at in zoned else d.wall_clock_t(at))
    return f"({loaded} IS NULL OR {loaded} <= {literal})"


def cut_fact(model: Model, fact: str) -> bool:
    """Whether `known_as_of` cuts the rows of the fact: its table (a fact of changes, one on a table of groups: its source's) is one with `loaded_at`."""
    f = model.facts[fact]
    if (src := model.made_of(f)) is not None:
        return cut_fact(model, src.name)
    cut, own = cut_tables(model), model.source(f.table)
    if own in cut or model.inputs(own) is None:
        return own in cut
    parts = model.behind(own)               # a union without a load time of its own: its parts are cut, each by its fact's
    if model.queried(own) is not None:      # a query may read a list too, which no fact loads
        parts = tuple(t for t in parts if t in {model.source(f.table) for f in model.facts.values()})
    if 0 < sum(t in cut for t in parts) < len(parts):
        raise Conflict(f"known_as_of: {fact} reads {own}, {'a union of' if model.united(own) else 'made by its sql from'} {', '.join(parts)}, and only {', '.join(t for t in parts if t in cut)} "
                       f"{'has' if sum(t in cut for t in parts) == 1 else 'have'} a load time (`loaded_at` of a fact): give {fact} a `loaded_at` over the columns of {own}")
    return bool(parts) and all(t in cut for t in parts)


def facts_read(model: Model, measured: Iterable[str], tables: Iterable[str]) -> list[str]:
    """The facts an answer reads: those of its measures, and those whose tables (`tables`, recorded as the statement was
    written) only a dimension or a filter reads (a dimension from a measure, a state, a first value). The entity's table
    is read by every such statement as a dimension's: a fact on it counts only when a measure reads it."""
    entity, read = model.entity.table if model.entity else None, set(tables)
    return list(dict.fromkeys([*measured, *(f.name for f in model.facts.values() if f.of is None and f.table in read and f.table != entity)]))


def known_note(model: Model, moment: dt.datetime, facts: Iterable[str], exposure: tuple[str, bool] | None = None) -> Note:
    """KNOWN_AS_OF: the moment, the facts read as known then and those read whole (no `loaded_at`). `exposure`: the name of
    an experiment and whether its exposures table has a `loaded_at` (cut then, or read whole)."""
    read = list(dict.fromkeys(facts))
    cut = [f for f in read if cut_fact(model, f)]
    whole = [f for f in read if f not in cut]
    said = f"the rows loaded by {shown(moment)} (`known_as_of`)" + (f" of {', '.join(cut)}" if cut else "")
    if whole:
        said += (f"; {', '.join(whole)} read whole: no time each row was loaded (`loaded_at`), so its rows loaded later are counted "
                 f"too (as SQL:2011 reads a table without system time)")
    if exposure is not None:
        name, loaded = exposure
        said += (f"; the exposures of {name} loaded by then" if loaded else
                 f"; the exposures of {name} read whole: no `loaded_at` on the experiment, so exposures logged later are counted too")
    return Note("KNOWN_AS_OF", said + "; the dimensions' tables as they are now")

