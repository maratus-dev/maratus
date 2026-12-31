"""Counters: a column that holds a running total (an energy meter, an odometer, bytes sent), read now and then, whose growth is what a
model adds up. `counters: {energy: {of: total_kwh, reset: restart}}` on a fact names a value of its rows: how much the counter grew since
the reading known before it. The rules are in SEMANTICS.md, section 1, the design in docs/design/counters.md."""
from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any

from sqlglot import exp

from .. import sqltree as sq
from ..formula import FormulaError, columns_in, fill, qualify
from .facts import RESETS, Counter, Fact, written_at
from .keys import MODEL_KEYS, _ident, _mapping
from .measures import Measure
from .objects import ModelError
from .tables import _own_table

READ_AT = (("from", "a row of a fact of intervals holds over days, and a counter is read at a moment"),
           ("changes", "declare the counter on the fact whose rows carry the readings"))


def falls_of(counter: str) -> str:
    """The measure the engine adds for a counter: how many readings are below the one known before."""
    return f"{counter}_falls"


def counters_of(name: str, v: dict[str, Any], table: str, taken: Collection[str]) -> tuple[Counter, ...]:
    """`counters` of the fact `name`; `taken`: the other names its rows have beside the table's columns."""
    what = f"fact {name}: counters"
    spec = _mapping(v.get("counters"), what)
    if not spec:
        return ()
    for key, why in READ_AT:
        if v.get(key) is not None:
            raise ModelError(f"{what}: not on a fact with `{key}`: {why}")
    if v.get("entity") is None and v.get("previous_per") is None:
        raise ModelError(f"{what}: a counter grows from one reading of a key to the next, and the fact has no `entity`; previous_per names the column "
                         "that tells the counters apart (previous_per: meter_id)")
    out: list[Counter] = []
    for n, given in spec.items():
        _ident(n, what)
        c = _mapping(given, f"{what}.{n}", MODEL_KEYS["fact counter"])
        of = c.get("of")
        if not isinstance(of, str) or not of.strip():
            raise ModelError(f"{what}.{n}: of is the column of {table} that holds the reading (or SQL over its columns): of: total_kwh")
        try:
            qualify(of, table)
        except FormulaError as e:
            raise ModelError(f"{what}.{n}: of: {e}") from e
        _own_table(of, table, f"{what}.{n}", "put the column on the fact's table upstream")
        reset = next((r for r in RESETS if r == c.get("reset")), None)
        if reset is None:
            raise ModelError(f"{what}.{n}: reset says what a reading below the one before it means: restart (the counter began again from 0: the reading "
                             "is what it grew by), ignore (a wrong reading: nothing is counted there) or refuse (it must not happen: a value over such "
                             f"a reading is empty); got {c.get('reset')!r}")
        x = Counter(n, of.strip(), reset)
        for own in (x.name, x.fell):
            if own in taken or own in columns_in(of) or any(own in (o.name, o.fell) for o in out):
                raise ModelError(f"{what}.{n}: {own} is the name of a column it reads or of another value of the row; give the counter a name of its own")
        out.append(x)
    return tuple(out)


def grown(f: Fact, rows: exp.Select, alias: str, order: Sequence[exp.Ordered]) -> exp.Select:
    """The fact's rows (`rows`, a query over its table aliased `alias`, which takes the reading before as a column) with what each counter
    grew by. The reading before is the last one of the same key that has a value: rows without one, without a key or a date stand in a
    partition of their own. Of one moment the smaller reading comes first, as a counter only grows."""
    if not f.counters:
        return rows
    def known(c: Counter) -> exp.Expr:
        read: list[sq.Piece] = [*(sq.column(k, alias) for k in f.sequence), written_at(alias, f.order_by[0] if f.order_by else f.date), qualify(c.of, alias)]
        return sq.and_(*(sq.not_(sq.is_null(sq.paren(x))) for x in read))

    def among(c: Counter) -> tuple[list[exp.Expr], list[exp.Ordered]]:
        part: list[exp.Expr]
        part = [*(sq.column(k, alias) for k in f.sequence), sq.case([(known(c), sq.lit(1))], sq.lit(0))]
        return part, [*(o.copy() for o in order), sq.ordered(sq.paren(qualify(c.of, alias)))]

    def before(c: Counter) -> exp.Expr:
        return sq.case([(known(c), sq.framed(sq.agg("max", qualify(c.of, alias)), *among(c), (1, "PRECEDING", 1, "PRECEDING")))])
    for c in f.counters:
        rows = rows.select(sq.aliased(before(c), _before(c)), copy=False)
        if c.dated:             # half the cost of another frame of one row, and only where the notes are counted: no database without it does (ClickHouse, Trino, SQL Server)
            rows = rows.select(sq.aliased(sq.window(sq.func("lag", f.start(alias)), *among(c)), c.since), copy=False)

    def value(c: Counter) -> exp.Expr:
        def x() -> exp.Expr:
            return sq.paren(qualify(c.of, alias))

        def was() -> exp.Expr:
            return sq.column(_before(c), alias)
        fell = sq.compare(x(), "<", was())
        if c.reset == "restart":          # one type on every database: the reading less 0, or less the one before
            return sq.minus(x(), sq.case([(fell, sq.lit(0))], was()))
        return sq.case([(sq.compare(x(), ">=", was()), sq.minus(x(), was()))])

    def fell(c: Counter) -> exp.Expr:
        return sq.case([(sq.compare(sq.paren(qualify(c.of, alias)), "<", sq.column(_before(c), alias)), sq.lit(1))], sq.lit(0))
    return sq.select([sq.star(alias), *(sq.aliased(x(c), n) for c in f.counters for n, x in ((c.name, value), (c.fell, fell)))], sq.subquery(rows, alias))


def _before(c: Counter) -> str:
    return f"__was_{c.name}"


def counters_read(f: Fact | None, *texts: str | None) -> tuple[Counter, ...]:
    """The counters of the fact whose growth the texts (a measure's `expr` and `where`) read."""
    if f is None or not f.counters:
        return ()
    names = {c for text in texts if text for c in columns_in(fill(text, lambda _: "NULL"))}
    return tuple(c for c in f.counters if c.name in names)


def falls(facts: dict[str, Fact], written: Collection[str]) -> dict[str, Measure]:
    """A measure per counter: the readings below the one before."""
    out: dict[str, Measure] = {}
    for f in facts.values():
        for c in f.counters if f.of is None and f.via is None else ():
            name = falls_of(c.name)
            if name in written or name in out:
                raise ModelError(f"fact {f.name}: counters.{c.name}: the engine adds the measure {name} (the readings below the one before), and the model has "
                                 "another one of that name; rename one of them")
            out[name] = Measure(name, f"readings of {c.of} below the one before", f.name, "count", None, f"{c.fell} = 1")
    return out


def refusing(name: str, guard: str | None, f: Fact | None, life: bool, *texts: str | None) -> str | None:
    """The guard of a measure that reads counters with `reset: refuse`: no reading among its rows is below the one before."""
    read = [c for c in counters_read(f, *texts) if c.reset == "refuse"]
    if not read or f is None:
        return guard
    if f.of is not None or f.via is not None or not life:
        raise ModelError(f"measure {name}: reads the counter {read[0].name}, whose `reset: refuse` empties a value over a reading below the one before; not built for "
                         "a measure with `date`, `via` or `life: false` of its own: say reset: restart or ignore, or leave them out")
    return " AND ".join([*([f"({guard})"] if guard else []), *(f"{falls_of(c.name)} = 0" for c in read)])
