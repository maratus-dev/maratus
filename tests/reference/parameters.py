"""A row per value of a parameter (SEMANTICS sections 2 and 10): the rows of a value are the answer of the request without the parameter in `by`, on
the model written with that value's literal in place of `{P}`. The model's text is written here, not by the engine: every `{P}`, wherever it stands."""
from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any


def written(raw: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """The raw model as its author would write it for these values (a parameter not among them: its default), without parameters."""
    chosen = {p: values.get(p, x["default"]) for p, x in raw["parameters"].items()}

    def literal(v: Any) -> str:
        return str(v).upper() if isinstance(v, bool) else f"'{v.replace(chr(39), chr(39) * 2)}'" if isinstance(v, str) else f"({v})" if v < 0 else str(v)

    def write(x: Any) -> Any:
        if isinstance(x, dict):
            return {k: write(v) for k, v in x.items()}
        if isinstance(x, list):
            return [write(v) for v in x]
        if isinstance(x, str):
            for p, v in chosen.items():
                if x == f"{{{p}}}":                    # the whole of a number (drop_largest: "{dropped}")
                    return v
                x = x.replace(f"{{{p}}}", literal(v))
        return x
    return write({k: v for k, v in raw.items() if k != "parameters"})


def answer_per_value(raw: dict[str, Any], req: dict[str, Any], answer: Callable[[dict[str, Any], dict[str, Any]], list[tuple]]) -> list[tuple]:
    """The rows of a request with parameters in `by`: `answer(raw model, request)` gives those of an ordinary one."""
    by, filters = req["by"], req.get("filters") or {}
    names = [k for k in by if k in raw["parameters"]]
    kept = []
    for p in names:
        given = filters.get(p, raw["parameters"][p]["values"])
        kept.append(given if isinstance(given, list) else [given])
    others = {p: v for p, v in filters.items() if p in raw["parameters"] and p not in names}
    plain = {k: v for k, v in req.items() if k not in ("sort", "limit")} | {
        "by": [k for k in by if k not in names], "filters": {d: v for d, v in filters.items() if d not in raw["parameters"]}}
    rows = []
    for values in itertools.product(*kept):
        now = dict(zip(names, values, strict=True))
        for r in answer(written(raw, others | now), plain):
            keys = dict(zip(plain["by"], r)) | now
            rows.append((*(keys[k] for k in by), *r[len(plain["by"]):]))
    columns = [*by, *req["measures"]]
    given = req.get("sort")
    pairs = [] if given is None else given if isinstance(given[0], list) else [given]
    for c, way in reversed([*pairs, *([k, "asc"] for k in by if k not in [c for c, _ in pairs])]):      # the last key first: a sort keeps the order of equal rows
        j = columns.index(c)
        there, empty = [r for r in rows if r[j] is not None], [r for r in rows if r[j] is None]
        rows = [*sorted(there, key=lambda r: r[j], reverse=way == "desc"), *empty]
    return rows[:req["limit"]] if req.get("limit") else rows
