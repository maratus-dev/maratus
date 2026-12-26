"""The SQL a model holds, read another way wherever it reads some columns: a column of instants as its local time (zones.py), a
column with codes of missing answers without them (missing.py)."""
from __future__ import annotations

import re
from collections.abc import Callable, Collection
from dataclasses import replace
from typing import TYPE_CHECKING

from sqlglot import exp

from ..formula import READ, _parse, fill, placeholders
from .pair import THIS
from .refs import IDENT

if TYPE_CHECKING:
    from .objects import Dimension, Model


def with_columns(text: str, columns: Collection[str], tables: tuple[str, ...], read: Callable[[str], str]) -> str:
    """SQL written in the model with each of `columns` (plain, or qualified by one of `tables`) read as the SQL `read` gives for it; the
    text as it is when it reads none. {dimension} placeholders stay."""
    if not columns or set(columns).isdisjoint(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text)):       # a cheap test before parsing
        return text
    names: dict[str, str] = {}

    def mark(d: str) -> str:            # a placeholder as a name sqlglot parses, put back afterwards
        names[f"__zph{len(names)}"] = d
        return f"__zph{len(names) - 1}"
    filled = fill(text, mark) if placeholders(text) else text

    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and node.name in columns and node.table in ("", THIS, *tables):
            return _parse(read(node.sql(dialect=READ)))
        return node
    out = _parse(filled).transform(put).sql(dialect=READ)
    for k, d in names.items():
        out = re.sub(rf"\b{k}\b", "{" + d + "}", out)
    return out


def rewritten(model: Model, sql: Callable[[str, str], str]) -> Model:
    """The model with `sql(text, table)` in place of each SQL text it holds over a table's columns: a dimension's, a measure's expr and
    where, a funnel's steps, a fact's `date`, `dates`, `time` and `from` written as SQL, its `to`, `last_day`, `latest_end`, previous and next values, the `where` of these and of row numbers, pairs, counters,
    `ties`, the `where` of its sessions, `version` and `per` of its versions, watermark, the values and `where` of a fact of changes, the `where` and `ties` of a first or last value, an axis's `since`, the columns, `where` and `order` of a table of groups, the columns and `where` of a union's parts, a table's own `columns`. The columns it only names (a date, a key) are
    not SQL."""
    def moment(text: str, table: str) -> str:      # a column named alone is read by its name
        return text if not text or IDENT.fullmatch(text) else sql(text, table)
    facts = {n: replace(f, date=moment(f.date, f.table), time=f.time and moment(f.time, f.table),
                        dates=tuple((k, moment(v, f.table)) for k, v in f.dates), order_by=tuple(moment(x, f.table) for x in f.order_by),
                        end=sql(f.end, f.table) if f.end and f.until in ("to", "last_day") else f.end, latest_end=f.latest_end and sql(f.latest_end, f.table),
                        previous=tuple((k, sql(v, f.table)) for k, v in f.previous), next=tuple((k, sql(v, f.table)) for k, v in f.next),
                        fits=tuple((k, sql(w, f.table)) for k, w in f.fits),
                        pairs=tuple(replace(p, where=sql(p.where, f.table), expr=p.expr and sql(p.expr, f.table)) for p in f.pairs),
                        counters=tuple(replace(c, of=sql(c.of, f.table)) for c in f.counters),
                        ties=tuple((sql(x, f.table), down) for x, down in f.ties),
                        sessions=tuple(replace(s, where=s.where and sql(s.where, f.table)) for s in f.sessions),
                        versions=f.versions and replace(f.versions, version=tuple(moment(x, f.table) for x in f.versions.version), per=tuple(moment(x, f.table) for x in f.versions.per)),
                        watermark=sql(f.watermark, model.marked(f)) if f.watermark else f.watermark)
             for n, f in model.facts.items()}
    facts |= {n: replace(f, changes=replace(ch, values=tuple((k, sql(v, t)) for k, v in ch.values), where=ch.where and sql(ch.where, t)))
              for n, f in facts.items() if (ch := f.changes) is not None for t in [facts[ch.of].table]}
    groups = {n: replace(g, where=g.where and sql(g.where, t), order=tuple((sql(x, t), down) for x, down in g.order),
                         columns=tuple(replace(c, expr=c.expr and sql(c.expr, t), where=c.where and sql(c.where, t)) for c in g.columns))
              for n, g in model.groups.items() for t in [facts[g.of].table]}
    unions = {n: replace(u, parts=tuple(replace(p, where=p.where and sql(p.where, p.table), columns=tuple(
                  (c, x and sql(x, p.table)) for c, x in p.columns)) for p in u.parts)) for n, u in model.unions.items()}
    ent = model.entity
    if ent is not None:
        ent = replace(ent, axes={n: replace(a, since=sql(a.since, ent.table)) for n, a in ent.axes.items()})

    def dimension(d: Dimension) -> Dimension:
        expr = sql(d.expr, d.table) if d.table and d.expr and not d.measure else d.expr
        where, ties = d.take_where, d.ties
        if d.take and (f := facts.get(str(d.take_fact))) is not None:
            where, ties = where and sql(where, f.table), tuple((sql(x, f.table), down) for x, down in ties)
        return replace(d, expr=expr, take_where=where, ties=ties, of_facts=tuple((fn, sql(text, facts[fn].table)) for fn, text in d.of_facts))
    dims = {n: dimension(d) for n, d in model.dimensions.items()}
    dims = {n: replace(d, per_sql=dims[str(d.per)].sql) if d.per_sql and d.per in dims else d for n, d in dims.items()}
    measures = {n: replace(x, expr=x.expr and sql(x.expr, facts[x.fact].table), where=x.where and sql(x.where, facts[x.fact].table))
                if x.base and x.fact in facts else x for n, x in model.measures.items()}
    funnels = {n: replace(fn, steps=tuple((s, sql(c, facts[fn.fact].table)) for s, c in fn.steps),
                          exclude=tuple(replace(e, where=sql(e.where, facts[fn.fact].table)) for e in fn.exclude))
               for n, fn in model.funnels.items()}
    return replace(model, facts=facts, columns={t: tuple((n, sql(x, t)) for n, x in own) for t, own in model.columns.items()}, groups=groups, unions=unions, entity=ent, dimensions=dims, measures=measures, funnels=funnels)
