"""A filter value that matches nothing (the review of 16 Dec 2026, A3): `filters: {country: "de"}` where the data says
"DE" answered 0 with no note, and 0 reads as "no sales".

- A dimension's `values` (a closed list) refuses another value of a filter, naming the listed value that differs from
  it by case or spaces (`refuse_unlisted`, when the request is read).
- Its `examples` (some values, as written in the data) give the note FILTER_VALUE_NEAR to such a value (`near_notes`).
- A text value of a filter (of `filters`, under `or` and `and` too, `in` or `not`) that is in no row of the data
  gets the note FILTER_MATCHED_NOTHING, with the spelling the data has when only case or spaces differ, in any answer,
  not only an empty one (`{"country": ["DE", "de"]}`: 'de' is in no row). The statement `run` sends carries the probe
  (probe.py): per value, whether the data has it and a spelling of the data near it, read back as `Probe`
  says and not shown as columns. Where it looks (`Looked.rows`): a dimension's own table (the customers' country), or
  the rows of the period of the fact whose table holds the dimension (an order's status), up to as_of without one.
  A conclusion about the measures ("every measure it cuts is 0 or empty", "it leaves out no row") is stated only when
  the probe looked beyond the period or every measure of the request reads only the period's rows.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .allowed import Allowed
from .errors import QueryError
from .model import Dimension, Model
from .model.missing import code_words
from .noise_small import Small, small_notes
from .notes import Note
from .orphans import Counted, Emptied, empty_notes, orphan_notes
from .probe_like import Liked, like_notes
from .warned import Warned, warned_names, warned_notes


def norm(v: str) -> str:
    """A text value as compared case and spaces aside: lower case, spaces at the ends cut, runs of spaces as one."""
    return " ".join(v.split()).casefold()


def _texts(a: Allowed, negated: bool = True) -> tuple[str, ...]:
    """The text values a filter lists (`in`, and `not` too when `negated`)."""
    return tuple(v for v in (*(a.one_of or ()), *((a.none_of or ()) if negated else ())) if isinstance(v, str))


def _like(v: str, listed: Sequence[Any]) -> list[str]:
    """The listed text values that are v but for case and spaces."""
    return [e for e in listed if isinstance(e, str) and e != v and norm(e) == norm(v)]


def _same(a: Any, b: Any) -> bool:
    """A value of the request is a listed one: as written, numbers by value (1 is 1.0), never a text against a number."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return type(a) is type(b) and a == b


def refuse_label(dim: Dimension, a: Allowed, at: str) -> None:
    """A filter value that is a label of the dimension's bins: the dimension's values are the lower edges."""
    edges, made = {label: edge for edge, label in dim.bin_labels}, dim.width_labels
    for v in (*(a.one_of or ()), *(a.none_of or ()), *(a.between or ()), a.above, a.below):
        if isinstance(v, str) and (edge := edges.get(v) if made is None else made.edge(v)) is not None:
            hint = "lt the first edge" if math.isinf(edge) else f"the bin's lower edge, {edge:g}" if made is not None else f"the bin's lower edge, {edge}"
            raise QueryError(f"{at}: {dim.name}: {v!r} is the label of a bin; filter by {hint}")


def refuse_unlisted(dim: Dimension, a: Allowed, at: str) -> None:
    """Refuse a value of `in` or `not` that is not one of the dimension's `values` (a closed list), or is a code of a missing answer."""
    if coded := [v for v in (*(a.one_of or ()), *(a.none_of or ())) if v in dim.codes]:
        raise QueryError(f"{at}.{dim.name}: {code_words(coded[0])}")
    if not dim.values:
        return
    for v in (*(a.one_of or ()), *(a.none_of or ())):
        if not any(_same(v, e) for e in dim.values):
            like = _like(v, dim.values) if isinstance(v, str) else []
            listed = ", ".join(map(repr, dim.values[:20])) + (", ..." if len(dim.values) > 20 else "")
            raise QueryError(f"{at}.{dim.name}: {v!r} is not one of its values ({listed})", repr(like[0]) if like else None)


def near_notes(model: Model, pairs: Sequence[tuple[str, Allowed]]) -> list[Note]:
    """FILTER_VALUE_NEAR for each text value of a filter that is not one of its dimension's examples but differs from one
    only by case or spaces."""
    out = []
    for d, a in pairs:
        dim = model.dimensions.get(d)
        if dim is None or not dim.examples:
            continue
        for v in _texts(a):
            if v not in dim.examples and (like := _like(v, dim.examples)):
                out.append(Note("FILTER_VALUE_NEAR", f"{d}: the filter value {v!r} is compared as written, and the model's examples of "
                                f"{d} write it {like[0]!r} (case or spaces differ): if {like[0]!r} was meant, write it so"))
    return list(dict.fromkeys(out))


@dataclass(frozen=True, slots=True)
class Looked:
    """A text value of a filter of the request, looked for in the data by the statement `run` sends."""
    dimension: str
    value: str
    negated: bool       # a value of `not` (nothing in the data: it leaves out no row)
    leaf: int           # the filter it is a value of (a position among the request's filters, then those under `or` and `and`)
    whole: bool         # of `in`, in a filter every row must meet that lists text values only: none in the data keeps no row
    rows: str           # where it was looked for, in words: "the table customers", "orders of the period, 2020-01-01 to 2020-01-31"
    period_only: bool = False   # looked for only in the rows of the request's period (a column of a fact's table)


@dataclass(frozen=True, slots=True)
class Probe:
    """The answer with the probe of its filter values and its orphan counts: one statement, which `run` sends instead
    of `Compiled.sql`. Its columns: the answer's, then per looked value whether the data has it (a count of its distinct
    values, 0 or 1) and a spelling the data has case and spaces aside (empty when none), then per orphan count its sum
    (orphans.py), then PROBE_ROW, empty in the one row the statement has when the answer has none."""
    sql: str
    looked: tuple[Looked, ...]
    outside: bool = False      # some measure of the request reads rows outside its period (see probe._reads_outside)
    orphans: tuple[Counted, ...] = ()
    empties: tuple[Emptied, ...] = ()      # after the orphan counts: the rows the nested measures leave out (orphans.empty_notes)
    warned: tuple[Warned, ...] = ()        # after those: what is counted for the notes of warned.py
    liked: tuple[Liked, ...] = ()          # the request's like-for-like contexts, whose left-out entities are counted (probe_like.py)
    small: tuple[Small, ...] = ()          # the measures over groups, last: their rows of few entities, their rows with an interval (noise_small.py)

    def split(self, width: int, rows: Sequence[Sequence[Any]]) -> tuple[tuple[tuple[Any, ...], ...], list[Note]]:
        """The answer's rows (the first `width` columns, without the probe's own row) and the notes of the values found
        in no row and of the rows whose key finds no row of a joined table."""
        kept = tuple(tuple(r[:width]) for r in rows if r[-1] is not None)
        if not rows:
            return kept, []
        found = width + 2 * len(self.looked)
        counted = found + len(self.orphans)
        emptied = counted + len(self.empties)
        end = emptied + len(warned_names(self.warned))
        last = len(rows[0]) - 1 - 2 * len(self.small)
        return kept, [*absent_notes(self.looked, rows[0][width:found], self.outside), *orphan_notes(self.orphans, rows[0][found:counted]),
                      *empty_notes(self.empties, rows[0][counted:emptied]), *warned_notes(self.warned, rows[0][emptied:end]),
                      *like_notes(self.liked, tuple(rows[0][end:last])),
                      *small_notes(self.small, rows[0][last:-1])]


PROBE_ROW = "__probe_row"


def absent_notes(looked: Sequence[Looked], probed: Sequence[Any], outside: bool = False) -> list[Note]:
    """FILTER_MATCHED_NOTHING per filter for its values in no row (`probed`: per value its count and a spelling the data
    has near it; `outside`: some measure of the request reads rows outside the period)."""
    groups: dict[tuple[int, str], list[tuple[Looked, str | None]]] = {}
    total: dict[tuple[int, str], int] = {}
    for k, v in enumerate(looked):
        count, near = probed[2 * k], probed[2 * k + 1]
        total[v.leaf, v.dimension] = total.get((v.leaf, v.dimension), 0) + 1
        if not count:
            groups.setdefault((v.leaf, v.dimension), []).append((v, None if near is None or str(near) == v.value else str(near)))
    out = []
    for key, absent in groups.items():
        first = absent[0][0]
        said = ", ".join(repr(v.value) for v, _ in absent)
        one = len(absent) == 1
        like = list(dict.fromkeys(n for _, n in absent if n is not None))
        conclude = not (outside and first.period_only)
        if first.negated:
            text = f"{first.dimension}: the {'value' if one else 'values'} {said} of `not` {'is' if one else 'are'} in no row of {first.rows}"
            if conclude:
                text += ", so it leaves out no row"
        else:
            text = f"{first.dimension}: the filter {'value' if one else 'values'} {said} {'is' if one else 'are'} in no row of {first.rows}"
            if conclude and first.whole and len(absent) == total[key]:
                text += ", so every measure it cuts is 0 or empty"
        text += (f"; the data writes {'it' if len(like) == 1 else 'them'} {', '.join(map(repr, like))} (case or spaces differ)" if like else
                 f"; look up the values with engine.values({first.dimension!r}, search=...)")
        out.append(Note("FILTER_MATCHED_NOTHING", text))
    return out
