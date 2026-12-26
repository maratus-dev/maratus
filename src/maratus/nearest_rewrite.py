"""What the candidates of nearest.py are (Candidate, Block, their kinds) and the rewrites of a request they are made with:
a measure, a key of `by` or a filter renamed or left out, the sort, `having` and `subtotals` with it."""
from __future__ import annotations

import copy
import datetime as dt
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Literal

from .cube import is_sets
from .formula import parse_reference
from .model import Life, Model
from .model.refs import with_brackets
from .request_filters import plain_filters
from .request_sort import sort_items

Kind = Literal["name", "dimension", "whole", "unfiltered", "without_measure", "without_dimension", "without_filter", "without_modifier",
               "without_key", "cohorts", "window", "period"]


@dataclass(frozen=True, slots=True)
class Candidate:
    """A request to try: its cost (lower is nearer: 1 a name or a key the error names, 6 a breakdown dropped), what it
    changes in words, and its kind."""
    cost: float
    request: dict[str, Any]
    change: str
    kind: Kind


@dataclass(frozen=True, slots=True)
class Block:
    """A measure of an answered request that is empty in every row of its breakdown: its fact cannot reach a dimension
    it reads (`link`), or no cohort the request counts has lived its life window by as_of (`life`)."""
    measure: str                    # as the request names it
    kind: Literal["link", "life"]
    why: str                        # in words, as the refusal says it
    facts: tuple[str, ...]          # link: the facts of its base measures that miss a dimension
    dims: tuple[str, ...] = ()      # link: the dimensions (or keys of `by`) they cannot reach
    life: Life | None = None        # life: the window, the last cohort day old enough, the request's keys that start after it
    cap: dt.date | None = None
    keys: tuple[str, ...] = ()
    span: tuple[dt.date, dt.date] | None = None     # life: the cohorts the request counts (its period, or its cohort)

    @property
    def code(self) -> str:
        return "NO_LINK" if self.kind == "link" else "AFTER_AS_OF"


def _refs(model: Model, body: dict[str, Any]) -> Iterator[tuple[int, Any]]:
    """(position in `measures`, the parsed reference) of the request's measures that parse."""
    names = frozenset([*model.measures, *_own(body)])
    for n, text in enumerate(body.get("measures") or []):
        if isinstance(text, str) and (r := parse_reference(text, names)) is not None:
            yield n, r


def bracketed(model: Model, body: dict[str, Any]) -> list[Candidate]:
    """The request with each bare share, delta or relative_change of its measures written in brackets, when what stands before it says how."""
    out, said = body, list[str]()
    for n, r in _refs(model, body):
        if (now := with_brackets(r.mods)) is not None:
            text = "@".join([r.name, *now])
            said.append(f"{text} instead of {body['measures'][n]}: what it compares with stands in brackets")
            out = _with_measure(out, n, text)
    return [Candidate(1, out, "; ".join(said), "name")] if said else []


def _own(body: dict[str, Any]) -> list[str]:
    """The measures a request names itself: its formulas and its definitions."""
    return [str(n) for k in ("formulas", "define") if isinstance(body.get(k), dict) for n in body[k]]


def _named(r: Any, head: str) -> bool:
    """Does the head of an error name this reference (its measure, with or without modifiers)?"""
    return bool(head) and (head.split("@")[0] == r.name)



def _rename_sort(body: dict[str, Any], old: str, new: str) -> None:
    sort = body.get("sort")
    if sort == old:
        body["sort"] = new
    elif isinstance(sort, list) and sort:
        pairs = [[new, *x[1:]] if isinstance(x, list) and x and x[0] == old else x for x in sort_items(sort)]
        body["sort"] = pairs if isinstance(sort[0], list) else pairs[0]


def _drop_sort(body: dict[str, Any], gone: str) -> None:
    sort = body.get("sort")
    if sort is None:
        return
    pairs = sort_items(sort)
    left = [x for x in pairs if not (isinstance(x, list) and x and x[0] == gone)]
    if not left:
        del body["sort"]
    elif len(left) < len(pairs):
        body["sort"] = left


def _without_filter(body: dict[str, Any], d: str) -> dict[str, Any]:
    out = copy.deepcopy(body)
    del out["filters"][d]
    if not out["filters"]:
        del out["filters"]
    return out


def _without_joined(body: dict[str, Any]) -> dict[str, Any]:
    """The request without the `or` and `and` of its filters."""
    out = copy.deepcopy(body)
    if left := plain_filters(out.pop("filters", None)):
        out["filters"] = left
    return out


def _without_measure(body: dict[str, Any], n: int) -> dict[str, Any]:
    """The request without its n-th measure (and the sort and the condition of `having` on it)."""
    out = copy.deepcopy(body)
    gone = out["measures"].pop(n)
    _drop_sort(out, gone)
    if isinstance(out.get("having"), dict) and gone in out["having"]:
        del out["having"][gone]
        if not out["having"]:
            del out["having"]
    return out


def _with_measure(body: dict[str, Any], n: int, text: str) -> dict[str, Any]:
    """The request with its n-th measure written otherwise (the sort and `having` on it too)."""
    out = copy.deepcopy(body)
    old, out["measures"][n] = out["measures"][n], text
    _rename_sort(out, old, text)
    if isinstance(out.get("having"), dict) and old in out["having"]:
        out["having"] = {(text if k == old else k): v for k, v in out["having"].items()}
    return out


def _rename_subtotals(body: dict[str, Any], old: str, new: str) -> None:
    """A key of `by` renamed in `subtotals` too: a list of dimensions, or of subsets."""
    spec = body.get("subtotals")
    if isinstance(spec, list):
        body["subtotals"] = [[new if x == old else x for x in d] if isinstance(d, list) else new if d == old else d for d in spec]


def _without_key(body: dict[str, Any], key: str) -> dict[str, Any]:
    """The request without a key of `by` (and the subtotals and the sort that name it)."""
    out = copy.deepcopy(body)
    out["by"] = [d for d in out["by"] if d != key]
    if isinstance(out.get("subtotals"), list):        # a list of dimensions, or of subsets (each without the key, none empty or whole)
        out["subtotals"] = [d for d in out["subtotals"] if d != key] if not is_sets(out["subtotals"]) else list(map(list, dict.fromkeys(
            k for k in (tuple(d for d in s if d != key) for s in out["subtotals"]) if 0 < len(k) < len(out["by"]))))
    if not out["by"] or out.get("subtotals") == [] or (out.get("subtotals") == "cube" and len(out["by"]) < 2):
        for k in ("subtotals", "sort_groups", *(("totals",) if not out["by"] else ())):
            out.pop(k, None)
    if not out["by"]:
        del out["by"]
    _drop_sort(out, key)
    return out
