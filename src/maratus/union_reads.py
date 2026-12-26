"""Which parts of a union the answer counts, for the notes of a part whose log skipped a month or ended before the others (profile_notes.py).

A union names the part of each row in a column (`service`). A part is not read where a condition of every measure on that column leaves it out: a filter
of the request, a filter or `where` of a modifier, the measure's own `where`. A condition is read when it compares the column, or the dimension
of it, with texts by =, <>, IN, NOT IN, a prefix, through AND and OR; any other leaves no part out."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TypeAlias

from sqlglot import exp

from .allowed import Allowed
from .builder.samples import _bases
from .compared import Walked
from .formula import AS_OF, _parse, fill
from .model import Fact, Model, TableUnion
from .request import Query

DIM = "__part_"             # a {dimension} of a condition as a column, for the parser

Parts: TypeAlias = tuple[tuple[str, tuple[str, ...]], ...]      # (fact on a union, the names of the parts the answer counts)


def parts_read(model: Model, q: Query, walked: Iterable[Walked]) -> Parts:
    """Per fact on a union, the parts some measure of the answer counts rows of."""
    out: dict[str, dict[str, None]] = {}
    for w in walked:
        for m in _bases(model, w.inst.measure):
            f = model.facts[m.fact] if m.fact else None
            if f is None or (u := model.united((log := model.log_of(f)).table)) is None:
                continue
            read = out.setdefault(f.name, {})
            for p in u.parts:
                if _counted(model, q, w, f, u, p.name, m.where) if log is f else _made(model, f, log, u, p.name):
                    read[p.name] = None
    return tuple((f, tuple(ps)) for f, ps in out.items())


def _counted(model: Model, q: Query, w: Walked, f: Fact, u: TableUnion, part: str, where: str | None) -> bool:
    """Whether the conditions of the instance may hold for a row of the part."""
    names = {d.name for d in model.dimensions.values() if d.table == f.table and d.expr.strip() == u.column and not d.bins and not d.take and not d.state}

    def passes(d: str, a: Allowed) -> bool:
        return d not in names or _allows(a, part)

    def may(text: str | None) -> bool:
        return not text or _may(_parse(fill(text, lambda d: "NULL" if d == AS_OF else DIM + d)), part, lambda c: (
            c.name.removeprefix(DIM) in names if c.name.startswith(DIM) else c.name == u.column and c.table in ("", f.table)))
    i = w.inst
    mods = [model.modifiers[n] for n in i.filters]
    asked = [c for x in q.filter_trees if (c := x.without(i.ignore)) is not None] if w.asked else []
    return (may(where) and all(may(x.where) and all(passes(d, a) for d, a in x.filters) for x in mods)
            and all(passes(d, a) for d, a in (q.filters if w.asked else ()) if d not in i.ignore) and all(c.holds(passes) for c in asked))


def _made(model: Model, f: Fact, log: Fact, u: TableUnion, part: str) -> bool:
    """Whether the rows of the part may be among those a fact on a table of groups, or of changes, is made of."""
    groups = model.grouped(f.table)
    where = groups.where if groups is not None else f.changes.where if f.changes is not None else None
    return not where or _may(_parse(where), part, lambda c: c.name == u.column and c.table in ("", log.table))


def _allows(a: Allowed, part: str) -> bool:
    """Whether a filter's values allow the name (its bounds are not looked at: a name is no number)."""
    return ((a.one_of is None or part in a.one_of) and (a.none_of is None or part not in a.none_of) and not a.empty
            and (a.prefix is None or part.startswith(a.prefix)))


def _may(x: exp.Expr, part: str, is_part: Callable[[exp.Column], bool]) -> bool:
    """Whether the condition may hold on a row of the part: False only when it surely does not."""
    def text(v: exp.Expr | None) -> str | None:
        return str(v.this) if isinstance(v, exp.Literal) and v.is_string else None

    def named(v: exp.Expr) -> bool:
        return isinstance(v, exp.Column) and is_part(v)
    match x:
        case exp.Paren():
            return _may(x.this, part, is_part)
        case exp.And():
            return _may(x.this, part, is_part) and _may(x.expression, part, is_part)
        case exp.Or():
            return _may(x.this, part, is_part) or _may(x.expression, part, is_part)
        case exp.EQ() | exp.NEQ():
            sides = (x.this, x.expression)
            value = next((text(b) for a, b in (sides, sides[::-1]) if named(a)), None)
            return value is None or (value == part) == isinstance(x, exp.EQ)
        case exp.In() if named(x.this):
            return (listed := _texts(x)) is None or part in listed
        case exp.Not(this=exp.In() as y) if named(y.this):
            return (listed := _texts(y)) is None or part not in listed
    return True


def _texts(x: exp.In) -> list[str] | None:
    """The texts of an IN list; None when it holds anything else (a query)."""
    values = x.expressions
    return [str(v.this) for v in values] if values and all(isinstance(v, exp.Literal) and v.is_string for v in values) else None
