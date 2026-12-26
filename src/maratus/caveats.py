"""CAVEAT: an author's warning (`caveat` of a measure, a fact or a dimension) on every answer that reads what it is
written on (docs/design/caveats.md). What an answer reads is taken from the request as the statement resolves it: the
measures it names, through formulas, nested measures, guards and the measures trims rank by; the dimensions it breaks
down, filters or is made of; and the facts those count, down to the facts their rows are made of. The text is the
model's, data shown as written, as a label is."""
from __future__ import annotations

import re
from collections.abc import Iterable

from .compared import Walked, _read, made_from, walk
from .formula import dimensions_of, parse_formula, parse_reference
from .model import ENTITY, Fact, Model, named_mods
from .model.params import reads
from .notes import Note
from .request import Query
from .totals import small_groups

DAY_TEXT = re.compile(r"\d{4}-\d{2}-\d{2}")


def caveat_notes(model: Model, q: Query, walked: list[Walked] | None = None, extra: Iterable[str] = ()) -> list[Note]:
    """One note per caveat text, naming everything read that carries it. `walked`: the instances of the statement, when
    the caller has them for this model and request; `extra`: dimensions read beside the request's (the columns of the
    rows behind a cell)."""
    if not any(x.caveat for group in (model.measures, model.facts, model.dimensions) for x in group.values()):
        return []
    walked = walk(model, q) if walked is None else walked
    measures, dimensions, facts = read_by(model, q, walked, extra)
    said: dict[str, list[str]] = {}
    for kind, name, text in (*(("measure", n, model.measures[n].caveat) for n in measures), *(("fact", f.name, f.caveat) for f in facts),
                             *(("dimension", n, model.dimensions[n].caveat) for n in dimensions)):
        if text:
            said.setdefault(text, []).append(f"{kind} {name}")
    return [Note("CAVEAT", f"the model's caveat on {', '.join(on)}: {text}") for text, on in said.items()]


def default_date_notes(model: Model, q: Query, walked: list[Walked]) -> list[Note]:
    """PARAMETER_DEFAULT: a parameter that is a date (by its default, a text YYYY-MM-DD), read by the answer and not given by the request, whose default is
    another day than `as_of`: ages counted on 2021-11-19 beside stays known on 2020-12-31. Parameters of other kinds are choices, not days."""
    given, written = dict(q.params), model.unbound
    days = {n: str(x.default) for n, x in model.parameters.items() if n not in given and DAY_TEXT.fullmatch(str(x.default)) and str(x.default) != str(q.as_of)}
    if not days or written is None:
        return []
    measures, dimensions, _ = read_by(model, q, walked, ())
    texts = [*((n, x.expr) for n in dimensions if (x := written.dimensions.get(n)) is not None),
             *((n, sql) for n in measures if (m := written.measures.get(n)) is not None for sql in (m.expr, m.where)),
             *((f"@{n}", mod.where) for n in dict.fromkeys(n for w in walked for n in w.inst.filters) if (mod := written.modifiers.get(n)) is not None)]
    readers: dict[str, dict[str, None]] = {}
    for name, sql in texts:
        for p in reads(sql):
            readers.setdefault(p, {})[name] = None
    return [Note("PARAMETER_DEFAULT", f"{p} = {day}, its default: the request does not give it, {', '.join(readers[p])} {'reads' if len(readers[p]) == 1 else 'read'} it, and the answer "
                                      f"is as of {q.as_of}; give it in `filters` ({{\"{p}\": \"{q.as_of}\"}}) to count from that day") for p, day in days.items() if p in readers]


def read_by(model: Model, q: Query, walked: list[Walked], extra: Iterable[str]) -> tuple[list[str], list[str], list[Fact]]:
    """(measures, dimensions, facts) the answer reads, each once."""
    names = frozenset(model.measures)
    refs = [*q.measures, *(m for m, _ in q.having), *(w.inst.measure for w in walked)]
    if small_groups(model, q):
        refs += _names(str(model.min_group), names)
    dims = [*q.by, *(d for d, _ in q.filters), *(d for w in q.filter_trees for d in w.dims()), *extra]
    for w in walked:
        dims += [d for d, _ in _read(model, q, w)]
    measures: dict[str, None] = {}
    dimensions: dict[str, None] = {}
    done: set[str] = set()
    while refs or dims:          # both grow: a measure reads dimensions, a dimension may be made of a measure
        if refs:
            ref = refs.pop(0)
            if ref in done or (r := parse_reference(ref, names)) is None:
                continue
            done.add(ref)
            for mod in (model.modifiers[m] for m in named_mods(r.mods, model.modifiers) if m in model.modifiers):
                refs += [mod.measure] if mod.measure else []
                dims += mod.dims
            x = model.measures[r.name]
            measures[r.name] = None
            dims += [*(d for d in x.pers if d != ENTITY), *dimensions_of(x.where), *dimensions_of(x.expr if x.base else None)]
            refs += [str(x.of)] if x.nested else _names(str(x.expr), names) if not x.base else []
            refs += _names(x.guard, names) if q.guards and x.guard else []
        else:
            name = dims.pop(0)
            if name in dimensions or (d := model.dimensions.get(name)) is None:
                continue
            dimensions[name] = None
            dims += made_from(d)
            refs += [d.measure] if d.measure else []
    return list(measures), list(dimensions), _facts(model, measures, dimensions)


def _names(text: str, names: frozenset[str]) -> list[str]:
    """The references of a formula, each with its modifiers."""
    return ["@".join([r.name, *r.mods]) for r in parse_formula(text, names).refs]


def _facts(model: Model, measures: Iterable[str], dimensions: Iterable[str]) -> list[Fact]:
    """The facts the measures count and the dimensions are made of; a fact read by another date or relationship as the
    fact it is, and with it the facts its rows are made of (changes, groups, the parts of a union, the
    tables a table given by SQL reads)."""
    todo = [str(x.fact) for n in measures if (x := model.measures[n]).fact]
    for d in (model.dimensions[n] for n in dimensions):
        todo += [f for f in (d.state, d.take_fact) if f]
        todo += [g.of] if d.table and (g := model.grouped(d.table)) is not None else _asked(model, d.table) if d.table else []
    out: dict[str, Fact] = {}
    while todo:
        f = model.facts[todo.pop(0)]
        f = model.facts[f.of] if f.of else f
        if f.name in out:
            continue
        out[f.name] = f
        if (source := model.made_of(f)) is not None:
            todo.append(source.name)
        if (union := model.united(f.table)) is not None:
            todo += [p.name for p in union.parts if p.name in model.facts and model.facts[p.name].table == p.table]
        todo += _asked(model, f.table)
    return list(out.values())


def _asked(model: Model, table: str) -> list[str]:
    """The facts on the tables that the query of a table given by SQL reads; none for another table."""
    return [] if (q := model.queried(table)) is None else [f.name for f in model.facts.values() if f.of is None and f.table in q.reads]
