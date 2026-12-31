"""A model before and after a change: which requests change, by how much, and why (docs/design/difference.md, "Stage 2").

The two model files are compared as YAML mappings, key by key (`measures.revenue.where`); each key that differs is a
part of the difference. A request (each saved one of both models, and any given) is compiled on both: the same SQL is
unchanged; else its own differences are those whose step alone moves its SQL, both answers are run and compared row by
row, and every measure whose values changed gets the difference whose steps are the request on the models in between (the
before mapping with some differences taken from the after one), stacked in one statement as `engine.difference` stacks its
steps, its parts the Shapley values of the model's differences.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml

from . import sqltree as t
from .as_of_data import dated_by_data, last_days
from .compiler import Compiled, compile_query, parse
from .dialect import DialectLike
from .dialect import dialect as get_dialect
from .difference import MAX_DIFFERENCES, REFUSED, SAME, Decomposition, _part_t, _zero, difference_rows
from .difference_pair import Difference
from .errors import QueryError
from .extend import resolve
from .features_saved import Body, FeatureBody, compile_body, run_body, saved_body
from .key_labels import labels_of
from .model import Model, ModelError, build
from .notes import Note
from .quack import opened
from .request_periods import asks_data, undated
from .result import Result

if TYPE_CHECKING:
    from . import Engine

ENTRIES = ("measures", "dimensions", "modifiers", "facts", "tables", "funnels", "parameters", "units")   # compared key by key of each entry
IGNORED = ("name", "controls", "saved", "rollups", "samples")    # no number of a request read from the base tables depends on them
TOLERANCE = 1e-9                                      # two values the same within this relative difference (sums in another order)
FOLD = 40                                             # a difference of more rows is folded in the report
_ABSENT = object()

Status = Literal["unchanged", "sql changed", "same numbers", "changed", "added", "removed", "refused"]
Key = tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Change:
    """A difference of the two models: one key of an entry (`measures.revenue.where`), an entry, or a top key; or several
    such joined (a model in between that takes them one at a time does not load)."""
    paths: tuple[Key, ...]
    before: tuple[Any, ...]
    after: tuple[Any, ...]

    @property
    def label(self) -> str:
        if len(self.paths) > 1:
            return f"{_common(self.paths)}: {', '.join('.'.join(p) for p in self.paths)} changed together"
        path, a, b = ".".join(self.paths[0]), self.before[0], self.after[0]
        if a is _ABSENT:
            return f"{path} added" + (f": {_shown(b)}" if len(self.paths[0]) > 2 else "")
        if b is _ABSENT:
            return f"{path} removed"
        return f"{path}: {_shown(a)} -> {_shown(b)}"


@dataclass(frozen=True, slots=True)
class RequestDiff:
    """A request on both models: its status, the model's differences that move its SQL, how its numbers changed, and
    the difference of each measure that changed (or why there is none)."""
    name: str
    status: Status
    changes: tuple[str, ...] = ()
    cells: int = 0                                         # values that differ in rows of both answers
    only: tuple[int, int] = (0, 0)                         # rows only in the answer before, only after
    largest: tuple[str, tuple[Any, ...], Any, Any] | None = None     # (measure, row key, before, after)
    differences: dict[str, Result | str] = field(default_factory=dict)
    error: str = ""


@dataclass(frozen=True, slots=True)
class ModelDiff:
    """The model's differences and every request compared."""
    changes: tuple[Change, ...]
    requests: tuple[RequestDiff, ...]
    ran: bool                                              # the answers were run (a connection was given)

    @property
    def changed(self) -> bool:
        """A number changed (with the data), or a statement did (without)."""
        moved: tuple[Status, ...] = ("changed", "added", "removed", "refused") if self.ran else ("sql changed", "added", "removed", "refused")
        return any(r.status in moved for r in self.requests)

    def to_dict(self) -> dict[str, Any]:
        return {"changes": [c.label for c in self.changes], "requests": [
            {"name": r.name, "status": r.status, "changes": list(r.changes), "cells": r.cells, "only_before": r.only[0], "only_after": r.only[1],
             "largest": None if r.largest is None else {"measure": r.largest[0], "row": list(r.largest[1]), "before": r.largest[2], "after": r.largest[3]},
             "differences": {m: b.to_dict() if isinstance(b, Result) else {"refused": b} for m, b in r.differences.items()}, "error": r.error}
            for r in self.requests]}

    def text(self) -> str:
        """The report a CI job prints: the model's differences, a line per request, then each change and its differences."""
        out = [f"# The model's differences ({len(self.changes)})", "", *(f"- {c.label}" for c in self.changes), "", "# Requests", "",
               "| request | status | differences | values changed | rows only before / after | largest change |", "|---|---|---|---:|---:|---|"]
        for r in self.requests:
            big = "" if r.largest is None else f"{r.largest[0]} {_row(r.largest[1])}: {_value(r.largest[2])} -> {_value(r.largest[3])}"
            counted = f"{r.cells} | {r.only[0]} / {r.only[1]}" if r.status in ("changed", "same numbers") else " | "
            out.append(f"| {r.name} | {r.status} | {'; '.join(r.changes) or r.error} | {counted} | {big} |")
        for r in self.requests:
            for measure, b in r.differences.items():
                out += ["", f"## {r.name}: why {measure} changed", ""]
                if isinstance(b, str):
                    out.append(f"no difference: {b}")
                    continue
                shown = b.text(max_rows=FOLD)
                out += ["```", shown, "```"]
        return "\n".join(out) + "\n"


def model_diff(before: str | Path | dict[str, Any], after: str | Path | dict[str, Any], con: Any = None, requests: dict[str, Any] | None = None,
               tables: dict[str, str] | None = None, dialect: DialectLike = None) -> ModelDiff:
    """Which requests change from the model `before` to `after` (files or parsed YAML mappings), by how much and why: the
    saved requests of both and `requests` (name -> request), run on `con` when given (SQL only without)."""
    raw = (_raw(before), _raw(after))
    full = (_built(raw[0], "before"), _built(raw[1], "after"))
    changes = tuple(_changes(raw[0], raw[1]))
    models = _Models(raw, changes)
    d = get_dialect(dialect)
    bodies: dict[str, list[Any]] = {}
    for side, m in enumerate(full):
        for s in m.saved.values():         # a saved feature request: its feature table, the moving dates of each model
            bodies.setdefault(s.name, [None, None])[side] = saved_body(m, s)
    for name, body in (requests or {}).items():
        if name in bodies:
            raise QueryError(f"model_diff: {name} is a saved request of the model; give the other requests other names")
        bodies[name] = [body, body]
    if isinstance(con, (str, Path)):
        _duckdb()                              # the message that tells to install it
        con = opened(con)
    engines = (_engine(models.ends[0], tables, con, d), _engine(models.ends[1], tables, con, d)) if con is not None else None
    days = _Days(tables, d, engines[0] if engines is not None else None)
    out = [_request(name, (b[0], b[1]), changes, models, tables, d, engines, days) for name, b in bodies.items()]
    return ModelDiff(changes, tuple(out), con is not None)


class _Models:
    """The models in between, each the before mapping with the changes of a set taken from the after one; built once."""

    def __init__(self, raw: tuple[dict[str, Any], dict[str, Any]], changes: tuple[Change, ...]):
        self.raw, self.changes = (_bare(raw[0]), _bare(raw[1])), changes
        self.cache: dict[frozenset[Key], Model | ModelError] = {}
        self.ends = (self.get(()), self.get(changes))

    def get(self, taken: Sequence[Change]) -> Model:
        """The model with these changes from the after mapping; ModelError when it does not load."""
        key = frozenset(p for c in taken for p in c.paths)
        if key not in self.cache:
            raw = copy.deepcopy(self.raw[0])
            for c in taken:
                for path, value in zip(c.paths, c.after):
                    _put(raw, path, value)
            try:
                self.cache[key] = build(raw)
            except ModelError as e:
                self.cache[key] = e
        got = self.cache[key]
        if isinstance(got, ModelError):
            raise got
        return got


class _Days:
    """`as_of: data` on each of the models: the day is the one that model reads (its watermarks, the facts its measures count), so a
    difference that moves the day has its part in the difference. Each statement is read once."""

    def __init__(self, tables: dict[str, str] | None, d: Any, engine: Engine | None):
        self.tables, self.d, self.engine = tables, d, engine
        self.read: dict[str, Sequence[Sequence[Any]]] = {}

    def dated(self, model: Model, body: Any) -> tuple[Any, str]:
        """The request as of the day `model` reads; without the data as of its default day, and the statement that would read the day."""
        if not asks_data(body):
            return body, ""
        if self.engine is None:
            return undated(body), last_days(model, body, self.tables, self.d).sql or ""
        return dated_by_data(model, body, self._rows, self.engine.tables, self.d)[0], ""

    def _rows(self, sql: str) -> Sequence[Sequence[Any]]:
        assert self.engine is not None
        if sql not in self.read:
            self.read[sql] = self.engine._rows(sql)
        return self.read[sql]


def _request(name: str, bodies: tuple[Any, Any], changes: tuple[Change, ...], models: _Models, tables: dict[str, str] | None, d: Any,
             engines: tuple[Engine, Engine] | None, days: _Days) -> RequestDiff:
    if bodies[0] is None or bodies[1] is None:
        return RequestDiff(name, "added" if bodies[0] is None else "removed")
    own = (Change((("saved", name),), (_plain(bodies[0]),), (_plain(bodies[1]),)),) if bodies[0] != bodies[1] else ()
    every = (*changes, *own)

    def body(taken: Sequence[Change]) -> Any:
        return bodies[1] if own and own[0] in taken else bodies[0]

    def sql(taken: Sequence[Change]) -> str:
        model = models.get([c for c in taken if c not in own])
        request, day = days.dated(model, body(taken))
        return day + compile_body(model, request, tables, d, {}).sql
    try:
        start = sql(())
    except QueryError as e:
        return RequestDiff(name, "refused", error=f"before: {e}")
    try:
        end = sql(every)
    except (QueryError, ModelError) as e:
        return RequestDiff(name, "refused", error=f"after: {e}")
    if start == end:
        return RequestDiff(name, "unchanged")
    mine = tuple(c for c in every if _moves(c, every, start, end, sql))
    mine = mine if _same(mine, every, end, sql) else every
    labels = tuple(c.label for c in mine)
    if engines is None:
        return RequestDiff(name, "sql changed", labels)
    answers = (run_body(engines[0], bodies[0]), run_body(engines[1], bodies[1]))
    cells, only, largest, moved = _compared(*answers)
    if not cells and not any(only):
        return RequestDiff(name, "same numbers", labels)
    differences = {m: _difference(m, bodies, mine, own, models, tables, d, engines[0], days) for m in moved}
    return RequestDiff(name, "changed", labels, cells, only, largest, differences)


def _moves(c: Change, every: tuple[Change, ...], start: str, end: str, sql: Callable[[Sequence[Change]], str]) -> bool:
    """Whether the change alone moves the request's SQL, from the before model or back from the after one; a model in
    between that does not load or a request it refuses counts as moved."""
    try:
        return sql([c]) != start or sql([x for x in every if x != c]) != end
    except (ModelError, QueryError):
        return True


def _same(mine: tuple[Change, ...], every: tuple[Change, ...], end: str, sql: Callable[[Sequence[Change]], str]) -> bool:
    """The request's own changes give the after model's SQL (else every change is kept)."""
    try:
        return len(mine) == len(every) or sql(mine) == end
    except (ModelError, QueryError):
        return False


def _compared(before: Result, after: Result) -> tuple[int, tuple[int, int], tuple[str, tuple[Any, ...], Any, Any] | None, list[str]]:
    """The values that differ in rows of both answers, the rows of one only, the largest change, and the measures whose
    values changed (in a row of both, or in a row of one only)."""
    def rows(r: Result) -> dict[tuple[Any, ...], dict[str, Any]]:
        keys = [r.columns.index(k) for k in r.keys] + [r.columns.index(f) for f in r.flags]
        return {tuple(row[j] for j in keys): dict(zip(r.columns, row)) for row in r.rows}
    a, b = rows(before), rows(after)
    measures = [c for c in before.columns if c in after.columns and c not in (*before.keys, *before.flags)]
    cells, largest, size, moved = 0, None, -1.0, []
    for key in a.keys() & b.keys():
        for m in measures:
            x, y = a[key][m], b[key][m]
            if _equal(x, y):
                continue
            cells += 1
            moved += [m] if m not in moved else []
            gap = abs(float(x) - float(y)) if _number(x) and _number(y) else math.inf
            if gap > size:
                size, largest = gap, (m, key, x, y)
    for key in a.keys() ^ b.keys():
        moved += [m for m in measures if m not in moved]
    return cells, (len(a.keys() - b.keys()), len(b.keys() - a.keys())), largest, [m for m in measures if m in moved]


def _difference(measure: str, bodies: tuple[Any, Any], mine: tuple[Change, ...], own: tuple[Change, ...], models: _Models, tables: dict[str, str] | None,
            d: Any, engine: Engine, days: _Days) -> Result | str:
    """The difference of one measure of the request between the two models, or why there is none. A feature table's: each
    row of its key and date split, its steps the feature table on the models in between."""
    if isinstance(bodies[0], FeatureBody) != isinstance(bodies[1], FeatureBody):
        return "the saved request is a feature table on one of the two models only"
    dates: tuple[dt.date, ...] | None = None
    if isinstance(bodies[0], FeatureBody) and isinstance(bodies[1], FeatureBody):
        if bodies[0].dates != bodies[1].dates:
            return "the saved feature table's dates changed: a difference splits the difference of each row of one breakdown"
        dates = bodies[0].dates
        bodies = (bodies[0].request, bodies[1].request)
    if not isinstance(bodies[0], dict) or not isinstance(bodies[1], dict):
        return "the request is not a mapping"
    if refused := [k for k in (*REFUSED, "intervals") if bodies[0].get(k) not in (None, False) or bodies[1].get(k) not in (None, False)]:
        return f"the request has {', '.join(refused)}: they choose or order the rows by values that change from step to step"
    if moved := [k for k in SAME if bodies[0].get(k) != bodies[1].get(k)]:
        return f"the saved request's rows changed ({', '.join(moved)}): a difference splits the difference of each row of one breakdown"
    if measure not in bodies[0]["measures"] or measure not in bodies[1]["measures"]:
        return f"{measure} is a measure of one of the two bodies of the saved request only"
    if dates is None and any(m.min_group and bodies[0].get("by") and bodies[0].get("min_group", True) for m in models.ends):
        return "the model merges the small groups of a breakdown (min_group), which change from step to step; give \"min_group\": false"
    note: Note | None = None
    groupings: list[tuple[Change, ...]] = []
    for g in (mine, _linked(mine), _by_entry(_linked(mine)), (_joined(mine),)):
        groupings += [g] if all(g != h for h in groupings) else []
    for grouping in groupings:
        if len(grouping) > MAX_DIFFERENCES:
            continue
        try:
            steps = _steps(measure, bodies, grouping, own, models, tables, d, days, dates)
        except (ModelError, QueryError) as e:
            note = Note("DIFFERENCE_JOINED", f"difference: some of the model's differences are joined into one part: a model in between that takes them "
                                         f"one at a time does not load or cannot answer the request ({e})")
            continue
        b = _stacked(measure, grouping, steps, d, note)
        columns, rows, notes = difference_rows(b, engine._rows(b.sql))
        return Result(columns, rows, notes, b.sql, b.keys, {"measure": measure}, None, None, b.flags, labels_of(b.labels, b.label_rules, columns, rows))
    return (f"{len(mine)} differences of the model, at most {MAX_DIFFERENCES}: " + "; ".join(c.label for c in mine) if len(_by_entry(mine)) > MAX_DIFFERENCES
            else f"a model in between cannot answer the request: {note}")


def _steps(measure: str, bodies: tuple[Any, Any], grouping: Sequence[Change], own: tuple[Change, ...], models: _Models, tables: dict[str, str] | None,
           d: Any, days: _Days, dates: tuple[dt.date, ...] | None = None) -> list[tuple[Model, Any, Compiled]]:
    """The request of one measure on each model in between; with `dates`, its feature table (features_saved.py)."""
    each = d.inside()
    out = []
    for on in range(1 << len(grouping)):
        taken = [c for j, c in enumerate(grouping) if on >> j & 1]
        flat = [x for c in taken for x in _parts(c)]
        model = models.get([c for c in flat if c not in own])
        whole, _ = days.dated(model, bodies[1] if any(c in own for c in flat) else bodies[0])      # the day of the whole request, not of the measure's fact alone
        body = {**whole, "measures": [measure]}
        q = parse(model, body)
        out.append((model, q, compile_query(model, q, tables, each, {}) if dates is None else compile_body(model, FeatureBody(body, dates), tables, each, {})))
    return out


def _stacked(measure: str, grouping: Sequence[Change], steps: list[tuple[Model, Any, Compiled]], d: Any, note: Note | None) -> Decomposition:
    distinct: dict[str, Compiled] = {}
    for _, _, c in steps:
        distinct.setdefault(c.sql, c)
    number = {sql: n for n, sql in enumerate(distinct)}
    sql = d.around(t.union_all([_part_t(n, c) for n, c in enumerate(distinct.values())]))
    first = steps[0][2]
    seen: list[Note] = []
    for _, _, c in steps:
        seen += [n for n in c.notes if isinstance(n, Note) and n not in seen]
    if len(grouping) >= 2:
        seen.append(Note("DIFFERENCE_PARTS", f"difference: each part is the change a difference of the model makes, averaged over every order of the "
                                         f"{len(grouping)} differences (its Shapley value), from {len(steps)} models in between in one statement; "
                                         f"the parts add up to after - before"))
    seen += [note] if note is not None else []
    differences = tuple(Difference("key", f"model: {c.label}", None, None, ".".join(c.paths[0])) for c in grouping)
    return Decomposition(sql, first.keys, first.flags, differences, tuple(number[c.sql] for _, _, c in steps),
                  tuple((_zero(m, q),) for m, q, _ in steps), (f"{measure} (before)", f"{measure} (after)"), tuple(seen), dict(first.labels), label_rules=first.label_rules)


def _plain(body: Body) -> Any:
    """A saved request's body as the model writes it, for the label of its difference."""
    return body.shown() if isinstance(body, FeatureBody) else body


def _engine(model: Model, tables: dict[str, str] | None, con: Any, d: Any) -> Engine:
    from . import Engine
    return Engine(model, tables, con, d, rollups={}, check_keys=False)      # rows compared: no profile


def _duckdb() -> Any:
    import duckdb
    return duckdb


def _raw(source: str | Path | dict[str, Any]) -> dict[str, Any]:
    """A model file (or a parsed one) as one mapping, its bases (`extends`) merged in."""
    if isinstance(source, dict):
        raw, _, _ = resolve(copy.deepcopy(source))
    else:
        text = Path(source).read_text(encoding="utf-8")
        raw, _, _ = resolve(yaml.safe_load(text), Path(source), text)
    if not isinstance(raw, dict):
        raise ModelError(f"model_diff: {source} is not a model (a mapping)")
    return raw


def _built(raw: dict[str, Any], side: str) -> Model:
    try:
        return build(copy.deepcopy(raw))
    except ModelError as e:
        raise ModelError(f"model_diff, the model {side}: {e}") from e


def _bare(raw: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in raw.items() if k not in IGNORED}


def _changes(a: dict[str, Any], b: dict[str, Any]) -> list[Change]:
    out: list[Change] = []
    for key in dict.fromkeys([*a, *b]):
        va, vb = a.get(key, _ABSENT), b.get(key, _ABSENT)
        if key in IGNORED or va == vb:
            continue
        if not (isinstance(va, dict) and isinstance(vb, dict)):
            out.append(Change(((key,),), (va,), (vb,)))
            continue
        for name in dict.fromkeys([*va, *vb]):
            xa, xb = va.get(name, _ABSENT), vb.get(name, _ABSENT)
            if xa == xb:
                continue
            if key in ENTRIES and isinstance(xa, dict) and isinstance(xb, dict):
                out += [Change(((key, name, sub),), (xa.get(sub, _ABSENT),), (xb.get(sub, _ABSENT),)) for sub in dict.fromkeys([*xa, *xb])
                        if xa.get(sub, _ABSENT) != xb.get(sub, _ABSENT)]
            else:
                out.append(Change(((key, name),), (xa,), (xb,)))
    return out


def _put(raw: dict[str, Any], path: Key, value: Any) -> None:
    at = raw
    for p in path[:-1]:
        nxt = at.get(p)
        if not isinstance(nxt, dict):
            nxt = at[p] = {}
        at = nxt
    if value is _ABSENT:
        at.pop(path[-1], None)
    else:
        at[path[-1]] = copy.deepcopy(value)


def _parts(c: Change) -> list[Change]:
    """A joined change as its single ones (the steps take a set of them)."""
    return [Change((p,), (a,), (b,)) for p, a, b in zip(c.paths, c.before, c.after)]


def _linked(changes: Sequence[Change]) -> tuple[Change, ...]:
    """Each change that reads an entry added by another (or that another removes) joined with it: a model in between
    with one and not the other does not load (`aov` now reads `net_revenue`, which is new)."""
    group = list(range(len(changes)))

    def root(i: int) -> int:
        while group[i] != i:
            i = group[i]
        return i
    for i, c in enumerate(changes):
        for j, d in enumerate(changes):
            if i != j and len(d.paths) == 1 and len(d.paths[0]) == 2 and _reads(c, d):
                group[root(i)] = root(j)
    out: dict[int, list[Change]] = {}
    for i, c in enumerate(changes):
        out.setdefault(root(i), []).append(c)
    return tuple(_joined(g) if len(g) > 1 else g[0] for g in sorted(out.values(), key=lambda g: changes.index(g[0])))


def _reads(c: Change, d: Change) -> bool:
    """Whether the change `c` reads the entry `d` adds (in its value after) or removes (in its value before)."""
    side = c.after if d.before[0] is _ABSENT else c.before if d.after[0] is _ABSENT else ()
    word = re.compile(rf"(?<![\w.]){re.escape(d.paths[0][1])}(?![\w])")
    return any(v is not _ABSENT and word.search(json.dumps(v, default=str)) is not None for v in side)


def _by_entry(changes: Sequence[Change]) -> tuple[Change, ...]:
    """The changes of one entry (`measures.revenue`) joined into one."""
    groups: dict[Key, list[Change]] = {}
    for c in changes:
        groups.setdefault(c.paths[0][:2], []).append(c)
    return tuple(_joined(g) if len(g) > 1 else g[0] for g in groups.values())


def _joined(changes: Sequence[Change]) -> Change:
    flat = [x for c in changes for x in _parts(c)]
    return Change(tuple(x.paths[0] for x in flat), tuple(x.before[0] for x in flat), tuple(x.after[0] for x in flat))


def _common(paths: Sequence[Key]) -> str:
    first = paths[0]
    n = 0
    while n < len(first) and all(len(p) > n and p[n] == first[n] for p in paths):
        n += 1
    return ".".join(first[:n]) or "the model"


def _equal(x: Any, y: Any) -> bool:
    if x is None or y is None:
        return x is None and y is None
    if _number(x) and _number(y):
        a, b = float(x), float(y)
        if math.isnan(a) or math.isnan(b):
            return math.isnan(a) and math.isnan(b)
        return abs(a - b) <= TOLERANCE * max(abs(a), abs(b))
    return bool(x == y)


def _number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) or type(x).__name__ == "Decimal"


def _shown(v: Any) -> str:
    if v is _ABSENT:
        return "(none)"
    text = v if isinstance(v, str) else json.dumps(v, default=str, ensure_ascii=False)
    return text if len(text) <= 80 else text[:77] + "..."


def _row(key: tuple[Any, ...]) -> str:
    """A row's key: its values, "total" for the key a total row leaves empty."""
    total = any(k is True for k in key)
    shown = ["total" if k is None and total else str(k) for k in key if not isinstance(k, bool)]
    return f"({', '.join(shown)})" if shown else "(the whole)"


def _value(v: Any) -> str:
    return f"{float(v):,.6g}" if _number(v) else str(v)
