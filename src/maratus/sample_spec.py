"""What a request says of its sample (`sample`): a fraction of the entities, and which of them are kept whole.

    "sample": 0.1                                                     one entity in ten, by the hash of its key
    "sample": {"fraction": 0.1, "whole": {"measure": "revenue", "above_quantile": 0.99}}   ... and every entity above the 99 % quantile
                                                                      of its own revenue in `period`, each weighing 1
    "sample": {"error": 0.01}                                         as many as a relative error of 1 % needs, found by a
                                                                      pilot of one entity in a hundred in the same statement
    "sample": "tenth"                                                 a sample the model stores in tables (`samples`)

docs/design/sampling.md derives the estimators."""
from __future__ import annotations

import difflib
from dataclasses import dataclass
from typing import Any, Literal

from sqlglot import exp

from .errors import QueryError
from .model import Model, Whole
from .model.samples import whole_of

Stratum = Literal["big", "rest"]      # of an instance (an inner statement): the entities kept whole, or the sampled others

SAMPLE_KEYS = ("fraction", "error", "pilot", "whole")
PILOT = 0.01            # the fraction of the entities a pilot reads


@dataclass(frozen=True, slots=True)
class StoredFact:
    """How a sampled request meets a stored sample of a fact's rows: its table is read (`relation`), its rows the
    sample's as they are (`exact`) or to be cut to a smaller fraction, or not read, and why."""
    fact: str
    table: str
    relation: str | None = None
    exact: bool = False
    why: str = ""


@dataclass(frozen=True, slots=True)
class Sampling:
    """How a sampled request reads its entities, beside the fraction (Query.sample)."""
    whole: Whole | None = None
    error: float | None = None            # the relative half width of the 95 % interval asked for: the statement finds the fraction
    name: str | None = None               # the model's stored sample asked for by its name
    # set by the engine (sampling.py), never by a request:
    stratum: Stratum | None = None        # of an inner statement: only these entities' rows
    ctes: tuple[exp.CTE, ...] = ()            # the CTEs the sample's cut reads (__whales), written first in the answer's statement
    stored: tuple[StoredFact, ...] = ()   # the facts a stored sample holds


ALIKE = Sampling()          # every sampled entity weighs alike


def _fraction(v: Any, at: str = "sample") -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= 1:
        raise QueryError(f"{at}: expected the fraction of the entities to read, a number above 0 and at most 1 (0.1: one entity in ten)")
    return float(v)


def sample_schema(model: Model) -> dict[str, Any]:
    """The JSON Schema of a request's `sample`, for an assistant that writes requests."""
    fraction = {"type": "number", "exclusiveMinimum": 0, "maximum": 1}
    whole = {"type": "object", "additionalProperties": False, "required": ["measure"],
             "properties": {"measure": {"type": "string"}, "above_quantile": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1}, "above_value": {"type": "number"}}}
    return {"anyOf": [fraction, {"type": "object", "additionalProperties": False, "required": ["fraction"], "properties": {"fraction": fraction, "whole": whole}},
                      {"type": "object", "additionalProperties": False, "required": ["error"],
                       "properties": {"error": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
                                      "pilot": {"type": "number", "exclusiveMinimum": 0, "maximum": 0.5}, "whole": whole}},
                      *([{"enum": list(model.samples)}] if model.samples else [])],
            "description": "read this fraction of the entities (0.1: one in ten, chosen by the hash of their key, each with all of its "
                           "rows): sums, counts and distinct counts of the entity scaled back, each with a 95 % interval in the columns "
                           "<measure>__low and <measure>__high, and is_few_sampled true in a row where a measure's cell has too few sampled entities "
                           "(fewer than 30, or than Cochran's 25 g1^2) for that interval to hold; averages and ratios read as they are; faster on "
                           "large data, a note says what is an estimate. {\"fraction\": 0.1, \"whole\": {\"measure\": \"revenue\", \"above_quantile\": 0.99}}: the entities "
                           "above that quantile of their own revenue are all read, only the others sampled: for a sum that rests on a few large ones. {\"error\": 0.01}: "
                           "as large a sample as keeps every row's 95 % interval within 1 % of its value, the fraction read in the column sample_fraction"
                           + ("; a name: a sample the model keeps in tables" if model.samples else "")}


def parse_sample(model: Model, spec: Any) -> tuple[float | None, Sampling]:
    """`sample`: (the fraction of the entities read, the rest of the sample's design); (None, ALIKE) for none."""
    if spec is None:
        return None, ALIKE
    if isinstance(spec, str):
        s = model.samples.get(spec)
        if s is None:
            close = difflib.get_close_matches(spec, list(model.samples), n=1)
            if not model.samples:
                raise QueryError(f"sample: expected the fraction of the entities to read, a number above 0 and at most 1 (0.1: one entity in ten), "
                                 f"not {spec!r} (a name is a stored sample's, and the model has no `samples`)")
            raise QueryError(f"sample: unknown stored sample {spec!r}" + (f", did you mean {close[0]}?" if close else f" (the model has {', '.join(model.samples)})"))
        return s.fraction, Sampling(whole=s.whole, name=s.name)
    if not isinstance(spec, dict):
        return _fraction(spec), ALIKE
    if extra := [k for k in spec if k not in SAMPLE_KEYS]:
        raise QueryError(f"sample: unknown key {extra[0]!r} (it takes {', '.join(SAMPLE_KEYS)})")
    if ("fraction" in spec) == ("error" in spec):
        raise QueryError("sample: expected `fraction`, the fraction of the entities to read (0.1: one entity in ten), or `error`, the relative "
                         "error to stay within (0.01: 1 %), one of the two")
    if (error := spec.get("error")) is not None or "error" in spec:
        if isinstance(error, bool) or not isinstance(error, (int, float)) or not 0 < error < 1:
            raise QueryError("sample.error: expected the half width of the 95 % interval relative to the value, a number between 0 and 1 (0.01: 1 %)")
        f = _fraction(spec.get("pilot", PILOT), "sample.pilot")
        if f > 0.5:
            raise QueryError("sample.pilot: expected at most 0.5: a pilot is a small part of what it saves")
    elif "pilot" in spec:
        raise QueryError("sample.pilot: the pilot finds the fraction an `error` needs; with `fraction` there is none")
    else:
        error, f = None, _fraction(spec["fraction"], "sample.fraction")
    if spec.get("whole") is None:
        return f, ALIKE if error is None else Sampling(error=float(error))
    if round(f * 16 ** 8) >= 16 ** 8:
        raise QueryError("sample.whole: at a fraction of 1 every entity is read: leave `whole` out")
    return f, Sampling(whole=whole_of(spec["whole"], model.measures, "sample.whole", QueryError), error=error)
