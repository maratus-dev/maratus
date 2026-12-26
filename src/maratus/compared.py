"""What a compiled statement compares, for the data profile's notes (data_notes.py, profile_notes.py): taken from the
request's measures as the statement resolves them, not from the request's text. A column is compared by the breakdown,
the request's `filters`, the filters and conditions of modifiers, a measure's own condition and formula, a
funnel's steps, an open row's cap and the groups of a nested measure or a trim; and the same again in every statement
inside: a nested measure's, a trim's ranking, the measure a dimension is made of, the condition of the model's min_group."""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace

from .filter_tree import FilterTree
from .formula import columns_in, dimensions_of, parse_formula
from .model import ENTITY, EVERY, Dimension, Model, each_of
from .model.total_rows import told_by
from .request import Query, Use
from .resolve import Inst, Resolver, _show
from .totals import small_groups

_OP = r"(?:=|<>|!=|<=|>=|<|>)"


@dataclass(frozen=True, slots=True)
class Walked:
    """An instance the statement counts: `asked`, the request's filters and breakdown apply to it (not the measure a
    dimension is made of, which is counted on its own); `ranking`, it ranks what a trim leaves out."""
    inst: Inst
    asked: bool = True
    ranking: bool = False


def _asked(model: Model, q: Query) -> Resolver:
    r = Resolver(model, q.guards, q.period)
    for name in dict.fromkeys([*q.measures, *(m for m, _ in q.having)]):
        r.ref(name)
    return r


def asked(model: Model, q: Query) -> list[Walked]:
    """The instances of the request's measures only, not of the statements inside."""
    return [Walked(i) for i in _asked(model, q).insts]


def walk(model: Model, q: Query) -> list[Walked]:
    """Every instance of the statement, each once: the request's, their trims' rankings, the inner ones of nested measures
    those of the measures that dimensions they read are made of (compared, or in the value they add up), the events windows are counted
    around, and those of the model's min_group where the statement merges small groups."""
    tops = [_asked(model, q)]
    if small_groups(model, q):
        tops.append(Resolver(model, q.guards, q.period))
        for r in parse_formula(str(model.min_group), frozenset(model.measures)).refs:
            tops[-1].ref("@".join([r.name, *r.mods]))
    todo = [(top, Walked(i)) for top in tops for i in top.insts]
    out: dict[Walked, None] = {}
    made: set[str] = set()
    named = list(q.by)

    def alone(ref: str) -> list[tuple[Resolver, Walked]]:
        """The instances of a measure the statement counts in no request's context."""
        r = Resolver(model, q.guards, q.period)
        r.ref(ref)
        return [(r, Walked(i, asked=False)) for i in r.insts]
    while todo or named:
        while named:
            d = named.pop()
            x = model.dimensions.get(d)
            if x is None or d in made:
                continue
            made.add(d)
            named += made_from(x)
            if x.measure:
                todo += alone(x.measure)
        if not todo:
            continue
        at, w = todo.pop()
        if w in out:
            continue
        out[w] = None
        i = w.inst
        if i.anchor and (events := each_of(i.anchor)):
            todo += alone(events)
        if i.trim:
            todo.append((at, Walked(i.trim[1], w.asked, True)))
        if i.per and not model.measures[i.measure].base:
            inner = at.inner(i)[1]
            todo += [(inner, Walked(j, w.asked, w.ranking)) for j in inner.insts]
        named += _named(model, q, w)
    return list(out)


def _named(model: Model, q: Query, w: Walked) -> list[str]:
    """The dimensions one instance reads, beside the breakdown: those it compares, and those in the value it adds up (`amount * {usd_rate}`)."""
    x = model.measures[w.inst.measure]
    return [*(d for d, _ in _read(model, q, w)), *dimensions_of(x.expr if x.base else None)]


def made_from(d: Dimension) -> list[str]:
    """The dimensions a dimension reads itself: those its expression is over, the key it has a value per, the condition of a first or last value."""
    return [*d.over, *([d.per] if d.per else []), *dimensions_of(d.take_where)]


def dims_read(model: Model, q: Query, walked: list[Walked]) -> list[str]:
    """Every dimension the statement reads, each once: the breakdown's, those of its instances (`walked`), and those they are made from."""
    todo = [*q.by, *(d for w in walked for d in _named(model, q, w))]
    out: dict[str, None] = {}
    for name in todo:           # grows
        if name not in out and (d := model.dimensions.get(name)) is not None:
            out[name] = None
            todo += made_from(d)
    return list(out)


def _read(model: Model, q: Query, w: Walked) -> Iterator[tuple[str, bool]]:
    """(dimension, compared with a number) of what one instance compares, beside the breakdown."""
    i, x = w.inst, model.measures[w.inst.measure]
    f = model.facts[str(x.fact)] if x.fact else None
    if w.asked:
        yield from ((d, _numbers(a.one_of, a.none_of, a.between, (a.above, a.below))) for d, a in q.filters if d not in i.ignore)
        for c in q.filter_trees:
            if (kept := c.without(i.ignore)) is not None:
                yield from _leaves(kept)
    for name in i.filters:
        mod = model.modifiers[name]
        yield from ((d, _numbers(a.one_of, a.none_of, a.between, (a.above, a.below))) for d, a in mod.filters)
        yield from _placeholders(mod.where)
        if mod.per:
            yield mod.per, False
    if i.trim and (per := model.modifiers[i.trim[0]].per):
        yield per, False
    if i.per and i.per[2] != ENTITY:
        yield i.per[2], False
    yield from ((d, False) for d in x.pers if d != ENTITY)
    for sql in (x.where, x.expr if x.expr and "'" in x.expr else None, f.latest_end if f else None):
        yield from _placeholders(sql)
    if x.funnel:
        fn = model.funnels[x.funnel[0]]
        yield from ((d, False) for d in (fn.per, fn.hold) if d and d != ENTITY)
        for sql in (*(c for _, c in fn.steps), *(e.where for e in fn.exclude)):
            yield from _placeholders(sql)


def entity_values(model: Model, q: Query, walked: list[Walked], facts: Callable[[str], Iterable[str]]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """(fact, the dimensions from a measure with a value per entity) the rows of each fact are read by: in the breakdown, a filter, a condition or the
    value of a measure. A row whose entity the entity's table does not hold has none. `facts`: those a measure counts."""
    out: dict[str, dict[str, None]] = {}
    for w in walked:
        read = dims_read(model, q if w.asked else replace(q, by=()), [w])
        if values := [d for d in read if (x := model.dimensions[d]).measure and not x.per]:
            for name in facts(w.inst.measure):
                out.setdefault(name, {}).update(dict.fromkeys(values))
    return tuple((f, tuple(ds)) for f, ds in out.items())


def columns_told(model: Model, q: Query, walked: Iterable[Walked]) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    """(fact, measure, the columns its rows are told apart by) of every instance the statement counts: in the breakdown (not where total rows
    add it up), a condition, its value, the groups of a nested measure."""
    out: dict[tuple[str, str, tuple[str, ...]], None] = {}
    walked = list(walked)
    grouped = {d for w in walked for d in (*model.measures[w.inst.measure].pers, *([w.inst.per[2]] if w.inst.per else [])) if d != ENTITY}
    adds_up = q.totals or bool(q.subtotals)
    for w in walked:
        i, x = w.inst, model.measures[w.inst.measure]
        if not x.base or x.fact is None:
            continue
        f = model.facts[x.fact]
        keys = [] if adds_up or not w.asked or EVERY in i.whole else [k for k in q.by if k not in i.whole and (i.keep is None or k in i.keep)]
        dims = {*keys, *grouped, *(d for d, _ in _read(model, q, w)), *dimensions_of(x.expr)}
        texts = [t for t in (x.where, x.expr, *(model.modifiers[n].where for n in i.filters)) if t]
        columns = {c for d in dims for c in told_by(model, f, d)} | {c.lower() for t in texts for c in columns_in(t)}
        out[f.of or f.name, _show(i), tuple(sorted(columns))] = None
    return tuple(out)


def _leaves(w: FilterTree) -> Iterator[tuple[str, bool]]:
    if w.match is not None:
        d, a = w.match
        yield d, _numbers(a.one_of, a.none_of, a.between, (a.above, a.below))
    for part in w.parts:
        yield from _leaves(part)


def _numbers(*values: tuple[object, ...] | None) -> bool:
    return any(isinstance(v, (int, float)) and not isinstance(v, (bool, dt.date)) for vs in values if vs for v in vs)


def _with_number(sql: str, name: str) -> bool:
    """Whether the condition compares `name` (a placeholder or a column) with a number."""
    n = r"-?\d+(?:\.\d+)?"
    return bool(re.search(rf"(?:{name})\s*(?:{_OP}|(?:NOT\s+)?BETWEEN\s|(?:NOT\s+)?IN\s*\()\s*{n}|(?<![\w.']){n}\s*{_OP}\s*(?:{name})", sql, re.IGNORECASE))


def _placeholders(sql: str | None) -> Iterator[tuple[str, bool]]:
    if sql:
        yield from ((d, _with_number(sql, rf"\{{{re.escape(d)}\}}")) for d in dimensions_of(sql))


def compared(model: Model, q: Query, walked: list[Walked]) -> tuple[tuple[Use, ...], tuple[str, ...]]:
    """(the columns the statement compares, the facts it looks values up in): columns of dimensions (a dimension over
    dimensions by those it reads) and those a condition names itself, on its fact's table; a fact of a state or of a
    first or last value is read for the dimension, not counted, wherever the dimension is read (in the value of a measure too)."""
    dims: dict[tuple[str, bool], None] = {(d, False): None for d in q.by}
    raw: dict[Use, None] = {}
    for w in walked:
        dims.update(dict.fromkeys(_read(model, q, w)))
        i, x = w.inst, model.measures[w.inst.measure]
        if not x.fact:
            continue
        f = model.facts[x.fact]
        texts = [x.where, x.expr, f.latest_end, *(model.modifiers[n].where for n in i.filters)]
        if x.funnel:
            fn = model.funnels[x.funnel[0]]
            texts += [*(c for _, c in fn.steps), *(e.where for e in fn.exclude)]
        for sql in texts:
            if not sql:
                continue
            plain = re.sub(r"\{\w+\}", "NULL", sql)     # the placeholders are dimensions, told above
            for c in columns_in(plain):
                number = _with_number(plain, rf"(?<![\w.]){re.escape(c)}(?!\w)")
                if ("'" in plain or number) and not c.startswith("__"):
                    raw[Use(f"{f.table}.{c}", f.table, c, number=number, text="'" in plain)] = None
    out: dict[Use, None] = {}
    todo = list(dims)
    for name, number in todo:       # grows: the inputs of a dimension over dimensions join it
        if (d := model.dimensions.get(name)) is None:
            continue
        if d.over:
            todo += [(o, False) for o in d.over]
        elif not (d.measure or d.of_facts or d.value_type == "date"):
            out[Use(name, d.table, d.expr, number=number)] = None
    looked = [f for name in dims_read(model, q, walked) for f in (model.dimensions[name].state, model.dimensions[name].take_fact) if f]
    return (*out, *raw), tuple(dict.fromkeys(looked))
