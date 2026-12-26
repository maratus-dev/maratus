"""Roles of a table in the draft (docs/design/drafts.md, "Roles of a table"): a table joined by different columns
(`orders.campaign_id`, `customers.acq_campaign_id`) plays a role per column, each a table of the model under its own
name (`acq_campaigns: {table: campaigns, key: campaign_id}`). Every query is rewritten with its tables' roles, so that
what is mined after (joins, dimensions, conditions) is per role."""
from __future__ import annotations

import dataclasses
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlglot import exp

from .anchors import Life
from .exprs import Col
from .names import ident
from .parse import Cond, Edge, Out, Query

if TYPE_CHECKING:
    from .mine import _Miner

# A role: the table, the column it is joined by, and the role it is joined from when that is a role itself ("" else).
RoleKey = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class Role:
    name: str
    table: str                       # the table it is a role of
    word: str                        # what tells it apart (`acq`), for the names of its dimensions
    by: tuple[str, ...]              # the columns it is joined by, written table.column (role names)


def physical(node: str) -> str:
    return node.split("~")[0]


def assign(m: _Miner) -> None:
    """Give every table of the queries its role, register the roles with the tables, and rewrite each query with them;
    a query that joins one table twice in the same role is not read."""
    named: dict[RoleKey, str] = {}
    words: dict[str, str] = {}
    for _ in range(8):                                       # a role's name depends on the role it is joined from
        new, new_words = _names(m, m.qs, named, words)
        if new == named:
            break
        named, words = new, new_words
    roles: dict[str, Role] = {}
    kept: list[Query] = []
    for q in m.qs:
        to = _nodes(q, named)
        twice = Counter(to.values())
        if dup := [n for n, k in twice.items() if k > 1]:
            m.plan.unread.append((q.entry, (f"the table {physical(dup[0])} twice in the same role (joined by the same column from the same "
                                           "table): the query reads one row twice")))
            continue
        q = renamed(q, to)
        for e in q.edges:
            if e.one.table in named.values():
                r = roles.get(e.one.table)
                by = tuple(sorted({*(r.by if r else ()), e.many.sql()}))
                roles[e.one.table] = Role(e.one.table, physical_of(named, e.one.table), words.get(e.one.table, ""), by)
        kept.append(q)
    m.qs = kept
    for r in roles.values():
        m.db.play(r.name, r.table)
    m.plan.roles = roles


def physical_of(named: dict[RoleKey, str], name: str) -> str:
    return next(k[0] for k, v in named.items() if v == name)


def _walk(q: Query) -> Iterable[Edge]:
    """The query's joins from its fact outwards: each one after the join that reaches its `many` table."""
    reached, left = {q.fact}, list(q.edges)
    while left:
        step = [e for e in left if e.many.table in reached]
        if not step:
            return
        for e in step:
            reached.add(e.one.table)
            left.remove(e)
            yield e


def _nodes(q: Query, named: dict[RoleKey, str]) -> dict[str, str]:
    """Each table of the query (`campaigns~a` for a second occurrence) -> its role's name, the table's own by default."""
    to = {q.fact: q.fact}
    for e in _walk(q):
        to[e.one.table] = named.get(_key(e, to), physical(e.one.table))
    return to


def _key(e: Edge, to: dict[str, str]) -> RoleKey:
    parent = to.get(e.many.table, e.many.table)
    return physical(e.one.table), e.many.name, parent if parent != physical(e.many.table) else ""


def _names(m: _Miner, qs: list[Query], named: dict[RoleKey, str], words: dict[str, str]) -> tuple[dict[RoleKey, str], dict[str, str]]:
    """The roles' names when the queries' tables are named by `named`: of a table's roles, the one the most queries join
    keeps the table's name (then the one joined by a column named as its key), each other is named by its column without
    the key's name, or by the role it is joined from."""
    uses: dict[str, Counter[RoleKey]] = defaultdict(Counter)
    keys: dict[str, str] = {}
    for q in qs:
        to = {q.fact: q.fact}
        seen: set[RoleKey] = set()
        for e in _walk(q):
            k = _key(e, to)
            to[e.one.table] = named.get(k, physical(e.one.table))
            keys[k[0]] = e.one.name
            seen.add(k)
            if k[0] == physical(q.fact) and not (physical(e.many.table) == k[0] and e.many.name == e.one.name):
                seen.add((k[0], "", ""))          # the fact's table joined to itself by a key: its rows counted are a role that keeps its name
        for k in seen:
            uses[k[0]][k] += 1
    out: dict[RoleKey, str] = {}
    out_words: dict[str, str] = {}
    taken = set(m.db.names()) | set(uses)
    for table, counted in uses.items():
        if len(counted) < 2:
            continue
        ranked = sorted(counted, key=lambda k: (k[1] != "", -counted[k], k[1] != keys[table], k))
        for k in ranked[1:]:
            word = _word(k, keys[table], words)
            name = _free(ident(f"{word}_{table.split('.')[-1]}", "role"), taken)
            taken.add(name)
            out[k], out_words[name] = name, word
    return out, out_words


def _word(k: RoleKey, key: str, words: dict[str, str]) -> str:
    _, column, parent = k
    word = "" if column == key else column.removesuffix(key).removesuffix("_id").strip("_")
    return word or words.get(parent, "") or f"by_{column}"


def _free(name: str, taken: set[str]) -> str:
    n, out = 2, name
    while out in taken:
        out, n = f"{name}_{n}", n + 1
    return out


def renamed(q: Query, to: dict[str, str]) -> Query:
    """The query with its tables named by `to` (every column, join, key and condition)."""
    if all(k == v for k, v in to.items()):
        return q

    def col(c: Col) -> Col:
        return Col(to.get(c.table, c.table), c.name)

    def life(x: Life | None) -> Life | None:
        return None if x is None else dataclasses.replace(x, anchor=col(x.anchor), date=col(x.date))

    def out(o: Out) -> Out:
        return dataclasses.replace(o, lives=tuple(life(x) for x in o.lives))

    return dataclasses.replace(
        q, edges=tuple(Edge(col(e.many), col(e.one), e.left, e.bridge) for e in q.edges),
        keys=tuple(dataclasses.replace(k, table=to.get(k.table, k.table)) for k in q.keys),
        outs=tuple(out(o) for o in q.outs), conds=tuple(_cond(c, col) for c in q.conds),
        tables=tuple(to.get(t, t) for t in q.tables))


def _cond(c: Cond, col: Callable[[Col], Col]) -> Cond:
    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and node.table:
            return exp.column(node.name, table=col(Col(node.table, node.name)).table)
        return node
    tree = c.tree.copy().transform(put)
    bound = dataclasses.replace(c.bound, col=col(c.bound.col)) if c.bound is not None else None
    if c.filter:                                  # a semi-join's: its text says what it reads, its filter is per role
        return Cond(c.sql, tree, tuple(col(x) for x in c.columns), None, tuple((col(x), v) for x, v in c.filter))
    return Cond(tree.sql("duckdb"), tree, tuple(sorted(col(x) for x in c.columns)), bound)
