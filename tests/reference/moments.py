"""A fact's `date`, `dates` and `time` written as SQL (SEMANTICS section 1): the value of the SQL on each row of the table, kept
beside the row's columns under the text itself, so that whatever reads the row's date reads it as it reads a column."""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Iterable
from typing import Any

from maratus.model import Fact

NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def own_columns(row: dict) -> list[str]:
    """The columns of the table itself in one of its rows, one with a space in its name too (without __rid and the values of SQL, kept under their text)."""
    return [c for c in row if c != "__rid" and re.fullmatch(r"\w[\w ]*", c)]


def add_moments(rows: list[dict], facts: Iterable[Fact], column: Callable[[str, str], dict[int, Any]]) -> None:
    """`facts`: those whose rows these are; `column(alias, sql)`: rowid -> the value of the SQL on the row."""
    for alias, text in dict.fromkeys((f.table, x) for f in facts for x in (f.date, f.time) if x and not NAME.fullmatch(x)):
        values = column(alias, text)
        for r in rows:
            r[text] = values[r["__rid"]]


def of_row(alias: str, moment: str) -> str:
    """SQL of a moment in a statement that reads the table as `alias` alone."""
    return f"{alias}.{moment}" if NAME.fullmatch(moment) else f"({moment})"


def starts_on_days(f: Fact, table: Callable[[str], list[dict]]) -> bool:
    """Whether `from` is SQL that gives days without a time (SEMANTICS section 10): every value of it a DATE, or cut to a day
    or a longer period by date_trunc. A column alone is not SQL: what it holds is not said by the model."""
    if NAME.fullmatch(f.date):
        return False
    if re.match(r"date_trunc\(\s*'(day|week|month|quarter|year)'", f.date, re.IGNORECASE):
        return True
    values = [v for r in table(f.table) if (v := r[f.date]) is not None]
    return bool(values) and not any(isinstance(v, dt.datetime) for v in values)
