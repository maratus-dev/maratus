"""What the MCP server says of a period that is not over: the row of the month as_of lies in, or a `period` that is such a month so far.

The answer is right (it counts the days there are), and a real model handed the half month in beside a whole one. Amplitude and Mixpanel draw such an interval
dashed; an assistant sees rows alone. The engine's own answers do not have the note: a chart or a report over them says what it shows."""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .dates import _next_start, _start
from .model import Model, Unit

CODE = "PERIOD_NOT_OVER"
COMPARED = re.compile(r"@(?:shift|delta|relative_change)\(")
WHOLE: tuple[Unit, ...] = ("month", "quarter", "year")        # what a `period` from its first day to as_of is taken for, the shortest first


def period_not_over(model: Model, request: Mapping[str, Any], out: Mapping[str, Any]) -> dict[str, str] | None:
    """The note of an answer (as the server sends it) with a row, or a period, cut by as_of; None when every period in it is whole."""
    dates = out["dates"]
    as_of = dt.date.fromisoformat(dates["as_of"])
    first, last = (dt.date.fromisoformat(d) for d in dates["period"]) if dates.get("period") else (None, as_of)
    if last < as_of or any(isinstance(m, str) and COMPARED.search(m) for m in request.get("measures", ())):
        return None                    # the days were cut by who asked; or set against the same days before already
    cal = model.calendar
    for k, column in enumerate(out["columns"]):
        unit = cal.unit(column["name"]) if column["role"] == "key" and column["name"] not in model.dimensions else None
        if unit is None or unit == "day":
            continue
        start = _start(unit, as_of, cal)
        if any(str(row[k])[:10] == start.isoformat() for row in out["rows"]):
            return _note(model, request, unit, max(start, first or start), as_of, _next_start(as_of, unit, cal), f"the row {start} of {column['name']}")
        return None
    if first is not None and (unit := next((u for u in WHOLE if _start(u, as_of, cal) == first), None)):
        return _note(model, request, unit, first, as_of, _next_start(as_of, unit, cal), "`period`")
    return None


def _note(model: Model, request: Mapping[str, Any], unit: Unit, first: dt.date, as_of: dt.date, after: dt.date, what: str) -> dict[str, str] | None:
    held, whole = (as_of - first).days + 1, (after - _start(unit, as_of, model.calendar)).days
    if held >= whole:
        return None
    of = _measure(model, request.get("measures", ()))
    return {"code": CODE, "text": f"not over: {what} holds {held} of the {whole} days of its {unit}, up to as_of ({as_of}): never set a sum or a count of it against a whole {unit}. "
                                  f"The same days of the {unit} before: {of}@shift(-1, {unit}); the change from them: {of}@relative_change(-1, {unit})"}


def _measure(model: Model, asked: Sequence[Any]) -> str:
    return next((m.split("@")[0] for m in asked if isinstance(m, str) and m.split("@")[0] in model.measures), "revenue")
