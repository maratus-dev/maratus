"""Rows of totals nobody declared (docs/design/stored-totals.md): a column of a fact with a value named as a total ("All Grades", "Total", "Overall"),
whose rows a measure adds to those they are totals of. The data profile looks for them, one scan a column within its budget: by the name, and by
the sums, a total being at least as much as any other value on most of its days. An answer that adds them up has the note TOTALS_LIKELY; `check`
says the same of the model, and which days have no total row where the model reads one."""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from .formula import qualify
from .model import Fact, Model
from .model.facts import StoredTotal
from .model.total_rows import plain_columns
from .notes import Note

NAMES = ("all", "total", "totals", "overall", "grand total", "_t")
STARTS = ("all ", "total ", "overall ", "grand total ")
SAME = 0.01                 # the total and its parts are the same sum when they differ by no more of it


@dataclass(frozen=True, slots=True)
class Likely:
    """What the profile found of a column: `value`, named as a total; the sums of `measure` in its rows and in the others', on the days that have both."""
    fact: str
    column: str
    dimension: str
    value: str
    measure: str | None = None
    total: float | None = None
    others: float | None = None

    @property
    def said(self) -> str:
        if self.measure is None or self.total is None or self.others is None:
            return f"by its name, '{self.value}' of {self.column} is a total of the others"
        if abs(self.total - self.others) <= SAME * abs(self.total):
            return f"'{self.value}' of {self.column} is the total of the others: its {self.measure}, {_figure(self.total)}, is what theirs add up to"
        return (f"by its name, '{self.value}' of {self.column} is a total of the others (its {self.measure} is {_figure(self.total)}, no less than that of any other value on most "
                f"of the days; together the others have {_figure(self.others)})")


def _figure(x: float) -> str:
    return f"{x:,.0f}" if x == int(x) or abs(x) >= 1000 else f"{x:,.4g}"


def named(value: str) -> bool:
    """Whether a value is named as a total of the others."""
    v = value.lower()
    return v in NAMES or v.startswith(STARTS) or v.endswith(" total")


def summed(model: Model, f: Fact) -> tuple[str, str] | None:
    """A plain sum of the fact (its name, its value on a row) that totals are told by; None: a fact of counts, told by the names alone."""
    found = [x for x in model.measures.values() if x.base and x.fact == f.name and x.agg == "sum" and x.expr and "{" not in x.expr and x.date is None and not x.via]
    return next(((x.name, str(x.expr)) for x in sorted(found, key=lambda x: x.where is not None)), None)


def _per_day(f: Fact, rel: str, column: str, total: str, value: str | None) -> str:
    """Per day of the fact and per value of the column its sum (or its rows), folded per day: a total's name, its sum, that of the others, the largest of them."""
    day = f"CAST({f.start(f.table)} AS DATE)" if f.date else "1"
    rows = f"SELECT {day} AS d, CAST({f.table}.{column} AS VARCHAR) AS v, {qualify(value, f.table) if value else '1'} AS x FROM {rel} AS {f.table}"
    summed_ = f"SELECT d, v, sum(x) AS s FROM ({rows}) AS __r GROUP BY d, v"
    return (f"SELECT d, min(CASE WHEN {total} THEN v END) AS n, sum(CASE WHEN {total} THEN s END) AS t, sum(CASE WHEN {total} THEN NULL ELSE s END) AS o, "
            f"max(CASE WHEN {total} THEN NULL ELSE s END) AS b FROM ({summed_}) AS __s GROUP BY d")


def likely_sql(model: Model, f: Fact, rel: str, column: str) -> str:
    """One row: a value named as a total, its sum and the others' on the days that have both, the days one of the others is more, all these days."""
    like = " OR ".join([f"lower(v) IN ({', '.join(map(_text, NAMES))})", *(f"lower(v) LIKE '{x}%'" for x in STARTS), "lower(v) LIKE '% total'"])
    x = summed(model, f)
    return (f"SELECT min(n), sum(t), sum(o), sum(CASE WHEN b > t THEN 1 ELSE 0 END), count(*) FROM ({_per_day(f, rel, column, f'({like})', x[1] if x else None)}) AS __d "
            "WHERE n IS NOT NULL AND o IS NOT NULL")


def unmatched_sql(f: Fact, rel: str, x: StoredTotal) -> str:
    """The days with rows of the column and no total row, of a total the model reads by default."""
    v = x.values[0]
    return f"SELECT count(*) FROM ({_per_day(f, rel, x.column, f'v = {_text(str(v))}', None)}) AS __d WHERE n IS NULL"


def _text(x: str) -> str:
    return "'" + x.replace("'", "''") + "'"


def candidates(model: Model) -> Iterator[tuple[Fact, str, str]]:
    """(fact, column, dimension) where a total nobody declared may stand: a column of the fact a dimension shows as it is."""
    for f in model.facts.values():
        if f.of is None and not f.interval and not model.is_derived(f.table) and any(x.fact == f.name for x in model.measures.values()):
            yield from ((f, column, d) for column, d in plain_columns(model, f).items())


def judged(model: Model, f: Fact, column: str, dimension: str, row: Sequence[Any]) -> Likely | None:
    """What the row of `likely_sql` says; None where nothing is named so, or another value is more on most days."""
    name, total, others, more, days = row
    if name is None or not days:
        return None
    x = summed(model, f)
    if x is None or total is None or others is None:
        return Likely(f.name, column, dimension, str(name))
    return None if 2 * int(more or 0) > int(days) else Likely(f.name, column, dimension, str(name), x[0], float(total), float(others))


def likely_notes(model: Model, likely: Iterable[Likely], told_: Iterable[tuple[str, str, tuple[str, ...]]]) -> list[Note]:
    """TOTALS_LIKELY of the columns whose totals the answer adds to the others."""
    out = []
    for x in likely:
        f = model.facts.get(x.fact)
        if f is None or x.column not in plain_columns(model, f):        # declared since the profile was read
            continue
        if adds := list(dict.fromkeys(m for fact, m, columns in told_ if fact == x.fact and x.column.lower() not in columns)):
            out.append(Note("TOTALS_LIKELY", f"{x.fact}, by the data profile: {x.said}, and {', '.join(adds)} {'reads' if len(adds) == 1 else 'read'} them together: counted "
                            f"twice where a row is not of one value of {x.dimension}. Filter or break down by {x.dimension}, or say it in the model: stored_totals: {{{x.column}: {x.value}}} on {x.fact}"))
    return out
