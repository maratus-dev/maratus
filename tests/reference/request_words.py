"""The words of a request read on their own values: `where`, filters, subtotals, sorting, `having`, the aggregates and the sample
(SEMANTICS sections 5, 7 and 12)."""
from __future__ import annotations

import datetime as dt
import hashlib
import itertools
import math
import re
import statistics
from decimal import Decimal
from typing import Any

from maratus.model import Model

from .data import Data
from .durations import Held, union
from .vocabulary import Refused


class _Desc:
    """A value that sorts in the reverse order (a descending key in a tuple of keys)."""
    __slots__ = ("v",)

    def __init__(self, v: Any):
        self.v = v

    def __lt__(self, other: _Desc) -> bool:
        return bool(other.v < self.v)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Desc) and self.v == other.v

    def __hash__(self) -> int:
        return hash(self.v)


def _close(a: Any, b: Any) -> bool:
    """Two sort values a sum in another order could swap: fractional numbers within the last bits of each other. Whole
    numbers, texts, dates and empty values compare exactly, and equal ones are ordered by the keys."""
    if not isinstance(a, (float, Decimal)) or not isinstance(b, (float, Decimal)):
        return False
    return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)


def subtotals(spec: Any, by: list[str], limit: Any) -> list[str]:
    """The dimensions of `by` with a subtotal row per value, in `by` order (SEMANTICS section 5)."""
    if spec is False or spec == []:
        return []
    if spec is True:
        spec = by[:-1]
        if not spec:
            raise Refused("subtotals of a breakdown by one dimension or none")
    if not isinstance(spec, list) or len(set(spec)) != len(spec) or any(d not in by or d == by[-1] for d in spec):
        raise Refused("subtotals: not distinct dimensions of `by` before the last")
    return sorted(spec, key=by.index)


def subsets(spec: Any, by: list[str]) -> list[tuple[int, ...]] | None:
    """The positions of the keys of `by` each level of subtotal rows keeps, for "cube" (every subset but the whole and the
    empty one) or a list of subsets of `by` (SEMANTICS section 5); None for subtotals along `by` (true, false, a list of
    dimensions), and for a list of subsets that are all prefixes of `by` (those are subtotals along it)."""
    if spec == "cube":
        if len(by) < 2 or len(by) > 5:
            raise Refused("subtotals: a cube over fewer than 2 or more than 5 keys")
        return [kept for size in range(len(by) - 1, 0, -1) for kept in itertools.combinations(range(len(by)), size)]
    if not (isinstance(spec, list) and spec and all(isinstance(x, list) for x in spec)):
        return None
    out: list[tuple[int, ...]] = []
    for x in spec:
        if len(set(x)) != len(x) or any(d not in by for d in x) or not 0 < len(x) < len(by):
            raise Refused("subtotals: a subset that is not a proper, non-empty subset of `by`")
        kept = tuple(sorted(by.index(d) for d in x))
        if kept in out:
            raise Refused("subtotals: a subset listed twice")
        out.append(kept)
    if len(out) > 30:
        raise Refused("subtotals: more than 30 subsets")
    return None if all(k == tuple(range(len(k))) for k in out) else out


def along(spec: Any, by: list[str]) -> Any:
    """`subtotals` as a list of dimensions when it is a list of subsets that are all prefixes of `by`."""
    if isinstance(spec, list) and spec and all(isinstance(x, list) for x in spec) and subsets(spec, by) is None:
        return [by[len(x) - 1] for x in spec]
    return spec


def _iso_day(v: str) -> bool:
    """Is the text YYYY-MM-DD a day of the calendar (2026-02-30 is not)?"""
    try:
        dt.date.fromisoformat(v)
        return True
    except ValueError:
        return False


def _day_of(v):
    """A value of `having` on a payback: a date written YYYY-MM-DD as the date, anything else as it is."""
    return dt.date.fromisoformat(v) if isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", v) else v


def passes(spec: dict, v) -> bool:
    """A request filter on one value: `in` needs the value among them, `not` lets a missing value through,
    `between` is closed and may be open on a side, `gt` and `lt` are strict, `gte` and `lte` not, `starts_with`, `ends_with` and
    `contains` need a text with one of them at its start, its end, anywhere, `case_sensitive: false` reads every text in small letters, `empty` asks for a missing value or for any value. Against a date, a text YYYY-MM-DD is that date (section 2)."""
    if isinstance(v, dt.date):
        spec = {k: [_day_of(x) for x in s] if isinstance(s, (list, tuple)) else _day_of(s) for k, s in spec.items()}
    if spec.get("case_sensitive") is False:
        lowered = lambda x: x.lower() if isinstance(x, str) else x
        v = lowered(v)
        spec = {k: ([lowered(x) for x in s] if isinstance(s, (list, tuple)) else lowered(s)) if k in ("in", "not", "starts_with", "ends_with", "contains") else s
                for k, s in spec.items()}
    listed = lambda key: spec[key] if isinstance(spec[key], list) else [spec[key]]
    if "in" in spec and (v is None or v not in listed("in")):
        return False
    if "not" in spec and v is not None and v in listed("not"):
        return False
    if "between" in spec:
        lo, hi = spec["between"]
        if v is None or (lo is not None and v < lo) or (hi is not None and v > hi):
            return False
    if ("gt" in spec and (v is None or not v > spec["gt"])) or ("lt" in spec and (v is None or not v < spec["lt"])):
        return False
    if ("gte" in spec and (v is None or v < spec["gte"])) or ("lte" in spec and (v is None or v > spec["lte"])):
        return False
    if "starts_with" in spec and (v is None or not any(str(v).startswith(t) for t in listed("starts_with"))):
        return False
    if "ends_with" in spec and (v is None or not any(str(v).endswith(t) for t in listed("ends_with"))):
        return False
    if "contains" in spec and (v is None or not any(t in str(v) for t in listed("contains"))):
        return False
    return "empty" not in spec or (v is None) == spec["empty"]


def level_rank(text: str) -> tuple[str, ...] | None:
    """The keys of a formula that is rank(x, key, ..., all_levels) whole (ranked among the rows of every level; `all`: none), else None."""
    if not whole_call("rank", text):
        return None
    text = text.strip()
    while not text.lower().startswith("rank"):           # in parentheses
        text = text[1:-1].strip()
    text = "rank(" + text[4:].lstrip()[1:]
    args, depth, part = [], 0, ""
    for ch in text[5:-1]:
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth == 0:
            args.append(part.strip())
            part = ""
        else:
            part += ch
    args.append(part.strip())
    return tuple(a for a in args[1:-1] if a != "all") if args[-1] == "all_levels" else None


JOINS = ("or", "and")           # the keys of a condition that join others; any other is a dimension with its filter


def tree_conjuncts(node: dict) -> list[dict]:
    """A condition as those that must all hold: its dimensions together, each part of its `and`, its `or`."""
    own = {d: spec for d, spec in node.items() if d not in JOINS}
    return [*([own] if own else []), *(c for p in node.get("and", []) for c in tree_conjuncts(p)), *([{"or": node["or"]}] if "or" in node else [])]


def tree_leaves(node: dict) -> list[tuple[str, dict]]:
    """(dimension, filter) of every part of a condition."""
    return [leaf for k, x in node.items() for leaf in ([y for p in x for y in tree_leaves(p)] if k in JOINS else [(k, x if isinstance(x, dict) else {"in": x})])]


def tree_dims(node: dict) -> list[str]:
    return [d for d, _ in tree_leaves(node)]


def tree_without(node: dict, ignore) -> dict | None:
    """The condition without its parts on the ignored dimensions, each true for every row (SEMANTICS.md, section 2): an `or` with such a part is
    true. None: nothing left to hold."""
    out: dict = {}
    for k, x in node.items():
        if k not in JOINS:
            if k not in ignore:
                out[k] = x
            continue
        parts = [tree_without(p, ignore) for p in x]
        if (left := [p for p in parts if p is not None]) and not (k == "or" and None in parts):
            out[k] = left
    return out or None


def every_calls(cond: str) -> tuple[str, list[str]]:
    """A model's condition with each `every(c)` in it replaced by the name `__every<n>`, and the conditions c."""
    calls: list[str] = []
    while m := re.search(r"\bevery\s*\(", cond, re.IGNORECASE):
        depth, quote, j = 1, "", m.end()
        while depth:
            c = cond[j]
            if quote:
                quote = "" if c == quote else quote
            elif c in "'\"":
                quote = c
            else:
                depth += (c == "(") - (c == ")")
            j += 1
        calls.append(cond[m.end():j - 1])
        cond = f"{cond[:m.start()]} __every{len(calls) - 1} {cond[j:]}"
    return cond, calls


def tree_holds(node: dict, values: dict, reached: dict | None = None) -> bool:
    """Whether a row with these values passes the condition. `reached`: per dimension behind a bridge, every value the
    row reaches; a part with `every` on one of them is true when each of those passes it, whichever row met is read."""
    for d, spec in node.items():
        if d in JOINS:
            if not (any if d == "or" else all)(tree_holds(p, values, reached) for p in spec):
                return False
            continue
        spec = spec if isinstance(spec, dict) else {"in": spec}
        if spec.get("every") and reached is not None and d in reached:
            if not all(passes(spec, v) for v in reached[d]):
                return False
        elif not passes(spec, values.get(d)):
            return False
    return True


def is_flag(m: Model, name: str) -> bool:
    """Whether a measure's value is true or false: a formula whose outermost operation compares (`>`, `BETWEEN`, `AND`,
    `NOT`, ...), is `complete(...)` or `anomaly(x, n, k)`, or is another such measure whole."""
    x = m.measures.get(name)
    if x is None or x.agg is not None or not x.expr:
        return False
    text = x.expr.strip()
    while text.startswith("(") and whole_paren(text):
        text = text[1:-1].strip()
    if text in m.measures:
        return is_flag(m, text)
    if whole_call("complete", text) or (whole_call("anomaly", text) and text.count(",") >= 2):
        return True
    depth, top = 0, []
    for c in text:          # the text outside parentheses and strings
        depth += (c == "(") - (c == ")")
        top.append(c if depth == 0 and c not in "()" else " ")
    outer = "".join(top).upper()
    if re.search(r"^\s*CASE\b", outer):
        return False
    return bool(re.search(r"[<>=]|!=|\bBETWEEN\b|\bAND\b|\bOR\b|^\s*NOT\b|^\s*(TRUE|FALSE)\s*$", outer))


def whole_paren(text: str) -> bool:
    """Whether the text is one parenthesis, whole: `(a > b)`, not `(a) + (b)`."""
    depth = 0
    for j, c in enumerate(text):
        depth += (c == "(") - (c == ")")
        if depth == 0:
            return j == len(text) - 1
    return False


def whole_call(name: str, text: str) -> bool:
    """Whether the formula is one call of the function `name`, whole (`payback(a, b)`, not `payback(a, b) + 1`)."""
    text = text.strip()

    def closes_at_end(s: str) -> bool:
        depth = 0
        for j, c in enumerate(s):
            depth += (c == "(") - (c == ")")
            if depth == 0 and c == ")":
                return j == len(s) - 1
        return False
    if text.startswith("(") and closes_at_end(text):       # in parentheses
        return whole_call(name, text[1:-1])
    return bool(re.match(rf"{name}\s*\(", text, re.IGNORECASE)) and closes_at_end(text)


def used(formulas: dict[str, str], names: list[str]) -> list[str]:
    """The formulas of a request that `names` (measures with their modifiers) read, and those they read in turn."""
    out: list[str] = []
    todo = [n.split("@")[0] for n in names]
    while todo:
        n = todo.pop()
        if n in formulas and n not in out:
            out.append(n)
            todo += re.findall(r"[A-Za-z_]\w*", formulas[n])
    return out


def sample_keys(data: Data, m: Model, fraction: float) -> frozenset:
    """The entities in a sample: the keys of the entity table whose md5 (of the key as text) begins, in its first 8 hex
    digits, below the fraction of their range."""
    k = ("sample", fraction)
    if k not in data.cache:
        bound = round(fraction * 16 ** 8)
        data.cache[k] = frozenset(key for key in data.by_key(m.entity.table) if key is not None
                                  and int(hashlib.md5(str(key).encode()).hexdigest()[:8], 16) < bound)
    return data.cache[k]


def aggregate(agg: str, values: list, empty: Any = 0) -> Any:
    """An aggregate over values; empty values are skipped. A sum of no rows is `empty`: 0 in a row of the answer
    (section 7), an empty value for the group of a nested measure (SQL's sum over no values); a sum of rows whose
    values are all empty is empty."""
    nn = [v for v in values if v is not None]
    if agg in ("covered time", "longest stretch"):
        return union(agg, nn) if values or agg == "longest stretch" else empty
    if agg == "max" and nn and isinstance(nn[0], Held):      # the longest a row holds, however its days are labelled
        return union(agg, nn)
    if agg == "sum":
        return sum(nn) if nn else empty if not values else None
    if agg == "count":
        return len(nn)
    if agg == "count_distinct":
        return len(set(nn))
    if not nn:
        return None
    if agg == "avg":
        return sum(nn) / len(nn)
    if agg == "stddev":
        return statistics.stdev(nn) if len(nn) > 1 else None
    if agg.startswith("quantile("):
        return quantile(sorted(nn), float(agg[9:-1]))
    if agg == "median":
        return quantile(sorted(nn), 0.5)
    return (min if agg == "min" else max)(nn)


def quantile(sorted_values: list, q: float) -> float | None:
    """Interpolated quantile: position q * (n - 1), linear between neighbours."""
    if not sorted_values:
        return None
    pos = q * (len(sorted_values) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)
