"""The labels of a dimension's bins (`labels`, LookML's tier): written, or made from the edges. A row's value stays the
lower edge of its bin, so bins sort and filter by the edge; a label is how that edge reads (as a bracket of days of life)."""
from __future__ import annotations

import itertools
import math
from typing import Any, Literal, assert_never, get_args

from .error import ModelError

LabelStyle = Literal["integer", "interval"]
Labels = tuple[str, ...] | LabelStyle           # () for a dimension without labels


def load_labels(value: Any, edges: object, what: str) -> Labels:
    """`labels` as the model writes it, checked against `bins`: a text per edge, or how to make them from the edges."""
    if value is None:
        return ()
    if not isinstance(edges, tuple) or not edges:
        raise ModelError(f"{what}: labels name the bins of listed edges; give `bins` as a list: bins: [0, 10, 20, 100] (bins of one width have no labels; groups by quantiles are numbered)")
    if value == "integer":
        if not all(isinstance(e, int) for e in edges):
            raise ModelError(f"{what}: labels: integer writes 0-9, 10-19 for whole values and needs whole edges; give labels: interval or a list")
        return "integer"
    if value == "interval":
        return "interval"
    if (not isinstance(value, list) or len(value) != len(edges) or not all(isinstance(v, str) and v.strip() for v in value)
            or len({*value, f"<{edges[0]}"}) != len(edges) + 1):
        raise ModelError(f"{what}: labels is {' or '.join(get_args(LabelStyle))}, or a list of {len(edges)} different texts, one per edge "
                         f"of bins from the lowest (the bin below {edges[0]} is labelled <{edges[0]} by itself)")
    return tuple(value)


def bin_pairs(edges: tuple[float, ...], labels: Labels, below: bool) -> tuple[tuple[float, str], ...]:
    """(the value of a bin in an answer, its label), the bin below the first edge (minus infinity) first, when there is one."""
    low = ((-math.inf, f"<{edges[0]}"),) if below else ()
    match labels:
        case "integer":
            inner = [str(a) if b - 1 == a else f"{a}-{int(b) - 1}" for a, b in itertools.pairwise(edges)]
            texts = [*inner, f"{edges[-1]}+"]
        case "interval":
            texts = [*(f"[{a}, {b})" for a, b in itertools.pairwise(edges)), f">={edges[-1]}"]
        case tuple():
            texts = list(labels)
        case _:
            assert_never(labels)
    return (*low, *zip(edges, texts, strict=True))
