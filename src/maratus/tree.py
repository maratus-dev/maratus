"""The tree of a change (docs/design/change.md, "Two dimensions at once"): the whole's change split by the dimension
that explains most of it, then each group that carries the change through its own rate split again by the dimension
that explains most of that group's change, level by level, as Power BI's decomposition tree with its "AI split", the
parts kept exact across the levels.

A group g's rate part in a split is w_g (r_gE - r_gS), its rate's change times its weight. One level down the node is
the request filtered to g, whose measure is r_g (the ratio; a sum's rate over its volume), so its own split adds up to
r_gE - r_gS; times w_g it adds up to g's rate part above. Every node's parts are shown in the root's units: its weight
is the product of the w on its path (Kitagawa's split nested within strata)."""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from .change import DEN, NUM, TOLERANCE, Shape, Side, Split, split_request
from .drivers import MAX_DIMENSIONS, MAX_GROUPS, MIN_SHARE, Candidate, Driver, Scan, Search, label, scan, shown
from .errors import QueryError
from .fdr import correct, p_value
from .model import Model
from .notes import Note
from .request import HIGH, LOW

MAX_DEPTH, MAX_BRANCHES, MAX_STATEMENTS = 3, 5, 500
DEPTH, BRANCHES, STATEMENTS = 2, 2, 60          # the defaults
ROOT = "(all)"
RATE_OF = "__node_rate"                          # a node's measure for a sum against its volume: the sum over the volume
Compile = Callable[[dict[str, Any], Any, Candidate], Split]     # (the node's request, its volume, a candidate) -> its statement


@dataclass(frozen=True, slots=True)
class Node:
    """A node to search: its level, its path from the root, its request, its volume (the root's only), its weight (the
    product of the groups' rate weights on its path), the numbers its whole must have (its group's above) and its
    group's rate part above, in the root's units."""
    level: int
    path: tuple[tuple[Candidate, Any], ...]
    body: dict[str, Any]
    volume: Any
    weight: Fraction
    group: Side | None
    part: Fraction | None
    half: float | None = None                    # with the noise: the half-width of its part, in the root's units


def tree(model: Model, body: Any, compile: Compile, run: Callable[[str], Sequence[Sequence[Any]]], volume: Any = None, dimensions: Any = None,
         depth: int = DEPTH, branches: int = BRANCHES, max_dimensions: int = MAX_DIMENSIONS, max_groups: int = MAX_GROUPS,
         min_share: float = MIN_SHARE, max_statements: int = STATEMENTS) -> Search:
    """The decomposition tree of the request's change: the root searched as `drivers` searches it, its groups that carry
    the change through their own rate split again, to `depth` levels, at most `branches` groups per node and
    `max_statements` statements in all (docs/design/change.md)."""
    for name, value, low, high in (("depth", depth, 1, MAX_DEPTH), ("branches", branches, 1, MAX_BRANCHES), ("max_statements", max_statements, 1, MAX_STATEMENTS)):
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise QueryError(f"drivers_tree: {name} is a whole number from {low} to {high}")
    q, shape = split_request(model, body, volume)
    asked = q.intervals is not None
    within: list[str] = []
    todo = [Node(0, (), dict(body), volume, Fraction(1), None, None)]
    rows: list[tuple[Any, ...]] = []
    notes: list[Note] = []
    statements: list[str] = []
    cut: list[str] = []
    dead: frozenset[str] = frozenset()             # left out at the root for no link or a refusal: no filter gives them one
    change: Fraction | None = None
    while todo:
        node = todo.pop(0)
        left = max_statements - len(statements)
        if left <= 0:
            cut += [_name(n) for n in (node, *todo)]
            break
        found = scan(model, node.body, _compiler(compile, node), run, node.volume, dimensions, max_dimensions, max_groups, min_share,
                     exclude=frozenset(label(c) for c, _ in node.path) | dead, budget=left)
        statements += found.statements
        if node.level == 0:
            change, dead = found.change, found.dead
            notes += found.notes
        else:
            notes += [Note(n.code, f"drivers_tree, {_name(node)}: {n}") for n in found.notes if n.code == "DRIVERS_SKIPPED"]
        if found.unsearched:
            cut.append(f"{_name(node)} ({', '.join(found.unsearched)} not searched)")
        chosen = _chosen(found)
        if (why := _differs(node, found)) is not None:
            notes.append(Note("DRIVERS_TREE_SKIPPED", f"drivers_tree: {_name(node)} is not split: {why}"))
            chosen = None
        rows.append(_row(node, chosen, found, shape, asked))
        if chosen is not None and change and node.level + 1 < depth:
            down, held = _children(node, chosen, change, min_share, branches)
            within += [f"{_name(node)}: {label(chosen.dimension)} = {shown(key)} ({float(part):,.6g} -+ {half:,.6g})" for key, part, half in held]
            todo[:0] = [_child(node, chosen, key, weight, side, part, shape, half) for key, weight, side, part, half in down]
    if within:
        notes.append(Note("WITHIN_NOISE", f"drivers_tree: groups whose rate part would go down but is within the noise, not split: {'; '.join(within)}"))
    if cut:
        notes.append(Note("DRIVERS_CUT", f"drivers_tree: max_statements ({max_statements}) reached; not searched: {'; '.join(cut)}"))
    notes.append(Note("DRIVERS_TREE", "drivers_tree: each node is split by the dimension that explains most of its own change; a node below is a group "
                                      "whose own rate carries the change, the request filtered to it, its measure the group's rate; every part is in "
                                      "the root's units (weight: the product of the groups' rate weights on its path), so a node's mix and rate add "
                                      "up to its part, its group's rate part above, and its children's parts with the rate parts of its groups not "
                                      "shown add up to its rate"))
    factor = ("volume",) if shape.factors == 3 else ()
    named = (*factor, "mix", "rate", "part", "top_lift") if asked else ()
    columns = ("level", "node", "dimension", "groups", "start", "end", "weight", *factor, "mix", "rate", "part", "top", "top_lift", "explained",
               *(f"{c}{end}" for c in named for end in (LOW, HIGH)))
    return Search(columns, tuple(rows), tuple(notes), ";\n".join(statements))


def _compiler(compile: Compile, node: Node) -> Callable[[Candidate], Split]:
    """A candidate's statement in this node."""
    return lambda d: compile(node.body, node.volume, d)


def _chosen(found: Scan) -> Driver | None:
    """The dimension a node splits by: the first ranked past those made of the measure's own parts (DRIVERS_OWN), which
    explain the split by construction; the first ranked when every one is; none when nothing explains the change."""
    plain = [d for d in found.ranked if label(d.dimension) not in found.own]
    ranked = plain or list(found.ranked)
    return ranked[0] if ranked else None


def _differs(node: Node, found: Scan) -> str | None:
    """Why a node's whole is not its group's numbers (its numerator and denominator in both periods, within the split's
    tolerance); None when it is, or at the root."""
    if node.group is None or found.whole is None or found.whole[1].total is None:
        return None
    total = found.whole[1].total
    for name, side in (("numerator", "a"), ("denominator", "b")):
        for p, when in enumerate(("the period compared with", "`period`")):
            got, want = getattr(total, side)[p], getattr(node.group, side)[p]
            if abs(got - want) > TOLERANCE * max(abs(got), abs(want)):
                return (f"filtered to its group, its {name} is {float(got):,.6g} in {when}, the group's {float(want):,.6g} (the filter cuts otherwise "
                        f"than the group: a guard, a dimension through a bridge)")
    return None


def _children(node: Node, chosen: Driver, change: Fraction, min_share: float,
              branches: int) -> tuple[list[tuple[Any, Fraction, Side, Fraction, float | None]], list[tuple[Any, Fraction, float]]]:
    """The groups of the chosen split that go down: a rate in both periods, a rate part (in the root's units) the way of
    the root's change and at least min_share of it, beyond the noise when it is checked (passing the false discovery rate
    correction over every group of the split); the largest first, at most
    `branches`. (key, weight, numbers, part, its half-width), and the groups left for the noise (key, part, half-width)."""
    o = chosen.outcome
    assert o.parts is not None
    sign = (change > 0) - (change < 0)
    k = len(chosen.parts)
    noise = o.noise.parts if o.noise is not None and o.noise.why is None and o.noise.parts else None
    out = []
    held = []
    level = o.noise.level if o.noise is not None else 0.95
    ps = [p_value(float(p.parts[-1]), h[k - 1], level) if noise is not None and (h := noise[n]) is not None and p.both and p.parts is not None
          else None for n, p in enumerate(o.parts)]
    family = correct(ps, 1 - level) if noise is not None else None      # every group of the split is a test
    for n, (key, p, side) in enumerate(zip(o.keys, o.parts, o.sides)):
        if not p.both or p.parts is None:
            continue
        part = node.weight * p.parts[-1]
        if sign * part > 0 and sign * part >= Fraction(min_share) * abs(change):
            halves = noise[n] if noise is not None else None
            half = None if halves is None else float(node.weight) * halves[k - 1]
            if half is not None and family is not None and not family.passes(ps[n]):
                held.append((key, part, half))
            else:
                out.append((key, node.weight * p.weight, side, part, half))
    out.sort(key=lambda x: -sign * x[3])
    return out[:branches], held


def _child(node: Node, chosen: Driver, key: Any, weight: Fraction, side: Side, part: Fraction, shape: Shape, half: float | None) -> Node:
    """The request of a group one level down: the node's request filtered to the group, its measure the group's rate."""
    dims = chosen.dimension if isinstance(chosen.dimension, tuple) else (chosen.dimension,)
    keys = key if isinstance(chosen.dimension, tuple) else (key,)
    filters = {**node.body.get("filters", {}), **{d: ({"empty": True} if k is None else [k]) for d, k in zip(dims, keys)}}
    body = {**node.body, "filters": filters}
    if node.level == 0 and shape.kind == "volume":         # a sum against its volume: the group's rate is the sum over the volume
        formulas = dict(shape.formulas)
        body |= {"measures": [RATE_OF], "formulas": {**node.body.get("formulas", {}), RATE_OF: f"({formulas[NUM]}) / nullif(({formulas[DEN]}), 0)"}}
    return Node(node.level + 1, (*node.path, (chosen.dimension, key)), body, None, weight, side, part, half)


def _name(node: Node) -> str:
    return " & ".join(f"{label(d)} = {shown(k)}" for d, k in node.path) or ROOT


def _row(node: Node, chosen: Driver | None, found: Scan, shape: Shape, asked: bool) -> tuple[Any, ...]:
    """A node's row: its path, the dimension it splits by, its measure in both periods, its weight and its parts in the
    root's units (with the noise, their intervals after)."""
    w = node.weight
    start, end = found.whole[1].whole if found.whole is not None else (None, None)
    part = node.part if node.part is not None else found.change
    volume: tuple[float | None, ...] = ()
    if shape.factors == 3:
        volume = (float(chosen.parts[0]) if chosen is not None and node.level == 0 else None,)
    head = (node.level, _name(node), None if chosen is None else label(chosen.dimension), None if chosen is None else chosen.groups, start, end, float(w))
    if chosen is None:
        return (*head, *volume, None, None, None if part is None else float(part), None, None, None, *(_bounds(node, None, found, part, shape) if asked else ()))
    return (*head, *volume, float(chosen.parts[-2] * w), float(chosen.parts[-1] * w), None if part is None else float(part),
            None if chosen.top is None else shown(chosen.top), float(chosen.lift * w), None if chosen.explained is None else float(chosen.explained),
            *(_bounds(node, chosen, found, part, shape) if asked else ()))


def _bounds(node: Node, chosen: Driver | None, found: Scan, part: Fraction | None, shape: Shape) -> tuple[float | None, ...]:
    """A node's (volume,) mix, rate, part and top lift as low and high, in the root's units: its own split's intervals
    times its weight (the weights on its path taken as known); its part's, its group's rate part's above (the root's:
    the change's)."""
    w = float(node.weight)
    whole = found.whole[1].noise if found.whole is not None else None
    half = node.half if node.level else (whole.total[-1] if whole is not None and whole.why is None and whole.total else None)
    k = shape.factors

    def pair(v: float | None, h: float | None) -> tuple[float | None, float | None]:
        return (None, None) if v is None or h is None or math.isnan(h) else (v - h, v + h)
    if chosen is None or chosen.halves is None:
        own: list[tuple[float | None, float | None]] = [(None, None)] * (k + 1)
    else:
        own = [pair(float(chosen.parts[j]) * w, chosen.halves[j] * w) for j in range(k)] + [pair(float(chosen.lift) * w, chosen.halves[k] * w)]
    if k == 3 and node.level:
        own[0] = (None, None)
    mid = pair(None if part is None else float(part), half)
    return tuple(x for b in (*own[:k], mid, own[k]) for x in b)
