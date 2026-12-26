"""Subtotals over subsets of `by` that are not its prefixes: `"subtotals": "cube"`, every subset (SQL's `GROUP BY CUBE`,
Gray et al. 1996, section 3), or a list of chosen subsets (SQL's `GROUPING SETS`). docs/design/subtotals.md, "Every
subset of the keys"; SEMANTICS section 5.

Each subset is a level of subtotal rows: the request by those keys, computed again, as a level along `by` is. A list
whose subsets are all prefixes of `by` is the subtotals along `by` (`[["country"]]` is `["country"]`). The parsing of
`subtotals` and `sort_groups` lives here too."""
from __future__ import annotations

from itertools import combinations
from typing import Any

from .errors import Conflict, QueryError
from .request_sort import SortKeys

MAX_SETS = 30           # levels of subtotal rows from subsets: a cube over 5 keys (2^5 - 2, the rows and the totals row aside)


def subsets(spec: Any, by: list[str]) -> tuple[tuple[str, ...], ...]:
    """The keys each level of subtotal rows keeps (in `by` order): every subset of `by` but the whole and the empty one for
    "cube", else the listed ones; refused past MAX_SETS levels."""
    if spec == "cube":
        if len(by) < 2:
            raise Conflict("subtotals: a cube of a breakdown by one dimension or none has no subtotals (its total is \"totals\": true)")
        if (n := 2 ** len(by) - 2) > MAX_SETS:
            raise Conflict(f"subtotals: a cube over {len(by)} keys of `by` is {n} levels of subtotal rows; at most {MAX_SETS} (a cube over 5 keys): "
                           f"each level is the request by its keys, a statement of its own wherever GROUPING SETS cannot serve, and the "
                           f"answer grows with each; list the subsets you need ([[\"{by[0]}\"], [\"{by[1]}\"]])")
        return tuple(tuple(by[j] for j in kept) for size in range(len(by) - 1, 0, -1) for kept in combinations(range(len(by)), size))
    assert isinstance(spec, list)
    out: list[tuple[str, ...]] = []
    for s in spec:
        if not isinstance(s, list) or not all(isinstance(d, str) for d in s) or len(set(s)) != len(s):
            raise QueryError("subtotals: a list of subsets is a list of lists of distinct dimensions of `by` ([[\"country\"], [\"channel\"]])")
        if unknown := [d for d in s if d not in by]:
            raise QueryError(f"subtotals: {unknown[0]!r} is not a dimension of `by`")
        if not s:
            raise Conflict("subtotals: a subset without keys adds up every key: that is the totals row (\"totals\": true)")
        if len(s) == len(by):
            raise Conflict(f"subtotals: the subset {s} keeps every key of `by`: those are the rows of the breakdown themselves")
        kept = tuple(sorted(s, key=by.index))
        if kept in out:
            raise QueryError(f"subtotals: the subset {list(kept)} is listed twice")
        out.append(kept)
    if len(out) > MAX_SETS:
        raise Conflict(f"subtotals: {len(out)} subsets; at most {MAX_SETS} levels of subtotal rows in a request")
    return tuple(out)


def prefixes(by: list[str], sets: tuple[tuple[str, ...], ...]) -> tuple[str, ...] | None:
    """When every subset is a prefix of `by`, the dimensions of the subtotals along `by` they are (each subset's last); else None."""
    if all(s == tuple(by[:len(s)]) for s in sets):
        return tuple(sorted((s[-1] for s in sets), key=by.index))
    return None


def is_sets(spec: Any) -> bool:
    """Is a value of `subtotals` a cube or a list of subsets (not true, false or a list of dimensions)?"""
    return spec == "cube" or (isinstance(spec, list) and bool(spec) and all(isinstance(s, list) for s in spec))


def parse_subtotals(spec: Any, by: list[str]) -> tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]:
    """The dimensions of `by` with a subtotal row for each of their values (in `by` order): a list of them, true for every
    dimension but the last (each level of the breakdown, as SQL's ROLLUP and Power BI's matrix), false or [] for none.
    Or the subsets of `by` whose keys a level of subtotal rows keeps: "cube" for every one (SQL's CUBE), or a
    list of them; subsets that are all prefixes of `by` are the subtotals along it."""
    if is_sets(spec):
        sets = subsets(spec, by)
        along = prefixes(by, sets)
        return (along, ()) if along is not None else ((), sets)
    if spec is False or spec == []:
        return (), ()
    if spec is True:
        if not by:
            raise Conflict("subtotals: a request without `by` has no subtotals")
        spec = by[:-1]
        if not spec:
            raise Conflict("subtotals: a breakdown by one dimension has no subtotals (its total is \"totals\": true)")
    if not isinstance(spec, list) or not all(isinstance(d, str) for d in spec) or len(set(spec)) != len(spec):
        raise QueryError("subtotals: expected true, false, a list of distinct dimensions of `by`, \"cube\" or a list of subsets of `by`")
    for d in spec:
        if d not in by:
            raise QueryError(f"subtotals: {d!r} is not a dimension of `by`")
        if d == by[-1]:
            raise Conflict(f"subtotals: {d} is the last dimension of `by`, so the rows of the breakdown are its subtotals; "
                           f"a subtotal of {d} adds up the dimensions after it in `by`: put them after {d}, or ask for "
                           f"\"subtotals\": [[\"{d}\"]], a row per {d} adding up the other keys (a subset of `by`, as SQL's GROUPING SETS)")
    return tuple(sorted(spec, key=by.index)), ()


def parse_sort_groups(spec: Any, subtotals: tuple[str, ...], sort: SortKeys | None, measures: list[str], sets: tuple[tuple[str, ...], ...] = ()) -> bool:
    """`sort_groups`: true orders the groups of every subtotal by their subtotal's value of the `sort` measure, and the rows
    within each group by their own (Power BI's matrix, Excel's pivot table); false (the default) keeps the groups in the
    order of their values and sorts the rows within the deepest subtotal (Looker)."""
    if not isinstance(spec, bool):
        raise QueryError("sort_groups: expected true or false")
    if spec and sets:
        raise Conflict("sort_groups: orders the groups of the subtotals along `by`, each nested in the one before; subtotals over other "
                       "subsets of `by` (a cube) have no such nesting: ask without sort_groups")
    if spec and not subtotals:
        raise Conflict("sort_groups: orders the groups of subtotals by their subtotal rows; the request has no `subtotals`")
    if spec and (sort is None or sort[0][0] not in measures):
        raise Conflict("sort_groups: orders the groups by a measure's subtotals: `sort` names a requested measure")
    return spec


__all__ = ["MAX_SETS", "is_sets", "parse_sort_groups", "parse_subtotals", "prefixes", "subsets"]
