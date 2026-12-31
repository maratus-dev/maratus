"""Which measures of a request have their rows looked at once it is answered (row_notes.py)."""
from __future__ import annotations

import re
from collections.abc import Collection

from sqlglot import exp

from .builder.samples import single
from .formula import parse_reference
from .model import Model
from .notes import NoteCode
from .request import Query, subtotaled
from .resolve import Inst, Resolver
from .rounding import places_asked
from .row_notes import RowChecks, ShareKind
from .whole_numbers import round_of

COUNTS = ("count", "count_distinct")
# a name (or a description) with one of these words says that the measure is a part of a whole; with "per" it is so many of one for one of another
RATE_WORDS = frozenset({"share", "rate", "conversion", "retention", "percent", "percentage", "pct", "proportion", "fraction", "ctr", "cr"})


def _called_a_rate(model: Model, name: str) -> bool:
    x = model.measures.get(name)
    words = set(re.findall(r"[a-z]+", f"{name} {x.description if x is not None else ''}".lower()))
    return not words.isdisjoint(RATE_WORDS) and "per" not in words


def _is_share(model: Model, ref: str) -> bool:
    """Whether the reference is `x@share(...)`, or a measure whose formula is one."""
    names = frozenset(model.measures)
    r = parse_reference(ref, names)
    if r is None:
        return False
    if any(m.lower().split("(")[0] == "share" for m in r.mods):
        return True
    text = model.measures[r.name].expr if model.measures[r.name].agg is None else None
    return text is not None and _is_share(model, text)


def _counts(model: Model, side: exp.Expr, insts: dict[str, Inst]) -> list[Inst] | None:
    """The instances one side of a quotient adds up, when it is counts and nothing else: no number scales it (100 * x)."""
    if any(not isinstance(n, (exp.Column, exp.Identifier, exp.Paren, exp.Add, exp.Nullif, exp.Coalesce, exp.Cast, exp.DataType, exp.Literal)) for n in side.walk()):
        return None
    if any(isinstance(n, exp.Literal) and not isinstance(n.parent, (exp.Nullif, exp.Coalesce)) for n in side.walk()):
        return None
    read = [insts[c.name] for c in side.find_all(exp.Column)]
    return read if read and all((i.per[1] if i.per else model.measures[i.measure].agg) in COUNTS for i in read) else None


def _over(e: exp.Expr) -> exp.Div | None:
    """The quotient a measure is, without the parentheses, the cast and the guard around it."""
    while isinstance(e, (exp.Paren, exp.Cast)) or (isinstance(e, exp.Case) and len(e.args["ifs"]) == 1 and e.args.get("default") is None):
        e = e.args["ifs"][0].args["true"] if isinstance(e, exp.Case) else e.this      # a guard's CASE
    return e if isinstance(e, exp.Div) else None


def _started(model: Model, e: exp.Expr, insts: dict[str, Inst]) -> str | None:
    """What to ask instead of a count of entities in the first n days of life over a count of the cohort (`players@D7 / new_players`, `retention@D7`: with days of life
    of its own or without), when the measure is one: day 0 is the day the life starts. None for any other measure."""
    if (q := _over(e)) is None:
        return None
    over, under = _counts(model, q.this, insts), _counts(model, q.expression, insts)
    if over is None or under is None or any(i.shift or i.over_dates for i in (*over, *under)) or len(over) != 1 or len(under) != 1:
        return None
    (i,), (whole,) = over, under
    x = model.measures[i.measure]
    if (x.agg != "count_distinct" or not x.fact or x.expr != model.facts[x.fact].entity or i.life is None or i.life.hours or i.life.first > 0 or i.life.last is None or i.life.last < 1
            or i.per or whole.per or (whole.measure, whole.filters) == (i.measure, i.filters)):
        return None
    return f"{i.measure}@life(1, {i.life.last})"


def _share_keys(model: Model, q: Query, e: exp.Expr, insts: dict[str, Inst]) -> tuple[str, ...]:
    """The keys of `by` whose share of the whole a measure multiplies: a product of measures in which one is divided by itself over all values of
    the key (`x / x@total(grade) * (pay - pay@shift(-1, year))`), an effect meant to be added up over the rows. None of a share alone: its rows add up to 1, as its total says."""
    if not any(n.this.find(exp.Column) and n.expression.find(exp.Column) for n in e.find_all(exp.Mul)):
        return ()
    keys: dict[str, None] = {}
    for d in e.find_all(exp.Div):
        over = [insts[c.name] for c in d.this.find_all(exp.Column) if c.name in insts]
        for whole in (insts[c.name] for c in d.expression.find_all(exp.Column) if c.name in insts):
            if whole.whole and any(i.measure == whole.measure and not i.whole for i in over):
                keys |= dict.fromkeys(k for k in q.by if k in whole.whole or whole.whole == ("*",))
    return tuple(keys)


def _quotient_of_counts(model: Model, e: exp.Expr, insts: dict[str, Inst]) -> bool:
    """Whether a measure is a count divided by a count, both of the same dates (a count over the same count a month before is a growth)."""
    if (q := _over(e)) is None:
        return False
    over, under = _counts(model, q.this, insts), _counts(model, q.expression, insts)
    return over is not None and under is not None and {(i.shift, i.window) for i in over} == {(i.shift, i.window) for i in under}


def _distinct(model: Model, i: Inst | None) -> bool:
    """Whether a measure is a distinct count whose total counts the rows' own values, each once: not a level read on a day, nor what a trim, a
    window over dates or a cut of the breakdown (@total, @by) makes of the total another set of rows."""
    if i is None or i.per or i.trim or i.over_dates or i.anchor or i.whole or i.keep is not None:
        return False
    x = model.measures[i.measure]
    return x.agg == "count_distinct" and x.on is None


def _is_number(e: exp.Expr) -> bool:
    n = e.unnest()
    return isinstance(n, exp.Literal) and not n.is_string


def _adds_up(model: Model, e: exp.Expr, insts: dict[Inst, str]) -> bool:
    """Whether a measure's value in a total is the sum of its values in the rows: sums and counts of rows, added, subtracted, times or over a number."""
    if (i := single(e, insts)) is not None:
        x = model.measures[i.measure]
        return x.agg in ("sum", "count") and x.on is None and not (i.per or i.trim or i.over_dates or i.whole) and i.keep is None
    match e:
        case exp.Paren() | exp.Neg():
            return _adds_up(model, e.this, insts)
        case exp.Add() | exp.Sub():
            return _adds_up(model, e.this, insts) and _adds_up(model, e.expression, insts)
        case exp.Mul() if _is_number(e.this):
            return _adds_up(model, e.expression, insts)
        case exp.Mul() | exp.Div():
            return _is_number(e.expression) and _adds_up(model, e.this, insts)
        case _:
            return False


def _rounded_sum(model: Model, r: Resolver, name: str) -> int | None:
    """The places a sum is rounded to in the answer, by its measure's `round` or by a formula that is `round(x, n)`; None for a measure that is not rounded, or no sum."""
    e = r.ref(name)
    n = places_asked(model, name)
    while isinstance(e, exp.Paren) and round_of(e) is None:
        e = e.this
    if (written := round_of(e)) is not None:
        e, n = written[0], written[1] if n is None else min(n, written[1])
    return n if n is not None and _adds_up(model, e, r.insts) else None


def row_checks(model: Model, q: Query, r: Resolver, said: Collection[NoteCode]) -> RowChecks:
    """`r`: a resolver of the request; `said`: the codes of the notes its answer has already."""
    # the rows of a bridge are said to add up to more (MANY_VALUES); an approximate count's rows may, by its error alone
    adding = q.totals and "MANY_VALUES" not in said and not q.approximate
    distinct = [n for n in q.measures if _distinct(model, single(r.ref(n), r.insts))] if adding else []
    # `having` and `limit` leave rows out that the total counts: another difference
    weighed = [(n, k) for n in q.measures if (k := _share_keys(model, q, r.ref(n), {a: i for i, a in r.insts.items()}))] if q.totals and not (q.having or q.limit or q.shown) else []
    # rows a total counts and the answer does not show: another difference again
    whole = (q.totals or subtotaled(q)) and not ((q.having or (q.limit and not q.others)) and not q.shown) and not {"MANY_VALUES", "TOTALS_WIDER"} & set(said)
    rounded = tuple((n, places) for n in q.measures if (places := _rounded_sum(model, r, n)) is not None) if whole else ()
    shares: list[tuple[str, ShareKind]] = []
    started: list[tuple[str, str]] = []
    for name in q.measures:
        ref = parse_reference(name, frozenset(model.measures))
        if ref is None:
            continue
        if (instead := _started(model, r.ref(name), {a: i for i, a in r.insts.items()})) is not None:
            started.append((name, instead))
        if _is_share(model, name):
            shares.append((name, "part"))
        elif _called_a_rate(model, ref.name):
            e = r.ref(name)
            if _quotient_of_counts(model, e, {a: i for i, a in r.insts.items()}):
                shares.append((name, "counts"))
    return RowChecks(tuple(shares), tuple(started), tuple(distinct), rounded, q.by if rounded else (), tuple(weighed))
