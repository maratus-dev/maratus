"""The largest groups found on a sample and counted exactly (`candidates` in a request; docs/design/sketches.md, "Candidates").

    {"measures": ["revenue", "buyers"], "by": ["product"], "sort": ["revenue", "desc"], "limit": 20,
     "candidates": {"sample": 0.05, "keep": 200}}

The statement asks the request twice: over a sample of the entities, for the `keep` groups with the largest estimate
(the CTE __candidates), then exactly over those groups only. A value shown is exact; which groups were counted was
decided on the sample, and the note CANDIDATES says so."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from . import sqltree as t
from .allowed import Allowed
from .calc_words import _calc
from .dialect import DuckDB
from .errors import Conflict, QueryError
from .limits import MAX_LIMIT
from .model import Model
from .notes import Note
from .request_sort import SortKeys
from .resolve import Resolver
from .sample_spec import ALIKE, Sampling, parse_sample, sample_schema

if TYPE_CHECKING:
    import datetime as dt

    from .request import Query

CANDIDATES = "__candidates"          # the CTE of the groups to count, in the column k
KEPT = 10                            # `keep` of a request that names none: this many times its `limit`


@dataclass(frozen=True, slots=True)
class Candidates:
    """The sample the groups are chosen on, and how many of them are counted."""
    sample: float
    sampling: Sampling
    keep: int


def candidates_schema(model: Model) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": ["sample"],
            "properties": {"sample": {k: v for k, v in sample_schema(model).items() if k != "description"}, "keep": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT}},
            "description": "the largest groups of one dimension (`sort` by a measure, descending, and `limit`) chosen on a sample of the entities (as `sample`), "
                           "the `keep` largest there (ten times `limit` when absent), then counted exactly over every row: exact values, faster where the "
                           "dimension has very many groups (products, pages); a group the sample missed is not shown"}


def parse_candidates(model: Model, spec: Any, body: Mapping[str, Any], sort: SortKeys | None, limit: int | None, by: list[str]) -> Candidates | None:
    """`candidates` checked against the rest of the request: one dimension, sorted by a measure from the largest, cut by `limit`."""
    if spec is None:
        return None
    if not isinstance(spec, dict) or "sample" not in spec or set(spec) - {"sample", "keep"}:
        raise QueryError('candidates: expected {"sample": 0.05, "keep": 200}: the sample the groups are chosen on (as `sample`), and how many are counted')
    sample, sampling = parse_sample(model, spec["sample"])
    if sample is None or model.entity is None:
        raise Conflict("candidates.sample: a sample is of entities, and " + ("none is asked for" if model.entity else "the model has no entity"))
    if sampling.error is not None:
        raise Conflict("candidates.sample: name a fraction: an `error` is of the values shown, and those are exact here")
    if len(by) != 1 or by[0] not in model.dimensions:
        raise Conflict("candidates: chooses among the values of one dimension: `by` is that dimension alone, not a period of the calendar")
    if sort is None or limit is None or sort[0][1] != "desc" or sort[0][0] in by:
        raise Conflict('candidates: finds the largest groups: give `sort` by a measure, "desc", and `limit` (the smallest groups are those a sample misses)')
    for key in ("sample", "totals", "subtotals", "having"):
        if body.get(key):
            raise Conflict(f"candidates, {key}: " + ("the values shown are exact: leave `sample` out" if key == "sample" else
                           "it reads every group, and only the candidates are counted: ask for it apart"))
    if model.min_group is not None and body.get("min_group", True):
        raise Conflict('candidates: the model merges small groups into one row, which reads every group: "min_group": false shows the groups as they are')
    keep = spec.get("keep", min(KEPT * limit, MAX_LIMIT))
    if isinstance(keep, bool) or not isinstance(keep, int) or not limit <= keep <= MAX_LIMIT:
        raise QueryError(f"candidates.keep: expected a whole number from `limit` ({limit}) to {MAX_LIMIT}: how many groups are counted")
    return Candidates(sample, sampling, keep)


def prepared_candidates(model: Model, q: Query, tables: dict[str, str], d: DuckDB, stored: Mapping[str, dt.date | None]) -> tuple[Query, Note | None]:
    """The request over the candidates only: the CTE that finds them written first in its statement, and a filter that
    keeps their rows; and the note."""
    if q.candidates is None or q.sort is None:
        return q, None
    from .builder import _Builder
    from .sampling import prepared_sample
    from .statement import _statement  # the statement these are parts of: imported when used
    c, by, measure = q.candidates, q.by[0], q.sort[0][0]
    _refuse_whole(model, q)
    asked = replace(q, measures=(measure,), sort=((measure, "desc"),), sample=c.sample, sampling=c.sampling, limit=c.keep, candidates=None, intervals=None, bootstrap=None, approximate=(), ranges=False)
    within, first = prepared_sample(model, asked, tables, d, stored)
    b = _Builder(within, first, tables, d, None)
    r = Resolver(within, q.guards, q.period)
    r.ref(measure)
    if any(b.unknowable(i) for i in r.insts):
        raise Conflict(f"candidates: {measure} cannot be estimated from a sample of entities (a distinct count of other values than the entity): "
                       "sort by another measure")
    if any(within.many(b.fact(i), within.dimensions[by]) for i in r.insts):
        raise Conflict(f"candidates: a row may have several values of {by} (through a bridge): its other values would be counted in part")
    if any(b.missing(i)[1] for i in r.insts):
        raise Conflict(f"candidates: {measure} is empty by {by} (its fact has no link to it): sort by a measure that has values there")
    sql, _, _ = _statement(within, replace(first, sampling=replace(first.sampling, ctes=())), tables, d)
    found = t.cte(CANDIDATES, t.select([t.alias(t.col(by, "s"), "k", quoted=False)], t.subquery(sql, "s")), materialized=d.once_t)
    share = f"{c.sample * 100:g} % of the entities"
    note = Note("CANDIDATES", f"{by}: at most {c.keep} values were counted, those with the largest {measure} in a sample of {share} "
                              f"({'the stored sample ' + c.sampling.name if c.sampling.name else 'by the hash of their key'}); their values are {'read from sketches' if q.approximate else 'exact'}, over every row, "
                              f"and the first {q.limit} of them are shown; a value the sample placed lower is not shown, however large it is")
    return replace(q, candidates=None, filters=(*q.filters, (by, Allowed(listed_in=CANDIDATES))),
                   sampling=replace(ALIKE, ctes=(*first.sampling.ctes, found))), note


def _refuse_whole(model: Model, q: Query) -> None:
    """Refuses a measure that reads other groups than its row's: the candidates are the only groups counted."""
    for n in q.measures:
        r = Resolver(model, q.guards, q.period)
        e = r.ref(n)
        if any(_calc(node) is not None for node in e.walk()):
            raise Conflict(f"candidates, {n}: it is calculated over the rows of every group, and only the candidates are counted")
        if any(i.whole or i.keep is not None or i.ignore or (i.trim and (i.trim[1].whole or i.trim[1].keep is not None)) for i in r.insts):
            raise Conflict(f"candidates, {n}: @total, @by, @ignore and @share read the other groups too, and only the candidates are counted")
