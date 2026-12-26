"""The SQL of the ends of a fact of intervals where the engine makes a table of its rows: the sessions of intervals (derived_sessions.py) and
the end of a group of them (derived_groups.py). A row holds from `from` until `to` (not included) or to the end of its `last_day`; it is open
while that is empty or the model's `open`.

Sessions count in whole seconds from the start of 1970, as a duration does (builder/durations.py): a day may start a row that a moment ends, and no
database compares a date with a moment as the next does. An open row reaches farther than any other."""
from __future__ import annotations

import datetime as dt

from .dialect import DuckDB
from .formula import requalify
from .model import Fact, Model
from .model.zones import UTC
from .sqltree import duckdb_text

EPOCH = dt.date(1970, 1, 1)
NEVER = 9_000_000_000_000                       # seconds: later than any date a database holds
SECONDS = {"minute": 60, "hour": 3600, "day": 86400}


def raw_end(f: Fact, alias: str) -> str:
    """The value of the row's `to` or `last_day`."""
    return f"({requalify(str(f.end), f.table, alias)})"


def opened(f: Fact, alias: str, d: DuckDB) -> str:
    """SQL, a condition: the row has no end."""
    end = raw_end(f, alias)
    return f"{end} IS NULL" + (f" OR {duckdb_text(d.as_date_t(d.moment_t(end)))} = {duckdb_text(d.date_t(f.open))}" if f.open else "")


def ended_by(f: Fact, alias: str, day: str, d: DuckDB) -> str:
    """SQL, a condition: the row ends on the day or before, its `to` then, its `last_day` the day before at the latest."""
    return f"{duckdb_text(d.as_date_t(d.moment_t(raw_end(f, alias))))} {'<' if f.until == 'last_day' else '<='} {day}"


def reach(model: Model, f: Fact, alias: str, d: DuckDB) -> tuple[str, str]:
    """The seconds the row starts at and those it holds until, not before it starts: on the clock of elapsed time where `from` or `to` is an
    instant and the zone's clocks change, else on the clock on the wall."""
    zone = model.timezone or UTC
    start, end_at = (None, None) if zone == UTC else (f.utc(alias, f.date), f.ended(alias))
    starts, ends = start is not None, end_at is not None

    def seconds(moment: str, at: bool) -> str:
        wall = moment if at or not (starts or ends) else duckdb_text(d.utc_clock_t(moment, zone))
        return f"CAST({duckdb_text(d.seconds_t(wall, d.date_t(EPOCH)))} AS BIGINT)"
    first = seconds(start or f.start(alias), starts)
    if f.end is None:
        return first, str(NEVER)
    end = duckdb_text(d.moment_t(raw_end(f, alias)))
    if end_at is not None:
        end = end_at
    elif f.until == "last_day":
        end = duckdb_text(d.shift_t(d.as_date_t(end), 1, "day"))
    return first, f"CASE WHEN {opened(f, alias, d)} THEN {NEVER} ELSE greatest({seconds(end, ends)}, {first}) END"
