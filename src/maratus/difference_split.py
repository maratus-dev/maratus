"""A difference's parts split inside the measure (docs/design/difference.md, "A difference inside a formula"): by the terms of
its formula (`formula`), or in the totals row by the groups of the breakdown into mix and rate (`mix`).

Each part of the difference is its difference's change averaged over the orders of the differences (a Shapley value); here
every change it averages, between a step S and the step S + i, is split again, among the formula's terms by their own
Shapley value over the formula, or among mix and rate as `mix_rate` splits two periods. Weighted as the part is, the
pieces add up to it: the Owen value, with the differences as the groups and the terms as the players within each. A
term that is itself a formula of measures is split again, down to its own terms (at most MAX_DEPTH levels, MAX_PIECES
pieces): the players nested as the formulas are, each level's share split within it as the level above splits (the
Owen value of a hierarchy of unions, Winter's), so a term's pieces add up to what the term gets one level up.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Literal

from sqlglot import exp

from .change import DEN, NUM, Side, decompose, split_request
from .define import with_defined
from .errors import Conflict, QueryError
from .formula import REF, parse_formula
from .model import Model, compare_of, is_share
from .notes import Note, NoteCode
from .request import key_of, parse, request_paths, with_formulas
from .shapley import weights

TERM = "__term"                          # the request's formulas of the terms, computed in every step
THROUGH = "through"                      # the column of the answer: the term or `mix` / `rate` a row of a part goes through
TOLERANCE = Fraction(1, 10 ** 9)         # the formula of the terms against the measure's own value, relative
MIX, RATE = "mix", "rate"
MAX_DEPTH = 3                            # levels of formulas a split goes down: the measure's, its terms', theirs
MAX_PIECES = 8                           # pieces of a part at most (2^n evaluations per change between two steps)
PLAYER = "__player"                      # a piece's column in the formula while its levels are put together

Mode = Literal["formula", "mix"]
Value = Fraction | None
Group = int | tuple["Group", ...]          # a piece (its number), or the pieces of one formula, nested as the formulas are


@dataclass(frozen=True, slots=True)
class Terms:
    """What each step computes besides its measure, and how a change splits: the formula's terms (`formula`), or the
    ratio's numerator and denominator by the groups of the breakdown (`mix`)."""
    mode: Mode
    labels: tuple[str, ...]                  # the terms as the answer names them: `revenue`, `orders`; `mix`, `rate`
    formulas: tuple[tuple[str, str], ...]    # the request's formulas the steps add: (__term0, revenue), ...
    tree: exp.Expr | None = None             # `formula`: the measure's formula down to its pieces, piece p the column __ref{p}
    slots: tuple[int, ...] = ()              # piece p -> the term (formula of the steps) whose value it takes
    group: Group = ()                        # `formula`: the pieces nested as the formulas are
    kept: tuple[str, ...] = ()               # terms that are formulas and are not split further, and why

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(name for name, _ in self.formulas)


def terms_of(model: Model, ends: tuple[dict[str, Any], dict[str, Any]], name: str | None, tail: Sequence[str], split: Any) -> Terms | None:
    """The terms of a split asked for (None: none), or the reason it is refused; `ends`: the first and the last step."""
    match split:
        case None:
            return None
        case "formula":
            q = parse(model, ends[0])
            return _formula(with_formulas(with_defined(model, q.define), q.formulas), name, tail)
        case "mix":
            return _mix(model, ends, name)
        case _:
            raise QueryError(f"difference: split is \"formula\" (each part by the terms of the measure's formula) or \"mix\" (the totals row's "
                             f"parts into mix and rate by the breakdown's groups), not {split!r}")


def _formula(model: Model, name: str | None, tail: Sequence[str]) -> Terms:
    if name is None:
        raise Conflict("difference: split formula takes one measure on both sides; two measures have two formulas with no terms in common, "
                       "so the measure's difference is one part")
    if tail:
        raise Conflict(f"difference: split formula of {name}@{'@'.join(tail)}: a share or a comparison at the end is not a formula of terms")
    x = model.measures[name]
    if x.base or x.nested or x.funnel or not x.expr:
        raise Conflict(f"difference: split formula: {name} is a base measure, a nested measure or a funnel's step, not a formula over measures; "
                       f"nothing to split")
    _arithmetic(parse_formula(str(x.expr), frozenset(model.measures)).tree, name)
    players: list[tuple[str, str]] = []
    kept: list[str] = []
    group, tree = _expand(model, name, (), "", 1, players, kept)
    if len(players) > MAX_PIECES:
        raise Conflict(f"difference: split formula: {name} goes down to {len(players)} pieces ({', '.join(label for label, _ in players)}), at most "
                       f"{MAX_PIECES}: split a measure of fewer terms")
    tree = tree.transform(lambda n: exp.column(REF + n.name[len(PLAYER):]) if isinstance(n, exp.Column) and n.name.startswith(PLAYER) else n)
    terms = list(dict.fromkeys(ref for _, ref in players))
    return Terms("formula", tuple(label for label, _ in players), tuple((f"{TERM}{j}", t) for j, t in enumerate(terms)), tree,
                 tuple(terms.index(ref) for _, ref in players), group, tuple(kept))


def _expand(model: Model, name: str, mods: tuple[str, ...], prefix: str, depth: int, players: list[tuple[str, str]],
            kept: list[str]) -> tuple[Group, exp.Expr]:
    """The pieces of a measure's formula (its terms, and the terms of those that are formulas of measures, down to
    MAX_DEPTH levels; a reference repeated in one formula is one piece) and the formula over them, a piece p the column
    __player{p}; `mods`: the modifiers of the reference, which go down to the terms as they go down to base measures."""
    f = parse_formula(str(model.measures[name].expr), frozenset(model.measures))
    local: dict[str, tuple[Group, exp.Expr]] = {}
    children: list[Group] = []
    shown: list[str] = []
    for r in f.refs:
        text = "@".join([r.name, *r.mods, *mods])
        shown.append(text)
        if text in local:
            continue
        why = _not_split(model, r.name, (*r.mods, *mods))
        if why is None and depth >= MAX_DEPTH:
            raise Conflict(f"difference: split formula: {prefix}{text} is a formula of measures {MAX_DEPTH} levels down; the split goes down at "
                           f"most {MAX_DEPTH} levels: split a measure nearer its base measures")
        if why is None:
            local[text] = _expand(model, r.name, (*r.mods, *mods), f"{prefix}{text} > ", depth + 1, players, kept)
        else:
            if why:
                kept.append(f"{prefix}{text} ({why})")
            local[text] = (len(players), exp.column(f"{PLAYER}{len(players)}"))
            players.append((prefix + text, text))
        children.append(local[text][0])

    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and node.name.startswith(REF):
            return exp.Paren(this=local[shown[int(node.name[len(REF):])]][1].copy())
        return node
    return tuple(children), f.tree.copy().transform(put)


def _not_split(model: Model, name: str, mods: tuple[str, ...]) -> str | None:
    """None when a term is a formula of measures to split further; else why not ("" for a base measure)."""
    x = model.measures.get(name)
    if x is None or x.base or x.nested or x.funnel or not x.expr:
        return ""
    if any(is_share(m) or compare_of(m) for m in mods):
        return "a share or a comparison"
    if x.guard:
        return f"its guard {x.guard} may leave it empty"
    try:
        _arithmetic(parse_formula(str(x.expr), frozenset(model.measures)).tree, name)
    except Conflict:
        return "a formula with more than + - * /, nullif and coalesce"
    return None


def _mix(model: Model, ends: tuple[dict[str, Any], dict[str, Any]], name: str | None) -> Terms:
    q = parse(model, ends[0])
    if len(q.by) != 1 or not q.totals:
        raise Conflict("difference: split mix splits the totals row by the groups of one dimension: give one dimension in `by` and \"totals\": true")
    paths = request_paths(model, {"measures": list(q.measures), "by": list(q.by), "formulas": dict(q.formulas)})
    if key_of(paths, q.by[0]).kind not in ("dimension", "stage"):
        raise QueryError(f"difference: split mix: {q.by[0]} is a calendar key, a step of life or a part of a date; the mix is of a dimension's groups (country, channel)")
    if name is None:
        raise Conflict("difference: split mix takes one measure on both sides, a ratio of sums: two measures have two numerators")
    shapes = []
    for reference in (name, *(str(body["measures"][0]) for body in ends)):      # the ratio, and each side as it is (a trim is refused)
        body = {"measures": [reference], "period": ["2000-01-01", "2000-01-01"], "formulas": ends[0].get("formulas", {}), "define": ends[0].get("define", {})}
        try:
            shapes.append(split_request(model, body, None)[1])
        except QueryError as e:
            raise type(e)(f"difference: split mix: {str(e).replace('mix_rate: ', '')}") from e
        if shapes[-1].kind != "ratio":         # a sum with the model's volume: three factors, not the ratio's two
            raise Conflict(f"difference: split mix: {reference} is a sum (its volume {shapes[-1].base} is the model's): the difference splits the mix and "
                           f"rate of a ratio of sums; split {reference} over its volume as a formula of the request instead")
    formulas = dict(shapes[0].formulas)
    return Terms("mix", (MIX, RATE), ((f"{TERM}0", formulas[NUM]), (f"{TERM}1", formulas[DEN])))


def _arithmetic(tree: exp.Expr, name: str) -> None:
    for node in tree.walk():
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Neg, exp.Paren, exp.Literal, exp.Column, exp.Identifier)):
            continue
        if isinstance(node, (exp.Nullif, exp.Coalesce)):
            continue
        what = node.sql_name() if isinstance(node, exp.Func) else type(node).__name__
        raise Conflict(f"difference: split formula: {name} uses {what}; the split evaluates + - * /, nullif and coalesce over its terms, and the "
                       f"value of anything else cannot be split by terms")


def evaluate(tree: exp.Expr, slots: Sequence[int], values: Sequence[Value]) -> Value:
    """The formula's value from its terms' values, in rationals; None where SQL's would be empty (a value empty, a
    division by 0 outside nullif, nullif of its second argument)."""
    match tree:
        case exp.Paren():
            return evaluate(tree.this, slots, values)
        case exp.Column() if tree.name.startswith(REF):
            return values[slots[int(tree.name[len(REF):])]]
        case exp.Literal() if not tree.is_string:
            return Fraction(str(tree.this))
        case exp.Neg():
            v = evaluate(tree.this, slots, values)
            return None if v is None else -v
        case exp.Nullif():
            a, b = evaluate(tree.this, slots, values), evaluate(tree.expression, slots, values)
            return None if a is None or a == b else a
        case exp.Coalesce():
            for e in (tree.this, *tree.expressions):
                if (v := evaluate(e, slots, values)) is not None:
                    return v
            return None
        case exp.Add() | exp.Sub() | exp.Mul() | exp.Div():
            a, b = evaluate(tree.this, slots, values), evaluate(tree.expression, slots, values)
            if a is None or b is None:
                return None
            if isinstance(tree, exp.Div):
                return None if b == 0 else a / b
            return a + b if isinstance(tree, exp.Add) else a - b if isinstance(tree, exp.Sub) else a * b
    raise QueryError(f"difference: split formula: cannot evaluate {tree.sql('duckdb')}")


def exact(v: Any) -> Value:
    """A value read as a rational; None for empty and NaN."""
    if v is None:
        return None
    f = float(v)
    return Fraction(f) if math.isfinite(f) else None


def owen(k: int, n: int, piece: Callable[[int, int], list[Any] | None]) -> list[list[Any]] | None:
    """The part of each of k differences split into n pieces: the sum over the steps S without difference i of S's
    weight times piece(S, i), the pieces of the change from step S to S + i; None where a change cannot be split."""
    w = weights(k)
    out: list[list[Any]] = [[Fraction(0)] * n for _ in range(k)]
    for i in range(k):
        for on in range(1 << k):
            if on >> i & 1:
                continue
            got = piece(on, i)
            if got is None:
                return None
            for j in range(n):
                out[i][j] += w[on.bit_count()] * got[j]
    return out


def by_terms(t: Terms, terms: Sequence[Sequence[Value]], value: Sequence[Value], k: int) -> tuple[list[list[Fraction]] | None, str | None]:
    """`formula`: the parts split by the pieces, from each step's terms and measure; None and why when not given."""
    assert t.tree is not None
    tree = t.tree
    for on, (xs, v) in enumerate(zip(terms, value)):
        f = evaluate(tree, t.slots, xs) if all(x is not None for x in xs) else None
        if f is None or v is None:
            return None, f"a step has no value of the formula ({_step(on)})"
        if abs(f - v) > TOLERANCE * max(abs(f), abs(v), Fraction(1, 10 ** 12)):
            return None, f"the formula of the terms gives {float(f):,.6g} and the measure {float(v):,.6g} ({_step(on)})"
    out = terms_split(t, terms, k)
    return (out, None) if out is not None else (None, "a mix of two steps' terms divides by 0")


def terms_split(t: Terms, terms: Sequence[Sequence[Any]], k: int) -> list[list[Any]] | None:
    """The parts split by the pieces (the Owen value of by_terms), with no check of the terms against the measure: the
    numbers are Fractions, or numbers that carry their derivatives (difference_split_noise.py); None where a change cannot
    be split."""
    assert t.tree is not None
    tree, n = t.tree, len(t.labels)
    every = list(range(n))

    def piece(on: int, i: int) -> list[Any] | None:
        a, b = [terms[on][j] for j in t.slots], [terms[on | 1 << i][j] for j in t.slots]
        game: dict[int, Any] = {}

        def v(mask: int) -> Any:
            if mask not in game:
                game[mask] = evaluate(tree, every, [b[p] if mask >> p & 1 else a[p] for p in every])
            return game[mask]
        if any(v(mask) is None for mask in range(1 << n)):
            return None
        got = nested(t.group, 0, v)
        return [got.get(p, Fraction(0)) for p in every]
    return owen(k, n, piece)


def nested(group: Group, base: int, v: Callable[[int], Value]) -> dict[int, Fraction]:
    """The change v(base + the group's pieces) - v(base) split among the group's pieces: among its members by Shapley,
    every set R of the other members weighted as Shapley weighs it, then within each member the same way with R's
    pieces in the base (Winter's value of nested unions; a flat group is Shapley's). The pieces add up to the change."""
    if isinstance(group, int):
        after, before = v(base | 1 << group), v(base)
        assert after is not None and before is not None
        return {group: after - before}
    w = weights(len(group))
    out: dict[int, Fraction] = {}
    for j, member in enumerate(group):
        others = [g for jj, g in enumerate(group) if jj != j]
        for r in range(1 << len(others)):
            mask = base
            for q, g in enumerate(others):
                if r >> q & 1:
                    mask |= _mask(g)
            for p, x in nested(member, mask, v).items():
                out[p] = out.get(p, Fraction(0)) + w[r.bit_count()] * x
    return out


def _mask(group: Group) -> int:
    return 1 << group if isinstance(group, int) else sum((_mask(g) for g in group), 0)


def by_mix(groups: Sequence[Sequence[tuple[Value, Value]]], whole: Sequence[tuple[Value, Value, Value]],
           k: int) -> tuple[list[list[Fraction]] | None, tuple[NoteCode, str] | None]:
    """`mix`: the totals row's parts split into mix and rate, from each step's groups (a, b) and the whole (measure, a,
    b); None and why when not given. groups[g][on] are group g's a and b in step on (0 where it has no row)."""
    for on, (v, a_all, b_all) in enumerate(whole):
        a = sum((g[on][0] or Fraction(0) for g in groups), Fraction(0))
        b = sum((g[on][1] or Fraction(0) for g in groups), Fraction(0))
        if a_all is None or b_all is None or _far(a, a_all) or _far(b, b_all):
            said = f"the groups add up to {float(a):,.6g} over {float(b):,.6g}, the whole is {_shown(a_all)} over {_shown(b_all)}"
            return None, ("SPLIT_NOT_ADDITIVE", f"{said} ({_step(on)}): a row is in several groups")
        if v is not None and b_all and _far(a_all / b_all, v):
            return None, ("SPLIT_NOT_ADDITIVE", f"the measure is {float(v):,.6g}, its numerator over its denominator {float(a_all / b_all):,.6g} ({_step(on)})")
        if not b_all:
            return None, ("SPLIT_EMPTY", f"the denominator is 0 over all the groups ({_step(on)})")
        if any(not g[on][1] and g[on][0] for g in groups):
            return None, ("SPLIT_NO_BASE", f"a group has a numerator without a denominator ({_step(on)})")
    out = mix_split(groups, k)
    return (out, None) if out is not None else (None, ("SPLIT_EMPTY", "the denominator is 0 over all the groups in a step"))


def mix_split(groups: Sequence[Sequence[tuple[Any, Any]]], k: int) -> list[list[Any]] | None:
    """The totals row's parts split into mix and rate (by_mix) with no checks: the numbers are Fractions, or numbers
    that carry their derivatives (difference_split_noise.py); None where a step's denominator is 0 over all the groups."""
    def piece(on: int, i: int) -> list[Any] | None:
        sides = [Side((None, None), (g[on][0] or Fraction(0), g[on | 1 << i][0] or Fraction(0)), (g[on][1] or Fraction(0), g[on | 1 << i][1] or Fraction(0)))
                 for g in groups]
        split = decompose(sides, 2)
        if split is None:
            return None
        parts, _ = split
        return [sum((p.parts[j] for p in parts if p.parts is not None), Fraction(0)) for j in (0, 1)]
    return owen(k, 2, piece)


def split_parts(t: Terms | None, k: int, cells: dict[tuple[Any, ...], list[tuple[Value, ...]]],
                width: int) -> tuple[dict[tuple[Any, ...], list[list[Fraction]]], list[Note]]:
    """The split of each row's parts (formula: every row; mix: the totals row) from each step's values in the row (the
    measure, then its terms), and a note on the rows not split."""
    if t is None:
        return {}, []
    out: dict[tuple[Any, ...], list[list[Fraction]]] = {}
    why: list[tuple[NoteCode, str]] = []
    if t.mode == "formula":
        for key, c in cells.items():
            split, reason = by_terms(t, [x[1:] for x in c], [x[0] for x in c], k)
            if split is not None:
                out[key] = split
            elif reason is not None:
                why.append(("DIFFERENCE_SPLIT", reason))
    else:
        groups = [c for key, c in cells.items() if not any(key[width:])]
        for key, c in cells.items():
            if any(key[width:]):
                split, unsplit = by_mix([[(x[1], x[2]) for x in g] for g in groups], [(x[0], x[1], x[2]) for x in c], k)
                if split is not None:
                    out[key] = split
                elif unsplit is not None:
                    why.append(unsplit)
    if not why:
        return out, []
    code, text = why[0]
    rows = "the totals row" if t.mode == "mix" else f"{len(why)} of {len(cells)} rows"
    return out, [Note(code, f"difference: the parts of {rows} are not split: {text}")]


def split_note(t: Terms, measure: str, by: Sequence[str]) -> Note:
    if t.mode == "formula":
        deeper = any(not isinstance(g, int) for g in t.group) if isinstance(t.group, tuple) else False
        return Note("DIFFERENCE_SPLIT", f"difference: each part split by the terms of {measure}'s formula ({', '.join(t.labels)}"
                                    f"{'; a term that is a formula split by its own terms, `a > b`' if deeper else ''}): every change between two "
                                    f"steps the part averages split among the terms by their Shapley value over the formula"
                                    f"{', and within a term among its own terms the same way' if deeper else ''}, weighted as the part "
                                    f"(the Owen value); the terms' parts add up to the part"
                                    + (f"; not split further: {'; '.join(t.kept)}" if t.kept else ""))
    return Note("DIFFERENCE_SPLIT", f"difference: in the totals row each part split into mix (the shares of {by[0]}'s groups in {measure}'s denominator "
                                f"moved, each counted against the whole's rate) and rate (each group's own {measure} moved), every change between "
                                f"two steps split as mix_rate splits two periods, weighted as the part")


def _far(a: Fraction, b: Fraction) -> bool:
    return abs(a - b) > TOLERANCE * max(abs(a), abs(b), Fraction(1, 10 ** 12))


def _shown(v: Value) -> str:
    return "empty" if v is None else f"{float(v):,.6g}"


def _step(on: int) -> str:
    return f"step {on}" if on else "the start"


