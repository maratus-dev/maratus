"""The invariants as contracts: run one at a time (within the time budget), and when one fails, the contracts of the
data that explain it: a breakdown whose groups add up to more than the whole is a repeated key on the way from the
measure's fact to the dimension's table, counted cell by cell; anything else no contract of the data explains."""
from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from functools import partial
from typing import Any

from ..compiler import compile_query
from ..invariants import checks
from ..model import Model
from ..reconcile import Outcome
from ..request import parse, values_only
from .data import fanout, key_name, repeats
from .report import Cell, Contract, Planned, Status
from .source import Run

BY = ("total = groups by ", "share of all = 1 by ")       # the invariants of a breakdown a repeated key on the way breaks
FAILED = ("the request failed", "cannot ask", "the formulas could not be computed")    # an invariant that could not be asked


def invariant_checks(run: Run, results: list[Contract], sample: int | None) -> list[Planned]:
    """Every invariant of the model, as `invariants` asks it, over the days checked. `results`: the contracts run so far
    (the keys run first), read when an invariant fails."""
    s = run.src
    found = checks(s.model, lambda q: s.answer(values_only(parse(s.model, q))), s.run, s.dialect.finish, run.bound.request(),
                   lambda model, q: compile_query(model, values_only(parse(model, q)), s.tables, s.dialect), sorted(run.measures) if run.measures is not None else None, sample)
    return [Planned((name,), "invariant", partial(_invariant, run, name, check, results)) for name, check in found]


def _invariant(run: Run, name: str, check: Callable[[], Outcome | None], results: list[Contract]) -> list[Contract]:
    start = time.perf_counter()
    o = check()
    if o is None:                       # nothing to compare (no measure takes the modifier): no contract
        return []
    status: Status = "pass" if o.ok else "error" if all(p.startswith(FAILED) for p in o.problems) else "fail"
    cells: tuple[Cell, ...] = ()
    diagnosis: tuple[str, ...] = ()
    if status == "fail":
        cells, diagnosis = _diagnose(run, name, o, results)
    return [Contract(name, "invariant", status, time.perf_counter() - start, {"rows": o.rows}, cells, (), diagnosis, o.problems, o.notes)]


def _diagnose(run: Run, name: str, o: Outcome, results: list[Contract]) -> tuple[tuple[Cell, ...], tuple[str, ...]]:
    """The cells and the causes of a failed invariant, when a contract of the data explains it."""
    m = run.src.model
    status = {c.name: c.status for c in results if c.kind == "key"}

    def broken(table: str, contract: str | None) -> bool:     # a key contract not run yet (`only`) is asked now
        return contract is not None and (status[contract] == "fail" if contract in status else repeats(run, table))
    by = next((name.removeprefix(p) for p in BY if name.startswith(p)), None)
    dim = m.dimensions.get(by) if by else None
    cells: list[Cell] = []
    said: list[str] = []
    if by and dim is not None and not dim.measure and not dim.state and not dim.of_facts:
        for x in _measures(m, o.problems):
            f = m.facts[str(m.measures[x].fact)]
            hops = m.route(f, dim.table) or ()
            for i, h in enumerate(hops):
                contract = key_name(m, h.to)
                if not broken(h.to, contract):
                    continue
                found = fanout(run, f, hops[:i + 1], by, [x])
                cells += found.cells
                extra = found.extra.get(x, 0.0)
                whole = run.src.ask({"measures": [x], **run.bound.request(), "min_group": False})
                diff = found.groups.get(x, 0.0) - _num(whole[0][0] if whole else None)
                share = "the whole difference" if _close(extra, diff) else f"{_fmt(extra)} of the difference of {_fmt(diff)}"
                said.append(f"{x} by {by}: the groups add up to {_fmt(diff)} more than the whole; the rows of {f.name} through a repeated key of "
                            f"{h.to} (contract '{contract}') count {_fmt(extra)} more than once: {share}")
    if not said:
        said.append(f"no contract of the data explains it: the engine's two answers disagree; ask them (`invariants --only \"{name}\"`) and report "
                    f"them as an engine bug")
    return tuple(cells), tuple(said)


def _measures(m: Model, problems: Sequence[str]) -> list[str]:
    """The measures a check names in its problems ("revenue: the groups add up to ...")."""
    return list(dict.fromkeys(p.split(":")[0] for p in problems if p.split(":")[0] in m.measures))


def _num(v: Any) -> float:
    return 0.0 if v is None else float(v)


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-9 * max(abs(a), abs(b), 1.0)


def _fmt(v: float) -> str:
    return f"{v:.10g}"
