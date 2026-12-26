"""The nearest requests the model can answer, for a request it refuses: each a real request, compiled before it is
offered, with one sentence of what it changes, so that an assistant asks the user instead of writing SQL around the model.

A refusal is a QueryError, or an answer with a measure empty in every row of its breakdown (its fact has no link to a
dimension it reads; no cohort of the request has lived its life window). `nearest_edits.py` makes the candidates; this
module checks which of them the engine answers, the nearest first, within bounds. docs/design/nearest.md has the rules.

Prior art: Snowflake Cortex Analyst answers a question it cannot turn into SQL with `suggestions` (other questions);
MetricFlow's error for a group-by item a metric cannot reach suggests the items it can; Databricks and DuckDB list the
names an unknown one probably meant.
"""
from __future__ import annotations

import datetime as dt
import json
import time
from dataclasses import dataclass, replace
from typing import Any

from .builder import _Builder
from .compiler import compile_query
from .dialect import DialectLike
from .dialect import dialect as get_dialect
from .errors import QueryError
from .limits import too_deep
from .model import Model, life_name
from .nearest_edits import Block, Candidate, Kind, for_blocks, for_error
from .request import parse, request_paths, with_anchor, with_entity, with_formulas
from .request_over import one_value
from .request_periods import asks_data, undated
from .resolve import Resolver

OFFERED = 3             # alternatives offered at most
TRIED = 24              # candidates compiled at most
SECONDS = 2.0           # ... within this time


@dataclass(frozen=True, slots=True)
class Alternative:
    """A request the model answers, near one it refused: the request, what it changes in words, and the kind of change
    (docs/reference.md, "Alternatives")."""
    request: dict[str, Any]
    change: str
    kind: Kind

    def as_dict(self) -> dict[str, Any]:
        return {"request": self.request, "change": self.change, "kind": self.kind}


@dataclass(frozen=True, slots=True)
class Refusal:
    """Why a request is not answered: the code of its error (QUERY_ERRORS), or of the note of a measure empty in every
    row (NO_LINK, AFTER_AS_OF), and the text."""
    code: str
    text: str

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "text": self.text}


@dataclass(frozen=True, slots=True)
class Nearest:
    """What the engine says of a request: why it is refused (empty when it is answered as asked) and the nearest
    requests it answers, the nearest first; `tried`: the candidates compiled to find them."""
    refused: tuple[Refusal, ...]
    alternatives: tuple[Alternative, ...]
    tried: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {"refused": [r.as_dict() for r in self.refused], "alternatives": [a.as_dict() for a in self.alternatives]}

    def __str__(self) -> str:
        if not self.refused:
            return "answered as asked"
        lines = [f"refused: {r.code}: {r.text}" for r in self.refused]
        if not self.alternatives:
            return "\n".join([*lines, "no request near it is answered"])
        lines.append("the nearest requests the model answers (each changes the question as it says: ask before running one):")
        for n, a in enumerate(self.alternatives, 1):
            lines += [f"{n}. {a.change}", f"   {json.dumps(a.request, ensure_ascii=False, default=str)}"]
        return "\n".join(lines)


def nearest(model: Model, request: Any, tables: dict[str, str] | None = None, dialect: DialectLike = None) -> Nearest:
    """Why the request is not answered as asked, and the nearest requests the model answers; nothing refused when it is."""
    start = time.perf_counter()
    try:
        compile_query(model, request, tables, dialect)
    except QueryError as e:
        return _from_error(model, request, tables, dialect, e, start)
    if not isinstance(request, dict):
        return Nearest((), ())
    model = _picked(model, request)
    as_of, blocks = blocked(model, request, tables, dialect)
    if not blocks:
        return Nearest((), ())
    refused = tuple(Refusal(b.code, b.why) for b in blocks)
    return _search(model, request, tables, dialect, refused, for_blocks(model, request, blocks, as_of), start)


def _picked(model: Model, request: dict[str, Any]) -> Model:
    """The model of the entity the request picks; the model as it is for a name it has no entity of."""
    try:
        return with_entity(model, request.get("entity"))
    except QueryError:
        return model


def alternatives(e: QueryError, request: Any = None) -> tuple[Alternative, ...]:
    """The alternatives of a refusal raised by compile_query (QueryError.alternatives), of the request it was given or
    of `request`, the one its caller wrote (QueryError.alternatives_to); none for another refusal."""
    if e.asked is None:
        return ()
    model, given, tables, dialect = e.asked
    if asks_data(request) and isinstance(given, dict):      # as of the day read for it
        request = {**undated(request), **({"as_of": given["as_of"]} if "as_of" in given else {})}
    return _from_error(model, given if request is None else request, tables, dialect, e, time.perf_counter()).alternatives


def _from_error(model: Model, request: Any, tables: dict[str, str] | None, dialect: DialectLike, e: QueryError, start: float) -> Nearest:
    refused = (Refusal(e.code, str(e)),)
    if not isinstance(request, dict) or too_deep(request):
        return Nearest(refused, ())
    model = _picked(model, request)
    return _search(model, request, tables, dialect, refused, for_error(model, request, e), start)


def blocked(model: Model, request: dict[str, Any], tables: dict[str, str] | None = None, dialect: DialectLike = None) -> tuple[dt.date, list[Block]]:
    """(as_of, the measures of an answered request that are empty in every row of its breakdown): a base measure of one
    cannot reach a dimension it reads, as the statement's NO_LINK note says; or every cohort the request counts (its
    `period`, its `cohort`) comes after the last one old enough for its life window, as AFTER_AS_OF says."""
    q = one_value(parse(model, request, stacks=True))[0][1]        # a row per value of a parameter: what keeps a measure empty is the same in each
    m = with_anchor(with_formulas(request_paths(model, q), q.formulas), q.anchor)
    q = replace(q, as_of=q.as_of or m.default_as_of())
    assert q.as_of is not None
    m = m.at(q.as_of)
    b = _Builder(m, q, tables or {}, get_dialect(dialect))
    out = []
    for name in q.measures:
        r = Resolver(m, q.guards, q.period)
        r.ref(name)
        missing = {i: b.missing(i) for i in r.insts if m.measures[i.measure].fact is not None
                   and (not b.nest(i) or (i.anchor is not None and not m.measures[i.measure].nested))}
        if gaps := {i: miss for i, miss in missing.items() if miss[1]}:
            facts = tuple(dict.fromkeys(f for f, _ in gaps.values()))
            dims = tuple(dict.fromkeys(d.split(" (")[0] for _, ds in gaps.values() for d in ds))
            where = "every row of the breakdown" if all(d in q.by for d in dims) else "every row"
            out.append(Block(name, "link", f"{name}: empty in {where}: {', '.join(facts)} has no link to {', '.join(dims)}", facts, dims))
            continue
        for i in r.insts:
            if not i.life or i.windowed or b.nest(i) or m.measures[i.measure].fact is None:
                continue
            cap = b.window_cap(i)
            spans = {k: s for k, s in (("period", b.span(i)), ("cohort", q.cohort)) if s and s[0] > (b.own_old(i, cap) if k == "cohort" and b.later(i) else cap)}
            if spans:
                span = (max(s[0] for s in spans.values()), min(s[1] for s in spans.values()))
                why = (f"{name}: empty in every row: no cohort of the request's {' and '.join(spans)} has lived {life_name(i.life)} by as_of "
                       f"({q.as_of}); the last cohort day old enough is {cap}")
                out.append(Block(name, "life", why, (b.fact(i).name,), life=i.life, cap=cap, keys=tuple(spans), span=span))
                break
    return q.as_of, out


def _search(model: Model, request: dict[str, Any], tables: dict[str, str] | None, dialect: DialectLike, refused: tuple[Refusal, ...],
            candidates: list[Candidate], start: float) -> Nearest:
    """The candidates the engine answers, cheapest first (ties in the order they were made), within the bounds."""
    seen, found, tried = {_key(request)}, list[Alternative](), 0
    for c in sorted(candidates, key=lambda c: c.cost):
        if len(found) >= OFFERED or tried >= TRIED or time.perf_counter() - start > SECONDS:
            break
        if (k := _key(c.request)) in seen:
            continue
        seen.add(k)
        tried += 1
        if _answers(model, c.request, tables, dialect):
            found.append(Alternative(c.request, c.change, c.kind))
    return Nearest(refused, tuple(found), tried)


def _answers(model: Model, request: dict[str, Any], tables: dict[str, str] | None, dialect: DialectLike) -> bool:
    """Does the engine answer the request, every measure with a value somewhere?"""
    try:
        compile_query(model, request, tables, dialect)
        return not blocked(model, request, tables, dialect)[1]
    except (QueryError, TypeError, ValueError):
        return False


def _key(request: dict[str, Any]) -> str:
    return json.dumps(request, sort_keys=True, default=str)
