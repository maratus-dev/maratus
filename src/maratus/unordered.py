"""ROWS_UNORDERED: rows of a fact at one moment that nothing orders, where the answer reads their order: which of two is the first in `row_number`, which is
the row before (`previous`, `next`, a counter), which holds until the next (`until_next`). The number then follows the order the rows are stored in: a sum over
`nth = 1` of two rows of one moment is the value of either. A first and a last value need none of it: of equal rows they take the smallest value.

The data profile counts such rows once, over all the history (a GROUP BY of the key, the moment and the fact's `ties`), `check` says them of the model, and an
answer that reads such an order has the note."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

from .formula import dimensions_of, qualify
from .model import Model
from .notes import Note
from .request import Compiled
from .row_order import neighbours_t, order_t
from .sqltree import duckdb_text


@dataclass(frozen=True, slots=True)
class Order:
    """An order of a fact's rows that a value of theirs, or the end of an interval, is read by."""
    fact: str
    key: tuple[str, ...]            # the columns whose rows are in that order
    names: tuple[str, ...]          # what is read by it, columns of the rows; none: the start of the next row, which ends an interval
    undefined: str                  # what the order of two such rows would have said
    cure: str
    sql: str                        # counts the rows at one moment with another of the same key

    @property
    def subject(self) -> str:
        return f"{self.fact}:{','.join(self.names) or 'until_next'}"


def orders(model: Model, rel: Callable[[str], str]) -> Iterator[Order]:
    for f in model.facts.values():
        if f.of is not None:
            continue
        cure = f"{'a finer `time`' if f.time else 'a `time` column'}, or `ties`, would order them"
        t, dated = f.table, f"{f.start(f.table)} IS NOT NULL" if f.date else ""

        def count(columns: Sequence[str], keys: Sequence[str], *conds: str, table: str = t) -> str:
            where = " AND ".join([*(f"{table}.{k} IS NOT NULL" for k in columns), *(c for c in conds if c)])
            return (f"SELECT sum(n) FROM (SELECT count(*) AS n FROM {rel(table)} AS {table} WHERE {where} "
                    f"GROUP BY {', '.join([*(f'{table}.{k}' for k in columns), *keys])} HAVING count(*) > 1) AS d")
        if f.interval and f.until == "until_next" and f.end:
            yield Order(f.name, (f.end,), (), "which of them holds after that moment is not defined (the others hold for no time)", cure,
                        count([f.end], [duckdb_text(o.this) for o in order_t(f, t)], dated))
        if not f.along and not f.row_number:
            continue
        moment = [duckdb_text(o.this) for o in neighbours_t(f, t)]
        if f.along and f.sequence:
            beside = "; ".join(f"{word}: " + ", ".join(n for n, _ in refs) for word, refs in (("previous", f.previous), ("next", f.next), ("counters", tuple((c.name, c.of) for c in f.counters))) if refs)
            yield Order(f.name, f.sequence, (*(n for n, _ in f.neighbours), *(n for c in f.counters for n in (c.name, c.fell))),
                        f"which of them is the previous row of the other ({beside}) is not defined", cure, count(f.sequence, moment))
        for n, keys in f.row_number:          # a row that does not fit, or without a date, has no number
            fits = dict(f.fits).get(n)
            yield Order(f.name, keys, (n,), f"which of them has the lower {n} is not defined", cure,
                        count(keys, moment, dated, f"({qualify(fits, t)})" if fits and not dimensions_of(fits) else ""))


def unordered_said(o: Order, count: int) -> str:
    """The sentence of `check`."""
    if not o.names:
        return f"fact {o.fact}: {count:,} rows start at the same moment as another row of the same {o.key[0]}; {o.undefined}: {o.cure}"
    return f"fact {o.fact}: {count:,} rows are at the same moment as another row of the same {', '.join(o.key)}; {o.undefined}: {o.cure}"


def _read_by(model: Model, o: Order, c: Compiled) -> list[str]:
    """What the answer reads by the order: the names its statement makes, or the end of an interval."""
    if not o.names:
        return [f"the end of a row (until_next: {o.key[0]})"] if o.fact in (*c.ends, *c.lookups) else []
    if not re.search(rf"\b{re.escape(model.facts[o.fact].table)}\b", c.sql):
        return []
    return [n for n in o.names if re.search(rf"""\bAS ["`\[]?{re.escape(n)}\b""", c.sql, re.IGNORECASE)]


def unordered_notes(model: Model, counted: Sequence[tuple[str, int]], c: Compiled) -> list[Note]:
    """ROWS_UNORDERED for each order the answer reads by which the profile found rows at one moment (`counted`: an order's subject, its rows)."""
    out, found = list[Note](), {x: n for x, n in counted if n}
    for o in orders(model, str) if found else ():
        if (n := found.get(o.subject)) and (read := _read_by(model, o, c)):
            out.append(Note("ROWS_UNORDERED", f"{o.fact}: {n:,} rows of all its history are at the same moment as another row of the same {', '.join(o.key)} (by the data profile), and nothing "
                                              f"orders them: {', '.join(read)} is read by the order they happen to be stored in, so a number made of it may be another after a load: {o.cure}"))
    return out


def unordered_unread(model: Model, unchecked: Sequence[tuple[str, str]], c: Compiled) -> list[str]:
    """Of the orders nobody counted (an order's subject, why) those the answer reads and the model says no `ties` for, in words."""
    why = dict(unchecked)
    return [f"{o.fact} by {', '.join(o.key)} ({why[o.subject]})" for o in orders(model, str) if o.subject in why and not model.facts[o.fact].ties and _read_by(model, o, c)] if why else []
