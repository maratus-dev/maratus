"""A sum over a value that stands on several rows (docs/design/repeated-sums.md): the freight of an order written on each of its lines, summed once a
line. The data profile looks for it and `check` does: a column that names something of several rows (order_id), all of one day, in which the summed value
is the same though values differ from one to another too much for chance. An answer with such a sum has the note SUM_REPEATED, with the sum once per key.

It is a note and never a refusal: three tickets of one price look the same in the data, and their sum is right. An amount split evenly over the lines
(freight / count(*) OVER (PARTITION BY order_id)) is told by its digits: a share is not round, and the shares of a key add up to an amount that is."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .formula import columns_in, qualify
from .model import IDENT, Fact, Model
from .model.private import named_private
from .notes import Note

KEY_NAME = re.compile(r"(id|key|number|uuid|guid|(^|_)(no|nr|num))$", re.IGNORECASE)      # a column named as what tells things apart: order_id, SalesOrderNumber
SAMPLE = 1000               # the keys a value is tried on first: most columns are told by them, in one scan without a group per key
MOST_KEYS = 12              # the columns tried of one fact, those the model names first
DIFFER = 0.01               # the share of the keys whose rows may differ all the same (rows repaired by hand)
BY_CHANCE = 5.0             # the keys whose rows would differ, were the values dealt at random: fewer say nothing (a quantity that is nearly always 1)
PLACES = 4                  # the decimal places an amount of money has at most; a share of one has more
NEAR = 0.000001             # what floats may miss of a round amount
HARM = 0.01                 # the sum is off by at least this much of itself

Rows = Callable[[str], Sequence[Sequence[Any]]]


@dataclass(frozen=True, slots=True)
class RepeatedSum:
    """Sums of a fact whose value is one per `key`: the keys with several rows, those of them whose rows differ, the sum over the rows and once per key."""
    fact: str
    key: str
    measures: tuple[str, ...]
    column: str | None          # the value, where it is a column as it is
    keys: int
    differ: int
    total: float
    once: float

    @property
    def said(self) -> str:
        of = f"all {self.keys:,}" if not self.differ else f"{self.keys - self.differ:,} of the {self.keys:,}"
        return (f"the value {' and '.join(self.measures)} {'adds' if len(self.measures) == 1 else 'add'} up is the same on every row of one {self.key}, in {of} "
                f"{self.key} with several rows: over the whole table {_figure(self.total)} by its rows, {_figure(self.once)} once per {self.key}")

    @property
    def cure(self) -> str:
        name = self.column or "value"
        given = "{agg: max}" if self.column else "{agg: max, expr: ...}"
        return (f"If it belongs to the whole {self.key} (the freight of an order on each of its lines), sum it once: a table with `groups: {{of: {self.fact}, per: {self.key}, "
                f"columns: {{{name}: {given}}}}}`, a fact on it and the measure there. If it is each row's own (tickets of one price), nothing is wrong")


def _figure(x: float) -> str:
    return f"{x:,.0f}" if x == int(x) or abs(x) >= 1000 else f"{x:,.4g}"


def sums_of(model: Model, f: Fact) -> dict[str, tuple[str, ...]]:
    """The value on a row -> the sums of the fact that add it up: SQL over the columns of its table (one read through a dimension has VALUE_REPEATED, and what
    the engine reads off the rows around a row, `previous` or a counter, is the row's own)."""
    beside = {n.lower() for n in f.row_values}
    out: dict[str, tuple[str, ...]] = {}
    for x in model.measures.values():
        if not x.base or x.agg != "sum" or not x.expr or x.on is not None or x.fact is None or (model.facts[x.fact].of or x.fact) != f.name or "{" in x.expr + (x.where or ""):
            continue
        if beside & {c.lower() for sql in (x.expr, x.where) if sql for c in columns_in(sql)}:
            continue
        value = qualify(x.expr, f.table)
        value = f"CASE WHEN {qualify(x.where, f.table)} THEN {value} END" if x.where else value
        out[value] = (*out.get(value, ()), x.name)
    return out


def keys_of(model: Model, f: Fact, columns: Iterable[str] = ()) -> tuple[str, ...]:
    """The columns of the fact that may name something of several rows: those the model counts distinct, joins by or orders within, then those of the table
    (`columns`, by the catalog) named as keys; the entity's last, whose rows are many things' more often than one's."""
    counted = [x.expr for x in model.measures.values() if x.base and x.agg == "count_distinct" and x.fact is not None and (model.facts[x.fact].of or x.fact) == f.name]
    named = [*(c for c in counted if c), *f.joins.values(), *f.sequence, *(c for c in columns if KEY_NAME.search(c))]
    hidden = {*(c.lower() for t, c in named_private(model) if t == f.table), *(n.lower() for n in f.row_values)}
    entity = [f.entity] if f.entity else []
    found = {c.lower(): c for c in reversed([*(c for c in named if c.lower() not in {e.lower() for e in entity}), *entity]) if IDENT.fullmatch(c) and c.lower() not in hidden}
    return tuple(reversed(found.values()))[:MOST_KEYS]


def candidates(model: Model) -> list[Fact]:
    """The facts whose sums are looked at: of events with a date, on a table of the database."""
    return [f for f in model.facts.values() if f.date and f.of is None and not f.interval and not model.is_derived(f.table) and sums_of(model, f)]


def keys_sql(f: Fact, rel: str, key: str, values: Sequence[str], sample: bool) -> str:
    """One row: how many keys, and per value: the keys with several rows of it, those whose rows differ, those whose rows are of several days, its sum
    once per key and over the rows, its least and its greatest, the keys with several rows whose value is not
    round, and those of them where the values add up to one that is. `sample`: of the first keys met alone."""
    t, day = f.table, f"CAST({f.start(f.table)} AS DATE)"
    each = ", ".join(f"count({v}) AS n{j}, min({v}) AS a{j}, max({v}) AS z{j}, sum({v}) AS s{j}" for j, v in enumerate(values))
    first = f" AND {t}.{key} IN (SELECT k FROM (SELECT DISTINCT {key} AS k FROM {rel} AS __f WHERE {key} IS NOT NULL LIMIT {SAMPLE}) AS __s)" if sample else ""
    inner = f"SELECT {t}.{key} AS k, min({day}) AS lo, max({day}) AS hi, {each} FROM {rel} AS {t} WHERE {t}.{key} IS NOT NULL{first} GROUP BY {t}.{key}"

    def off_round(x: str) -> str:
        return f"abs({x} - round({x}, {PLACES}))"
    told = ", ".join(f"sum(CASE WHEN n{j} > 1 THEN 1 ELSE 0 END), sum(CASE WHEN n{j} > 1 AND a{j} <> z{j} THEN 1 ELSE 0 END), "
                     f"sum(CASE WHEN n{j} > 1 AND lo <> hi THEN 1 ELSE 0 END), sum(a{j}), sum(s{j}), min(a{j}), max(z{j}), "
                     f"sum(CASE WHEN n{j} > 1 AND {off_round(f'a{j}')} > {NEAR} THEN 1 ELSE 0 END), "
                     f"sum(CASE WHEN n{j} > 1 AND {off_round(f'a{j}')} > {NEAR} AND {off_round(f's{j}')} <= {NEAR} THEN 1 ELSE 0 END)" for j in range(len(values)))
    return f"SELECT count(*), {told} FROM ({inner}) AS __k"


def alike_sql(f: Fact, rel: str, value: str) -> str:
    """One row: the chance that two rows of the fact taken at random have one value."""
    return (f"SELECT sum(CAST(c AS DOUBLE) * c) / (sum(CAST(c AS DOUBLE)) * sum(CAST(c AS DOUBLE))) FROM (SELECT count(*) AS c FROM {rel} AS {f.table} "
            f"WHERE {value} IS NOT NULL GROUP BY {value}) AS __v")


@dataclass(frozen=True, slots=True)
class _Told:
    """What `keys_sql` says of one value by one key."""
    several: int
    differ: int
    days: int
    once: float
    total: float
    least: float
    most: float

    rough: int
    shared: int

    @property
    def one_value(self) -> bool:
        """The rows of a key have one value and one day, all but a few."""
        return self.differ <= DIFFER * self.several and self.days <= DIFFER * self.several

    @property
    def meant(self) -> bool:
        """A value whose sum is right as it is: marks of rows (is_online) added up to count them, or an amount split evenly over the rows."""
        return (self.least in (0, 1) and self.most in (0, 1)) or (self.rough > 0 and self.shared >= (1 - DIFFER) * self.rough)

    @property
    def off(self) -> bool:
        return abs(self.total - self.once) >= HARM * abs(self.once) and self.total != self.once


def _told(row: Sequence[Any], count: int) -> list[_Told]:
    parts = [row[1 + 9 * j:10 + 9 * j] for j in range(count)]
    return [_Told(int(several or 0), int(differ or 0), int(days or 0), float(once or 0), float(total or 0), float(least or 0), float(most or 0), int(rough or 0), int(shared or 0))
            for several, differ, days, once, total, least, most, rough, shared in parts]


def per_key(model: Model, f: Fact, rel: str, columns: Iterable[str], rows: Rows) -> list[RepeatedSum]:
    """The sums of the fact over a value that is one per key: by the first keys met, then over the whole table, then against chance. `rows` runs a
    statement in DuckDB's SQL. Of several keys the one whose rows never differ, then the one of the fewest: the order, not its lines."""
    sums = sums_of(model, f)
    values = list(sums)
    best: dict[str, tuple[tuple[int, int], str, _Told]] = {}
    keys, failed = keys_of(model, f, columns), 0
    for key in keys:
        try:
            first = rows(keys_sql(f, rel, key, values, True))[0]
        except Exception:
            if (failed := failed + 1) == len(keys):
                raise
            continue
        some = [v for v, x in zip(values, _told(first, len(values)), strict=True) if x.one_value]
        if not some:
            continue
        row = rows(keys_sql(f, rel, key, some, False))[0]
        for v, x in zip(some, _told(row, len(some)), strict=True):
            rank = (x.differ, int(row[0]))
            if x.several and x.one_value and x.off and not x.meant and (v not in best or rank < best[v][0]):
                best[v] = rank, key, x
    out = []
    for v, (_, key, x) in best.items():
        by_chance = x.several * (1 - float(rows(alike_sql(f, rel, v))[0][0] or 1))
        if by_chance >= BY_CHANCE and x.differ <= by_chance / 10:
            column = v.removeprefix(f"{f.table}.")
            out.append(RepeatedSum(f.name, key, sums[v], column if IDENT.fullmatch(column) else None, x.several, x.differ, x.total, x.once))
    return out


def repeated_notes(model: Model, sums: Iterable[RepeatedSum], told: Iterable[tuple[str, str, tuple[str, ...]]]) -> list[Note]:
    """SUM_REPEATED of the sums the answer adds up (`told`: the fact and the measure, with its modifiers, of all it counts)."""
    asked = {(fact, measure.split("@")[0]) for fact, measure, _ in told}
    return [Note("SUM_REPEATED", f"{x.fact}, by the data profile: {x.said}. {x.cure}") for x in sums if any((x.fact, m) in asked for m in x.measures)]


def columns_by(catalog: Mapping[str, Mapping[str, str]] | None, name: str | None) -> tuple[str, ...]:
    """The columns of a table by the database's catalog; none where it does not say."""
    return tuple((catalog or {}).get(name.lower(), {})) if name else ()
