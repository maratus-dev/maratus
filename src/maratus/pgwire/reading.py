"""What the translation of a SELECT shares: the error it raises, what it collects while it reads a SELECT, the columns of
the model's table, and the literals of conditions read as values of a dimension's type."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlglot import exp

from ..model import Calendar
from .messages import Notice
from .table import Column, Table

FIRST, LAST = dt.date(1900, 1, 1), dt.date(2299, 12, 31)   # an open side of a range of dates (ClickHouse's Date32 holds them)


class Refused(Exception):
    """A statement the endpoint does not answer: an error for the client, with its SQLSTATE."""

    def __init__(self, message: str, code: str = "0A000", hint: str = ""):
        super().__init__(message)
        self.notice = Notice(code, message, hint=hint)


@dataclass(slots=True)
class Build:
    """What a SELECT asks, collected while it is read."""
    table: Table
    calendar: Calendar
    measures: list[str] = field(default_factory=list)
    formulas: dict[str, str] = field(default_factory=dict)
    keys: list[str] = field(default_factory=list)
    spans: dict[str, tuple[dt.date, dt.date]] = field(default_factory=dict)
    empty: bool = False

    def measure(self, ref: str) -> str:
        if ref not in self.measures:
            self.measures.append(ref)
        return ref


def column(x: exp.Expr, b: Build) -> Column | None:
    return b.table.column(x.name) if isinstance(x, exp.Column) else None


def value(x: exp.Expr | None) -> Any:
    """A literal's value: a text, a number, a boolean, NULL; a date or a timestamp from a cast of a text."""
    match x:
        case exp.Paren():
            return value(x.this)
        case exp.Literal() if x.is_string:
            return str(x.this)
        case exp.Literal():
            s = str(x.this)
            return int(s) if re.fullmatch(r"-?\d+", s) else float(s)
        case exp.Boolean():
            return bool(x.this)
        case exp.Null():
            return None
        case exp.Neg():
            v = value(x.this)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return -v
        case exp.Cast():
            v = value(x.this)
            to = x.to.this.name if isinstance(x.to, exp.DataType) else ""
            if v is None or to not in ("DATE", "TIMESTAMP", "TIMESTAMPTZ", "TEXT", "VARCHAR", "INT", "BIGINT", "SMALLINT", "DOUBLE", "FLOAT",
                                       "DECIMAL", "BOOLEAN", "CHAR"):
                return v
            return cast_value(v, to)
    raise Refused(f"{x.sql(dialect='postgres') if x is not None else 'nothing'}: a value of a condition is a literal (a text, a number, a date)")


def cast_value(v: Any, to: str) -> Any:
    try:
        match to:
            case "DATE":
                return dt.date.fromisoformat(str(v)[:10])
            case "TIMESTAMP" | "TIMESTAMPTZ":
                return v if isinstance(v, dt.datetime) else dt.datetime.fromisoformat(str(v))
            case "INT" | "BIGINT" | "SMALLINT":
                return int(v)
            case "DOUBLE" | "FLOAT" | "DECIMAL":
                return float(v)
            case "BOOLEAN":
                return str(v).lower() in ("t", "true", "1", "yes", "on") if isinstance(v, str) else bool(v)
            case _:
                return str(v)
    except ValueError as e:
        raise Refused(f"{v!r} is not a {to.lower()}", "22007" if to in ("DATE", "TIMESTAMP", "TIMESTAMPTZ") else "22P02") from e


def as_date(v: Any) -> dt.date | dt.datetime:
    if isinstance(v, (dt.date, dt.datetime)):
        return v
    try:
        s = str(v)
        return dt.datetime.fromisoformat(s) if len(s) > 10 else dt.date.fromisoformat(s)
    except ValueError as e:
        raise Refused(f"{v!r} is not a date", "22007") from e


def day_of(v: dt.date | dt.datetime) -> dt.date:
    return v.date() if isinstance(v, dt.datetime) else v


def coerce(c: Column, v: Any) -> Any:
    """A value as the dimension's type: a date for a date, a number for a number; Decimal as a float."""
    if v is None:
        return None
    try:
        match c.type.name:
            case "date":
                d = as_date(v)
                if isinstance(d, dt.datetime) and d.time() != dt.time():
                    raise Refused(f'"{c.name}" is a date: compare it with a date, not {v!r}', "22007")
                return day_of(d)
            case "timestamp" | "timestamptz":
                return v.isoformat(sep=" ") if isinstance(v, dt.datetime) else str(v)
            case "int2" | "int4" | "int8":
                return int(v) if not isinstance(v, bool) else v
            case "float4" | "float8" | "numeric":
                return float(v) if not isinstance(v, bool) else v
            case "bool":
                return v if isinstance(v, bool) else str(v).lower() in ("t", "true", "1", "yes", "on")
            case _:
                return v if isinstance(v, str) else str(v)
    except (TypeError, ValueError) as e:
        raise Refused(f'"{c.name}" is a {c.type.shown}: {v!r} is not one', "22P02") from e


def whole(x: exp.Expr | None, what: str) -> int:
    v = value(x)
    if isinstance(v, Decimal):
        v = int(v)
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        raise Refused(f"{what} takes a whole number from 0", "22023")
    return v
