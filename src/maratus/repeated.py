"""A key that repeats in a table an answer joins (the review of 16 Dec 2026, A1). The statement joins a dimension table by
its key with a LEFT JOIN, trusting the model's word that the key is unique, as LookML trusts a declared primary
key: one `campaigns` row written twice counted every order of that campaign twice, with no note.

The keys are read once, in the data profile (data_profile.py, as dbt's tests: an engine made with a connection reads
it when it is made): one statement over every keyed table, count(key) - count(DISTINCT key), as `engine.check()` does.
A table whose key repeats is then read one row per key (one_row.py, now), and the answer has the note
KEY_READ_ONCE; where its rows are counted as they stand (a fact's own rows, a column no one value can be taken of) it has
KEY_REPEATED. Without a profile (`check_keys=False`, or an engine made without a connection) an answer that joins a keyed table
has the note KEYS_NOT_CHECKED instead, but for a table given by SQL whose key its query makes unique (model/query_keys.py)."""
from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any

from .formula import fill_tables
from .join_types import WRITINGS, Compared, joined_tables
from .model import Model
from .model.query_keys import unique_by_query
from .notes import Note
from .version_rows import READ

ROWS = "rows of "           # what recorded.py holds for a table whose key repeats, read as its rows stand: each repeat counted
READS = "a value of "        # ... and a column of it that a dimension reads (rows_differ.py)
ONCE = "one row per key of "       # ... and read one row per key


def keyed(model: Model) -> list[tuple[str, str]]:
    """(model table, key) of every table joined by its key: the tables with a key (not a bridge) and the entity's; not a
    table of groups read by what it is grouped by, one row each by its making."""
    ent = model.entity
    out = [(t, k) for t, k in model.tables.items() if k and t not in model.bridges]
    out += [(ent.table, ent.key)] if ent and (ent.table, ent.key) not in out else []
    return [(t, k) for t, k in out if (g := model.grouped(t)) is None or g.per != (k,)]


def proven(model: Model, table: str, key: str, rel: Callable[[str], str]) -> bool:
    """Whether the key of a table given by SQL is unique by its query (model/query_keys.py), whatever the data; not where the engine reads another
    relation in its place (`tables`)."""
    q = model.queried(table)
    return q is not None and unique_by_query(q.sql, key) and rel(table) == f"({fill_tables(q.sql, rel)})"


def assumed(model: Model, read: Collection[str], rel: Callable[[str], str]) -> tuple[str, ...]:
    """The keys (`campaigns.id`) a statement joins as they stand: unique by the model's word, or by a check of the data as it was, not by the statement itself."""
    joined = joined_tables(model)
    return tuple(f"{t}.{k}" for t, k in keyed(model) if t in read and t in joined and ONCE + t not in read and t not in model.hierarchies and not proven(model, t, k, rel))


def read_keyed(model: Model, read: Collection[str]) -> tuple[str, ...]:
    """The keyed tables, the hierarchies and the facts whose versions were chosen among the model tables a statement reads (recorded.py: where the builder writes each relation,
    so that a table an inner query reads counts as one joined at the top does)."""
    return (*(t for t, _ in keyed(model) if t in read), *(t for t in model.hierarchies if t in read),
            *(x for x in read if x.startswith(READS)), *(READ + f for f in model.facts if READ + f in read), *(x + t for t in dict.fromkeys([*model.repeats, *model.rewritten]) for x in (ONCE, ROWS) if x + t in read))


def repeated_keys(model: Model, rel: Callable[[str], str], finish: Callable[[str], str], rows: Callable[[str], Sequence[Any]]) -> dict[str, int]:
    """Model table -> rows that repeat a value of its key, in one statement (a table read once for all its roles). A table
    the statement cannot read is looked at alone; one that fails then is left out (the answer that reads it fails too)."""
    groups: dict[tuple[str, str], list[str]] = {}
    for t, k in keyed(model):
        groups.setdefault((rel(t), k), []).append(t)
    branches = [f"SELECT {j} AS j, count({k}) - count(DISTINCT {k}) AS n FROM {r}" for j, (r, k) in enumerate(groups)]
    if not branches:
        return {}
    try:
        counts = {int(j): int(n or 0) for j, n in rows(finish(" UNION ALL ".join(branches)))}
    except Exception:  # noqa: BLE001 — a table that cannot be read: each one alone
        counts = {}
        for j, b in enumerate(branches):
            try:
                counts |= {int(x): int(n or 0) for x, n in rows(finish(b))}
            except Exception:  # noqa: BLE001, S112 — left out: the answer that reads it fails with the database's own error
                continue
    return {t: counts[j] for j, ts in enumerate(groups.values()) if j in counts for t in ts}


def key_notes(model: Model, joins: Sequence[str], repeated: dict[str, int] | None, why: str = "check_keys=False",
              skipped: Mapping[str, str] | None = None, compared: Sequence[Compared] = (),
              alike: Callable[[str], str] = lambda _: "a column has the value every row of the key has, and is empty where they differ") -> list[Note]:
    """KEY_READ_ONCE for each joined table whose key repeats, read one row per key; KEY_REPEATED for one whose rows are counted as they stand
    (a fact's own, or a table `model.repeats` does not hold); KEYS_NOT_CHECKED when the keys were not read (None), `why`,
    or for the joined tables the profile did not check (`skipped`: table -> why)."""
    once, whole = ({t.removeprefix(x) for t in joins if t.startswith(x)} for x in (ONCE, ROWS))
    out = _converted_notes(model, joins, once, compared)
    joins = [t for t in joins if t not in model.hierarchies and not t.startswith((READ, READS, ONCE, ROWS))]       # hierarchy_checks.hierarchy_notes, version_rows.version_row_notes
    if not joins:
        return out
    unread = list(joins) if repeated is None else [t for t in joins if t not in repeated]
    safely = ("the answer reads them one row per key, so that a key that repeats would multiply nothing (a column on which its rows differ would be empty): the numbers are "
              "those of a checked key, slower over a large table")
    for does, tables in ((safely, [t for t in unread if t in once]),
                         ("the answer counts their rows as they stand, a key that repeats too", [t for t in unread if t not in once and t in whole]),
                         ("the answer reads them by their keys, and a key that repeats counts every row joined to it once per repeat", [t for t in unread if t not in once | whole])):
        if tables:
            reason = why if repeated is None else "; ".join(dict.fromkeys((skipped or {}).get(t, "not in the data profile") for t in tables))
            out.append(Note("KEYS_NOT_CHECKED", f"the keys of {', '.join(tables)} were not checked ({reason}): {does}; engine.read_profile(con) reads them, "
                            "Engine(..., profile=...) takes them, engine.check() looks"))
    keys = dict(keyed(model))
    for t in joins:
        if (n := (repeated or {}).get(t, 0)) <= 0:
            continue
        said = f"{t}: {n:,} {'row repeats' if n == 1 else 'rows repeat'} a value of its key {keys[t]}, and the answer "
        fix = "make the key unique (engine.check() names the table too)"
        if t in once:
            entity = " and as a fact" if model.repeats[t].entity else ""
            out.append(Note("KEY_READ_ONCE", f"{said}reads {t} by it{entity} one row per {keys[t]}, so nothing is counted twice: {alike(t)}; {fix}"))
        if t in whole or t not in once:
            out.append(Note("KEY_REPEATED", said + (f"counts the rows of {t} themselves: a repeat is counted as a row of its own, so the numbers over those rows are too large "
                                                    "if it is one" if t in whole else
                                                    f"reads {t} by it: every row joined to such a value, or the repeated row itself, is counted once per repeat, so the numbers "
                                                    "over those rows are too large") + f"; {fix}"))
    return out


def _converted_notes(model: Model, joins: Sequence[str], once: Collection[str], compared: Sequence[Compared]) -> list[Note]:
    """KEY_READ_ONCE of the columns read in which a join finds two values one, being of another type; KEY_REPEATED where they are read as they are."""
    out: dict[tuple[str, str, bool], Note] = {}
    for t, c, to, text, frm, by, n in compared:
        if n <= 0 or (t not in once and t not in joins):
            continue
        said = (f"{t}: {n:,} of the values of {c} {'is' if n == 1 else 'are'} another's as {f'its join with {frm}.{by}' if frm else 'the columns that name the entity'} "
                f"{'compares' if frm else 'compare'} them, converted to {to}" + (WRITINGS if text else ""))
        fix = f"keep {t}.{c} in the type of what it is joined with (engine.check() names it too)"
        if t in once:
            how = "one row per value, in which a column is empty where its rows differ" if t in model.repeats else "in one writing"
            out[t, c, True] = Note("KEY_READ_ONCE", f"{said}; the answer reads {t} {how}, so nothing is counted twice; {fix}")
        elif t not in model.repeats:
            out[t, c, False] = Note("KEY_REPEATED", f"{said}, and the rows joined to such a value are counted once per writing, so the numbers over them are too large; {fix}")
    return list(out.values())
