"""What PostgreSQL's planner misjudges in the engine's statements, and the same SQL written so that it does not.

`apart`: a chain of subqueries keeps what each computes in a column of its own.

A subquery (or a CTE read once) without an aggregate, a window or a LIMIT is no step of PostgreSQL's plan: it is pulled up into the
query around it, and each of its columns is replaced by its expression wherever it is read. A chain whose every step reads a
column of the one before two or three times grows by that factor a step: the credible interval of a shrunk rate, its density at a
point of a grid, was an expression of tens of thousands of nodes computed for every point (docs/design/other-databases.md).
OFFSET 0 changes no row, and PostgreSQL pulls up no query that has it.

`first_rows`: the first row of each group, `row_number() OVER (...) = 1`, is one row in two hundred to PostgreSQL, whose default for
an equality it knows nothing of that is: of a few hundred customers' states one row, over which it nests loops. `<= 1` keeps
the same rows and is one in three."""
from __future__ import annotations

from collections import Counter
from typing import NamedTuple

from sqlglot import exp

from .walks import find

GROWN = 1000          # nodes more than written: a SELECT that would grow by more reads the queries it grows by as they are
STEP = ("group", "having", "distinct", "order", "limit", "offset")       # with one of these a query is a step of the plan


class Pulled(NamedTuple):
    """A query pulled up into the one that reads it, and its columns, each with the nodes of the expression that stands for it."""
    query: exp.Select
    sizes: dict[str, int]


def apart(tree: exp.Expr) -> exp.Expr:
    """The statement with OFFSET 0 in each subquery and CTE whose expressions PostgreSQL would write out too many times."""
    selects = find(tree, exp.Select)
    ctes = {id(x): cte for x in find(tree, exp.Table) if (cte := _cte_of(x)) is not None}
    read = Counter(map(id, ctes.values()))
    done: dict[int, Pulled | None] = {}

    def pulled(query: exp.Select) -> Pulled | None:
        """The query as the one around it takes it in; None: it is a step of the plan."""
        if id(query) not in done:
            done[id(query)] = None              # a recursive CTE reads itself
            done[id(query)] = _taken(query, sources(query))
        return done[id(query)]

    def sources(query: exp.Select) -> dict[str, Pulled]:
        from_ = query.args.get("from_")
        out = {}
        for x in [*([from_.this] if from_ is not None else []), *(j.this for j in query.args.get("joins") or [])]:
            cte = ctes.get(id(x))
            inner = x.this if isinstance(x, exp.Subquery) else cte.this if cte is not None and read[id(cte)] == 1 and not cte.args.get("materialized") else None
            if isinstance(inner, exp.Select) and (p := pulled(inner)) is not None:
                out[x.alias_or_name] = p
        return out

    for query in selects:
        pulled(query)
    return tree


def first_rows(tree: exp.Expr) -> exp.Expr:
    """The statement with `n <= 1` for `n = 1` where n is the row_number() of a query read there."""
    for query in find(tree, exp.Select):
        from_, joins = query.args.get("from_"), query.args.get("joins") or []
        numbered = {(x.alias_or_name, name) for x in [*([from_.this] if from_ is not None else []), *(j.this for j in joins)] for name in _row_numbers(x)}
        if not numbered:
            continue
        for part in (query.args.get("where"), *(j.args.get("on") for j in joins)):
            for eq in _equalities(part) if part is not None else ():
                n, one = eq.this, eq.expression
                if (isinstance(n, exp.Column) and isinstance(one, exp.Literal) and one.this == "1" and not one.is_string
                        and any(n.name == name and n.table in ("", source) for source, name in numbered)):
                    eq.replace(exp.LTE(this=n, expression=one))
    return tree


def _row_numbers(source: exp.Expr) -> list[str]:
    """The columns of a subquery or a CTE that are a row_number()."""
    cte = _cte_of(source) if isinstance(source, exp.Table) else None
    query = source.this if isinstance(source, exp.Subquery) else cte.this if cte is not None else None
    return [e.alias for e in query.expressions if isinstance(e.unalias(), exp.Window) and isinstance(e.unalias().this, exp.RowNumber)] if isinstance(query, exp.Select) else []


def _equalities(node: exp.Expr) -> list[exp.EQ]:
    """The equalities every row a condition lets through holds."""
    match node:
        case exp.EQ():
            return [node]
        case exp.Where() | exp.Paren():
            return _equalities(node.this)
        case exp.And():
            return [*_equalities(node.left), *_equalities(node.right)]
        case _:
            return []


def _cte_of(table: exp.Table) -> exp.CTE | None:
    """The CTE a table's name is, in the nearest WITH around it."""
    node: exp.Expr | None = None if table.db else table
    while node is not None:
        if (with_ := node.args.get("with_")) is not None:
            for cte in with_.expressions:
                if cte.alias == table.name:
                    return cte if isinstance(cte, exp.CTE) else None
        node = node.parent
    return None


def _taken(query: exp.Select, sources: dict[str, Pulled]) -> Pulled | None:
    """`query` with the queries it reads pulled up into it, but for those it would grow too much by, which are kept apart."""
    parts = [*query.expressions, *(p for k in ("where", "group", "having", "order", "qualify") if (p := query.args.get(k)) is not None),
             *(on for j in query.args.get("joins") or [] if (on := j.args.get("on")) is not None)]
    grown: Counter[str] = Counter()
    for p in parts:
        _count(p, sources, grown)
    for name, n in grown.most_common():
        if grown.total() <= GROWN:
            break
        if n:
            sources[name].query.set("offset", exp.Offset(expression=exp.Literal.number(0)))
            del sources[name], grown[name]
    if any(query.args.get(k) for k in STEP) or any(_aggregates(e) for e in query.expressions):
        return None
    sizes: dict[str, int] = {}
    for e in query.expressions:
        if isinstance(e, exp.Star) or isinstance(e, exp.Column) and isinstance(e.this, exp.Star):
            for name, p in sources.items():
                if isinstance(e, exp.Star) or e.table == name:
                    sizes |= p.sizes
        else:
            sizes[e.alias_or_name] = _count(e.unalias(), sources, Counter())
    return Pulled(query, sizes)


def _aggregates(node: exp.Expr) -> bool:
    """Whether an expression holds an aggregate or a window of its own query."""
    if isinstance(node, (exp.AggFunc, exp.Window)):
        return True
    return not isinstance(node, exp.Query) and any(_aggregates(c) for c in node.iter_expressions())


def _count(node: exp.Expr, sources: dict[str, Pulled], grown: Counter[str]) -> int:
    """The nodes of an expression once its columns are written out; `grown` gets how many more they are, by source. A subquery inside is one node."""
    n, left = 0, [node]
    while left:
        x = left.pop()
        n += 1
        if isinstance(x, exp.Column):
            for name, p in sources.items():
                if (not x.table or x.table == name) and (size := p.sizes.get(x.name)) is not None:
                    n += size - 1
                    grown[name] += size - 1
                    break
        elif not isinstance(x, exp.Query):
            left += x.iter_expressions()
    return n
