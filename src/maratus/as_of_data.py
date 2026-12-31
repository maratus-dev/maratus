"""`as_of: data` in a request: the last complete day of the data it reads, so that "last 7 days" are the last seven days there
is data for (Rill's `as of watermark`; SEMANTICS section 2, docs/design/as-of-data.md).

A statement is built as of a day it knows: the dates of `period` and of the rows `fill` adds, which cohorts are old enough,
which rollup may be read are all decided before there is SQL. So the day is read first, by one small statement (an aggregate
per fact), and the request is answered as of it, as it would be with the date written in it."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Any

from . import sqltree as t
from .builder import _Builder
from .builder.samples import _bases
from .compared import dims_read, walk
from .dates import _end
from .dialect import DialectLike, DuckDB
from .dialect import dialect as get_dialect
from .errors import QueryError
from .experiments import experiment_request
from .grains import whole_until
from .known import known_tables, parse_known
from .last_day_sql import mark_row_t
from .model import Calendar, Fact, Model
from .notes import Note
from .request import Query, parse, request_paths, request_zone, with_anchor, with_formulas
from .request_over import one_value
from .request_periods import undated
from .rollup_days import day_of

EXPOSURES = "__x_"            # the facts an experiment adds: its exposures, no fact of the model
Rows = Callable[[str], Sequence[Sequence[Any]]]


@dataclass(frozen=True, slots=True)
class LastDays:
    """The statement that reads the last day of data of each fact that decides, and what it is read for."""
    sql: str | None                     # None: no fact decides
    facts: tuple[Fact, ...]             # a row (its position, its day) for each
    others: tuple[str, ...]             # the facts read without a watermark, next to facts with one: they decide nothing
    latest: dt.date                     # the day the request is as of without `as_of`: never later than this


def facts_read(model: Model, q: Query) -> list[Fact]:
    """The facts the request reads: those its measures count (through formulas, nested measures, the rankings of trims, the
    events of a window, the model's min_group where it merges groups) and those the dimensions it reads are made of. Not a fact without a date, nor one dated ahead, whose
    last row says nothing of the data's end. `model`: with the request's formulas, paths and anchor."""
    read = {_loaded(model, model.facts[n]).name for n in _under(model, q)}
    return [f for f in model.facts.values() if f.name in read and f.date and not f.ahead and not f.name.startswith(EXPOSURES)]


def _under(model: Model, q: Query) -> Iterator[str]:
    """The facts under the request's measures, and those the dimensions it reads are made of (a state, a first or last value, a column of
    a table of groups; the measure of one is among the instances walked)."""
    walked = walk(model, q)
    yield from (str(x.fact) for w in walked for x in _bases(model, w.inst.measure) if x.fact)
    for d in (model.dimensions[n] for n in dims_read(model, q, walked)):
        yield from (f for f in (d.state, d.take_fact) if f)
        if d.table and (g := model.grouped(d.table)) is not None:
            yield g.of


def _loaded(model: Model, f: Fact) -> Fact:
    """The fact whose rows were loaded: the fact itself, not its rows by another of their dates; of one made of another fact's
    rows (its changes, its groups) and without a watermark of its own, that fact, whose latest row is where its data ends too."""
    f = model.facts[f.of] if f.of else f
    src = model.made_of(f) if f.watermark is None else None
    return f if src is None else _loaded(model, src)


def last_days(model: Model, request: dict[str, Any], tables: dict[str, str] | None = None, dialect: DialectLike = None) -> LastDays:
    """The statement that reads where the data of the request ends. A fact's last complete day is its `watermark`; where no fact
    read has one, the day of each one's latest row."""
    d: DuckDB = get_dialect(dialect)
    body, asked = undated(request), model
    try:
        if body.get("experiment") is not None:
            model, body, _, _ = experiment_request(model, body)
        q = one_value(parse(model, body, stacks=True))[0][1]        # a row per value of a parameter: each value reads the same facts
        model = with_anchor(with_formulas(request_paths(model, q), q.formulas), q.anchor)
        known = parse_known(model, request, request_zone(request) or model.timezone)
        latest = known[1] if known else model.default_as_of()
        model = model.at(latest)
        read = facts_read(model, q)
    except QueryError as e:
        e.ask(asked, undated(request), tables, dialect)
        raise
    marked = [f for f in read if f.watermark is not None]
    facts, others = (marked, [f.name for f in read if f.watermark is None]) if marked else (read, [])
    if not facts:
        return LastDays(None, (), (), latest)
    if known:
        tables = known_tables(model, known[0], tables or {}, d, q.snapshot)
    b = _Builder(model, replace(q, as_of=latest, known_as_of=None), tables or {}, d)
    parts = []
    for n, f in enumerate(facts):
        on = f.table if f.watermark is None else model.marked(f)
        last = f.watermark or f"max({f.start(f.table)})"
        moment = t.lit(None) if f.watermark is not None or f.grain is not None else t.agg("max", f.moment(f.table))
        parts.append(mark_row_t([t.alias(t.lit(n), "n", quoted=False), t.alias(t.cast(last, "DATE"), "last_day", quoted=False),
                                 t.alias(t.cast(moment, "TIMESTAMP"), "last_moment", quoted=False)], last, f"{b.rows_of(on)} AS {on}"))
    return LastDays(b.d.finish(t.union_all(parts)), tuple(facts), tuple(others), latest)


def dated_by_data(model: Model, request: dict[str, Any], rows: Rows, tables: dict[str, str] | None = None,
                  dialect: DialectLike = None) -> tuple[dict[str, Any], Note]:
    """The request as of the last complete day of the data it reads, a date, and the note that says which day and why."""
    x = last_days(model, request, tables, dialect)
    found = rows(x.sql) if x.sql is not None else ()
    read = {int(n): day_of(v) for n, v, _ in found}
    cut = {x.facts[int(n)].name: at for n, _, v in found if (at := _within(v, read[int(n)])) is not None}
    ends = {f.name: _whole(f, day, model.calendar) for n, f in enumerate(x.facts) if (day := read.get(n)) is not None}
    day = min([x.latest, *ends.values()])
    return {**request, "as_of": day.isoformat()}, Note("AS_OF_DATA", _words(x, ends, day, cut))


def _within(moment: Any, day: dt.date | None) -> str | None:
    """The time of a fact's latest row, when its column holds one: the last day may be loaded up to it only. None for a day alone."""
    if moment is None or day is None or day_of(moment) != day:
        return None
    at = str(moment)[11:16]
    return None if at in ("", "00:00") else at


def _whole(f: Fact, day: dt.date, cal: Calendar) -> dt.date:
    """The last day of data of a fact, of one whose row stands for a period (`grain`) the last day of its last whole one: of its
    latest row's, or of the last one over by the day its `watermark` names (builder/grains.py reads it so)."""
    if f.grain is None:
        return day
    return _end(f.grain, day, cal) if f.latest or f.watermark is None else whole_until(f.grain, day, cal)


def _words(x: LastDays, ends: dict[str, dt.date], day: dt.date, cut: dict[str, str]) -> str:
    if not ends:
        return f"as_of: data: the request reads no fact with a dated row, so it is as of {day}, as without `as_of`"
    marked = x.facts[0].watermark is not None
    own = ("its watermark" if marked else "the day of its latest row: it has no `watermark`, so that day counts as complete") if len(ends) == 1 else (
        "their watermarks" if marked else "the days of their latest rows: they have no `watermark`, so those days count as complete")
    if cut:         # the day is taken whole all the same: a shop closes at 18:00 every day, and only the model's author knows
        own += f", though {', '.join(f'the last row of {n} is of {at}' for n, at in cut.items())}: what came after it that day may not be loaded, and `watermark: max(...) - INTERVAL 1 DAY` ends the data a day earlier"
    said = f"{', '.join(f'{n} {d}' for n, d in ends.items())} ({own})"
    if day < min(ends.values()):
        out = f"as_of: data: as of {day}, the last complete day by the calendar; the data goes on after it: {said}"
    else:
        out = f"as_of: data: as of {day}, the {'earliest ' if len(ends) > 1 else ''}last day of the data the request reads: {said}"
    if empty := [f.name for f in x.facts if f.name not in ends]:
        out += f"; {', '.join(empty)}: no dated row"
    return out + (f"; {', '.join(x.others)}: without a `watermark`, so not asked where the data ends" if x.others else "")
