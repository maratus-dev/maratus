"""A curve along a second time axis (docs/design/survival.md, "Along a second time axis"): survival(x, n) and projected(x)
by a key of `entity.axes` (hours since the sign-up) and a cohort key. Which cells a cohort has lived is told by its anchor
day and as_of, so the axis must count from the anchor in use; its steps start at 0 where those of life start at 1."""
from __future__ import annotations

from sqlglot import exp

from .builder import _Builder
from .calc_words import _calc
from .errors import Conflict
from .request import Query
from .resolve import Inst


def curve_axis(b: _Builder, q: Query, exprs: list[exp.Expr], merge: bool) -> int | None:
    """The position in `by` of the axis key the curves of the statement go along: None without a curve, without a cohort key,
    or with a step of life in `by` (they go along it). Refused where the cohort key does not say which cells are lived."""
    kinds = [k.kind for k in b.by]
    if "life" in kinds or "cohort" not in kinds or "axis" not in kinds or any(n in b.m.steps for n in q.like_by or ()):       # a level of subtotals that adds the step of life up has no curve
        return None
    calls = [c.kind for e in exprs for n in e.walk() if (c := _calc(n)) is not None and c.kind in ("survival", "projected")]
    if not calls:
        return None
    words = f"{calls[0]}(...)"
    if kinds.count("axis") > 1:
        raise Conflict(f"{words} goes along one key of an axis, and `by` has {' and '.join(k.name for k in b.by if k.kind == 'axis')}: keep one")
    j = kinds.index("axis")
    name, ent = b.by[j].name, b.m.entity
    base = (b.m.unzoned or b.m).entity
    assert ent is not None and base is not None
    if ent.anchor is None:            # refused with the measures that read the cohorts (lifeless)
        return None
    since = base.axes[b.m.axes[name][0].name].since
    if since != ent.anchor:
        anchor = next((a for a, column in ent.anchors.items() if column == since), None)
        ask = f'ask with "anchor": "{anchor}"' if anchor else f"name {since} in the model's entity.anchors and ask with that anchor"
        raise Conflict(f"{words} along {name}: which steps a cohort has lived is known from its anchor, {ent.anchor}, and {name} counts from "
                       f"{since}: {ask}")
    if q.period:
        raise Conflict(f"{words} along {name}: `period` cuts the days read, so a cohort's steps before and after it would look like steps without "
                       f"rows: choose the cohorts with `cohort` instead, and the last day with as_of")
    if merge or not q.fill:
        raise Conflict(f"{words} along {name} reads a lived step without rows as 0, and those rows are not added "
                       + (f"while groups are merged into one row: ask without {b.merger}" if merge else 'with "fill": false: leave it out'))
    return j


def refused_along(b: _Builder, kind: str, insts: list[Inst]) -> None:
    """The measures a curve along an axis does not read: those whose rows are not all of the entity's own days up to as_of,
    counted from the anchor (a cell would look lived and hold a part)."""
    if b.curve_axis is None:
        return
    for i in insts:
        why = ("a shift moves its rows' dates and as_of cuts them there" if i.shift or i.like else
               "a window over dates reads other days than the step's" if i.windowed else
               "@before and @after cut its days" if i.cut else
               "it is counted by an inner statement" if b.nest(i) else None)
        if why:
            raise Conflict(f"{kind}(...) along {b.by[b.curve_axis].name}: {i.measure}: {why}; along an axis a curve reads measures without it "
                           f"(along a step of life, life_day or life_week, it is built)")


__all__ = ["curve_axis", "refused_along"]
