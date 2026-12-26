"""The evaluation context and the instances of measures: modifiers, life windows and the references scanned in a formula."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from functools import cache
from typing import Any

import sqlglot
from sqlglot import exp

from .values import Allowed, NotCovered


@dataclass(frozen=True, slots=True)
class _FilterMod:
    name: str
    fields: tuple[tuple[str, Allowed], ...]
    where: str | None


@dataclass(frozen=True, slots=True)
class _Ctx:
    filters: tuple[_FilterMod, ...] = ()
    life: tuple[int, int | None] | None = None
    shift: tuple[int, str] | None = None       # (n, unit) as written (resolved for `period`): rows move by -n units
    all_dims: frozenset[str] = frozenset()
    ignore: frozenset[str] = frozenset()
    ignore_period: bool = False
    anchor: str | None = None                  # the anchor name (one of entity.anchors)
    cut: tuple[dt.date | None, dt.date | None] | None = None


@dataclass(frozen=True, slots=True)
class _Ref:
    name: str
    mods: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Inst:
    measure: str
    ctx: _Ctx


@dataclass(slots=True)
class _InstResult:
    empty: bool
    cells: dict[tuple[Any, ...], list[Any]]
    full_keys: set[tuple[Any, ...]]


_LIFE_PATTERNS = [
    re.compile(r"(?i)^(DAY(?=\d)|D(?=[1-9]))(0|[1-9]\d{0,3})(\+?)$"),
    re.compile(r"(?i)^life\(\s*(0|-?[1-9]\d{0,3})\s*,\s*(0|-?[1-9]\d{0,3})\s*\)$"),
]
_SHIFT = re.compile(r"(?i)^shift\(\s*(-?\d+)\s*,\s*([A-Za-z_]+)\s*\)$")
_SCOPE = re.compile(r"(?i)^(total|by|ignore)\((.*)\)$")
_ANCHOR = re.compile(r"(?i)^anchor\(([A-Za-z_][A-Za-z0-9_]*)\)$")
_CUT = re.compile(r"(?i)^(before|after)\(\s*(\d{4}-\d{2}-\d{2})\s*\)$")
_CALENDAR_GRAINS = ("day", "week", "month", "quarter", "year", "fiscal_quarter", "fiscal_year")
_RETAIL_GRAINS = ("retail_week", "retail_month", "retail_quarter", "retail_year")
_AGGS = ("sum", "count", "count_distinct", "min", "max", "avg", "median", "stddev", "quantile")


def _life(token: str) -> tuple[int, int | None]:
    """The first and the last day of life, days since the anchor day: D7 is a length, the days 0 to 6."""
    m = _LIFE_PATTERNS[0].match(token)
    if m:
        kind, n, plus = m.group(1).upper(), int(m.group(2)), m.group(3) == "+"
        if plus:
            if kind != "DAY":
                raise NotCovered(f"life window {token}")
            return (n, None)
        if kind == "D":
            return (0, n - 1)
        return (n, n)
    m = _LIFE_PATTERNS[1].match(token)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        return (a, b)
    raise NotCovered(f"life window {token}")


def _scan_formula(text: str, known: frozenset[str]) -> tuple[str, tuple[tuple[str, str], ...]]:
    """Replace measure references in a formula by placeholder identifiers; return the SQL text and the references."""
    out: list[str] = []
    refs: list[tuple[str, str]] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "'":
            j = i + 1
            while j < n:
                if text[j] == "'":
                    if j + 1 < n and text[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(text[i:j])
            i = j
            continue
        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in "_."):
                j += 1
            tok = text[i:j]
            if tok in known:
                k = j
                while k < n and text[k] == "@":
                    k += 1
                    while k < n and (text[k].isalnum() or text[k] in "_+"):
                        k += 1
                    if k < n and text[k] == "(":
                        depth = 1
                        k += 1
                        while k < n and depth:
                            if text[k] == "(":
                                depth += 1
                            elif text[k] == ")":
                                depth -= 1
                            k += 1
                ph = f"__cell_ref_{len(refs)}"
                refs.append((ph, text[i:k]))
                out.append(ph)
                i = k
                continue
            out.append(tok)
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out), tuple(refs)


@cache
def _parse_formula(text: str, known_tuple: tuple[str, ...]) -> tuple[exp.Expression, tuple[tuple[str, str], ...]]:
    known = frozenset(known_tuple)
    sql, refs = _scan_formula(text, known)
    try:
        ast = sqlglot.parse_one(sql, read="duckdb")
    except Exception as e:
        raise NotCovered(f"formula {text!r}: {e}") from e
    return ast, refs
