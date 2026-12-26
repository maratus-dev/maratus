"""A nested measure with `agg: mix` or `agg: rate`: the part of a ratio's change that comes from its groups' shares moving, or from each group's own
ratio moving, added up over the groups of `per` (docs/design/change.md, "The split in a request"; SEMANTICS section 5)."""
from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass

from sqlglot import exp

from ..formula import REF, Formula, FormulaError, parse_formula, parse_reference
from .checks import _not_a_sum, refs_under
from .measures import Measure
from .objects import Fact, Model, ModelError
from .quantile_bins import entity_value
from .refs import compare_args, like_of, scope_name
from .total_rows import told_apart
from .versions import tells_versions

SIZE = "__size"      # beside a group's part, its terms added up without their signs: what the noise of the part is measured against (split_size)
CANCELLED = 1e-10    # of the size: parts that add up to no more than this are 0. Sums of doubles were off by up to 5e-13 over 50 M rows (change.md)


@dataclass(frozen=True, slots=True)
class Change:
    """What a split reads: the ratio a / b (formulas over the model's measures), the modifiers on it, and the shift it is compared with."""
    ratio: str
    mods: tuple[str, ...]
    shift: str
    a: str
    b: str


def bare(e: exp.Expr) -> exp.Expr:
    """An expression without the parentheses around it."""
    while isinstance(e, exp.Paren):
        e = e.this
    return e


def halves(f: Formula) -> tuple[exp.Expr, exp.Expr] | None:
    """(a, b) of a formula a / b, b taken out of nullif(b, 0); None for another formula."""
    top = bare(f.tree)
    if not isinstance(top, exp.Div):
        return None
    b = bare(top.expression)
    if isinstance(b, exp.Nullif) and isinstance(zero := bare(b.expression), exp.Literal) and float(zero.this) == 0:
        b = bare(b.this)
    return top.this, b


def written(tree: exp.Expr, f: Formula, mods: tuple[str, ...] = ()) -> str:
    """A part of a parsed formula as a formula again: each placeholder the reference it stands for, with `mods` on top of its own."""
    def ref(m: re.Match[str]) -> str:
        r = f.refs[int(m[1])]
        return "@".join([r.name, *r.mods, *mods])
    return re.sub(rf"\b{REF}(\d+)\b", ref, tree.sql(dialect="duckdb"))


def change_of(measures: dict[str, Measure], x: Measure) -> Change:
    """The change a split measure names in `of` (`arpu@paid@delta(-1, month)`); ModelError when it is not the change of a ratio."""
    what, names = f"measure {x.name}: agg: {x.split}", frozenset(measures)
    try:
        ref = parse_reference(str(x.of), names)
    except FormulaError as e:
        raise ModelError(f"measure {x.name}: of: {e}") from e
    if ref is None:
        raise ModelError(f"measure {x.name}: of: {x.of!r} is not a reference to a measure")
    compared = [(m, args) for m in ref.mods if (args := compare_args(m)) is not None]
    if len(compared) != 1 or compared[0][1][0] != "delta":
        raise ModelError(f"{what} splits a change: `of` is a ratio with @delta(n, unit) ({ref.name}@delta(-1, year)); the part in percent is a formula of "
                         f"it over {ref.name}@shift(n, unit)")
    mark, (_, n, unit) = compared[0]
    mods = tuple(m for m in ref.mods if m != mark)
    if any(like_of(m) is not None for m in mods):
        raise ModelError(f"{what}: not built over like-for-like (@same_entities); engine.mix_rate takes it")
    y = measures[ref.name]
    f = None if y.base or y.nested or y.funnel or y.expr is None else parse_formula(y.expr, names)
    parts = halves(f) if f is not None else None
    if f is None or parts is None:
        shown = f"agg: {y.agg}" if y.agg is not None else y.expr
        hint = "; write an average as a ratio of a sum and a count" if y.agg == "avg" else ""
        raise ModelError(f"{what}: {ref.name} is {shown}, not a ratio a / b of sums and counts, whose change has a mix and a rate{hint}")
    return Change(ref.name, mods, f"shift({n}, {unit})", written(parts[0], f), written(parts[1], f))


def split_formula(measures: dict[str, Measure], x: Measure) -> str:
    """The part of one group, as a formula over the measures: a and b of the group and, with @total(per), of the whole the groups divide.

    The group's share is b over the whole's b; the rate part is its ratio's change at the mean of its two shares (0 when it has a ratio in one period
    only), the mix part the rest of the change of a over the whole's b, counted against the mean of the whole's two ratios (Kitagawa's split). So
    rate + mix, added over the groups, is the change of the ratio whatever is empty."""
    (a1, a0, b1, b0), (all_a1, all_a0, all_b1, all_b0) = _sides(measures, x)
    s1, s0 = f"coalesce({b1}, 0) / nullif({all_b1}, 0)", f"coalesce({b0}, 0) / nullif({all_b0}, 0)"
    rate = f"(({s0}) + ({s1})) / 2 * coalesce({a1} / nullif({b1}, 0) - {a0} / nullif({b0}, 0), 0)"
    if x.split == "rate":
        return rate
    mean = f"({all_a1} / nullif({all_b1}, 0) + {all_a0} / nullif({all_b0}, 0)) / 2"
    return (f"coalesce({a1}, 0) / nullif({all_b1}, 0) - coalesce({a0}, 0) / nullif({all_b0}, 0) - ({rate}) - (({s1}) - ({s0})) * {mean}")


def _sides(measures: dict[str, Measure], x: Measure) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """a now and then, b now and then, of a group; and of the whole its groups divide."""
    c = change_of(measures, x)
    names, whole = frozenset(measures), scope_name("total", x.pers)

    def of(part: str, *more: str) -> str:
        f = parse_formula(part, names)
        return f"({written(f.tree, f, (*c.mods, *more))})"
    return (of(c.a), of(c.a, c.shift), of(c.b), of(c.b, c.shift)), (of(c.a, whole), of(c.a, c.shift, whole), of(c.b, whole), of(c.b, c.shift, whole))


def split_size(measures: dict[str, Measure], x: Measure) -> str:
    """The size of a group's part: the terms of its definition (SEMANTICS section 5) added up without their signs."""
    (a1, a0, b1, b0), (all_a1, all_a0, all_b1, all_b0) = _sides(measures, x)
    shares = " + ".join(f"abs(coalesce({b}, 0) / nullif({all_b}, 0))" for b, all_b in ((b1, all_b1), (b0, all_b0)))
    r1, r0 = f"abs({a1} / nullif({b1}, 0))", f"abs({a0} / nullif({b0}, 0))"
    if x.split == "rate":
        return f"({shares}) / 2 * coalesce({r1} + {r0}, 0)"
    ratios = f"coalesce({r1}, {r0}, 0) + coalesce({r0}, {r1}, 0) + abs({all_a1} / nullif({all_b1}, 0)) + abs({all_a0} / nullif({all_b0}, 0))"
    bare_ = " + ".join(f"CASE WHEN coalesce({b}, 0) = 0 THEN abs(coalesce({a}, 0) / nullif({all_b}, 0)) ELSE 0 END" for a, b, all_b in ((a1, b1, all_b1), (a0, b0, all_b0)))
    return f"({shares}) * ({ratios}) / 2 + {bare_}"


def check_split(model: Model, x: Measure) -> None:
    """The groups of a split add up to the whole, told from the model: `per` names dimensions that put each row in one group, and a and b are sums and
    counts of rows. What only the numbers tell (a distinct count of customers over the category they bought) is left to engine.mix_rate, which checks
    them in each answer."""
    c = change_of(model.measures, x)
    what = f"measure {x.name}: agg: {x.split}"
    if x.volume is not None or x.guard is not None:
        raise ModelError(f"{what} takes no {'volume' if x.volume is not None else 'guard'}: {c.ratio}'s own guard hides it where it hides the change")
    if (bad := next((p for p in x.pers if p not in model.dimensions), None)) is not None:
        raise ModelError(f"{what}: per {bad}: the groups whose shares move are those of dimensions (channel, grade)")
    for part, text in (("numerator", c.a), ("denominator", c.b)):
        f = parse_formula(text, frozenset(model.measures))
        why = next((w for r in f.refs if (w := _not_a_sum(model, r.name, (*r.mods, *c.mods))) is not None), None)
        if why is None and (not f.refs or not _sums(f.tree)):
            why = f"not a sum or a difference of sums and counts ({text})"
        reads = [(n, ms) for r in f.refs for n, ms in refs_under(model, r.name, (*r.mods, *c.mods))]
        why = why or next((w for n, _ in reads if (w := _overlaps(model, model.measures[n], x.pers)) is not None), None)
        if why is not None:
            raise ModelError(f"{what}: the {part} of {c.ratio}: {why}; engine.mix_rate checks on the numbers of an answer whether its groups add up")


def _sums(tree: exp.Expr) -> bool:
    """Whether every number of a formula multiplies or divides (100.0 * buyers): one that is added would be added once for each group."""
    return all(isinstance(bare_parent(n), (exp.Mul, exp.Div)) for n in tree.find_all(exp.Literal))


def bare_parent(e: exp.Expr) -> exp.Expr | None:
    """The node around an expression, parentheses and signs left out."""
    at = e.parent
    while isinstance(at, (exp.Paren, exp.Neg)):
        at = at.parent
    return at


def _overlaps(model: Model, y: Measure, pers: Collection[str]) -> str | None:
    """Why a measure's values in the groups of `pers` may not add up to its value over them all; None when they do."""
    if y.guard is not None:
        return f"{y.name} has a guard, which hides it in some groups"
    if y.funnel or (y.nested and y.agg != "sum"):
        return f"{y.name} is {'a step of a funnel' if y.funnel else f'a nested {y.agg}'}: one journey or group may be in two groups"
    if not y.base:
        return None
    fact = model.facts[str(y.fact)]
    for d in pers:
        dim = model.dimensions[d]
        if model.many(fact, dim):
            return f"a row of {fact.name} has several values of {d} (through a bridge)"
        if tells_versions(model, fact, d) or told_apart(model, fact, d):
            return f"{d} tells kinds of rows of {fact.name} that are not parts of one whole"
        if y.agg == "count_distinct" and not (_per_entity(fact, y) and entity_value(model, dim, fact)):
            return f"{y.name} is a distinct count, and one value of it may be in two groups of {d}"
    return None


def _per_entity(fact: Fact, y: Measure) -> bool:
    """Whether each value a distinct count counts belongs to one entity: the entity itself, or a value the model says so of."""
    return y.one_entity_per_value or (fact.entity is not None and re.fullmatch(rf"\s*(?:\w+\.)?{re.escape(fact.entity)}\s*", str(y.expr or "")) is not None)
