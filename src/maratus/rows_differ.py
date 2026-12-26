"""Where the rows of a repeated key differ, and which condition or group of an answer reads that (docs/design/safe-join.md, "What an answer loses").

A table whose key repeats is read one row per key, and a column on which its rows differ is empty (one_row.py). So a filter on it leaves the rows joined to that
key out, a breakdown puts them into the empty group, and the answer looks as any other: 0 for the sales of a shop whose two rows say Moscow and Kazan. The data
profile counts, only for a table whose key repeats, the keys whose rows differ in each column the model reads; the builder records which of these columns a
statement reads, and for what; the note KEY_ROWS_DIFFER, before all others, says it."""
from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Sequence
from typing import Any, Final, Literal

from .formula import columns_in
from .model import Dimension, Fact, Model
from .notes import Note
from .one_row import differing_t, key_of
from .repeated import READS

CODE: Final = "KEY_ROWS_DIFFER"
How = Literal["by", "condition", "anchor"]
Differing = tuple[str, str, int]     # (table, a column the model reads, the keys whose rows differ in it): each column of a table counted is there


def count(model: Model, rel: Callable[[str], str], rows: Callable[[str], Sequence[Sequence[Any]]], small: Callable[[str], bool]) -> list[Differing]:
    """For each table of the model read one row per key, by any of the ways its key is compared: the keys whose rows differ, a column at a time. `small`: whether a table is
    not too large to be read for it."""
    out: dict[tuple[str, str], int] = {}
    for m in (model, *model.entities.values()):
        for t in filter(small, m.repeats):
            for columns, sql in differing_t(m, t, rel(t)):
                try:
                    got = rows(sql)[0]
                except Exception:  # noqa: BLE001, S112 — a table that cannot be read: the answer that reads it fails with the database's own error
                    continue
                for c, n in zip(columns, got, strict=True):
                    out[t, c] = max(out.get((t, c), 0), int(n or 0))
    return [(t, c, n) for (t, c), n in sorted(out.items())]


# READS (what recorded.py holds): "a value of", then the table, its column, the name that reads it, for what
def told(model: Model, fact: Fact, d: Dimension, how: How) -> Iterator[str]:
    """What to record of a dimension read on a fact's rows: each column of a table read one row per key that its value goes through."""
    for name in (*d.over, *([d.per] if d.per else [])):
        yield from told(model, fact, model.dimensions[name], how)
    if d.over or d.measure or d.of_facts:           # made of the others; the measure's own dimensions are read where it is counted
        return
    at = model.facts.get(d.take_fact or d.state or fact.name, fact)
    route = model.route(at, d.table) or ()
    sides = {h.to: (h.frm, h.column) for h in route}
    for t, columns in [*((h.frm, (h.column,)) for h in route), (d.table, columns_in(d.expr))]:
        x = model.repeats.get(t)
        if x is not None and (x.own or sides.get(t) in x.compared or None in x.compared) and (x.entity or t in sides):        # a fact's own rows are read as they are
            yield from ("|".join((READS + t, c, d.name, how)) for c in columns if c != key_of(model, t))


def anchor_told(model: Model) -> list[str]:
    """The same of the day an entity's life starts, which a cohort and a life window read."""
    ent = model.entity
    return [] if ent is None or ent.anchor is None or ent.table not in model.repeats else ["|".join((READS + ent.table, ent.anchor, f"{ent.table}.{ent.anchor}", "anchor"))]


def notes(model: Model, read: Collection[str], found: Sequence[Differing]) -> list[Note]:
    """KEY_ROWS_DIFFER for each name the statement reads (`read`: as recorded) through a column on which the rows of a key differ."""
    keys = {(t, c.lower()): n for t, c, n in found if n > 0}
    uses: dict[tuple[str, str, str], list[str]] = {}
    for text in sorted(read):
        if text.startswith(READS):
            t, c, name, how = text.removeprefix(READS).split("|")
            if (t, c.lower()) in keys:
                uses.setdefault((t, c, name), []).append(how)
    out = []
    for (t, c, name), hows in uses.items():
        n, key = keys[t, c.lower()], key_of(model, t)
        those = "that key" if n == 1 else "those keys"
        lost = {"by": f"the rows of {those} are in the empty group of {name}, in none of its own",
                "condition": f"a condition on {name} leaves out the rows of {those} (but for one that keeps empty values), and a value read through it is empty for them: the answer is short of them",
                "anchor": f"the rows of {those} are in no cohort and no life window"}
        said = "; ".join(text for k, text in lost.items() if k in hows)
        out.append(Note(CODE, f"{name}{'' if name == f'{t}.{c}' else f' reads {t}.{c}, which'} has more than one value for {n:,} {'key' if n == 1 else 'keys'} ({key}) of {t}, "
                        f"so it is empty there: {said}. Make {key} unique in {t}, or its rows agree on {c}"))
    return out


def differ_said(table: str, found: Sequence[Differing]) -> str:
    """In what the rows of the table's repeated keys differ, for the note that it is read one row per key; empty where nobody counted."""
    mine = [(c, n) for t, c, n in found if t == table]
    if not mine:
        return "a column has the value every row of the key has, and is empty where they differ"
    if not any(n for _, n in mine):
        return "the rows of a key are the same in every column the model reads"
    shown = ", ".join(f"{c} ({n:,} {'key' if n == 1 else 'keys'})" for c, n in mine if n)
    return f"a column has the value every row of the key has, and is empty where they differ: {shown}"
