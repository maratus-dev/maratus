"""The report of a run of contracts: each contract's status, its numbers, the cells and rows behind a failure and the
diagnosis; printed as text, and as JSON for the next run and for whatever runs the contracts (cron, Dagster, Airflow)."""
from __future__ import annotations

import datetime as dt
import json
import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

Status = Literal["pass", "warn", "fail", "error", "skipped"]
Kind = Literal["key", "references", "future", "freshness", "reported", "volume", "invariant"]
FORMAT = 1                     # the version of the JSON report; a previous report of another one is not compared
WORST: tuple[Status, ...] = ("fail", "error", "warn", "pass", "skipped")     # the report's status: the first one any contract has
FAILING: tuple[Status, ...] = ("fail", "error")                             # exit code 1
SHOWN_LINES = 10               # cells, rows and diagnoses printed per contract (the JSON holds all it has)


@dataclass(frozen=True, slots=True)
class Cell:
    """A cell of a measure's answer a cause changes: its value now, the part of it due to the cause, and the value it
    would have without the cause (or had at the last run) where one is defined."""
    measure: str
    keys: dict[str, Any]                         # the keys of `by` that pick the cell: {"day": 2026-03-02}, {"channel": "paid"}
    value: Any                                   # the measure's value in the cell now
    part: Any                                    # the part due to the cause (counted twice, in the empty group, changed since)
    cause: str                                   # what the part is, in words: "counted again", "in the empty group"
    expected: Any = None                         # without the cause, or at the last run; None where none is defined
    rows: int | None = None                      # rows of the fact behind the part (copies beyond the first, rows more than then)
    behind: tuple[dict[str, Any], ...] = ()      # the first rows behind the cell, as engine.rows gives them


@dataclass(frozen=True, slots=True)
class Contract:
    name: str
    kind: Kind
    status: Status
    seconds: float = 0.0
    numbers: dict[str, Any] = field(default_factory=dict)
    cells: tuple[Cell, ...] = ()
    rows: tuple[dict[str, Any], ...] = ()        # the rows behind a failure: keys repeated, values without a row, days in the future
    diagnosis: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()               # an invariant's differences, a statement's error
    notes: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.status not in FAILING


@dataclass(frozen=True, slots=True)
class Planned:
    """Contracts not run yet: their names (known before they run, for `only` and the time budget), and what runs them
    (one statement may check several: every reference of a fact)."""
    names: tuple[str, ...]
    kind: Kind
    run: Callable[[], list[Contract]]


@dataclass(frozen=True, slots=True)
class Contracts:
    """A run of the contracts: what `engine.contracts` returns and the command prints (text) and writes (JSON)."""
    model: str
    database: str
    engine: str
    started: dt.datetime
    seconds: float
    today: dt.date
    as_of: dt.date
    period: tuple[dt.date, dt.date] | None
    results: tuple[Contract, ...]
    reported: dict[str, Any]                     # what the next run compares its reported days with
    notes: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.results)

    @property
    def status(self) -> Status:
        found = {c.status for c in self.results}
        return next((s for s in WORST if s in found), "pass")

    def to_dict(self) -> dict[str, Any]:
        counts = Counter(c.status for c in self.results)
        return {"format": FORMAT, "model": self.model, "database": self.database, "engine": self.engine,
                "started": self.started.isoformat(), "seconds": round(self.seconds, 3), "today": self.today.isoformat(),
                "as_of": self.as_of.isoformat(), "period": [d.isoformat() for d in self.period] if self.period else None,
                "status": self.status, "counts": {s: counts[s] for s in reversed(WORST) if counts[s]}, "notes": list(self.notes),
                "contracts": [_contract(c) for c in self.results], "reported": self.reported}

    def json(self, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent, allow_nan=False)

    def __str__(self) -> str:
        if not self.results:
            return "no contract to check"
        width = max(len(c.name) for c in self.results)
        out = [line for c in self.results for line in _lines(c, width)]
        counts = Counter(c.status for c in self.results)
        out.append(f"{self.status}: " + ", ".join(f"{counts[s]} {s}" for s in reversed(WORST) if counts[s]) + f" in {self.seconds:.2f} s")
        return "\n".join([*out, *(f"note: {n}" for n in self.notes)])


def plain(v: Any) -> Any:
    """A value as JSON holds it: a date as ISO text, a Decimal as a float, an infinite or undefined float as text."""
    if isinstance(v, dt.datetime | dt.date):
        return v.isoformat()
    if isinstance(v, Decimal):
        v = float(v)
    if isinstance(v, float) and not math.isfinite(v):
        return str(v)
    if isinstance(v, dict):
        return {str(k): plain(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [plain(x) for x in v]
    return v


def _contract(c: Contract) -> dict[str, Any]:
    return {"name": c.name, "kind": c.kind, "status": c.status, "seconds": round(c.seconds, 3), "numbers": plain(c.numbers),
            "cells": [{"measure": x.measure, "keys": plain(x.keys), "value": plain(x.value), "part": plain(x.part), "cause": x.cause, "expected": plain(x.expected),
                       "rows": x.rows, "behind": plain(list(x.behind))} for x in c.cells],
            "rows": plain(list(c.rows)), "diagnosis": list(c.diagnosis), "problems": list(c.problems), "notes": list(c.notes)}


def _lines(c: Contract, width: int) -> list[str]:
    numbers = ", ".join(f"{k} {_show(v)}" for k, v in c.numbers.items())
    out = [f"{c.status:<8}{c.name:<{width}}  {c.seconds:.2f} s" + (f"  {numbers}" if numbers else "")]
    out += [f"    {p}" for p in c.problems[:SHOWN_LINES]]
    out += [f"    ... and {len(c.problems) - SHOWN_LINES} more"] if len(c.problems) > SHOWN_LINES else []
    out += [f"    diagnosis: {d}" for d in c.diagnosis[:SHOWN_LINES]]
    out += [f"    ... and {len(c.diagnosis) - SHOWN_LINES} more"] if len(c.diagnosis) > SHOWN_LINES else []
    out += [f"    cell {x.measure} ({_keys(x.keys)}): {_show(x.value)}, {_show(x.part)} of it {x.cause}"
            + (f" ({'then' if c.kind == 'reported' else 'without'}: {_show(x.expected)})" if x.expected is not None or c.kind == "reported" else "")
            for x in c.cells[:SHOWN_LINES]]
    out += [f"    ... and {len(c.cells) - SHOWN_LINES} more cells"] if len(c.cells) > SHOWN_LINES else []
    out += [f"    row {_keys(r)}" for r in c.rows[:SHOWN_LINES]]
    return out + [f"    note: {n}" for n in c.notes]


def _keys(keys: dict[str, Any]) -> str:
    return ", ".join(f"{k} {_show(v)}" for k, v in keys.items())


def _show(v: Any) -> str:
    if v is None:
        return "empty"
    if isinstance(v, float | Decimal):
        return f"{float(v):.10g}"
    if isinstance(v, int) and not isinstance(v, bool):
        return f"{v:,}"
    return str(plain(v))
