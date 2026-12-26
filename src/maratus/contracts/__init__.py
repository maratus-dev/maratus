"""Contracts of metrics on live data (docs/design/contracts.md): the model's assumptions about the data checked on the
data (a key is unique, a reference finds its row, no row is dated in the future), the days a previous run reported
checked again, and the invariants; for each, a status, its numbers and its time, and for a failure the measures and
cells it changes, the rows behind them and a diagnosis. Run unattended by `engine.contracts` or the command
`contracts`, which an orchestrator calls on a schedule: the engine keeps no state, the caller keeps the report.
"""
from __future__ import annotations

import datetime as dt
import json
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..errors import QueryError, UnknownMeasure
from ..model.zones import today as today_in
from ..reconcile import chosen
from ..request import parse
from .data import future_checks, key_checks, reference_checks
from .loads import freshness_checks, volume_checks
from .meaning import invariant_checks
from .report import FORMAT, Cell, Contract, Contracts, Planned
from .reported import reported_checks
from .source import Bound, Run, Source

__all__ = ["Cell", "Contract", "Contracts", "Source", "run_contracts"]
ASKED = ("period", "as_of")         # the keys of the request: the days checked


Previous = dict[str, Any] | str | Path         # a report of a run, or the path of its JSON


def run_contracts(src: Source, request: dict[str, Any] | None = None, previous: Previous | Sequence[Previous] | None = None,
                  only: str | Sequence[str] | None = None, measures: Sequence[str] | None = None, sample: int | None = None,
                  budget: float | None = None, today: dt.date | None = None, shown: int = 10, engine: str = "",
                  now: dt.datetime | None = None) -> Contracts:
    """Every contract of the model on the source's database; see Engine.contracts."""
    started, clock = now or dt.datetime.now(dt.UTC), time.perf_counter()
    if started.tzinfo is None:
        raise QueryError("contracts: now is a moment with its zone (datetime.now(datetime.UTC))")
    model = src.model
    request = dict(request or {})
    if extra := sorted(set(request) - set(ASKED)):
        raise QueryError(f"contracts: the request takes {' and '.join(ASKED)} only (the days checked), not {', '.join(extra)}: a filter or a "
                         f"breakdown narrows an answer, not the data's contracts")
    if unknown := [x for x in measures or () if x not in model.measures]:
        raise UnknownMeasure(f"contracts: unknown measure {unknown[0]!r}")
    if isinstance(shown, bool) or not isinstance(shown, int) or shown < 1:
        raise QueryError("contracts: shown is a whole number of cells and rows, 1 or more")
    if budget is not None and (isinstance(budget, bool) or not isinstance(budget, int | float) or budget <= 0):
        raise QueryError("contracts: budget is a number of seconds, more than 0")
    if sample is not None and (isinstance(sample, bool) or not isinstance(sample, int) or sample < 1):
        raise QueryError("contracts: sample is a whole number of dimensions, 1 or more")
    q = parse(model, {"measures": [next(iter(model.measures))], **request})
    as_of = q.as_of or model.default_as_of()
    bound = Bound(q.period[0] if q.period else None, min(q.period[1], as_of) if q.period else as_of, as_of, q.period)
    reports, notes = _reports(previous, model.name)
    before = reports[-1] if reports else None
    run = Run(src, bound, frozenset(measures) if measures else None, shown, today or today_in(model.timezone), {}, started)
    results: list[Contract] = []
    saved: dict[str, Any] = {}
    plan = [*key_checks(run), *reference_checks(run), *future_checks(run), *freshness_checks(run), *reported_checks(run, before, saved, results),
            *volume_checks(run, reports, saved), *invariant_checks(run, results, sample)]
    spent = False
    for p in plan:
        names = [n for n in p.names if chosen(n, only)]
        if not names:
            continue
        if budget is not None and time.perf_counter() - clock > budget:
            spent = True
            results += [Contract(n, p.kind, "skipped", notes=(f"the time budget of {budget:g} s was spent before it started",)) for n in names]
            continue
        results += [c for c in _safely(p) if c.name in names]
    notes.insert(0, f"the rows dated {bound.first} to {bound.last} only (period); a table something joins to is read whole" if bound.first
                 else f"every row dated up to as_of ({bound.last})")
    notes += [f'"total = groups" by {sample} of the model\'s dimensions (sample)'] if sample else []
    notes += [f"the time budget of {budget:g} s was spent: the contracts after it were skipped"] if spent else []
    return Contracts(model.name, src.dialect.name, engine, started, time.perf_counter() - clock, run.today, as_of, q.period, tuple(results), saved, tuple(notes))


def _safely(p: Planned) -> list[Contract]:
    """The contracts a plan runs; a request refused or a statement that fails is an error of each of them."""
    start = time.perf_counter()
    try:
        return p.run()
    except QueryError as e:
        problem = f"cannot ask: {e}"
    except Exception as e:  # noqa: BLE001 — whatever the database says is the answer
        problem = f"a statement failed: {(str(e).strip().splitlines() or [type(e).__name__])[0]}"
    return [Contract(n, p.kind, "error", time.perf_counter() - start, problems=(problem,)) for n in p.names]


def _reports(previous: Previous | Sequence[Previous] | None, model: str) -> tuple[list[dict[str, Any]], list[str]]:
    """The previous runs' reports, the oldest first (by as_of, then the start): the newest one's reported days are
    compared, and all of them are the history the volumes are learnt from; with a note for each left out."""
    if previous is None:
        return [], ["no previous report: the reported days are not compared; this run's numbers are in `reported` for the next run"]
    given = [previous] if isinstance(previous, dict | str | Path) else list(previous)
    out: list[dict[str, Any]] = []
    notes: list[str] = []
    for p in given:
        r, why = _previous(p, model)
        out += [r] if r is not None else []
        notes += why
    out.sort(key=lambda r: (str(r.get("as_of")), str(r.get("started"))))
    if len(given) > 1 and len(out) > 1:
        notes.append(f"{len(out)} previous reports: the reported days are compared with the newest (as of {out[-1].get('as_of')}), "
                     f"the volumes learnt from all of them")
    return out, notes


def _previous(previous: Previous, model: str) -> tuple[dict[str, Any] | None, list[str]]:
    """A previous run's report, or None with a note saying why it is left out."""
    if isinstance(previous, str | Path):
        path = Path(previous)
        if not path.exists():
            return None, [f"no previous report at {path} (a first run): the reported days are not compared"]
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise QueryError(f"contracts: the previous report {path} is not JSON: {e}") from e
    if not isinstance(previous, dict) or previous.get("format") != FORMAT:
        return None, [f"the previous report is not a report of format {FORMAT}: the reported days are not compared"]
    if previous.get("model") != model:
        return None, [f"the previous report is of the model {previous.get('model')!r}, not {model!r}: the reported days are not compared"]
    return previous, []
