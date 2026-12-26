"""Whether the model's SQL of a moment is a day without a time, by its form: the types of the columns are not known when a
model is loaded."""
from __future__ import annotations

from functools import lru_cache

from sqlglot import exp

from ..expressions import parsed

TRUNCATED = ("day", "week", "month", "quarter", "year")


def dated(sql: str) -> bool:
    """Whether the model's SQL is a date, by its form (the model's SQL is DuckDB's, where only a date takes a number of
    days: `day + 7`): a cast to DATE or a date literal, a last_day, or one of these or a column plus or minus a whole number. A
    bare column may be a timestamp: not known without the table."""
    def date(node: exp.Expr, column: bool) -> bool:
        match node:
            case exp.Cast() if node.to.this == exp.DataType.Type.DATE:
                return True
            case exp.LastDay():
                return True
            case exp.Paren():
                return date(node.this, column)
            case exp.Column():
                return column
            case exp.Add():
                return _days(node.expression) and date(node.this, True) or _days(node.this) and date(node.expression, True)
            case exp.Sub():
                return _days(node.expression) and date(node.this, True)
            case _:
                return False
    try:
        return date(parsed(sql), False)
    except Exception:          # noqa: BLE001 — a form not understood is not known to be a date
        return False


def _days(node: exp.Expr) -> bool:
    """A whole number (of days, added to a date)."""
    return isinstance(node, exp.Literal) and not node.is_string and node.this.isdigit()


@lru_cache(maxsize=4096)
def a_day(sql: str) -> bool:
    """Whether the model's SQL gives moments at midnight only: a date by its form (`dated`), a moment cut to its day or to
    a longer period (a timestamp in DuckDB), the first of several of these that is there."""
    def day(node: exp.Expr) -> bool:
        match node:
            case exp.Paren():
                return day(node.this)
            case exp.DateTrunc() | exp.TimestampTrunc():
                return node.text("unit").lower() in TRUNCATED
            case exp.Coalesce():
                return all(day(x) for x in (node.this, *node.expressions))
            case exp.Date() | exp.TsOrDsToDate() | exp.DateFromParts():
                return True
            case _:
                return dated(node.sql(dialect="duckdb"))
    try:
        return day(parsed(sql))
    except Exception:          # noqa: BLE001 — a form not understood is not known to be a day
        return False
