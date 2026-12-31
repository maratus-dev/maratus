"""Statements that outlive the check of their keys: a view, the SELECT that fills a rollup or a stored sample (docs/design/safe-join.md, "A statement kept").

An answer is written for the data as it is, and joins a key that was counted unique as it stands. A view answers tomorrow, and the SELECT of a rollup, written by
an engine without a connection as a rule, runs after every load: no check of today holds then, so both read every table they join by its key one row per key, as an
answer does where the key repeats. Not where the database keeps the key unique, or the table's own query makes it so; and where the types of the columns are not known
(one row per key takes a maximum, which not every database has of true and false) the rows are joined as they are, and the statement names the keys it relies on.

A rollup is a table: what it was built by is no longer seen. Its comment tells it (`rollup_comment_sql`), and the engine reads a rollup over a key that repeats only
where the comment says that the key was read one row per value; else from the rows, with the reason among `rollups` of the compiled request."""
from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import date

from .join_types import NOT_COUNTED, Compared, joined_tables
from .model import Model
from .one_row import key_of, with_repeats
from .repeated import ONCE, keyed, proven

ONE_ROW = re.compile(r"__one_row_per\s*[=:]\s*([^\s;]+)")
CONVERTED = "~"                  # after a key read as its join compares it, converted to another type


def kept(model: Model, rel: Callable[[str], str], dialect: str, repeats: Mapping[str, int] | None = None, types: Iterable[tuple[str, str, str]] = (),
         compared: Sequence[Compared] = (), enforced: Collection[str] = ()) -> Model:
    """The model (as it was given, no table marked) as a statement kept for later reads it. The rest is the data profile's, where there is one: what `with_repeats`
    takes, and the tables whose key the database enforces."""
    if model.repeats or model.rewritten:           # an engine's own model: marked by its profile already
        return model
    joined = joined_tables(model)
    unsure = [t for t, k in keyed(model) if t in joined and t not in enforced and not proven(model, t, k, rel)]
    return with_repeats(model, repeats, types, dialect, [(*x[:-1], NOT_COUNTED) if x[4] and not x[-1] else x for x in compared], unsure)


def read_once(model: Model, read: Collection[str]) -> tuple[str, ...]:
    """The keys a statement reads one row per value (`campaigns.id`), by what it recorded (recorded.py)."""
    return tuple(f"{t}.{key_of(model, t)}{CONVERTED if x.compared else ''}" for t, x in sorted(model.repeats.items()) if ONCE + t in read)


def comment(day: date, once: Sequence[str]) -> str:
    """The comment of a rollup's table: the day it was built as of, and the keys it read one row per value."""
    return f"__as_of={day.isoformat()}" + (f" __one_row_per={','.join(once)}" if once else "")


def said_once(text: str | None) -> frozenset[str]:
    """The keys a rollup's comment says it was built by, one row per value."""
    return frozenset(m[1].split(",")) if text and (m := ONE_ROW.search(text)) is not None else frozenset()


def relied(keys: Sequence[str]) -> str:
    """The line before a statement that joins keys as they stand; without a semicolon, at which some clients cut a script."""
    return (f"/* relies on unique keys nobody checked: {', '.join(keys)}. A value there twice counts the rows joined to it twice, and "
            "an engine made with a connection checks */\n") if keys else ""


class Built(dict[str, date | None]):
    """The rollups that may be read, each with the day it was built as of (None: not built), and what to think of the keys each was built by."""

    def __init__(self, days: Mapping[str, date | None], doubt: Callable[[str], str | None] | None = None, told: Callable[[str], Collection[str]] | None = None):
        super().__init__(days)
        self._doubt, self._told = doubt, told

    def of(self, days: Mapping[str, date | None]) -> Built:
        """The same thought of other days."""
        return Built(days, self._doubt, self._told)

    def doubt(self, name: str) -> str | None:
        """Why the rollup is not to be read over the data as the profile found it (`doubted`)."""
        return self._doubt(name) if self._doubt is not None else None

    def told(self, name: str) -> Collection[str]:
        """What an answer that reads the rollup records of the tables it was built through (recorded.py), so that its notes are those of the rows: the tables whose key
        repeats, read one row per key; without a profile those whose keys nobody checked and its comment does not name."""
        return self._told(name) if self._told is not None else ()


def doubted(model: Model, read: Collection[str], once: Collection[str], checks: Mapping[str, int]) -> str | None:
    """Why a rollup is not read over the data as it is: it joins a table (`read`: what its SELECT records) whose key repeats, or was not counted, and nothing says that it
    was built one row per key (`once`: what its comment says)."""
    joined, out = joined_tables(model), []
    for t, k in keyed(model):
        n, x = checks.get(t), model.repeats.get(t)
        if ONCE + t not in read if x is not None else not (n and t in read and t in joined):
            continue
        need, converted = f"{t}.{k}", x is not None and bool(x.compared)
        if need + CONVERTED in once or need in once and not converted:
            continue
        out.append(f"{need} ({f'{n:,} repeated' if n else 'two of its values are one as a join compares them' if converted else 'not counted'})")
    return (f"it was built by joins on {', '.join(out)}, and the comment of its table does not say that it was built one row per key: fill it again by its rollup-sql "
            "and write its comment (rollup-sql --comment)") if out else None


def repeating(model: Model, read: Collection[str]) -> list[str]:
    """The tables a rollup joins one row per key, where one repeats, as a statement that joins them records them."""
    return [x for t in model.repeats if ONCE + t in read for x in (t, ONCE + t)]


def untold(model: Model, name: str, read: Collection[str], once: Collection[str], rel: Callable[[str], str]) -> tuple[str, ...]:
    """The tables a rollup joins by keys nobody checked and its comment does not name."""
    joined, own = joined_tables(model), model.facts[model.rollups[name].fact].table
    return tuple(t for t, k in keyed(model) if t in read and t in joined and t != own and f"{t}.{k}" not in once and f"{t}.{k}{CONVERTED}" not in once and not proven(model, t, k, rel))
