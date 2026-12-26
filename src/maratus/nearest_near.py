"""The dimensions that stand nearest one a measure cannot reach (nearest_edits.py offers them): the same column of its
table in another role, another column of that table, a table its table joins, a table a few joins away; the ranking is
in docs/design/nearest.md."""
from __future__ import annotations

import re
from collections import deque
from difflib import SequenceMatcher

from .formula import requalify
from .model import Dimension, Model, path_dimension, roles

NEAR = 2                # joins between two tables for a dimension of one to stand in for one of the other


def norm(text: str) -> str:
    """A name or a word as compared: lower case, separators as spaces."""
    return re.sub(r"[\s_\-.]+", " ", text.lower()).strip()


def substitutes(m: Model, d: str, facts: tuple[str, ...]) -> list[tuple[float, str, str]]:
    """(cost, dimension, the dimension with its description and why) of the dimensions every one of the facts reaches that stand nearest `d`: the same column of
    its table in another role, another column of that table in another role, a table its table joins, a table some joins
    away. A dimension in none of these relations is not offered."""
    dim = m.dimensions[d]
    if not dim.table or dim.table not in m.tables and dim.table not in {f.table for f in m.facts.values()}:
        return []
    cands: dict[str, Dimension] = {n: x for n, x in m.dimensions.items() if n != d and not x.measure and not x.state and not x.pick and not x.of_facts}
    for p in roles(m, d):
        if (x := path_dimension(m, p)) is not None and not any(y.table == x.table and _same(y, x) for y in cands.values()):
            cands[p] = x
    role, source = _graph(m, sources=False), _graph(m, sources=True)
    out = []
    for name, c in cands.items():
        if not all(m.reachable(m.facts[f], c) for f in facts):
            continue
        rel = _relation(m, dim, c, role, source)
        if rel is None:
            continue
        cost, why = rel
        route = m.route(m.facts[facts[0]], c.table)
        through = " -> ".join([m.facts[facts[0]].table, *(h.to for h in route or ())])
        out.append((cost, name, why + (f"; {name} is {c.description!r}" if c.description else "") + (f"; {facts[0]} reaches it through {through}" if route else "")))
    return sorted(out, key=lambda x: (x[0], -SequenceMatcher(None, d, x[1]).ratio(), x[1]))


def _same(a: Dimension, b: Dimension) -> bool:
    """The same column: b's expression is a's read on b's table."""
    return norm(requalify(a.expr, a.table, b.table)) == norm(requalify(b.expr, b.table, b.table)) if a.expr and b.expr else False


def _relation(m: Model, dim: Dimension, c: Dimension, role: dict[str, set[str]], source: dict[str, set[str]]) -> tuple[float, str] | None:
    """How a candidate's table stands to the dimension's: (cost, why), or None when it stands nowhere near."""
    t, u = dim.table, c.table
    if t != u and m.source(t) == m.source(u):
        if _same(dim, c):
            return 1, f"the same column of {m.source(t)}, read on its role {u}" if u != m.source(u) else f"the same column of {u}"
        return 2, f"another column of {m.source(t)}" + (f", read on its role {u}" if u != m.source(u) else "")
    if t == u:
        return 2, f"another column of {t}"
    if (k := _steps(role, t, u)) is not None:
        return 2 + k / 10, f"{c.name} is on {u}, which {t}, the table of {dim.name}, joins"
    if (k := _steps(source, m.source(t), m.source(u))) is not None:
        return 3 + k / 10, f"{c.name} is on {u}; {m.source(t)}, the table of {dim.name}, joins {m.source(u)} in another role"
    if (k := _distance(m, t, u)) is not None and k <= NEAR:
        return 3 + k, f"{c.name} is on {u}, {k} join{'s' if k > 1 else ''} from {t}, the table of {dim.name}"
    return None


def _graph(m: Model, sources: bool) -> dict[str, set[str]]:
    """Table -> the tables it joins (by the model's joins), as model tables or as the tables they are roles of."""
    out: dict[str, set[str]] = {}
    for t, joined in m.joins.items():
        out.setdefault(m.source(t) if sources else t, set()).update(m.source(u) if sources else u for u in joined)
    return out


def _steps(graph: dict[str, set[str]], a: str, b: str) -> int | None:
    """Joins from a to b following the joins' direction (a row of a reaches one row of b, or several through a bridge)."""
    seen, todo = {a: 0}, deque([a])
    while todo:
        x = todo.popleft()
        for y in graph.get(x, ()):
            if y not in seen:
                seen[y] = seen[x] + 1
                if y == b:
                    return seen[y]
                todo.append(y)
    return None


def _distance(m: Model, a: str, b: str) -> int | None:
    """Joins between two tables in any direction, by the model's joins (the entity's among them): a fact's own joins
    do not count, as two tables a fact reaches are not related by that."""
    edges: dict[str, set[str]] = {}
    def link(x: str, y: str) -> None:
        edges.setdefault(x, set()).add(y)
        edges.setdefault(y, set()).add(x)
    for t, joined in m.joins.items():
        for u in joined:
            link(t, u)
    seen, todo = {a: 0}, deque([a])
    while todo:
        x = todo.popleft()
        if x == b:
            return seen[x]
        for y in edges.get(x, ()):
            if y not in seen:
                seen[y] = seen[x] + 1
                todo.append(y)
    return None
