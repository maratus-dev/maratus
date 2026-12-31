"""Time zones: the model's `timezone` (an IANA name, UTC when absent) and the columns that hold instants (a TIMESTAMP
WITH TIME ZONE: `tables: {events: {zoned: [event_time]}}`).

The engine reads such a column as its wall-clock time in the model's zone, a plain TIMESTAMP, wherever it reads it: the
day of a row, the period cut, life windows, hours, weeks and the days of `as_of` all come from that local time, on every
database. A column without a zone (DATE, TIMESTAMP) is read as it is: its SQL does not change (SEMANTICS section 15).

The conversion is written in DuckDB's SQL, `CAST(timezone('Europe/Berlin', CAST(x AS TIMESTAMPTZ)) AS TIMESTAMP)`,
which DuckDB runs and each other dialect writes its own way (dialect.py: `local_time`).
"""
from __future__ import annotations

import datetime as dt
import difflib
import itertools
import re
import zoneinfo
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import lru_cache
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlglot import exp

from ..formula import READ, _parse, columns_in, fill, placeholders
from .moments import Clocks, Moment, by_moments, moment_values
from .refs import IDENT
from .rewrite import rewritten, with_columns
from .row_zones import IN_UTC

if TYPE_CHECKING:
    from .objects import Dimension, Fact, GroupColumn, Groups, Model, TableUnion

UTC = "UTC"
EAST, WEST = 14, 12          # the hours the clocks of the world are at most ahead of UTC, and behind it
ZONE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+){0,2}")   # Europe/Berlin, America/Argentina/Buenos_Aires, UTC
LOCAL = "timezone"          # DuckDB's function of a zone and an instant: the wall-clock time there (the marker dialect.py reads)


def zone_of(value: Any) -> str | None:
    """The model's `timezone`, checked: an IANA name the time zone database knows (`Europe/Berlin`); None when absent.
    A bare offset (`+03:00`) is refused: it has no daylight saving time, so its days would be an hour off half the year
    in most places (Cube refuses it too)."""
    from .objects import ModelError  # objects.py reads this module's SQL helpers
    if value is None:
        return None
    if not isinstance(value, str) or not ZONE_NAME.fullmatch(value) or re.fullmatch(r"(?:UTC|GMT)?[+-]\d.*", value):
        raise ModelError(f"timezone: an IANA time zone name (Europe/Berlin, America/New_York, UTC), got {value!r}; "
                         "a bare offset has no daylight saving time and is not taken")
    if value != UTC and not _known(value):
        known = zoneinfo.available_timezones()
        close = difflib.get_close_matches(value, sorted(known), n=1)
        hint = (f", did you mean {close[0]}?" if close else "") if known else (
            ": this Python has no time zone database (pip install tzdata)")
        raise ModelError(f"timezone: unknown time zone {value!r}{hint}")
    return value


@lru_cache(maxsize=64)
def _known(name: str) -> bool:
    try:
        zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return False
    return True


def now_in(zone: str | None) -> dt.datetime:
    """Now on the clock on the wall: in the model's zone when it names one, else the machine's own (as before zones were known)."""
    if zone is None:
        return dt.datetime.now()
    return dt.datetime.now(dt.UTC if zone == UTC else zoneinfo.ZoneInfo(zone)).replace(tzinfo=None)


def today(zone: str | None) -> dt.date:
    """Today, by now_in()."""
    return now_in(zone).date()


class Turn(NamedTuple):
    """The times from `start` until `end` on the clock on the wall that a zone's clocks skip (they go forward), or show twice."""
    start: dt.datetime
    end: dt.datetime
    twice: bool


def turns_of(zone: str | None, first: dt.date, last: dt.date) -> list[Turn]:
    """The changes of the zone's clocks on the days first .. last."""
    return [] if zone in (None, UTC) else [x for x in _turns(str(zone), first.year, last.year) if x.start.date() <= last and x.end.date() >= first]


@lru_cache(maxsize=256)
def _turns(zone: str, first: int, last: int) -> tuple[Turn, ...]:
    """The changes of the zone's clocks in these years: the offset is read every 12 hours, and the instant of a change found to the second."""
    tz = zoneinfo.ZoneInfo(zone)
    at = dt.datetime(max(first, 2) - 1, 12, 31, tzinfo=dt.UTC)
    end = dt.datetime(min(last, 9998) + 1, 1, 2, tzinfo=dt.UTC)
    step, out = dt.timedelta(hours=12), []
    while at < end:
        a, b = _offset(at, tz), _offset(at + step, tz)
        if a != b:
            change = _change(at, at + step, tz).replace(tzinfo=None)
            out.append(Turn(change + min(a, b), change + max(a, b), b < a))
        at += step
    return tuple(out)


def _offset(at: dt.datetime, tz: dt.tzinfo) -> dt.timedelta:
    """The offset of the zone's clocks from UTC at an instant."""
    offset = at.astimezone(tz).utcoffset()
    assert offset is not None
    return offset


def _change(a: dt.datetime, b: dt.datetime, tz: dt.tzinfo) -> dt.datetime:
    """The first second of the new offset, one offset holding at the instant a and another at b, whole seconds both."""
    while b - a > dt.timedelta(seconds=1):
        mid = a + dt.timedelta(seconds=(b - a) // dt.timedelta(seconds=2))
        a, b = (mid, b) if _offset(mid, tz) == _offset(a, tz) else (a, mid)
    return b


@lru_cache(maxsize=4096)
def day_start(zone: str, d: dt.date) -> tuple[dt.datetime, bool]:
    """The first instant (in UTC) whose wall clock in the zone is on day d or later, and whether every later instant's
    is too: then `local date of x >= d` is `x >= that instant`, a condition on the bare column an index or a partition
    can use. Not so where the clocks go back across midnight (a fall at 00:30 by an hour: the day before comes again)."""
    tz = dt.UTC if zone == UTC else zoneinfo.ZoneInfo(zone)
    start = dt.datetime.combine(d, dt.time(), tz).astimezone(dt.UTC)    # fold 0: the first of a time seen twice; a skipped one at the change
    step = dt.timedelta(hours=1)
    at = [start - dt.timedelta(days=2) + k * step for k in range(97)]
    for a, b in itertools.pairwise(at):
        if a.astimezone(tz).utcoffset() == b.astimezone(tz).utcoffset():
            continue
        b = _change(a, b, tz)
        if b.astimezone(tz).date() < (b - dt.timedelta(seconds=1)).astimezone(tz).date():
            return start, False
    return start, True


def local_time(x: str, zone: str, of_row: bool = False) -> str:
    """SQL: the instant x (a TIMESTAMP WITH TIME ZONE) as the wall-clock time in the zone, a TIMESTAMP; `of_row`: the zone is SQL over
    the row, not a name."""
    name = zone if of_row else f"'{zone}'"
    return f"CAST({LOCAL}({name}, CAST({x} AS TIMESTAMPTZ)) AS TIMESTAMP)"


def utc_time(x: str, zone: str) -> str:
    """SQL: the wall-clock time x in the zone (SQL over the row) as the wall clock in UTC of the moment it names there, a TIMESTAMP."""
    return f"CAST({LOCAL}('{UTC}', {LOCAL}({zone}, CAST({x} AS TIMESTAMP))) AS TIMESTAMP)"


def column_at(alias: str, column: str, zone: str, zoned: frozenset[str]) -> str:
    """The column of the row `alias`: its wall-clock time in the zone when it holds instants, else as it is."""
    return local_time(f"{alias}.{column}", zone) if column in zoned else f"{alias}.{column}"


def in_zone(text: str, zoned: frozenset[str], zone: str, tables: tuple[str, ...] = ()) -> str:
    """SQL written in the model with every column that holds instants (plain, or qualified by one of `tables`) read as
    its wall-clock time in the zone; the text as it is when it reads none. {dimension} placeholders stay."""
    return with_columns(text, zoned, tables, lambda column: local_time(column, zone))


CHOSEN = "instant__"          # the mark of an instant the text reads in a zone it names, while the others are read in the model's


def in_named_zone(text: str, instants: frozenset[str], tables: tuple[str, ...]) -> str:
    """The text with `timezone(zone, x)` and `x AT TIME ZONE zone` of a column x that holds instants as the wall clock of the zone it names: x is marked,
    so that it is not read in the model's zone first (its clock there, taken for one of the zone named, was hours off, with no word)."""
    if "zone" not in text.lower() or instants.isdisjoint(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text)):
        return text
    names: dict[str, str] = {}

    def mark(d: str) -> str:
        names[f"zph__{len(names)}"] = d
        return f"zph__{len(names) - 1}"

    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.AtTimeZone):
            x, zone = node.this, node.args["zone"]
        elif isinstance(node, exp.Anonymous) and node.name.lower() == LOCAL and len(node.expressions) == 2:
            zone, x = node.expressions
        else:
            return node
        if not isinstance(x, exp.Column) or x.name not in instants or x.table not in ("", *tables):
            return node
        return _parse(local_time(exp.column(f"{CHOSEN}{x.name}", table=x.args.get("table")).sql(dialect=READ), zone.sql(dialect=READ), of_row=True))
    out = _parse(fill(text, mark) if placeholders(text) else text).transform(put).sql(dialect=READ)
    for k, d in names.items():
        out = re.sub(rf"\b{k}\b", "{" + d + "}", out)
    return out


def zoned_columns(table: str, value: Any) -> frozenset[str]:
    """A table's `zoned`: the columns that hold instants (TIMESTAMP WITH TIME ZONE), a list of names."""
    from .objects import ModelError
    if value is None:
        return frozenset()
    if not isinstance(value, list) or not value or not all(isinstance(c, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", c) for c in value):
        raise ModelError(f"table {table}: zoned: a list of the columns that hold instants (TIMESTAMP WITH TIME ZONE), e.g. [event_time]")
    return frozenset(value)


def at_zone(model: Model, zone: str | None) -> Model:
    """The model with its days, hours and today in the zone of a request (`"timezone": "America/New_York"`, as Cube's,
    Looker's and Malloy's query time zone), its columns that hold instants read there; as it is without one, or in its
    own zone. Its rollups hold the days of the model's own zone (rollups.py reads none of them in another one)."""
    if zone is None or zone == model.timezone:
        return model
    base = model.unzoned or model
    return replace(with_zones(replace(base, timezone=zone)), unzoned=base)


def built_zone(model: Model) -> str | None:
    """The zone the model's rollups hold the days of, when a request reads its columns that hold instants in another
    zone; None when they are read in the model's own (or it has none)."""
    if not model.zoned or model.unzoned is None or model.unzoned.timezone == model.timezone:
        return None
    return model.unzoned.timezone or UTC


def with_instants(read: TableUnion, written: TableUnion, instants: frozenset[str]) -> TableUnion:
    """The union with its columns of instants as the parts' tables hold them: such a column is read in the zone where the union is read."""
    return replace(read, parts=tuple(replace(p, columns=tuple(was if was[0] in instants else now for now, was in zip(p.columns, w.columns, strict=True)))
                                     for p, w in zip(read.parts, written.parts, strict=True)))


def with_zones(model: Model) -> Model:
    """The model with its SQL over columns that hold instants converted to their local time in the model's zone (rewrite.py says which SQL).
    The columns a fact and the entity name (`date`, `time`, an anchor) are converted where they are read (Fact.start, Fact.moment,
    Entity.anchor_at)."""
    if not model.zoned and not model.row_zones:
        return model
    zone, of = model.timezone or UTC, model.zoned_in
    by_clocks: dict[tuple[str, str], str] = {}          # (a table, SQL over it) -> the form in it that takes the time between two moments by the clocks
    clocks = _clocks(model, zone)

    def sql(text: str, table: str) -> str:
        written = text
        text = in_named_zone(text, of(table) | {z.column for z in model.zones_in(table) if z.held == "instant"}, (table,))
        if (zone != UTC or model.row_zones) and (c := clocks.get(table)) is not None:
            text, form = by_moments(text, c)
            if form is not None:
                by_clocks[table, written] = form
        return in_zone(text, of(table), zone, (table,)).replace(CHOSEN, "")
    read = _ordered(model, rewritten(model, sql), clocks, zone)
    facts = {n: replace(f, zone=zone, zoned=of(f.table), own=model.zones_in(f.table),
                         end_instant=end if (end := model.facts[n].end) in of(f.table) and f.until == "to" else None,
                         moments=_dated(model.facts[n], clocks.get(f.table), sql)) if of(f.table) or model.zones_in(f.table) else f for n, f in read.facts.items()}
    facts = {n: replace(f, end_instant=f.end) if f.until == "to" and f.end_instant is None and any(m.wall == f.end for m in f.moments) else f for n, f in facts.items()}
    facts = {n: _with_instants(f, model.facts[n], c, sql) if (c := clocks.get(f.table)) is not None and c.taken else f for n, f in facts.items()}
    ent = read.entity
    for d in model.dimensions.values() if clocks and (zone != UTC or model.row_zones) else ():        # over other dimensions: it reads no column
        if d.over and (form := by_moments(d.expr, next(iter(clocks.values())))[1]) is not None:
            by_clocks["", d.expr] = form
    values = frozenset(n for n, x in model.measures.items() if x.base and x.agg in ("min", "max") and x.expr and (c := clocks.get(model.facts[str(x.fact)].table)) is not None and c.is_face(x.expr))
    dated = {("fact", n): x for n, f in model.facts.items() if f.of is None and (c := clocks.get(f.table)) is not None and c.own for x in (f.time or f.date,)
             if x and not IDENT.fullmatch(x) and c.is_moment(x) and any(z.column in columns_in(x) for z in c.own)}
    return replace(read, by_clocks=_named(model, by_clocks) | dated, clock_values=values, facts=facts, entity=ent and replace(ent, zone=zone, zoned=of(ent.table)), groups={n: with_kept(g, model.groups[n], of(n)) for n, g in read.groups.items()}, unions={
        n: with_instants(u, model.unions[n], of(n)) for n, u in read.unions.items()})


def _ordered(written: Model, read: Model, clocks: Mapping[str, Clocks], zone: str) -> Model:
    """The model `read` with every key that orders rows (the `ties` of a fact and of a first or last value, the `order` of a table of groups, the `version` of a record) that is a moment by
    its form in the order of the instants, as a fact's `date` and `time` are: the clock on the wall shows an hour twice. Any other key reads the clock."""
    if zone == UTC and not written.row_zones:
        return read

    def by_instants(keys: tuple[tuple[str, bool], ...], was: tuple[tuple[str, bool], ...], table: str) -> tuple[tuple[str, bool], ...]:
        c = clocks.get(table)
        return keys if c is None else tuple((_instant(x, c), down) if c.is_moment(x) else now for now, (x, down) in zip(keys, was, strict=True))

    def fact(f: Fact, was: Fact) -> Fact:
        if f.versions is not None and was.versions is not None and not written.zones_in(f.table):      # on a clock of its own a version is told by its column
            keys = by_instants(tuple((x, False) for x in f.versions.version), tuple((x, False) for x in was.versions.version), f.table)
            f = replace(f, versions=replace(f.versions, version=tuple(x for x, _ in keys)))
        return replace(f, ties=by_instants(f.ties, was.ties, f.table)) if f.ties else f
    return replace(read, facts={n: fact(f, written.facts[n]) for n, f in read.facts.items()},
                   dimensions={n: replace(d, ties=by_instants(d.ties, written.dimensions[n].ties, read.facts[str(d.take_fact)].table)) if d.ties else d for n, d in read.dimensions.items()},
                   groups={n: replace(g, order=by_instants(g.order, written.groups[n].order, read.facts[g.of].table)) if g.order else g for n, g in read.groups.items()})


def _instant(text: str, c: Clocks) -> str:
    """SQL that is a moment, as something that orders as the instants do: a column of them as the table holds it, else the clock of UTC."""
    return text if text in c.zoned else in_zone(c.instant_of(text), c.zoned, c.zone, (c.table,)).replace(CHOSEN, "")


def _clocks(model: Model, zone: str) -> dict[str, Clocks]:
    """The moments of each table, for SQL over it: those of others it reads as {dimensions}."""
    def in_utc(column: str) -> str:
        alias, _, name = column.rpartition(".")
        return local_time(f"{alias}{'.' if alias else ''}{CHOSEN}{name}", UTC)

    def wall_in_utc(x: str, of: str, of_row: bool) -> str:
        return utc_time(x, of if of_row else f"'{of}'")
    out: dict[str, Clocks] = {}
    for t in dict.fromkeys([*model.tables, *(f.table for f in model.facts.values()), *([model.entity.table] if model.entity else [])]):
        out[t] = Clocks(t, model.zones_in(t), model.zoned_in(t), zone, {}, in_utc, wall_in_utc)
    for t, g in model.groups.items():
        lost = {z.column for z in model.zones_in(model.facts[g.of].table)}
        if faces := frozenset(c.name for c in g.columns if c.agg in KEPT and c.expr in lost):
            out[t] = replace(out[t], faces=faces)
    beside = {t: moment_values(c, [_beside(f) for f in model.facts.values() if f.table == t and f.of is None]) for t, c in out.items()}
    read = {t: replace(c, beside=beside[t]) for t, c in out.items()}

    def is_moment(d: Dimension) -> bool:
        """Whether a dimension's value is the clock of a moment: a column that is one, a first or last value of one, the least or greatest of an entity."""
        if d.measure is not None:
            x = model.measures.get(str(d.measure))
            return x is not None and x.base and x.agg in ("min", "max") and bool(x.expr) and (c := read.get(model.facts[str(x.fact)].table)) is not None and c.is_moment(str(x.expr))
        return bool(d.expr) and not d.bins and not d.over and (c := read.get(d.table)) is not None and c.is_moment(d.expr)
    named = frozenset(n for n, d in model.dimensions.items() if is_moment(d))
    return {t: replace(c, moments=named) for t, c in read.items()}


def _beside(f: Fact) -> list[tuple[str, str]]:
    """The values a row has of one other row, a name and its SQL there: of the row before and after, and of one it makes a pair with."""
    return [*f.previous, *f.next, *((p.name, p.expr) for p in f.pairs if p.expr is not None and p.agg in KEPT)]


def _with_instants(f: Fact, written: Fact, c: Clocks, sql: Callable[[str, str], str]) -> Fact:
    """The fact with the instants of the values of the rows beside a row that some SQL takes the time from: each the value's own row's, chosen as the value is."""
    def more(refs: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
        return tuple((f"{IN_UTC}{n}", in_zone(c.instant_of(e), c.zoned, c.zone, (f.table,)).replace(CHOSEN, "")) for n, e in refs if n in c.taken)
    names = {n for n, _ in _beside(written)} & c.taken
    if not names:
        return f
    pairs = dict(more(tuple(_beside(written))))
    return replace(f, pairs=(*f.pairs, *(replace(p, name=f"{IN_UTC}{p.name}", expr=pairs[f"{IN_UTC}{p.name}"]) for p in f.pairs if f"{IN_UTC}{p.name}" in pairs)),
                   previous=(*f.previous, *more(written.previous)), next=(*f.next, *more(written.next)), skips_empty=f.skips_empty | {f"{IN_UTC}{n}" for n in names & f.skips_empty},
                   fits=(*f.fits, *((f"{IN_UTC}{n}", sql(w, f.table)) for n, w in written.fits if n in names)))


def _named(model: Model, found: dict[tuple[str, str], str]) -> dict[tuple[str, str], str]:
    """The forms by what of the model holds them: ("measure", its name), ("dimension", its name), ("funnel", its name)."""
    if not found:
        return {}
    texts = [*((("measure", x.name), model.facts[str(x.fact)].table, (x.expr, x.where)) for x in model.measures.values() if x.base and x.fact in model.facts),
             *((("dimension", d.name), "" if d.over else d.table, (d.expr,)) for d in model.dimensions.values() if (d.table or d.over) and not d.measure),
             *((("funnel", fn.name), model.facts[fn.fact].table, (*(c for _, c in fn.steps), *(x.where for x in fn.exclude))) for fn in model.funnels.values())]
    return {name: form for name, table, held in texts if (form := next((found[table, x] for x in held if x and (table, x) in found), None)) is not None}


CHANGED_AT = "valid_from"           # the column of a fact of changes that holds the moment a value starts (dbt's dbt_valid_from)
KEPT = ("first", "last", "min", "max")          # what a column of a table of groups takes of its rows' moments and gives as one of them


def made_instants(facts: Mapping[str, Fact], groups: Mapping[str, Groups], zoned: Mapping[str, frozenset[str]], sources: Mapping[str, str]) -> dict[str, frozenset[str]]:
    """The columns of instants of the tables the engine makes of a fact's rows, as those of a union are its parts': the moment a value starts (a fact of changes) and
    the first, the last, the least or the greatest of a column of instants named alone, or the end of a group of intervals (a table of groups)."""
    found = dict(zoned)

    def held(f: Fact) -> frozenset[str]:
        return found.get(f.table) or found.get(sources.get(f.table, f.table), frozenset())
    for _ in range(len(facts) + 1):          # a table may be made of one made before it
        now = {**{f.table: frozenset({CHANGED_AT}) for f in facts.values() if f.changes is not None and _holds(facts[f.changes.of].clock, facts[f.changes.of], held(facts[f.changes.of]))},
               **{t: columns for t, g in groups.items() if (columns := frozenset(c.name for c in g.columns if _keeps(c, facts[g.of], held(facts[g.of]))))}}
        if all(found.get(t) == columns for t, columns in now.items()):
            break
        found |= now
    return found


def _keeps(c: GroupColumn, f: Fact, held: frozenset[str]) -> bool:
    return c.agg in KEPT and _holds(c.expr, f, held) or c.agg == "end" and f.until == "to" and _holds(f.end, f, held)


def _holds(text: str | None, f: Fact, held: frozenset[str]) -> bool:
    """Whether a column, or SQL by its form, is an instant of the fact's table (`held`: its columns of instants)."""
    return text in held or bool(text and held) and Clocks(f.table, (), held, UTC, {}, str, lambda x, _, __: x).is_moment(str(text))


def _dated(f: Fact, c: Clocks | None, sql: Callable[[str, str], str]) -> tuple[Moment, ...]:
    """Of the fact's date, time and `to` written as SQL, those that are moments of the model's zone."""
    if c is None:
        return ()
    texts = dict.fromkeys(x for x in (f.date, f.time, f.end if f.until == "to" else None) if x and not IDENT.fullmatch(x))
    return tuple(Moment(sql(x, f.table), in_zone(c.instant_of(x), c.zoned, c.zone, (f.table,)).replace(CHOSEN, ""), x) for x in texts
                 if c.is_moment(x) and not any(z.column in columns_in(x) for z in c.own))


def with_kept(read: Groups, written: Groups, instants: frozenset[str]) -> Groups:
    """The table of groups with its columns of instants as the fact's table holds them: such a column is read in the zone where the table is read."""
    return replace(read, columns=tuple(replace(now, expr=was.expr) if was.name in instants else now for now, was in zip(read.columns, written.columns, strict=True)))
