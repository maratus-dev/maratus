"""The sample design of a survey's fact (`survey`): the weight of a row, how many people it stands for, and the replicate weights the publisher
computed from the design (docs/design/survey-weights.md). The interval of a weighted sum comes from them, never from the rows taken as
independent draws."""
from __future__ import annotations

import re
from typing import Any

from ..formula import columns_in, fill
from .checks import refs_under
from .facts import SURVEY_METHODS, Fact, Survey
from .keys import MODEL_KEYS, _ident, _mapping
from .measures import Measure
from .objects import Model, ModelError

MAX_REPLICATE_WEIGHTS = 500          # a column each in one SELECT: Oracle holds 1000
WEIGHTED = ("sum", "avg")            # the aggregates of a value multiplied by the weight; any other reads the weight as a column
RUN = re.compile(r"([A-Za-z_]\w*?)(\d+)\.\.([A-Za-z_]\w*?)(\d+)")          # PWEIGHT1..PWEIGHT80


def surveys_of(name: str, v: dict[str, Any]) -> tuple[Survey, ...]:
    """`survey: {weight, replicates, method, factor, waves}` of a fact, or a list of them (a person's weight and a household's)."""
    raw = v.get("survey")
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raw = [raw]
    for key in ("from", "changes", "versions"):
        if v.get(key) not in (None, False):
            raise ModelError(f"fact {name}: survey: not built with `{key}`: the rows of a sample are counted one by one; drop one of them")
    out = tuple(_design(f"fact {name}: survey", x) for x in raw)
    if not out or len({d.weight.lower() for d in out}) < len(out):
        raise ModelError(f"fact {name}: survey: a list of surveys, each of a weight of its own")
    return out


def _design(what: str, raw: Any) -> Survey:
    v = _mapping(raw, what, MODEL_KEYS["fact survey"])
    if v.get("weight") is None:
        raise ModelError(f"{what}: `weight` names the column of how many people a row stands for (survey: {{weight: PWEIGHT, replicates: PWEIGHT1..PWEIGHT80, "
                         "method: fay, factor: 0.5}})")
    weight = _ident(v["weight"], f"{what}: weight")
    samples = None if v.get("waves") is None else _ident(v["waves"], f"{what}: waves")
    if v.get("replicates") is None:
        if extra := next((k for k in ("method", "factor", "waves") if v.get(k) is not None), None):
            raise ModelError(f"{what}: `{extra}` says how `replicates` are read, and there are none: name the replicate weights, or leave `{extra}` out")
        return Survey(weight)
    replicates = _replicates(v["replicates"], f"{what}: replicates")
    if weight.lower() in {r.lower() for r in replicates}:
        raise ModelError(f"{what}: replicates: {weight} is the full weight, not a replicate of it")
    method = next((m for m in SURVEY_METHODS if m == v.get("method")), None)
    if method is None:
        raise ModelError(f"{what}: `method` says how the publisher made the replicates: {', '.join(SURVEY_METHODS)} (brr: half samples, also bootstrap weights; "
                         "fay: brr with a `factor`; jk1: one group left out at a time; jk2: pairs)")
    factor = v.get("factor")
    if (factor is not None) != (method == "fay"):
        raise ModelError(f"{what}: `factor` is Fay's, the part of its weight a unit left out keeps (0.5): given with `method: fay`, and with no other")
    if factor is not None and (isinstance(factor, bool) or not isinstance(factor, (int, float)) or not 0 <= factor < 1):
        raise ModelError(f"{what}: factor: a number from 0 to below 1 (0.5), not {factor!r}")
    return Survey(weight, replicates, method, float(factor or 0), samples)


def _replicates(raw: Any, what: str) -> tuple[str, ...]:
    """The columns: a list, or the first and the last of a numbered run (PWEIGHT1..PWEIGHT80, w01..w80)."""
    if isinstance(raw, str):
        m = RUN.fullmatch(raw.replace(" ", ""))
        if m is None or m[1] != m[3] or int(m[2]) >= int(m[4]):
            raise ModelError(f"{what}: the first and the last column of a numbered run (PWEIGHT1..PWEIGHT80), or a list of columns, not {raw!r}")
        if int(m[4]) - int(m[2]) >= MAX_REPLICATE_WEIGHTS:
            raise ModelError(f"{what}: at most {MAX_REPLICATE_WEIGHTS} replicate weights")
        width = len(m[2]) if m[2].startswith("0") else 0
        return tuple(f"{m[1]}{n:0{width}d}" for n in range(int(m[2]), int(m[4]) + 1))
    if not isinstance(raw, list):
        raise ModelError(f"{what}: a list of columns, or the first and the last of a numbered run (PWEIGHT1..PWEIGHT80)")
    out = tuple(_ident(c, what) for c in raw)
    if not 2 <= len(out) <= MAX_REPLICATE_WEIGHTS or len({c.lower() for c in out}) < len(out):
        raise ModelError(f"{what}: from 2 to {MAX_REPLICATE_WEIGHTS} columns, each once")
    return out


def _weights_read(f: Fact, x: Measure) -> list[Survey]:
    if not f.survey or not x.base or x.agg not in WEIGHTED or not x.expr:
        return []
    read = {c.lower() for c in columns_in(fill(x.expr, lambda _: "NULL"))}
    return [d for d in f.survey if d.weight.lower() in read]


def survey_of(model: Model, measure: str) -> Survey | None:
    """The design whose weight a base measure's values are multiplied by: its `expr` reads that column."""
    x = model.measures[measure]
    return next(iter(_weights_read(model.facts[str(x.fact)], x)), None) if x.base else None


def weighted_under(model: Model, measure: str) -> Survey | None:
    """The design of a weighted sum a measure reads, itself or through its formula or its `of`."""
    if model.measures[measure].base:
        return survey_of(model, measure)
    return next((d for m, _ in refs_under(model, measure) if (d := survey_of(model, m)) is not None), None)


def has_replicates(model: Model) -> bool:
    return any(d.replicates for f in model.facts.values() for d in f.survey)


def check_surveys(model: Model) -> None:
    """A measure reads one weight of its fact."""
    for x in model.measures.values():
        if x.base and len(found := _weights_read(model.facts[str(x.fact)], x)) > 1:
            raise ModelError(f"measure {x.name}: expr reads two weights of its fact's `survey` ({', '.join(d.weight for d in found)}): a row stands for "
                             "that many people or that many households, not for their product; multiply the value by one of them")
