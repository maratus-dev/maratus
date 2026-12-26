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

import re
from collections.abc import Collection, Sequence

from .data_profile import Profile
from .data_types import Family, family
from .model import IDENT, Fact, Hop, Model
from .notes import Note
from .request import Compiled, Use

SECONDS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}


class _Types:
    def __init__(self, profile: Profile):
        self.of = {(t, c): ty for t, c, ty in profile.types}

    def raw(self, table: str, column: str) -> str | None:
        return self.of.get((table, column.lower()))

    def family(self, table: str, column: str) -> Family | None:
        ty = self.raw(table, column)
        return None if ty is None else family(ty)


def _fact_types(model: Model, types: _Types, f: Fact, zone: str | None) -> list[str]:
    out: list[str] = []
    dated = [(f.date, f.table, "date"), *([(f.end, f.table, "end")] if f.interval and f.end and f.until != "until_next" else [])]
    ent = model.entity
    if ent is not None and ent.anchor is not None and f.entity:
        dated.append((ent.anchor, ent.table, "anchor"))
    for column, table, what in dated:
        if not column or not IDENT.fullmatch(column) or (fam := types.family(table, column)) is None:
            continue
        if fam == "text":
            out.append(f"{table}.{column}, the {what} of {f.name}, is {types.raw(table, column)}: the database refuses to compare it "
                       "with a date, or compares it as text; keep it as a date, or convert it in the model")
        elif fam == "zoned" and column not in (ent.zoned if ent is not None and table == ent.table and what == "anchor" else f.instants):
            out.append(f"{table}.{column}, the {what} of {f.name}, holds instants ({types.raw(table, column)}) and the model does not declare it `zoned`: "
                       f"its days are cut in the database's session zone{f' ({zone})' if zone else ''}, not in the model's")
    for x in model.measures.values():
        if x.base and x.fact == f.name and x.agg in ("sum", "avg") and x.expr and IDENT.fullmatch(x.expr) and types.family(f.table, x.expr) == "text":
            out.append(f"{f.table}.{x.expr}, summed by {x.name}, is {types.raw(f.table, x.expr)}: a database that adds up text fails or converts it row by row")
    hops = {h for routed in model.routes.get(f.name, {}).values() for h in routed}
    for h in sorted(hops, key=lambda h: (h.frm, h.column)):
        a, b = types.family(h.frm, h.column), types.family(h.to, h.key)
        if a is not None and b is not None and {a, b} == {"text", "number"}:
            out.append(f"{h.frm}.{h.column} ({types.raw(h.frm, h.column)}) joins {h.to}.{h.key} ({types.raw(h.to, h.key)}): a key that does not convert "
                       "finds no row, or the database refuses the comparison")
    return out


def type_notes(model: Model, profile: Profile, facts: Collection[str]) -> list[Note]:
    types = _Types(profile)
    said = [text for name in facts if (f := model.facts.get(name)) is not None for text in _fact_types(model, types, f, profile.server.zone)]
    return [Note("COLUMN_TYPE", text) for text in dict.fromkeys(said)]


def hour_notes(model: Model, profile: Profile, notes: tuple[str, ...]) -> tuple[str, ...]:
    """The notes without HOUR_OF_DATE for a fact whose date column holds times by its type: its hours are measured."""
    types = _Types(profile)
    timed = tuple(f"{f.name}: " for f in model.facts.values() if (raw := types.raw(f.table, f.date)) is not None
                  and family(raw) in ("date", "zoned") and not _a_day(raw))
    return tuple(n for n in notes if getattr(n, "code", None) != "HOUR_OF_DATE" or not str(n).startswith(timed))


def timeless(model: Model, profile: Profile, facts: Collection[str]) -> str | None:
    """Why a statement over these facts fails where it reads the time of a row: a fact's `time` is a column of numbers or of flags.
    (Such a column orders the rows of a day, so a statement that reads no hour runs.)"""
    types = _Types(profile)
    for name in facts:
        f = model.facts.get(name)
        if f is not None and f.time and IDENT.fullmatch(f.time) and types.family(f.table, f.time) in ("number", "boolean"):
            return (f"{f.table}.{f.time}, the `time` of {name}, is {types.raw(f.table, f.time)}, not a time: it orders the rows of a day and has no hour to read; "
                    f"make it one in the model, SQL over the columns of {f.table} (minutes of the day beside a date: `time: \"{f.date} + to_minutes({f.time})\"`)")
    return None


def case_notes(profile: Profile, uses: Collection[Use]) -> list[Note]:
    """CASE_IGNORED for the columns of text the statement compares (compared.py)."""
    server, types = profile.server, _Types(profile)
    if not server.ignores_case and not server.columns_ignoring_case:
        return []
    hit: dict[str, None] = {}
    for u in uses:
        column = (u.table.lower(), u.expr.lower())
        dimension = u.name != f"{u.table}.{u.expr}"      # an expression's type is not known: said; a column named in a condition must be text
        fam = types.family(u.table, u.expr) if IDENT.fullmatch(u.expr) else None
        if u.text and (column in server.columns_ignoring_case or (server.ignores_case and (fam == "text" or (fam is None and dimension)))):
            hit[u.name] = None
    if not hit:
        return []
    why = f"the database's collation {server.ignores_case}" if server.ignores_case else "the column's collation"
    return [Note("CASE_IGNORED", f"{', '.join(hit)}: text is compared without its case here ({why}): values that differ by case only are one value, "
                 "in a filter, a condition and a breakdown, as on a database that compares by bytes they are not")]


def session_notes(model: Model, profile: Profile, sql: str) -> list[Note]:
    """COLUMN_TYPE for sessions the statement reads whose rows have a day and no time by the column's type: a pause shorter than a day parts
    no two rows of one day. (Oracle's DATE holds a time; days of intervals that touch are what their sessions are made of.)"""
    types, out = _Types(profile), []
    for f in model.facts.values():
        column = f.time or f.date
        if profile.dialect == "oracle" or f.of is not None or f.interval or not _a_day(types.raw(f.table, column)):
            continue
        for s in f.sessions:
            n, unit = s.pause
            if unit != "day" and n * SECONDS[unit] < SECONDS["day"] and re.search(rf"""\.["`\[]?{s.name}\b""", sql, re.IGNORECASE):
                out.append(Note("COLUMN_TYPE", f"{f.table}.{column}, whose pauses make the sessions {s.name} of {f.name}, is {types.raw(f.table, column)}: a day without a time, so all the "
                                f"rows of one {s.per} on a day are one session, whatever its pause of {n} {unit}{'s' if n > 1 else ''}; give {f.name} `time`, a column that holds the time of the row"))
    return out


def _a_day(raw: str | None) -> bool:
    """Whether a column's type holds a day without a time."""
    return raw is not None and re.fullmatch(r"(nullable\()?date(32)?\)?", raw.strip().lower()) is not None


def day_notes(model: Model, profile: Profile, facts: Collection[str], sql: str) -> list[Note]:
    """COLUMN_TYPE for a dimension of a state read just before the time of a row (`before`) whose rows start on days by the type of
    their column, where the rows that read it hold a time: a row that starts on that day holds already."""
    types, out = _Types(profile), []
    for d in model.dimensions.values():
        if profile.dialect == "oracle" or not d.before or f'"__s_{d.name}"' not in sql and f"__s_{d.name}." not in sql:
            continue
        s = model.facts[str(d.state)]
        timed = [f"{f.table}.{f.clock}" for name in facts if (f := model.facts[name]) and (raw := types.raw(f.table, f.clock)) is not None
                 and family(raw) in ("date", "zoned") and not _a_day(raw)]
        if timed and _a_day(types.raw(s.table, s.date)):
            out.append(Note("COLUMN_TYPE", f"{s.table}.{s.date}, the start of {s.name}, is a day without a time, and {d.name} is read just before {', '.join(timed)}, a time of day: a "
                            f"row that starts on that day holds before it already, itself among them; write `from: CAST({s.date} AS DATE)` in {s.name} to read {d.name} "
                            "just before the day instead"))
    return out


def number_notes(profile: Profile, uses: Collection[Use]) -> list[Note]:
    """COLUMN_TYPE for a column of text the statement compares with a number."""
    types = _Types(profile)
    said = [f"{u.table}.{u.expr}{f', which dimension {u.name} reads,' if u.name != f'{u.table}.{u.expr}' else ''} is {types.raw(u.table, u.expr)} and is "
            "compared with a number: a database converts the text row by row, fails on a value that is not a number, or compares it as text"
            for u in uses if u.number and IDENT.fullmatch(u.expr) and types.family(u.table, u.expr) == "text"]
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


def data_notes(model: Model, profile: Profile, c: Compiled, as_of_given: bool) -> list[Note]:
    """The notes of the database and the columns for a compiled statement: the facts it reads or looks values up in,
    the columns it compares, and (`as_of_given`: the request said the day) the database's date."""
    facts = dict.fromkeys([*(f for f, _ in c.reads), *c.lookups])
    return [*type_notes(model, profile, facts), *session_notes(model, profile, c.sql), *day_notes(model, profile, facts, c.sql), *number_notes(profile, c.compared), *case_notes(profile, c.compared), *date_notes(profile, as_of_given)]
