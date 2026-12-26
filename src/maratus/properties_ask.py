"""Asking the engine for the properties of a request (properties.py): a request's statement and rows, each asked once,
and the comparison of two values."""
from __future__ import annotations

import datetime as dt
import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .errors import QueryError
from .reconcile import Outcome, _timed
from .request import Compiled

TOLERANCE = 1e-7                    # sums of the same doubles in another order

Request = dict[str, Any]
Compile = Callable[[Request], Compiled]
Rows = Callable[[str], Sequence[Any]]
Row = tuple[Any, ...]
Keyed = dict[Row, dict[str, Any]]     # (keys of `by`, flags) -> measure -> value


@dataclass(frozen=True, slots=True)
class Asked:
    """A request's statement and rows; `error` when it was refused or failed."""
    compiled: Compiled | None
    rows: list[Row]
    seconds: float
    error: str | None = None
    refused: bool = False               # by the engine (a QueryError), not by the database

    def keyed(self) -> Keyed:
        c = self.compiled
        assert c is not None
        n, f = len(c.keys), len(c.flags)
        names = c.columns[n:len(c.columns) - f]
        return {(*(_plain(v) for v in r[:n]), *(bool(x) for x in r[len(r) - f:])): dict(zip(names, map(_plain, r[n:len(r) - f]))) for r in self.rows}


@dataclass(slots=True)
class _Ask:
    """Asks the engine, each request once."""
    compile_: Compile
    run: Rows
    seen: dict[str, Asked] = field(default_factory=dict)

    def __call__(self, request: Request) -> Asked:
        key = json.dumps(request, sort_keys=True, default=str)
        if key not in self.seen:
            self.seen[key] = self._ask(request)
        return self.seen[key]

    def _ask(self, request: Request) -> Asked:
        try:
            c = self.compile_(request)
        except QueryError as e:
            return Asked(None, [], 0.0, f"refused: {e}", refused=True)
        got, seconds, err = _timed(self.run, c.sql)
        return Asked(c, got or [], seconds, err and f"failed: {err}")

    @property
    def seconds(self) -> float:
        return sum(a.seconds for a in self.seen.values())


def _failed(a: Asked) -> Outcome:
    """A request made from the request failed on the database: a problem. Refused by the engine: a note, nothing compared
    (without a filter or a key of `by` a measure may need what they gave: a state that has no link to the filter is
    empty, and refused by a key it is not built for once the filter is gone)."""
    if a.refused:
        return Outcome("", 0, (), (f"not checked: a request made from it was {a.error}",), 0.0, 0.0)
    return Outcome("", 0, (f"a request made from it was {a.error}",), (), 0.0, 0.0)


def _plain(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    return v.date() if isinstance(v, dt.datetime) and v.time() == dt.time() else v


def _num(v: Any) -> float:
    return 0.0 if v is None else float(v)


def _close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=TOLERANCE, abs_tol=1e-9)


def _same(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return _close(float(a), float(b))
    return bool(a == b)


def _fmt(v: float) -> str:
    return f"{v:.10g}"


def _value(v: Any) -> str:
    return "empty" if v is None else _fmt(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)


def _show(k: Row) -> str:
    return "(" + ", ".join("NULL" if v is None else str(v) for v in k) + ")"
