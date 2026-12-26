"""A filter of a request (`filters`, `having`, a definition's `filters`): its keys checked, what it allows, its SQL."""
from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import dataclass, replace
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .dialect import DuckDB
from .errors import QueryError
from .limits import MAX_TEXT
from .sqltree import Piece


@dataclass(frozen=True, slots=True)
class Allowed:
    """What a request filter allows of a dimension's value; every part given must hold."""
    one_of: tuple[Any, ...] | None = None         # a plain list: the value is one of these
    none_of: tuple[Any, ...] | None = None        # {"not": [...]}: none of these; a row without a value passes
    between: tuple[Any, Any] | None = None        # {"between": [lo, hi]}: lo <= value <= hi, a side may be open (null)
    empty: bool | None = None                     # {"empty": true}: no value; false: any value
    every: bool = False                           # {"every": true}: each of a row's values passes (through a bridge), not one of them
    above: Any = None                             # {"gt": x}: value > x (strictly)
    below: Any = None                             # {"lt": x}: value < x (strictly)
    prefix: tuple[str, ...] | None = None         # {"starts_with": "Unknown"}: the text starts with one of these, case as written
    listed_in: str | None = None                  # set by the engine: a value the CTE of this name lists in its column k (candidates.py)

    def sql_t(self, x: Piece, dialect: DuckDB) -> exp.Expr:
        """The condition on the value x, its values literal nodes."""
        parts: list[exp.Expr] = []
        if self.one_of is not None:
            parts.append(dialect.one_of_t(t.fresh(x), [_lit_t(v) for v in self.one_of]))
        if self.none_of is not None:
            parts.append(t.paren(t.or_(t.is_null(t.fresh(x)), t.not_(dialect.one_of_t(t.fresh(x), [_lit_t(v) for v in self.none_of])))))
        lo, hi = self.between or (None, None)
        bounds: tuple[tuple[Any, t.Compare], ...] = ((lo, ">="), (hi, "<="), (self.above, ">"), (self.below, "<"))
        parts += [t.compare(t.fresh(x), op, _lit_t(v)) for v, op in bounds if v is not None]
        if self.prefix is not None:
            parts.append(t.paren(t.or_(*(t.func("starts_with", t.fresh(x), _lit_t(v)) for v in self.prefix))))
        if self.empty is not None:
            parts.append(t.is_null(t.fresh(x)) if self.empty else t.not_(t.is_null(t.fresh(x))))
        if self.listed_in is not None:
            parts.append(listed_t(x, self.listed_in))
        return t.and_(*parts)

    def spec(self) -> list[Any] | dict[str, Any]:
        """As a request writes it: a list when it only lists values."""
        out: dict[str, Any] = {k: list(v) if isinstance(v, tuple) else v
                               for k, v in (("in", self.one_of), ("not", self.none_of), ("between", self.between), ("gt", self.above), ("lt", self.below),
                                            ("starts_with", self.prefix), ("empty", self.empty)) if v is not None}
        if self.every:
            out["every"] = True
        return list(self.one_of) if self.one_of is not None and set(out) == {"in"} else out

    def text(self, d: str) -> str:
        """In words, for descriptions: `country in (DE, FR) and country is not empty`."""
        def listed(vs: tuple[Any, ...]) -> str:
            return ", ".join(map(str, vs))
        parts = []
        if self.one_of is not None:
            parts.append(f"{d} in ({listed(self.one_of)})")
        if self.none_of is not None:
            parts.append(f"{d} not in ({listed(self.none_of)})")
        if self.between is not None:
            lo, hi = self.between
            parts.append(f"{d} >= {lo}" if hi is None else f"{d} <= {hi}" if lo is None else f"{d} between {lo} and {hi}")
        parts += [*([f"{d} > {self.above}"] if self.above is not None else []), *([f"{d} < {self.below}"] if self.below is not None else [])]
        if self.prefix is not None:
            parts.append(f"{d} starts with {' or '.join(self.prefix)}")
        if self.empty is not None:
            parts.append(f"{d} is {'' if self.empty else 'not '}empty")
        return ("every value: " if self.every else "") + " and ".join(parts)

    def size(self) -> int:
        """The values it holds, each a literal of the statement (limits.MAX_VALUES)."""
        return (sum(len(vs) for vs in (self.one_of, self.none_of, self.prefix) if vs is not None)
                + (2 if self.between is not None else 0) + (self.above is not None) + (self.below is not None))

    def values(self) -> tuple[Any, ...]:
        """Every value it compares with (in, not, between, gt, lt), not `starts_with`."""
        return (*(self.one_of or ()), *(self.none_of or ()), *(v for v in self.between or () if v is not None),
                *(v for v in (self.above, self.below) if v is not None))

    @property
    def ranged(self) -> bool:
        """Does it compare the value with numbers or dates (between, gt, lt), not only list values?"""
        return self.between is not None or self.above is not None or self.below is not None


def listed_t(x: Piece, cte: str) -> exp.Expr:
    """x is among the values the CTE lists in its column k, an empty one among them where it lists one."""
    def k() -> exp.Expr:
        return t.col("k", quoted=False)
    found = t.in_query(x, t.select([k()], t.table(cte), where=t.not_(t.is_null(k()))))
    empty = t.scalar(t.select([t.agg("count")], t.table(cte), where=t.is_null(k())))
    return t.paren(t.or_(found, t.paren(t.and_(t.is_null(t.fresh(x)), t.compare(empty, ">", t.lit(0))))))


FILTER_KEYS = ("in", "not", "between", "gt", "lt", "starts_with", "empty", "every")


def _allowed(d: str, spec: Any, where: str = "filters", check: Any = None, dates: bool = False) -> Allowed:
    """A filter of a request: a value, a list of values, or a mapping with `in`, `not`, `between`, `gt`, `lt`,
    `starts_with`, `empty` and `every` (each value of a row passes, not one of them: through a bridge). `where` names the
    key of the request in errors, `check` validates one value (a dimension's value by default); `dates`: the dimension's
    values are dates, and a text value is read as one (_as_dates)."""
    check = check or _value
    d = f"{where}.{d}"
    if not isinstance(spec, dict):
        spec = {"in": spec}
    if not spec or set(spec) - set(FILTER_KEYS):
        raise QueryError(f"{d}: expected values or a mapping with {', '.join(FILTER_KEYS)}")

    def values(key: str) -> tuple[Any, ...] | None:
        if key not in spec:
            return None
        vs = spec[key] if isinstance(spec[key], list) else [spec[key]]
        if not vs:
            raise QueryError(f"{d}: no values for {key!r}")
        for v in vs:
            check(d, v)
        return tuple(vs)

    between = spec.get("between")
    if between is not None:
        if not isinstance(between, list) or len(between) != 2 or between == [None, None]:
            raise QueryError(f"{d}: between expects [low, high], one of them may be null")
        for v in between:
            if v is not None:
                check(d, v)
        lo, hi = between
        if lo is not None and hi is not None and type(lo) is type(hi) and lo > hi:
            raise QueryError(f"{d}: between: the low end {lo!r} is above the high end {hi!r}")
        between = (lo, hi)
    above, below = (_bound(d, k, spec.get(k), check) for k in ("gt", "lt"))
    empty = spec.get("empty")
    if "empty" in spec and not isinstance(empty, bool):
        raise QueryError(f"{d}: empty expects true or false")
    every = spec.get("every", False)
    if not isinstance(every, bool) or (every and where == "having"):
        raise QueryError(f"{d}: every expects true or false" if where != "having" else f"{d}: every is for a filter of a dimension, "
                         "whose row may have several values; a measure has one value in a row")
    if every and set(spec) == {"every"}:
        raise QueryError(f"{d}: every says that each value of a row must pass the other parts: give `in`, `not`, `between` or `empty` too")
    if "starts_with" in spec and where == "having":
        raise QueryError(f"{d}: starts_with is for a dimension's text; a measure's value is a number (gt, lt, between)")
    a = Allowed(values("in"), values("not"), between, empty, every, above, below, _prefixes(d, spec))
    if empty and (a.one_of is not None or a.ranged or a.prefix is not None):
        raise QueryError(f"{d}: empty: true leaves no value for 'in', 'between', 'gt', 'lt' or 'starts_with' to match")
    return _as_dates(d, a) if dates else a


ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _as_dates(d: str, a: Allowed) -> Allowed:
    """The filter of a dimension whose values are dates, each text value read as a date (YYYY-MM-DD: JSON has no other
    way to write one), so that it reaches SQL as a date. DuckDB, PostgreSQL, ClickHouse and SQL Server read a text
    compared with a date as a date; Trino refuses the comparison and Oracle reads the text by the session's date format."""
    def days(vs: tuple[Any, ...] | None) -> tuple[Any, ...] | None:
        return None if vs is None else tuple(_day(d, v) for v in vs)
    between = None if a.between is None else (_day(d, a.between[0]), _day(d, a.between[1]))     # its order checked as text: the same
    return replace(a, one_of=days(a.one_of), none_of=days(a.none_of), between=between, above=_day(d, a.above), below=_day(d, a.below))


def _day(d: str, v: Any) -> Any:
    """A value of a dimension whose values are dates: a text read as a date (YYYY-MM-DD), any other value as it is."""
    if not isinstance(v, str):
        return v
    try:
        if ISO_DAY.fullmatch(v):
            return dt.date.fromisoformat(v)
    except ValueError:
        pass
    raise QueryError(f"{d}: the dimension's values are dates: a date is written YYYY-MM-DD, not {v!r}")


def _bound(d: str, key: str, v: Any, check: Any) -> Any:
    """The value of `gt` or `lt`: one value, compared strictly."""
    if v is None:
        return None
    if isinstance(v, (list, dict, bool)):
        raise QueryError(f"{d}: {key} expects one value (a number, a date or a text), not {v!r}")
    check(d, v)
    return v


def _prefixes(d: str, spec: dict[str, Any]) -> tuple[str, ...] | None:
    """The texts of `starts_with` (one or a list: the value starts with one of them)."""
    if "starts_with" not in spec:
        return None
    vs = spec["starts_with"] if isinstance(spec["starts_with"], list) else [spec["starts_with"]]
    if not vs or not all(isinstance(v, str) and v for v in vs):
        raise QueryError(f"{d}: starts_with expects a non-empty text, or a list of them (the value starts with one of them)")
    for v in vs:
        _text(d, v)
    return tuple(vs)


def _flag(d: str, v: Any) -> None:
    if not isinstance(v, bool):
        raise QueryError(f"{d}: a flag (a formula that compares) is compared with true or false, not {v!r}")


def _value(d: str, v: Any) -> None:
    if v is None or v == "" or not isinstance(v, (str, int, float, bool, dt.date)):
        raise QueryError(f"{d}: a value must be a non-empty string, a number, a boolean or a date, not {_short(v)}")
    _text(d, v)
    _finite(d, v)


def _text(d: str, v: Any) -> None:
    """A text value as every database can hold it, else a QueryError. Not the character NUL: PostgreSQL's text cannot
    hold one, and SQL Server's clients end the statement there (a syntax error, not an answer). Not a lone surrogate
    (JSON's "\\ud800"): no UTF-8 holds it, and the driver fails as it sends the statement. At most MAX_TEXT bytes in
    UTF-8: Oracle refuses a longer literal (ORA-01704), and no VARCHAR2 holds one."""
    if not isinstance(v, str):
        return
    if "\x00" in v:
        raise QueryError(f"{d}: a text value cannot hold the character NUL: {_short(v)}")
    try:
        size = len(v.encode("utf-8"))
    except UnicodeEncodeError:
        raise QueryError(f"{d}: a text value must be Unicode text, without a lone surrogate (\\ud800 to \\udfff): {_short(v)}") from None
    if size > MAX_TEXT:
        raise QueryError(f"{d}: a text value is at most {MAX_TEXT:,} bytes in UTF-8, not {size:,}: {_short(v)}")


def _finite(d: str, v: Any) -> None:
    """NaN and the infinities (JSON from Python's json reads them) have no literal: repr() wrote them as the names nan
    and inf, which SQL reads as columns."""
    if isinstance(v, float) and not math.isfinite(v):
        raise QueryError(f"{d}: a number must be finite, not {v!r}")
    if isinstance(v, int) and not isinstance(v, bool) and abs(v) >= 10 ** 38:     # DECIMAL(38)'s, the widest exact number of the databases
        raise QueryError(f"{d}: a whole number has at most 38 digits, not some {int(v.bit_length() * 0.30103) + 1:,}")


def _short(v: Any) -> str:
    """A value as an error quotes it: its repr, the middle of a long one left out."""
    try:
        text = repr(v)
    except ValueError:                  # an int of more than 4 300 digits has no repr (sys.set_int_max_str_digits)
        return f"a number of {v.bit_length():,} bits"
    return text if len(text) <= 200 else f"{text[:100]}...{text[-20:]} ({len(text):,} characters)"


def _number(d: str, v: Any) -> None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise QueryError(f"{d}: a measure's value is compared with a number, not {_short(v)}")
    _finite(d, v)


def _step_or_day(d: str, v: Any) -> None:
    """A value `having` compares a payback with: a number (a step of life or of an axis, along which it went) or a date
    (YYYY-MM-DD, along a date or a cohort): which one the breakdown says (calcs._payback_having)."""
    if isinstance(v, str) and ISO_DAY.fullmatch(v):
        try:
            dt.date.fromisoformat(v)
            return
        except ValueError:
            pass
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise QueryError(f"{d}: a payback is compared with a number (a step of life: 6, the sixth month of life) or a date "
                         f"(YYYY-MM-DD: the first day of a month along months or cohorts), not {_short(v)}")
    _finite(d, v)


def _as_days(a: Allowed) -> Allowed:
    """The texts of a condition on a payback as dates (_step_or_day has checked them), numbers as they are."""
    def day(v: Any) -> Any:
        return dt.date.fromisoformat(v) if isinstance(v, str) else v

    def days(vs: tuple[Any, ...] | None) -> tuple[Any, ...] | None:
        return None if vs is None else tuple(day(v) for v in vs)
    between = None if a.between is None else (day(a.between[0]), day(a.between[1]))
    return replace(a, one_of=days(a.one_of), none_of=days(a.none_of), between=between, above=day(a.above), below=day(a.below))


def _lit(v: Any) -> str:
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        _finite("a value", v)
        return repr(v)
    if isinstance(v, dt.date):
        return f"DATE '{v.isoformat()}'"
    if isinstance(v, str):
        _text("a value", v)
        return "'" + v.replace("'", "''") + "'"
    raise QueryError(f"unsupported filter value {v!r}")


def _lit_t(v: Any) -> exp.Expr:
    """_lit's value as a literal node (sqltree.lit), checked as _lit checks it."""
    if isinstance(v, bool | dt.date):
        return t.lit(v)
    if isinstance(v, (int, float)):
        _finite("a value", v)
        return t.lit(v)
    if isinstance(v, str):
        _text("a value", v)
        return t.lit(v)
    raise QueryError(f"unsupported filter value {v!r}")
