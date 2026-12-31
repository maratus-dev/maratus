"""The labels of a dimension's bins (`labels`, LookML's tier): written, or made from the edges. A row's value stays the
lower edge of its bin, so bins sort and filter by the edge; a label is how that edge reads (as a bracket of days of life).
Bins of one width have no list of edges: the label of each is made from its edge, for the edges an answer holds (key_labels.py)."""
from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, assert_never, get_args

from .error import ModelError

LabelStyle = Literal["integer", "interval"]
Labels = tuple[str, ...] | LabelStyle           # () for a dimension without labels


@dataclass(frozen=True, slots=True)
class WidthLabels:
    """How the bins of one width read, each from its lower edge: `integer`, 0-499 (whole values), or `interval`, [0, 500)."""
    width: float
    first: float | None         # the first edge (`from`): the bin below it is minus infinity; None: every multiple of the width
    style: LabelStyle

    def label(self, edge: float | Decimal) -> str:
        """The label of the bin that starts on `edge`, its ends as the model's decimal numbers give them: the third bin of 0.1 is
        [0.2, 0.3), though 3 * 0.1 is 0.30000000000000004 in a float."""
        width, first = Decimal(str(self.width)), Decimal(str(self.first or 0))
        if math.isinf(edge):
            return f"<{_plain(first)}"
        low = first + round((float(edge) - float(first)) / float(width)) * width
        match self.style:
            case "integer":
                return _plain(low) if width == 1 else f"{_plain(low)}-{_plain(low + width - 1)}"
            case "interval":
                return f"[{_plain(low)}, {_plain(low + width)})"
            case _:
                assert_never(self.style)

    def edge(self, text: str) -> float | None:
        """The lower edge of the bin this text is the label of, None when it is none's."""
        if self.first is not None and text == self.label(-math.inf):
            return -math.inf
        found = re.match(r"\[?(-?\d+(?:\.\d+)?)", text)
        edge = float(found[1]) if found else None
        return edge if edge is not None and self.label(edge) == text else None


def _plain(x: Decimal) -> str:
    """A number as people write it: 500, 2.5, never 5E+2."""
    return f"{x.normalize():f}" if x else "0"


def load_labels(value: Any, edges: object, what: str) -> Labels:
    """`labels` as the model writes it, checked against `bins`: a text per edge, or how to make them from the edges."""
    if value is None:
        return ()
    if (width := getattr(edges, "width", None)) is not None:        # bins of one width (EvenBins)
        if value not in get_args(LabelStyle) or not isinstance(value, str):
            raise ModelError(f"{what}: labels of bins of one width are made from each bin's edge: {' or '.join(get_args(LabelStyle))} (a list of texts names listed edges)")
        first = getattr(edges, "first", None)
        if value == "integer" and not all(isinstance(e, int) for e in (width, *(() if first is None else (first,)))):
            raise ModelError(f"{what}: labels: integer writes 0-9, 10-19 for whole values and needs a whole width and `from`; give labels: interval")
        return "integer" if value == "integer" else "interval"
    if not isinstance(edges, tuple) or not edges:
        raise ModelError(f"{what}: labels name the bins of listed edges; give `bins` as a list, bins: [0, 10, 20, 100], or a width (groups by quantiles are numbered)")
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
