"""Reported days unchanged: each fact's base measures by day, in the days checked, against the numbers a previous run's
report holds (the engine keeps none: the caller keeps the report and passes it in). A day once reported (up to that
run's as_of) that has changed since is late data, deleted rows or rows changed; the counts of the fact's rows then and
now tell which, and the first rows behind the changed cell are shown."""
from __future__ import annotations

import datetime as dt
import hashlib
import math
import time
from dataclasses import replace
from decimal import Decimal
from functools import partial
from typing import Any

from ..drill import compile_rows
from ..formula import reads_as_of
from ..model import Fact, Measure, Model
from .data import by_day, key_name
from .report import Cell, Contract, Planned, Status, plain
from .source import ROWS, Run, loaded_after, utc

TOLERANCE = 1e-9            # the same doubles added in another order differ in their last bits, never more
COUNTER = "__rows"          # the measure added to count a fact's rows by day
BEHIND = 5                  # rows shown behind a changed cell ...
BEHIND_CELLS = 3            # ... of the first so many changed cells


def compared(model: Model, m: Measure) -> bool:
    """A base measure whose value of a past day should not change: of a fact of dated rows (a state's end is filled in
    when it ends), not a funnel's step, not reading `{as_of}` (it moves with the run)."""
    return (m.base and m.funnel is None and m.on is None and not model.facts[str(m.fact)].interval
            and not reads_as_of(m.where) and not reads_as_of(m.expr))


def reported_checks(run: Run, previous: dict[str, Any] | None, saved: dict[str, Any], results: list[Contract]) -> list[Planned]:
    """`saved` gets each fact's numbers for the next run; `results`: the contracts run so far (the keys run first): a
    changed day with copies of a key says so."""
    m = run.src.model
    out = []
    for f in [f for f in m.facts.values() if not f.interval and f.date]:      # a fact without a date has no days to report
        ms = [x.name for x in m.measures.values() if x.fact == f.name and run.chosen(x.name) and compared(m, x)]
        if ms:
            name = f"reported days of {f.name} unchanged"
            out.append(Planned((name,), "reported", partial(_reported, run, f, ms, previous, saved, results, name)))
    return out


def fingerprint(model: Model, m: Measure) -> str:
    """What a measure's value of a day depends on in the model: two runs compare it only when these are the same."""
    f = model.facts[str(m.fact)]
    return hashlib.sha256(repr((m.fact, m.agg, m.expr, m.where, m.date, f.table, f.date, f.zoned, f.zone, *f.own)).encode()).hexdigest()[:16]


def _numbers(run: Run, f: Fact, ms: list[str]) -> dict[str, Any]:
    """The fact's rows and its measures by day, in the days checked: what the next run compares with."""
    m = run.src.model
    counter = Measure(COUNTER, fact=f.name, agg="count", date=m.measures[ms[0]].date)
    extended = replace(m, measures={**m.measures, COUNTER: counter})
    rows = run.src.ask({"measures": [*ms, COUNTER], "by": ["day"], **run.bound.request(), "fill": False, "min_group": False}, model=extended)
    days = {_iso(r[0]): {"rows": int(r[-1] or 0), **{x: plain(v) for x, v in zip(ms, r[1:-1])}} for r in rows if run.bound.holds(r[0])}
    return {"first": run.bound.first.isoformat() if run.bound.first else None, "last": run.bound.last.isoformat(), "as_of": run.bound.as_of.isoformat(),
            "fingerprints": {x: fingerprint(m, m.measures[x]) for x in ms}, "days": dict(sorted(days.items()))}


def _reported(run: Run, f: Fact, ms: list[str], previous: dict[str, Any] | None, saved: dict[str, Any], results: list[Contract],
              name: str) -> list[Contract]:
    start = time.perf_counter()
    now = _numbers(run, f, ms)
    saved[f.name] = now
    numbers: dict[str, Any] = {"days": len(now["days"]), "rows": sum(d["rows"] for d in now["days"].values())}
    if previous is None:
        return [Contract(name, "reported", "skipped", time.perf_counter() - start, numbers, notes=("no previous report to compare with",))]
    then = (previous.get("reported") or {}).get(f.name)
    if not isinstance(then, dict) or not isinstance(then.get("days"), dict):
        return [Contract(name, "reported", "pass", time.perf_counter() - start, numbers, notes=(f"{f.name} is not in the previous report",))]
    firsts = [d for d in (now["first"], then.get("first")) if d]
    lo, hi = max(firsts) if firsts else None, min(now["last"], str(then.get("last")))
    days = sorted(d for d in {*then["days"], *now["days"]} if (lo is None or d >= lo) and d <= hi)
    prints = then.get("fingerprints") or {}
    same = [x for x in ms if prints.get(x) == now["fingerprints"][x]]
    notes = [f"not compared, defined otherwise than at the last run: {', '.join(x for x in ms if x in prints and x not in same)}"] if set(prints) & set(ms) - set(same) else []
    notes += [f"not in the previous report: {', '.join(x for x in ms if x not in prints)}"] if any(x not in prints for x in ms) else []
    cells: list[Cell] = []
    diagnosis: list[str] = []
    rows_only = 0
    key = key_name(run.src.model, f.table)
    copied = {c.keys.get("day") for r in results if r.name == key and r.status == "fail" for c in r.cells}     # days with copies of a key
    changes = []
    for d in days:
        a, b = then["days"].get(d) or {"rows": 0}, now["days"].get(d) or {"rows": 0}
        more = int(b.get("rows") or 0) - int(a.get("rows") or 0)
        differ = [x for x in same if not _same(a.get(x), b.get(x))]
        if differ or more:
            changes.append((dt.date.fromisoformat(d), a, b, more, differ))
    since = utc(previous.get("started")) if f.loaded_at else None      # the rows loaded after the last run started: late
    late, late_parts, late_tables = _late(run, f, since, [d for d, *_ in changes]) if since and changes else ({}, {}, {})
    as_of = str(then.get("as_of") or previous.get("as_of"))
    for day, a, b, more, differ in changes:
        rows_only += not differ
        n = late.get(day, 0)
        cells += [Cell(x, {"day": day}, b.get(x), _minus(b.get(x), a.get(x)), "changed since the last run"
                       + (f"; {_num(late_parts[x, day])} of it in the rows loaded after it" if (x, day) in late_parts else ""), a.get(x), n if since else more)
                  for x in differ]
        diagnosis.append((_why_late(day, more, n, as_of, since) if since else _why(day, more, as_of))
                         + (f"; the contract '{key}' finds copies of a key that day (a load run twice?)" if day in copied else ""))
    changed = len(diagnosis)
    numbers.update({"days compared": len(days), "days changed": changed, **({"compared from": lo, "compared to": hi} if days and lo else {"compared to": hi} if days else {})})
    if since is not None:
        numbers["rows loaded after the last run"] = sum(late.values())
    if not changed:
        return [Contract(name, "reported", "pass", time.perf_counter() - start, numbers, notes=tuple(notes))]
    cells = [replace(c, behind=_behind(run, c, late_tables if late.get(c.keys["day"]) else {})) if k < BEHIND_CELLS else c for k, c in enumerate(cells)]
    status: Status = "fail" if cells else "warn"
    if rows_only and not cells:
        notes.append("rows of reported days changed, and no measure's value of those days did")
    return [Contract(name, "reported", status, time.perf_counter() - start, numbers, tuple(cells), (), tuple(diagnosis), notes=tuple(notes))]


def _why(day: dt.date, more: int, as_of: str) -> str:
    if more > 0:
        return f"{day}: {more:,} {'row' if more == 1 else 'rows'} more than at the last run (as of {as_of}): late data"
    if more < 0:
        return f"{day}: {-more:,} {'row' if more == -1 else 'rows'} fewer than at the last run (as of {as_of}): rows deleted"
    return f"{day}: as many rows as at the last run (as of {as_of}), other values: rows changed, or a table their value reads"


def _late(run: Run, f: Fact, since: dt.datetime, days: list[dt.date]) -> tuple[dict[dt.date, int], dict[tuple[str, dt.date], Any], dict[str, str]]:
    """The rows of the changed days loaded after the moment (the fact's `loaded_at`): their number per day, the part of
    each measure that adds up they make, and `tables` that read the fact's table as those rows."""
    src = run.src
    after = loaded_after(f, since, src.dialect)
    counts = src.sql(f"SELECT x.d, count(*) FROM (SELECT CAST({f.start(ROWS)} AS DATE) AS d FROM {src.rel(f.table)} AS {ROWS} "
                     f"WHERE {run.bound.where(f)} AND {after}) AS x GROUP BY x.d")
    late = {d: int(n) for d, n in ((_date(d), n) for d, n in counts) if d in days}
    tables = src.subset(f, after)
    parts = {(c.measure, _date(c.keys["day"])): c.part for c in by_day(run, f, tables, "", lambda value, part: None)} if late else {}
    return late, parts, tables


def _behind(run: Run, c: Cell, tables: dict[str, str]) -> tuple[dict[str, Any], ...]:
    """The first rows behind a changed cell, as engine.rows gives them: the rows of its day loaded after the last run
    (`tables` reads only those) when the fact has `loaded_at` and some were, else all the rows of the day (which of them
    came late the data does not say without a column of the time they were loaded)."""
    day = c.keys["day"].isoformat()
    s = run.src
    compiled = compile_rows(s.model, {"measures": [c.measure], "by": ["day"], "period": [day, day], "as_of": run.bound.as_of.isoformat()},
                            {"day": day}, None, (), BEHIND, {**s.tables, **tables}, s.dialect)
    return tuple(dict(zip(compiled.columns, (plain(v) for v in r))) for r in list(s.run(compiled.sql))[:BEHIND])


def _why_late(day: dt.date, more: int, late: int, as_of: str, since: dt.datetime) -> str:
    """What changed a day, the rows loaded after the last run known (`loaded_at`)."""
    when = f"after the last run ({since:%Y-%m-%d %H:%M} UTC)"
    if not late:
        return _why(day, more, as_of) + f"; no row of it was loaded {when}"
    said = f"{day}: {late:,} {'row was' if late == 1 else 'rows were'} loaded {when}: late data"
    if more != late:
        said += f"; {abs(more - late):,} {'row' if abs(more - late) == 1 else 'rows'} of the day {'deleted' if more < late else 'more'} besides"
    return said


def _num(v: Any) -> str:
    return f"{float(v):.10g}" if isinstance(v, float | Decimal) else str(v)


def _date(v: Any) -> dt.date:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, str):
        return dt.date.fromisoformat(v)
    assert isinstance(v, dt.date)
    return v


def _same(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, int | float | Decimal) and isinstance(b, int | float | Decimal) and not isinstance(a, bool) and not isinstance(b, bool):
        return math.isclose(float(a), float(b), rel_tol=TOLERANCE, abs_tol=1e-12)
    return bool(a == b)


def _minus(b: Any, a: Any) -> Any:
    numbers = (int, float, Decimal)
    if isinstance(b, numbers) and isinstance(a, numbers) and not isinstance(a, bool) and not isinstance(b, bool):
        return float(b) - float(a) if isinstance(a, float | Decimal) or isinstance(b, float | Decimal) else b - a
    return None


def _iso(v: Any) -> str:
    day: dt.date = v.date() if isinstance(v, dt.datetime) else v
    return day.isoformat()
