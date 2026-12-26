"""Controls: requests of the model checked against queries written by hand on the raw tables, or against rows known
from elsewhere (`expect`).

A control is the engine's answer and a hand-written query side by side, in the model (`controls:`). Reconciling runs
both on the same database and compares the rows by the breakdown: the same keys, and in each row the same values
(numbers within a relative tolerance, an empty value only where the other is empty too). Notes of the engine are
reported next to the result, not counted as a difference.

The hand-written query may also run on a reference database (DuckDB, the SQL it is written in) while the engine's
statement runs on others holding the same tables (PostgreSQL, ClickHouse): a query written once checks the engine on
every database, and runs once for all of them (`outcomes`).
"""
from __future__ import annotations

import datetime as dt
import math
import re
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .golden import Variant
from .model import Control

SHOWN = 10          # differences listed per control
COMMA = re.compile(r",(?![^(]*\))")      # a comma between names, not one inside "last(1, month)"


def chosen(name: str, only: str | Sequence[str] | None) -> bool:
    """Whether a control (a check, a saved request) is asked for: `only` is a text or several, and the name contains one."""
    return only is None or any(t in name for t in ([only] if isinstance(only, str) else only))


def texts(values: Sequence[str] | None) -> list[str] | None:
    """The texts of `--only` given once or several times, each a list separated by commas (not those inside brackets)."""
    out = [t.strip() for v in values or () for t in COMMA.split(v) if t.strip()]
    return out or None


@dataclass(frozen=True, slots=True)
class Outcome:
    name: str
    rows: int                           # rows of the hand-written query
    problems: tuple[str, ...]
    notes: tuple[str, ...]
    engine_seconds: float
    control_seconds: float
    explained: tuple[str, ...] = ()     # a golden number missed: the variants of the measure that meet it (golden.py)

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass(frozen=True, slots=True)
class Reconciliation:
    outcomes: tuple[Outcome, ...]
    kind: str = "controls"              # or "invariants": two requests of the engine instead of the engine and SQL by hand

    @property
    def ok(self) -> bool:
        return all(o.ok for o in self.outcomes)

    def __str__(self) -> str:
        if not self.outcomes:
            return "the model has no controls" if self.kind == "controls" else "nothing to check"
        width = max(len(o.name) for o in self.outcomes)
        return "\n".join(line for o in self.outcomes for line in lines(o, width, self.kind))


def lines(o: Outcome, width: int, kind: str = "controls", where: str = "") -> list[str]:
    """An outcome as printed: its verdict, name, rows and times, then its problems and notes; `where` names the
    database the engine ran on, when there are several."""
    seconds = (f"engine {o.engine_seconds:.2f} s  by hand {o.control_seconds:.2f} s" if kind == "controls"
               else f"{o.engine_seconds + o.control_seconds:.2f} s")
    out = [f"{'ok' if o.ok else 'DIFFERS':<8}{where}{o.name:<{width}}  {o.rows:>6} rows  {seconds}"]
    out += [f"    {p}" for p in o.problems[:SHOWN]]
    out += [f"    ... and {len(o.problems) - SHOWN} more"] if len(o.problems) > SHOWN else []
    out += [f"    {e}" for e in o.explained]
    return out + [f"    note: {n}" for n in o.notes]


@dataclass(frozen=True, slots=True)
class Target:
    """A database the engine's statements run on: its name, the engine's compile for it, and a way to run a statement there."""
    name: str
    compile_: Callable[[dict[str, Any]], Any]
    rows: Callable[[str], Sequence[Any]]


Variants = Callable[[dict[str, Any]], list[Variant]]


def reconcile(controls: list[Control], compile_: Callable[[dict[str, Any]], Any], rows: Callable[[str], Sequence[Any]],
              control_sql: Callable[[Control], str], reference: Callable[[str], Sequence[Any]] | None = None,
              variants: Variants | None = None) -> Reconciliation:
    """`compile_` turns a request into a Compiled statement, `rows` runs a statement of this database, `control_sql` is
    a control's query ready for the database it runs on: this one, or `reference` when given. `variants`: a request's
    variants of its measure (golden.variants), asked when the expected rows of a control (`expect`) are missed."""
    return Reconciliation(tuple(o for _, o in outcomes(controls, [Target("", compile_, rows)], reference or rows, control_sql, variants)))


def outcomes(controls: list[Control], targets: Sequence[Target], reference: Callable[[str], Sequence[Any]],
             control_sql: Callable[[Control], str], variants: Variants | None = None) -> Iterator[tuple[str, Outcome]]:
    """(target's name, outcome) of every control on every target, as each is known: a control's query (`control_sql`,
    ready for the reference database) runs once, on `reference`, and its rows are compared with the engine's on each target."""
    for c in controls:
        want, control_s, control_err = ([tuple(r) for r in c.expect], 0.0, None) if c.expect is not None else _timed(reference, control_sql(c))
        for t in targets:
            yield t.name, _outcome(c, t, want, control_s, control_err, variants)


def _outcome(c: Control, t: Target, want: list[tuple[Any, ...]] | None, control_s: float, control_err: str | None,
             variants: Variants | None = None) -> Outcome:
    compiled = t.compile_(c.request)
    got, engine_s, err = _timed(t.rows, compiled.sql)
    problems = [f"the engine's query failed: {err}"] if err else []
    problems += [f"the hand-written query failed: {control_err}"] if control_err else []
    explained: tuple[str, ...] = ()
    if not problems and got is not None and want is not None:
        problems = compare(got, want, _keys(c, compiled), len(compiled.columns), c.tolerance)
        if problems and c.expect is not None:
            explained = (*([f"source: {c.source}"] if c.source else []), *(_explain(c, t, want, variants(c.request)) if variants else ()))
    return Outcome(c.name, len(want or []), tuple(problems), tuple(compiled.notes), engine_s, control_s, explained)


def _keys(c: Control, compiled: Any) -> list[int]:
    """The columns rows are matched by: the `by` columns and the flags of the total rows."""
    n = len(compiled.columns)
    return [*range(len(c.request.get("by") or [])), *range(n - len(compiled.flags), n)]


def _explain(c: Control, t: Target, want: list[tuple[Any, ...]], found: list[Variant]) -> tuple[str, ...]:
    """The variants of the control's measure whose rows meet the expected ones; else the nearest, for one number."""
    if not found:
        return ()
    met, near = [], []
    for v in found:
        try:
            compiled = t.compile_({**c.request, "measures": [v.reference]})
        except Exception:  # noqa: BLE001, S112 — a variant the model cannot ask explains nothing
            continue
        got, _, err = _timed(t.rows, compiled.sql)
        if err is not None or got is None:
            continue
        if not compare(got, want, _keys(c, compiled), len(compiled.columns), c.tolerance):
            met.append(f"met by {v.reference}: {v.words}")
        elif len(got) == len(want) == 1 and len(got[0]) == len(want[0]) == 1 and _number(got[0][0]) and _number(want[0][0]) and want[0][0]:
            near.append((abs(_plain(got[0][0]) - _plain(want[0][0])) / abs(_plain(want[0][0])), v))
    if met:
        return tuple(met)
    tried = f"no variant of {c.request['measures'][0]} meets it ({len(found)} tried: each modifier left out or added, each measure of its fact and aggregation)"
    if near:
        off, v = min(near, key=lambda x: x[0])
        return (f"{tried}; nearest: {v.reference}, {off:.2%} off ({v.words})",)
    return (tried,)


def _number(v: Any) -> bool:
    return isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)


def _timed(rows: Callable[[str], Sequence[Any]], sql: str) -> tuple[list[tuple[Any, ...]] | None, float, str | None]:
    t = time.perf_counter()
    try:
        got = [tuple(r) for r in rows(sql)]
    except Exception as e:  # noqa: BLE001 — whatever the database says is the answer
        return None, time.perf_counter() - t, (str(e).strip().splitlines() or [type(e).__name__])[0]
    return got, time.perf_counter() - t, None


def compare(got: list[tuple[Any, ...]], want: list[tuple[Any, ...]], keys: list[int], columns: int, tolerance: float) -> list[str]:
    """Differences between the engine's rows and the hand-written ones, matched by their values at `keys`."""
    if any(len(r) != columns for r in want):
        return [(f"the hand-written query has {len(next(r for r in want if len(r) != columns))} columns, the request {columns}: the `by` columns, the measures "
                f"in the order of the request, then the flags of the total rows if the request has totals or subtotals")]
    g, w = _keyed(got, keys), _keyed(want, keys)
    if g is None or w is None:
        return [f"two rows of the {'engine' if g is None else 'hand-written query'} have the same key: compare needs one row per key"]
    problems = [f"missing row {_show(k)}: by hand {_show(w[k])}" for k in w if k not in g]
    problems += [f"extra row {_show(k)}: engine {_show(g[k])}" for k in g if k not in w]
    for k in w:
        if k in g and not all(_same(a, b, tolerance) for a, b in zip(g[k], w[k])):
            problems.append(f"row {_show(k)}: engine {_show(g[k])}, by hand {_show(w[k])}")
    return problems


def _plain(v: Any) -> Any:
    return float(v) if isinstance(v, Decimal) else v


def _keyed(rows: list[tuple[Any, ...]], keys: list[int]) -> dict[tuple[Any, ...], tuple[Any, ...]] | None:
    out: dict[tuple[Any, ...], tuple[Any, ...]] = {}
    for r in rows:
        r = tuple(_plain(v) for v in r)
        k = tuple(r[j] for j in keys)            # True == 1: a totals flag matches whether it comes as a boolean or a number
        if k in out:
            return None
        out[k] = tuple(v for j, v in enumerate(r) if j not in keys)
    return out


def _same(a: Any, b: Any, tolerance: float) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) == bool(b) and isinstance(a, (bool, int)) and isinstance(b, (bool, int))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=tolerance, abs_tol=1e-9)
    if isinstance(a, dt.datetime) != isinstance(b, dt.datetime):     # a date and a timestamp are different answers
        return False
    return bool(a == b)


def _show(values: tuple[Any, ...]) -> str:
    return "(" + ", ".join("NULL" if v is None else str(v) for v in values) + ")"
