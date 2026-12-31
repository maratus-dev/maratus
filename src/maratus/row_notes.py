"""Notes read from an answer's own rows, no statement of theirs (docs/design/warnings.md): what is true of the numbers shown, and a
reader would take for something else."""
from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, assert_never

from .notes import Note, Partly
from .request_query import SUBTOTAL, TOTAL

ShareKind = Literal["part", "counts"]      # x@share(...) (a part of its whole), or a rate by its name that divides counts
OVER = 1 + 1e-9                            # above 1 by more than the last bit of a sum


@dataclass(frozen=True, slots=True)
class RowChecks:
    """The measures of an answer whose rows are looked at (row_checks.py finds them)."""
    shares: tuple[tuple[str, ShareKind], ...] = ()
    started: tuple[tuple[str, str], ...] = ()     # (a count of entities in days of life from the first one over the cohort's, what to ask instead)
    distinct: tuple[str, ...] = ()       # with `totals`: the distinct counts, whose rows are added up beside the total

    rounded: tuple[tuple[str, int], ...] = ()     # with total rows: (a sum rounded to places, whose rounded rows a reader adds up)
    keys: tuple[str, ...] = ()           # the keys of the breakdown, when `rounded` has any

    weighed: tuple[tuple[str, tuple[str, ...]], ...] = ()     # with `totals`: (a product with a share of the whole, the keys the share is over)


NO_CHECKS = RowChecks()


def _numbers(rows: Sequence[Sequence[Any]], j: int) -> list[Any]:
    """The values of a column that are numbers."""
    return [r[j] for r in rows if r[j] is not None and not isinstance(r[j], (bool, str)) and r[j] == r[j]]


def _above_one(name: str, kind: ShareKind, values: Sequence[Any]) -> list[Note]:
    above = [v for v in values if v > OVER]
    if not above:
        return []
    match kind:
        case "part":
            why = "the part is larger than its whole there: the rest of the whole is below 0, or the whole does not hold the part"
        case "counts":
            why = ("what it counts is not a part of what it divides by there (rows against rows or people of another kind, repeated rows, other dates), "
                   "so it is no share of it")
        case _:
            assert_never(kind)
    return [Note("SHARE_ABOVE_ONE", f"{name}: above 1 in {len(above):,} of {len(values):,} {'row' if len(values) == 1 else 'rows'} (up to {float(max(above)):,.4g}): {why}")]


def _above_total(name: str, values: Sequence[Any], total: Any) -> list[Note]:
    added = sum(values)
    if len(values) < 2 or not added > total * OVER:
        return []
    return [Note("ROWS_ABOVE_TOTAL", f"{name}: the rows shown add up to {added:,.10g} and the total is {total:,.10g}: a distinct count, one met in several rows is counted "
                                     "in each of them and once in the total; the total is the number, not the sum of the rows")]


def _share_in_total(name: str, keys: Sequence[str], values: Sequence[Any], total: float) -> list[Note]:
    """A product with a share, whose rows are added up by a reader and whose total is the formula with a share of 1."""
    added = math.fsum(values)
    if not values or math.isclose(added, total, rel_tol=1e-6, abs_tol=1e-9 * max(abs(v) for v in values)):
        return []
    return [Note("SHARE_IN_TOTAL", f"{name}: the rows shown add up to {added:,.10g} and the totals row has {total:,.10g}: it is the formula at the level of the total, where the share of "
                                   f"{' and '.join(keys)} is 1, not the sum of the rows; the effect of all of them together is that sum. A change of a ratio split so that rows and total agree: a nested "
                                   f"measure `agg: rate` or `agg: mix` of it (`define`: {{agg: rate, of: pay@delta(-1, year), per: {keys[0]}}})")]


def _rounded_apart(name: str, places: int, checks: RowChecks, columns: Sequence[str], rows: Sequence[Sequence[Any]], flags: Sequence[str]) -> list[Note]:
    """A rounded total beside the sum of the rounded rows under it: the first total row (the grand total before a subtotal) where the two differ, by no
    more than the rounding of each can make."""
    at, unit = columns.index(name), 10.0 ** -places
    marks = {f: columns.index(f) for f in flags if f in columns}
    under: dict[tuple[str, ...], dict[tuple[Any, ...], list[float]]] = {}
    apart: list[tuple[bool, tuple[tuple[str, Any], ...], float, float]] = []
    shown = [r for r in rows if not any(r[k] for k in marks.values())]
    for r in rows:
        said = [f for f, k in marks.items() if r[k]]
        if not said or r[at] is None:
            continue
        kept = () if TOTAL in said else tuple(k for k in checks.keys if SUBTOTAL + k not in said)
        where = [columns.index(k) for k in kept]
        if kept not in under:
            under[kept] = {}
            for x in shown:
                if x[at] is not None:
                    under[kept].setdefault(tuple(x[k] for k in where), []).append(float(x[at]))
        parts = under[kept].get(tuple(r[k] for k in where), [])
        added, total = math.fsum(parts), float(r[at])
        if unit / 2 < abs(added - total) < unit * (len(parts) + 1.5) / 2:
            apart.append((bool(kept), tuple((k, r[j]) for k, j in zip(kept, where, strict=True)), added, total))
    if not apart:
        return []
    subtotal, values, added, total = min(apart, key=lambda a: a[0])
    whose = "the totals row" if not subtotal else f"their subtotal ({', '.join(f'{k} ' + ('empty' if v is None else str(v)) for k, v in values)})"
    more = f" (and {len(apart) - 1:,} more {'total differs' if len(apart) == 2 else 'totals differ'} so)" if len(apart) > 1 else ""
    to = f"{places} decimal {'place' if places == 1 else 'places'}" if places > 0 else "a whole number" if places == 0 else f"{10 ** -places:,}"
    return [Note("TOTAL_ROUNDED", f"{name}: the rows shown add up to {added:,.{max(places, 0)}f} and {whose} has {total:,.{max(places, 0)}f}{more}: each row and each total is rounded to "
                                  f"{to} by itself, the total from the values as computed; the total is the number, not the sum of the rounded rows")]


NAMED_ROW = re.compile(r"(\d{4}-\d\d-\d\d) of (\w+)")       # "D30 in the row 2026-11-01 of cohort_month counts the cohort days up to ..." (builder/cohorts.partly_lived)


def met(notes: Sequence[str], columns: Sequence[str], rows: Sequence[Sequence[Any]], flags: Sequence[str]) -> tuple[str, ...]:
    """The notes without a PARTLY_LIVED (for one: its `instead`; beside a kept one its `later`) that names rows none of which the answer has: cohorts nobody started in (as_of is yesterday, the data ends in May).
    Kept where no rows were read, and with total rows, which count the cohorts of rows not shown."""
    if not rows or any(f in columns for f in flags):
        return tuple(notes)

    def told(note: str) -> bool:
        if getattr(note, "code", None) != "PARTLY_LIVED" or "in every row" in note:
            return True
        named = [(day, key) for day, key in NAMED_ROW.findall(note) if key in columns]
        return not named or any(str(r[columns.index(key)])[:10] == day for day, key in named for r in rows)

    def ends_with(note: Partly) -> bool:      # no row after those it names
        return all(max((str(r[columns.index(key)])[:10] for r in rows if r[columns.index(key)] is not None), default=day) <= day
                   for day, key in NAMED_ROW.findall(note) if key in columns)
    return tuple(x for n in notes for x in ([n, *(n.later if isinstance(n, Partly) and ends_with(n) else ())] if told(n) else n.instead if isinstance(n, Partly) else []))


def row_notes(checks: RowChecks, columns: Sequence[str], rows: Sequence[Sequence[Any]], flags: Sequence[str]) -> list[Note]:
    """The notes of an answer's rows (`flags`: the columns that mark its total rows, `is_total` the last)."""
    out = []
    marks = [columns.index(f) for f in flags if f in columns]
    totals = [r for r in rows if r[marks[-1]]] if marks else []
    shown = [r for r in rows if not any(r[k] for k in marks)]
    for name in checks.distinct:
        if name in columns and (total := _numbers(totals, j := columns.index(name))):
            out += _above_total(name, _numbers(shown, j), total[0])
    for name, keys in checks.weighed:
        if name in columns and (total := _numbers(totals, j := columns.index(name))):
            out += _share_in_total(name, keys, [float(v) for v in _numbers(shown, j)], float(total[0]))
    for name, places in checks.rounded:
        if name in columns:
            out += _rounded_apart(name, places, checks, columns, rows, flags)
    for name, instead in checks.started:
        values = _numbers(rows, columns.index(name)) if name in columns else []
        if values and all(v == 1 for v in values):
            out.append(Note("START_COUNTED", f"{name}: 1 in {'the row' if len(values) == 1 else 'every row'}: its days of life begin with the day the life begins, on which everybody who "
                                             f"started is counted, so it says nothing of who came back: leave that day out, {instead}"))
    return [*out, *_shares(checks, columns, rows)]


def _shares(checks: RowChecks, columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[Note]:
    return [n for name, kind in checks.shares if name in columns for n in _above_one(name, kind, _numbers(rows, columns.index(name)))]
