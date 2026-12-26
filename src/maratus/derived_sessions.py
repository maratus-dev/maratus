"""The SQL of the sessions of a fact's rows (model/sessions.py): the fact's table with a column more for each, the key of the
session a row is in. It stands in FROM wherever the table is read (derived.py).

Per value of `per`, in the order of time, of the rows that pass `where`: a row starts a session when no row is before it, or the one before is farther than the
pause; the number of a session is the count of such starts so far. Rows of one moment get one number whatever their order: the
running count takes them together (the frame a window with an order has by default, RANGE). Standard SQL for the seven databases:
the moment before is a maximum over a one-row frame, empty where there is none, where ClickHouse's lag gives a default.

Of a fact of intervals a row starts a session when it starts farther than the pause from the latest end of all the rows before it, not from the end of
the one before: a row may lie inside another. Of rows that start together the first in the frame decides, and any of them would alike."""
from __future__ import annotations

from collections.abc import Sequence

from . import sqltree as t
from .derived_ends import SECONDS, reach
from .dialect import DuckDB
from .formula import requalify
from .model import Fact, Model, Session
from .model.zones import UTC, utc_time
from .sqltree import duckdb_text

AT, ON, STARTS = "__at_", "__on_", "__starts_"      # of a row, for the session named after: its moment, its day, whether it starts one
TILL = "__till_"                                    # ... and of an interval the second it holds until; its moment is a second too


def sessions_sql(model: Model, source: str, sessions: Sequence[tuple[Fact, Session]], d: DuckDB) -> str:
    """The rows of `source` with the key of each session first: were the table to have a column of that name, the
    model's sessions are what is read (`check` reports it)."""
    at = [x for f, s in sessions for x in (_reaches(model, f, s, d) if f.interval else _moments(f, s, model.timezone or UTC, d))]
    starts = [f"{_parted(s) if f.interval else _starts(s)} AS {STARTS}{s.name}" for f, s in sessions]
    keys = [f"{_key(s)} AS {s.name}" for _, s in sessions]
    return (f"SELECT {', '.join(keys)}, __r.* FROM (SELECT __m.*, {', '.join(starts)} FROM (SELECT __s.*, {', '.join(at)} "
            f"FROM {source} AS __s) AS __m) AS __r")


def made(source: str, sessions: Sequence[tuple[Fact, Session]]) -> bool:
    """Whether what stands in FROM has the sessions already (some rows of the table cut out of it, a contract's)."""
    return all(f" AS {STARTS}{s.name}" in source for _, s in sessions)


def _moments(f: Fact, s: Session, zone: str, d: DuckDB) -> list[str]:
    """The row's moment, on the clock of elapsed time when it is an instant (a column of `zoned` named alone), and with `cut` its
    day. A dated row whose `time` is empty is at the midnight of its day, a row without a date at no moment."""
    at_utc = f.utc("__s", f.time or f.date)
    instant = at_utc is not None
    local = f.moment("__s")          # as the table holds it: a cast would cut the fractions of a second on ClickHouse and Trino
    at = at_utc if at_utc is not None else local
    if at_utc is not None and f.own_zone(f.date) is not None and f.time in (None, f.date):        # an instant whose zone is not known is on no day
        at = f"CASE WHEN {local} IS NOT NULL THEN {at_utc} END"
    if f.time and f.time != f.date:
        start = f.start("__s")
        midnight = f"CAST({duckdb_text(d.as_date_t(start))} AS TIMESTAMP)"
        own = f.own_zone(f.date) or f.own_zone(f.time)
        there = midnight if not instant else duckdb_text(d.utc_clock_t(midnight, zone)) if own is None else utc_time(midnight, f"__s.{own.zone_name}")
        at, local = (f"CASE WHEN {start} IS NOT NULL THEN coalesce({x}, {y}) END" for x, y in ((at, there), (local, midnight)))
    return [f"{_kept(f, s, at)} AS {AT}{s.name}", *([f"{duckdb_text(d.as_date_t(local))} AS {ON}{s.name}"] if s.cut == "day" else [])]


def _kept(f: Fact, s: Session, at: str) -> str:
    """The row's moment when it makes sessions: a row that does not pass `where` is at none."""
    return at if s.where is None else f"CASE WHEN ({requalify(s.where, f.table, '__s')}) THEN {at} END"


def _reaches(model: Model, f: Fact, s: Session, d: DuckDB) -> list[str]:
    """The seconds an interval starts at and holds until."""
    first, last = reach(model, f, "__s", d)
    till = f"CASE WHEN {f.start('__s')} IS NOT NULL THEN {last} END"
    return [f"{_kept(f, s, first)} AS {AT}{s.name}", f"{_kept(f, s, till)} AS {TILL}{s.name}"]


def _parted(s: Session) -> str:
    """1 on an interval that starts a session: farther than the pause from the latest end of those before it."""
    n, unit = s.pause
    before = f"max(__m.{TILL}{s.name}) OVER (PARTITION BY __m.{s.per} ORDER BY __m.{AT}{s.name} ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)"
    return f"CASE WHEN __m.{AT}{s.name} IS NULL OR __m.{AT}{s.name} <= {before} + {n * SECONDS[unit]} THEN 0 ELSE 1 END"


def _starts(s: Session) -> str:
    """1 on a row that starts a session, 0 on one that goes on with the one before it and on a row at no moment."""
    def before(column: str) -> str:
        return (f"max(__m.{column}{s.name}) OVER (PARTITION BY __m.{s.per} ORDER BY __m.{AT}{s.name} "
                "ROWS BETWEEN 1 PRECEDING AND 1 PRECEDING)")
    n, unit = s.pause
    goes_on = f"__m.{AT}{s.name} <= {duckdb_text(t.plus(before(AT), t.interval(n, unit)))}"
    if s.cut == "day":
        goes_on += f" AND __m.{ON}{s.name} = {before(ON)}"
    return f"CASE WHEN __m.{AT}{s.name} IS NULL OR ({goes_on}) THEN 0 ELSE 1 END"


def _key(s: Session) -> str:
    """The value of `per`, a # and the number of the session among its own: one column that tells the sessions of all of them apart."""
    count = f"sum(__r.{STARTS}{s.name}) OVER (PARTITION BY __r.{s.per} ORDER BY __r.{AT}{s.name})"
    return (f"CASE WHEN __r.{s.per} IS NOT NULL AND __r.{AT}{s.name} IS NOT NULL THEN "
            f"CAST(__r.{s.per} AS VARCHAR) || '#' || CAST(CAST({count} AS BIGINT) AS VARCHAR) END")
