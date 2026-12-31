"""Notes an answer takes from what the data profile says of the database and of the tables' columns (data_profile.py):

- COLUMN_TYPE: a column of a fact the answer reads is kept in a type the model's use of it does not fit: a date as text,
  a sum or an average of text, a join key of another family than the key it is looked up by, or a date that holds
  instants (TIMESTAMP WITH TIME ZONE) the model does not declare `zoned`, so that days are cut in the session's zone;
  or days alone where the pauses between rows make sessions, or where rows are read as just before a time of day;
- CASE_IGNORED: the database, or the column, compares text without its case, and the statement compares such a column
  (compared.py), however the request came to it: "Paid" and "paid" are one value there;
- SERVER_DATE: the request names no `as_of`, and the database's current date is not the engine's (the engine's clock, in
  the model's zone, is the one as_of is taken from);
- ORPHANS_IN_DATA: a join of the answer whose orphans its statement does not count (total rows, a funnel, a sample, an
  inner statement, a difference, ClickHouse, Trino and SQL Server) has orphans over all the history, by the profile."""
from __future__ import annotations

import functools
import re
from collections.abc import Collection, Sequence

from sqlglot import exp

from .data_profile import Profile
from .data_types import Family, family
from .model import IDENT, Fact, Hop, Model
from .notes import Note
from .request import Compiled, Use
from .sqltree import duckdb_text, tree_of

SECONDS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}


class _Types:
    """The types of the columns by the catalog. A column of a union has one in each part: `kept` gives them all, and a note names the part."""
    def __init__(self, model: Model, profile: Profile):
        self.model, self.of = model, {(t, c): ty for t, c, ty in profile.types}

    def kept(self, table: str, column: str) -> list[tuple[str, str]]:
        """(where the column is kept, in words; its type) of each place it is kept in whose type is known: the table, or the parts of a union. SQL that casts
        has the type it casts to."""
        if (u := self.model.united(table)) is not None and column in u.columns:
            return [(f"{table}.{column} in the part {p.name}", ty) for p in u.parts if (x := dict(p.columns)[column]) is not None for _, ty in self.kept(p.table, x)]
        ty = self.of.get((table, column.lower())) if IDENT.fullmatch(column) else _cast_to(column)
        return [] if ty is None else [(f"{table}.{column}" if IDENT.fullmatch(column) else f"{column} of {table}", ty)]

    def of_family(self, table: str, column: str, *families: Family) -> list[tuple[str, str]]:
        """Those of `kept` whose type is of one of the families; of a column alone."""
        return [(at, ty) for at, ty in self.kept(table, column) if family(ty) in families] if IDENT.fullmatch(column) else []


@functools.lru_cache(maxsize=1024)
def _cast_to(sql: str) -> str | None:
    """The type SQL gives by the cast it is, None for any other."""
    x = tree_of(sql)
    while isinstance(x, exp.Paren):
        x = x.this
    return duckdb_text(x.args["to"]) if isinstance(x, exp.Cast) else None


def _fact_types(model: Model, types: _Types, f: Fact, zone: str | None) -> list[str]:
    out: list[str] = []
    dated = [(f.date, f.table, "date"), *([(f.end, f.table, "end")] if f.interval and f.end and f.until != "until_next" else [])]
    ent = model.entity
    if ent is not None and ent.anchor is not None and f.entity:
        dated.append((ent.anchor, ent.table, "anchor"))
    for column, table, what in dated:
        if not column:
            continue
        out += [f"{at}, the {what} of {f.name}, is {ty}: the database refuses to compare it with a date, or compares it as text; keep it as a date, or convert it in the model"
                for at, ty in types.of_family(table, column, "text")]
        if column not in (ent.zoned if ent is not None and table == ent.table and what == "anchor" else f.instants):
            out += [f"{at}, the {what} of {f.name}, holds instants ({ty}) and the model does not declare it `zoned`: its days are cut in the database's session "
                    f"zone{f' ({zone})' if zone else ''}, not in the model's" for at, ty in types.of_family(table, column, "zoned")]
    for x in model.measures.values():
        if x.base and x.fact == f.name and x.agg in ("sum", "avg") and x.expr:
            out += [f"{at}, summed by {x.name}, is {ty}: a database that adds up text fails or converts it row by row" for at, ty in types.of_family(f.table, x.expr, "text")]
    hops = {h for routed in model.routes.get(f.name, {}).values() for h in routed}
    for h in sorted(hops, key=lambda h: (h.frm, h.column)):
        out += [f"{at} ({ty}) joins {to} ({key}): a key that does not convert finds no row, or the database refuses the comparison"
                for at, ty in types.of_family(h.frm, h.column, "text", "number") for to, key in types.of_family(h.to, h.key, "text", "number") if family(ty) != family(key)]
    return out


def type_notes(model: Model, profile: Profile, facts: Collection[str]) -> list[Note]:
    types = _Types(model, profile)
    said = [text for name in facts if (f := model.facts.get(name)) is not None for text in _fact_types(model, types, f, profile.server.zone)]
    return [Note("COLUMN_TYPE", text) for text in dict.fromkeys(said)]


def hour_notes(model: Model, profile: Profile, notes: tuple[str, ...]) -> tuple[str, ...]:
    """The notes without HOUR_OF_DATE for a fact whose date column holds times by its type: its hours are measured."""
    types = _Types(model, profile)
    timed = tuple(f"{f.name}: " for f in model.facts.values() if f.date and (kept := types.kept(f.table, f.date)) and all(_timed(ty) for _, ty in kept))
    return tuple(n for n in notes if getattr(n, "code", None) != "HOUR_OF_DATE" or not str(n).startswith(timed))


def timeless(model: Model, profile: Profile, facts: Collection[str]) -> str | None:
    """Why a statement over these facts fails where it reads the time of a row: a fact's `time` is a column of numbers or of flags.
    (Such a column orders the rows of a day, so a statement that reads no hour runs.)"""
    types = _Types(model, profile)
    for name in facts:
        f = model.facts.get(name)
        if f is not None and f.time and (kept := types.of_family(f.table, f.time, "number", "boolean")):
            return (f"{kept[0][0]}, the `time` of {name}, is {kept[0][1]}, not a time: it orders the rows of a day and has no hour to read; "
                    f"make it one in the model, SQL over the columns of {f.table} (minutes of the day beside a date: `time: \"{f.date} + to_minutes({f.time})\"`)")
    return None


def case_notes(model: Model, profile: Profile, uses: Collection[Use]) -> list[Note]:
    """CASE_IGNORED for the columns of text the statement compares (compared.py)."""
    server, types = profile.server, _Types(model, profile)
    if not server.ignores_case and not server.columns_ignoring_case:
        return []
    hit: dict[str, None] = {}
    for u in uses:
        column = (u.table.lower(), u.expr.lower())
        dimension = u.name != f"{u.table}.{u.expr}"      # an expression's type is not known: said; a column named in a condition must be text
        kept = types.kept(u.table, u.expr) if IDENT.fullmatch(u.expr) else []
        if u.text and (column in server.columns_ignoring_case or (server.ignores_case and (any(family(ty) == "text" for _, ty in kept) or (not kept and dimension)))):
            hit[u.name] = None
    if not hit:
        return []
    why = f"the database's collation {server.ignores_case}" if server.ignores_case else "the column's collation"
    return [Note("CASE_IGNORED", f"{', '.join(hit)}: text is compared without its case here ({why}): values that differ by case only are one value, "
                 "in a filter, a condition and a breakdown, as on a database that compares by bytes they are not")]


def session_notes(model: Model, profile: Profile, sql: str) -> list[Note]:
    """COLUMN_TYPE for sessions the statement reads whose rows have a day and no time by the column's type: a pause shorter than a day parts
    no two rows of one day. (Oracle's DATE holds a time; days of intervals that touch are what their sessions are made of.)"""
    types, out = _Types(model, profile), []
    for f in model.facts.values():
        days = [] if profile.dialect == "oracle" or f.of is not None or f.interval or not f.clock else [(at, ty) for at, ty in types.kept(f.table, f.clock) if _a_day(ty)]
        if not days:
            continue
        united = model.united(f.table) is not None
        for s in f.sessions:
            n, unit = s.pause
            if unit != "day" and n * SECONDS[unit] < SECONDS["day"] and re.search(rf"""\.["`\[]?{s.name}\b""", sql, re.IGNORECASE):
                rows = f"rows of one {s.per} on a day"
                together = (f"the {rows} there are at one moment, its midnight, and in one session, one of its own unless a row of another part is that near" if united else
                            f"all the {rows} are one session")
                out += [Note("COLUMN_TYPE", f"{at}, whose pauses make the sessions {s.name} of {f.name}, is {ty}: a day without a time, so {together}, whatever its pause of "
                                            f"{n} {unit}{'s' if n > 1 else ''}; give {f.name} `time`, a column that holds the time of the row") for at, ty in days]
    return out


def _a_day(raw: str) -> bool:
    """Whether a column's type holds a day without a time."""
    return re.fullmatch(r"(nullable\()?date(32)?\)?", raw.strip().lower()) is not None


def _timed(raw: str) -> bool:
    """Whether a column's type holds a time of a day."""
    return family(raw) in ("date", "zoned") and not _a_day(raw)


def day_notes(model: Model, profile: Profile, facts: Collection[str], sql: str) -> list[Note]:
    """COLUMN_TYPE for a dimension of a state read just before the time of a row (`before`) whose rows start on days by the type of
    their column, where the rows that read it hold a time: a row that starts on that day holds already."""
    types, out = _Types(model, profile), []
    for d in model.dimensions.values():
        if profile.dialect == "oracle" or not d.before or f'"__s_{d.name}"' not in sql and f"__s_{d.name}." not in sql:
            continue
        s = model.facts[str(d.state)]
        timed = [at for name in facts if (f := model.facts[name]).clock for at, ty in types.kept(f.table, f.clock) if _timed(ty)]
        for at in (at for at, ty in types.kept(s.table, s.date) if timed and IDENT.fullmatch(s.date) and _a_day(ty)):
            out.append(Note("COLUMN_TYPE", f"{at}, the start of {s.name}, is a day without a time, and {d.name} is read just before {', '.join(timed)}, a time of day: a "
                            f"row that starts on that day holds before it already, itself among them; write `from: CAST({s.date} AS DATE)` in {s.name} to read {d.name} "
                            "just before the day instead"))
    return out


def number_notes(model: Model, profile: Profile, uses: Collection[Use]) -> list[Note]:
    """COLUMN_TYPE for a column of text the statement compares with a number."""
    types = _Types(model, profile)
    said = [f"{at}{f', which dimension {u.name} reads,' if u.name != f'{u.table}.{u.expr}' else ''} is {ty} and is "
            "compared with a number: a database converts the text row by row, fails on a value that is not a number, or compares it as text"
            for u in uses if u.number for at, ty in types.of_family(u.table, u.expr, "text")]
    return [Note("COLUMN_TYPE", text) for text in dict.fromkeys(said)]


def date_notes(profile: Profile, as_of_given: bool) -> list[Note]:
    ahead = profile.server.days_ahead
    if as_of_given or not ahead:
        return []
    return [Note("SERVER_DATE", f"the database's current date was {abs(ahead)} {'day' if abs(ahead) == 1 else 'days'} {'after' if ahead > 0 else 'before'} "
                 "the engine's when the data profile was read (their time zones, or a clock): as_of was taken from the engine's, in the model's zone; "
                 "say `as_of` to fix it")]


def uncounted_notes(model: Model, profile: Profile, uncounted: Sequence[tuple[str, Hop]], counts: bool) -> tuple[list[Note], bool]:
    """(notes, every join known): the orphans over all history of the joins the answer's statement did not count; the
    second is False when the profile did not check one of them. `counts`: whether this database counts them in the
    statement, so that a join it did not count is one the statement cannot (an unchecked one is then said)."""
    out: list[Note] = []
    missing: list[str] = []
    for fact, h in uncounted:
        n = profile.orphaned(fact, h.to, h.column)
        if n is None:
            missing.append(f"{fact} -> {h.to}")
        elif n:
            out.append(Note("ORPHANS_IN_DATA", f"{fact}: {n:,} {'row' if n == 1 else 'rows'} of all its history {'has' if n == 1 else 'have'} a {h.column} "
                            f"that finds no row of {h.to} (by the data profile): every value read through {h.to} is empty for "
                            f"{'it' if n == 1 else 'them'}; the answer's own statement does not count its rows of them"))
    if missing and counts:
        out.append(Note("ORPHANS_NOT_COUNTED", f"{', '.join(dict.fromkeys(missing))}: nobody counted whether there are rows whose key finds no row of the joined table "
                        "(neither the parts of this answer nor the data profile)"))
    return out, not missing


def filtered_notes(profile: Profile, c: Compiled) -> list[Note]:
    """ORPHANS_IN_DATA of the request's filters: the rows whose key finds no row of the table a filter reads are in no answer to it, whatever value it asks for
    (sales of the channel `paid` and of all the others add up to less than the sales). Not of a join whose rows uncounted_notes tells already."""
    out = []
    for fact, h, dims in c.filtered:
        if (n := profile.orphaned(fact, h.to, h.column)) and (fact, h) not in c.uncounted:
            one, on = n == 1, " and ".join(dims)
            out.append(Note("ORPHANS_IN_DATA", f"{fact}: {n:,} {'row' if one else 'rows'} of all its history {'has' if one else 'have'} a {h.column} that finds no row of {h.to} "
                            f"(by the data profile): {'it has' if one else 'they have'} no {on}, so the filter on {on} leaves {'it' if one else 'them'} out whatever value it asks for"))
    return out


def data_notes(model: Model, profile: Profile, c: Compiled, as_of_given: bool) -> list[Note]:
    """The notes of the database and the columns for a compiled statement: the facts it reads or looks values up in,
    the columns it compares, and (`as_of_given`: the request said the day) the database's date."""
    facts = dict.fromkeys([*(f for f, _ in c.reads), *c.lookups])
    return [*filtered_notes(profile, c), *type_notes(model, profile, facts), *session_notes(model, profile, c.sql), *day_notes(model, profile, facts, c.sql), *number_notes(model, profile, c.compared), *case_notes(model, profile, c.compared), *date_notes(profile, as_of_given)]
