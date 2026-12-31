"""A SELECT over a SELECT over the model's table (Power BI wraps its queries so), WITH read as one, and MIN, MAX and
COUNT(DISTINCT ...) of keys (the range of a date slicer), which are such a SELECT over the values of the keys."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from sqlglot import exp

from .clauses import limit_of, offset_of
from .messages import Field, Notice
from .over import Over, Reader, Rows
from .plans import Order, Plan, through
from .reading import Refused
from .table import Table

Planned = Callable[[exp.Select, list[str]], Plan]


def nulls_first(o: exp.Ordered) -> bool:
    nf = o.args.get("nulls_first")
    return bool(o.args.get("desc")) if nf is None else bool(nf)


def inlined(tree: exp.Select) -> exp.Select:
    """WITH name AS (SELECT ...): each use of the name as the SELECT in parentheses."""
    tree = tree.copy()
    while (sel := next((s for s in tree.find_all(exp.Select) if s.args.get("with_")), None)) is not None:
        clause = sel.args["with_"]
        if clause.args.get("recursive"):
            raise Refused("WITH RECURSIVE is not supported over the model's table")
        clause.pop()
        ctes = clause.expressions
        for i, cte in enumerate(ctes):
            if cte.args["alias"].args.get("columns"):
                raise Refused(f"WITH {cte.alias}(...): new names for the columns are not supported: name each column in its SELECT")
            for scope in (*(c.this for c in ctes[i + 1:]), sel):
                for t in list(scope.find_all(exp.Table)):
                    if t.name == cte.alias and not t.db:
                        t.replace(exp.Subquery(this=cte.this.copy(), alias=exp.TableAlias(this=exp.to_identifier(t.alias or t.name, quoted=True))))
    return tree


def outer(sel: exp.Select, names: list[str], inner: Plan, table: Table, describe: bool) -> Plan:
    """An outer SELECT: one that picks, renames, orders and cuts the inner's columns leaves the rest to the engine; WHERE, GROUP BY, HAVING and
    expressions are computed over the inner's rows."""
    limit, offset = (None, 0) if describe else (limit_of(sel), offset_of(sel))
    order = sel.args["order"].expressions if sel.args.get("order") else []
    distinct = bool(sel.args.get("distinct"))
    if not any(sel.args.get(k) for k in ("where", "group", "having")) and (picked := _picked(sel, names, inner, order)) is not None:
        fields, sources, by = picked
        own = {n: s for (n, _), s in zip(((f.name, f) for f in fields), sources)}
        p = Plan(fields, sources, order=by, offset=offset, limit=limit, distinct=distinct, inner=inner, exact=inner.exact or distinct,
                 bare=frozenset(n for n, s in own.items() if s in inner.bare), counts=frozenset(n for n, s in own.items() if s in inner.counts))
        return through(p, inner, table)
    said = [p.unalias() for p in sel.expressions]
    if any(x.find(exp.Window) for x in (*said, *order)):
        raise Refused("window functions are not supported over a SELECT over the model's table: a running total or a rank is a formula of the request (running, rank)")
    grouped = sel.args.get("group") is not None or sel.args.get("having") is not None or any(x.find(exp.AggFunc) for x in (*said, *order))
    keys = [g.unnest() for g in sel.args["group"].expressions] if sel.args.get("group") else []
    rows = Rows(inner.fields, inner.exact, inner.bare, inner.counts)
    r, plain = Reader(rows, keys if grouped else None), Reader(rows)
    outs = [r.read(x) for x in said]
    by_ = []
    for o in order:
        x, i = o.this, None
        if isinstance(x, exp.Literal) and not x.is_string:
            i = int(x.this) - 1
            if not 0 <= i < len(outs):
                raise Refused(f"ORDER BY position {i + 1} is not in select list", "42P10")
        elif isinstance(x, exp.Column) and not x.table:
            i = next((i for i, p in enumerate(sel.expressions) if p.alias == x.name), None)
        by_.append(((outs[i] if i is not None else r.read(x)).of, bool(o.args.get("desc")), nulls_first(o)))
    over = Over(None if describe or sel.args.get("where") is None else plain.condition(sel.args["where"].this), tuple(plain.read(k).of for k in keys) if grouped else None,
                tuple(v.of for v in outs), None if describe or sel.args.get("having") is None else r.condition(sel.args["having"].this), tuple(by_))
    through_ = {n: x.name for n, x in zip(names, said) if isinstance(x, exp.Column) and not grouped}
    return Plan(tuple(Field(n, v.type) for n, v in zip(names, outs)), tuple(map(str, range(len(outs)))), offset=offset, limit=limit, distinct=distinct,
                inner=as_rows(inner), over=over, exact=grouped or distinct or inner.exact, bare=frozenset(n for n, c in through_.items() if c in inner.bare),
                counts=frozenset(n for n, c in through_.items() if c in inner.counts), notices=tuple(dict.fromkeys(r.notices)))


def as_rows(p: Plan) -> Plan:
    """The rows of a slicer's list when something is computed from them: the keys a measure has rows for, as of the day of the request, and all of them
    (the list is cut, and is of the dimension's own table)."""
    if p.values_of is None:
        return p
    if p.request is None:
        raise Refused(f"no measure is broken down by {p.values_of}: its values are listed, nothing is computed from them")
    return replace(p, values_of=None)


def _picked(sel: exp.Select, names: list[str], inner: Plan, order: list[exp.Ordered]) -> tuple[tuple[Field, ...], tuple[str, ...], tuple[Order, ...]] | None:
    """The columns and the order of an outer SELECT that names the inner's columns only; None: it computes something."""
    cols = {f.name: f for f in inner.fields}
    outs = []
    for name, p in zip(names, sel.expressions):
        x = p.unalias()
        if not isinstance(x, exp.Column) or x.name not in cols:
            return None
        outs.append((name, cols[x.name]))
    by = []
    for o in order:
        x = o.this
        name = x.name if isinstance(x, exp.Column) else ""
        if isinstance(x, exp.Column) and not x.table and name in names:             # an output's name goes before an inner column's
            name = outs[names.index(name)][1].name
        elif name not in cols:
            return None
        by.append(Order(name, bool(o.args.get("desc")), nulls_first(o)))
    return tuple(Field(n, f.type) for n, f in outs), tuple(f.name for _, f in outs), tuple(by)


def key_aggregates(sel: exp.Select, names: list[str], table: Table, plan: Planned) -> Plan | None:
    """MIN, MAX and COUNT(DISTINCT ...) of keys, None when the SELECT has none: an outer SELECT over the values of the keys that have rows. Without
    GROUP BY each output is asked by itself, so that a key beside it changes nothing."""
    order = list(sel.args["order"].expressions) if sel.args.get("order") else []
    spoken = [*sel.expressions, *([sel.args["having"].this] if sel.args.get("having") else []), *order]
    aggregates = [a for x in spoken for a in x.find_all(exp.AggFunc)]
    kinds = [{c.kind for x in a.find_all(exp.Column) if (c := table.column(x.name)) is not None} for a in aggregates]
    if not any(k and "measure" not in k for k in kinds):
        return None
    named = [c.name for x in spoken for c in x.find_all(exp.Column) if c.table]           # without a table: ORDER BY an output's name
    if measure := next((n for n in named if (t := table.column(n)) is None or t.kind == "measure"), None):
        raise Refused(f'MIN, MAX and COUNT(DISTINCT ...) of a key beside the measure "{measure}" are not supported: ask them in a SELECT of their own')
    for a in aggregates:
        if not isinstance(a, (exp.Min, exp.Max)) and not (isinstance(a, exp.Count) and isinstance(a.this, exp.Distinct)):
            raise Refused(f"{a.sql(dialect='postgres')}: the model's table has no rows to count; of a key, MIN, MAX and COUNT(DISTINCT ...); or name a measure, as MEASURE(orders)")
    if sel.args.get("group") is None and sel.args.get("having") is None and len(sel.expressions) > 1:
        parts = []
        for name, x in zip(names, sel.expressions):
            one = sel.copy()
            for k in ("order", "limit", "offset", "distinct"):
                one.set(k, None)
            one.set("expressions", [x.copy()])
            parts.append(_of_keys(one, [name], table, plan))
        limit, offset = limit_of(sel), offset_of(sel)
        return Plan(tuple(p.fields[0] for p in parts), tuple(map(str, range(len(parts)))), offset=offset, limit=limit, parts=tuple(parts), exact=True)
    return _of_keys(sel, names, table, plan)


def _of_keys(sel: exp.Select, names: list[str], table: Table, plan: Planned) -> Plan:
    wrapped = sel.copy()
    keys = [g.copy() for g in wrapped.args["group"].expressions] if wrapped.args.get("group") else []
    asked: list[exp.Expr] = []

    def named(x: exp.Expr) -> exp.Expr:
        """A key of the breakdown, or a column, as a column of the inner SELECT."""
        if x not in keys and not isinstance(x, exp.Column):
            return x
        if isinstance(x, exp.Column) and not x.table and x not in keys:
            return x                                          # ORDER BY an output's name
        if x not in asked:
            asked.append(x.copy())
        return exp.column(f"k{asked.index(x)}", table="keys")
    for part in ("expressions", "group", "having", "order"):
        given = wrapped.args.get(part)
        if given is not None:
            wrapped.set(part, [x.transform(named) for x in given] if isinstance(given, list) else given.transform(named))
    inner = exp.Select(expressions=[exp.alias_(x, f"k{i}") for i, x in enumerate(asked)], distinct=exp.Distinct(), from_=sel.args["from_"].copy())
    if sel.args.get("where") is not None:
        inner.set("where", sel.args["where"].copy())
    wrapped.set("where", None)
    values = plan(inner, [f"k{i}" for i in range(len(asked))])
    out = outer(wrapped, names, values, table, False)
    if values.request is None:
        return out
    return replace(out, notices=(*out.notices, Notice("01000", f"KEYS_WITH_ROWS: the values of a key counted here are those {values.request['measures'][0]} has rows for", severity="NOTICE")))
