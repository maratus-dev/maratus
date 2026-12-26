"""A long SELECT's repeated row expressions computed once, in inline views around its source (`factored`): for a
database whose cost of a statement grows faster than its size. A retail period by a step of life nests the period's start
in its end and copies each into the next: Oracle's hard parse (docs/design/oracle.md, Speed) and Trino's code generation
for a filter (QUERY_EXCEEDED_COMPILER_LIMIT, docs/design/other-databases.md) give up on what DuckDB runs as written."""
from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from sqlglot import exp

from .walks import find

FACTORED_FROM, FACTORED_SIZE = 1000, 8       # nodes: a SELECT this large has its repeated expressions this large computed once
_VALUES = (exp.Func, exp.Case, exp.Cast, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Neg)     # what a column may stand for
_NOT_ROW = (exp.AggFunc, exp.Window, exp.Subquery, exp.Select, exp.Star, exp.Lateral)


def _factored(tree: exp.Expr) -> exp.Expr:
    """A large SELECT of one source (no join, no GROUP BY) with its repeated row expressions computed once: each a
    column of an inline view around the source, the smaller ones first, read by the larger ones and by the SELECT. A
    retail period by a step of life nests the period's start in its end, its argument a CASE, and copies each into the
    next: the differential test's median of aov by channel, life month and cohort retail month, 200 000 characters, held
    Oracle's hard parse past 70 s until the PGA limit stopped it (ORA-04036); 15 000 characters, 0.8 s. Oracle merges
    the views back into the SELECT (simple view merging) without copying the expressions again: the plan is the same.
    (A LATERAL view per expression is shorter still, but each is a table the optimizer orders: slower to parse.)"""
    n = 0
    for sel in reversed(find(tree, exp.Select)):
        src = sel.args.get("from_")
        if (src is None or not isinstance(src.this, (exp.Table, exp.Subquery)) or any(sel.args.get(k) for k in ("joins", "group", "having", "connect", "qualify"))
                or any(isinstance(e, exp.Star) or isinstance(e, exp.Column) and isinstance(e.this, exp.Star) for e in sel.expressions)):
            continue
        own = list(_own(sel))
        alias = src.this.args["alias"].this if src.this.args.get("alias") else src.this.this     # the name the SELECT reads it by
        if len(own) < FACTORED_FROM or any(isinstance(x, (exp.AggFunc, exp.Window)) for x in own) or not isinstance(alias, exp.Identifier):
            continue
        source = src.this.copy()
        for name, e in _repeated(sel, own, alias, n):
            n += 1
            view = exp.select(exp.Column(this=exp.Star(), table=alias.copy()), exp.alias_(e, exp.to_identifier(name, quoted=True))).from_(source)
            source = exp.Subquery(this=view, alias=exp.TableAlias(this=alias.copy()))
        sel.set("from_", exp.From(this=source))
    return tree


def _repeated(sel: exp.Select, own: list[exp.Expr], alias: exp.Identifier, n: int) -> list[tuple[str, exp.Expr]]:
    """The row expressions of the SELECT written twice or more, of FACTORED_SIZE nodes or more, smaller first, each
    (its column's name, the expression with the smaller ones in it as their columns), and each replaced in the SELECT
    by its column `alias.name`. Equal trees are found by numbering each node by its kind, its values and the numbers of
    its children (the nodes inside a node first): one pass."""
    number: dict[int, int] = {}         # id of a node -> the number of its tree; -1: not a row expression
    numbers: dict[tuple[Any, ...], int] = {}
    size: dict[int, int] = {}           # the number of a tree -> its nodes
    seen: dict[int, list[exp.Expr]] = {}
    for x in reversed(own):             # pre-order reversed: the nodes inside a node before it
        kids = list(x.iter_expressions())
        if isinstance(x, _NOT_ROW) or any(isinstance(c, _NOT_ROW) or number.get(id(c), -1) < 0 for c in kids):
            number[id(x)] = -1
            continue
        key = (type(x).__name__, *((k, _shape(v, number)) for k, v in sorted(x.args.items()) if k != "comments"))
        k = number[id(x)] = numbers.setdefault(key, len(numbers))
        size[k] = 1 + sum(size[number[id(c)]] for c in kids)
        if (size[k] >= FACTORED_SIZE and x.parent is not sel and isinstance(x, _VALUES) and not isinstance(x, exp.Predicate)
                and not (isinstance(x, exp.If) and isinstance(x.parent, exp.Case))     # WHEN ... THEN ... of a CASE is no value
                and not _in_lambda(x, sel)):    # it may read the lambda's argument (Trino's filter(a, __v -> ...)), unknown outside it
            seen.setdefault(k, []).append(x)
    twice: list[int] = []               # larger first: an occurrence inside another of a larger one is read once, in its definition
    for k in sorted((k for k, v in seen.items() if len(v) > 1), key=lambda k: -size[k]):
        reps = {id(seen[j][0]) for j in twice}
        if sum(_read(x, sel, number, set(twice), reps) for x in seen[k]) > 1:
            twice.append(k)
    twice.reverse()
    names = {k: f"__x{n + i}" for i, k in enumerate(twice)}

    def column(k: int) -> exp.Column:
        return exp.Column(this=exp.to_identifier(names[k], quoted=True), table=alias.copy())

    out = []
    for k in twice:                     # its definition: a copy of one occurrence, the smaller ones in it as their columns
        first = seen[k][0]
        e = first.copy()
        for o, c in list(zip(first.walk(), e.walk(), strict=True))[1:]:
            if number.get(id(o), -1) in names and c.parent is not None:
                c.replace(column(number[id(o)]))
        out.append((names[k], e))
    for x in own:                       # in the SELECT: the outermost occurrences (pre-order: outer first)
        if number.get(id(x), -1) in names and _within(x, sel):
            x.replace(column(number[id(x)]))
    return out


def _read(x: exp.Expr, sel: exp.Select, number: dict[int, int], factored: set[int], reps: set[int]) -> bool:
    """x is read once the larger repeated expressions (`factored`, by number) are columns: it is not inside one, or
    inside the occurrence one's definition is copied from (`reps`, ids of nodes)."""
    node = x.parent
    while node is not None and node is not sel:
        if number.get(id(node), -1) in factored:
            return id(node) in reps
        node = node.parent
    return True


def _shape(v: Any, number: dict[int, int]) -> Any:
    """A value of a node's argument as a part of its key: a child by its number, a list by its items, text and flags as
    they are (case kept: 'DE' is not 'de')."""
    if isinstance(v, exp.Expr):
        return ("node", number[id(v)])
    if isinstance(v, list):
        return tuple(_shape(x, number) for x in v)
    return v


def _in_lambda(x: exp.Expr, top: exp.Expr) -> bool:
    """x is inside the body of a lambda, below top."""
    node = x.parent
    while node is not None and node is not top:
        if isinstance(node, exp.Lambda):
            return True
        node = node.parent
    return False


def _within(x: exp.Expr, top: exp.Expr) -> bool:
    """x is still inside top (not in a part replaced already)."""
    node: exp.Expr | None = x
    while node is not None and node is not top:
        node = node.parent
    return node is top


def _own(sel: exp.Select) -> Iterator[exp.Expr]:
    """The nodes of a SELECT's select list and WHERE, not those of a subquery in them."""
    where = sel.args.get("where")
    stack: list[exp.Expr] = [*sel.expressions, *([where.this] if isinstance(where, exp.Where) else [])]
    while stack:
        x = stack.pop()
        yield x
        stack.extend(c for c in x.iter_expressions() if not isinstance(c, (exp.Subquery, exp.Select, exp.Lateral)))
