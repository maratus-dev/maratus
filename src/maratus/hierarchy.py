"""The SQL of a hierarchy (model/hierarchies.py): one row per node and each node above it, itself included, at any depth,
with the ancestor's row. It stands in FROM wherever the model's table is read, as a bridge between a row that names a
node (a sale and its seller) and everyone above that node: a row counts once under each of them.

The columns are the ancestor's own (`e.*`), then `__node` the rows join by, `__distance` the steps from the node up to
the ancestor (0: itself), `__depth` the ancestor's level (1: a root, as DAX's PATHLENGTH; empty where its way up reaches
no root: a cycle, or more than `max_levels`), `__is_leaf` 1 where no node is under the ancestor.

From a parent column the pairs are walked by a recursive CTE, which stops after `max_levels` steps on every database: a
cycle ends there and counts each node it holds once. Trino unrolls a recursive CTE into its plan (10 steps by default):
the pairs are walked there in an array, level by level, over a map of the parents."""
from __future__ import annotations

from collections.abc import Callable
from typing import assert_never

from sqlglot import exp

from . import sqltree as t
from .dialect import DuckDB
from .formula import columns_in
from .model.objects import DEPTH, DISTANCE, IS_LEAF, NODE, Dimension, Hierarchy, Model

ANCESTOR, PARENT, ROOTED, OWN, PATH = "__ancestor", "__parent", "__rooted", "__own", "__path"
Rel = Callable[[str], str]


def closure_sql(h: Hierarchy, rel: Rel, d: DuckDB) -> str:
    """The hierarchy as a relation for FROM: `rel` reads a table of the model (a file, a snapshot)."""
    pairs = pairs_sql(h, rel, d)
    if h.closure is None:
        pairs = _levelled(pairs)
    out = t.select([t.star("e"), *(column(c, "w") for c in (NODE, DISTANCE, DEPTH, IS_LEAF))], t.subquery(pairs, "w"),
                   joins=[t.join(of(rel(h.table), "e"), t.compare(column(h.key, "e"), "=", column(ANCESTOR, "w")), "LEFT")])
    return f"({t.duckdb_text(out)})"


def nodes(model: Model, dim: Dimension, table: str, rel: Rel, d: DuckDB) -> tuple[str, list[exp.Expr]]:
    """(what stands in FROM, conditions) to list a dimension's values: `table`; of a hierarchy's own columns its relation,
    a row per node (itself), or per pair for the distances."""
    h = model.hierarchies.get(dim.table)
    if h is None or not h.own(dim):
        return table, []
    return closure_sql(h, rel, d), [] if DISTANCE in columns_in(dim.expr) else [t.compare(column(DISTANCE, dim.table), "=", t.lit(0))]


def pairs_sql(h: Hierarchy, rel: Rel, d: DuckDB) -> exp.Expr:
    """The pairs of a node and a node above it, once each: with ROOTED from a parent column, with the levels from a closure."""
    if h.closure is not None:
        return _from_closure(h, h.closure, rel)
    match d.walks:
        case "distinct":
            return _walked(h, rel, paths=False)
        case "path":
            return _walked(h, rel, paths=True)
        case "array":
            return _folded(h, rel)
        case _:
            assert_never(d.walks)


def column(n: str, table: str) -> exp.Column:
    return t.col(n, table, quoted=False)


def _as(x: t.Piece, n: str) -> exp.Alias:
    return t.alias(x, n, quoted=False)


def of(rel: str, as_: str) -> t.Relation:
    return t.relation(f"{rel} AS {as_}")


def _int(x: t.Piece) -> exp.Cast:
    return t.cast(x, "INTEGER")


def _flag(when: t.Piece) -> exp.Case:
    return t.case([(when, t.lit(1))], t.lit(0))


def _walked(h: Hierarchy, rel: Rel, paths: bool) -> exp.Expr:
    """(node, ancestor, distance, rooted) by a recursive CTE: from every node a step up at a time, not on to the node it is
    on (a root that is its own parent) nor back to where the walk started. `rooted`: the ancestor has no node above it.
    Two ways to one node at the same distance go on as one (DISTINCT), or, with `paths`, no way meets a node twice."""
    table, key, parent, up = rel(h.table), h.key, str(h.parent), "__up"
    cols = [NODE, ANCESTOR, PARENT, DISTANCE, *([PATH] if paths else [])]

    def named(*xs: t.Piece) -> list[t.Piece]:
        return [_as(x, n) for x, n in zip(xs, cols, strict=True)]

    def met(as_: str) -> list[t.Piece]:
        """A key of the path: between two characters no key holds."""
        return [t.func("chr", t.lit(31)), t.cast(column(key, as_), "VARCHAR"), t.func("chr", t.lit(31))]

    def path(*xs: t.Piece) -> list[t.Piece]:
        return [t.cast(t.concat(*xs), "VARCHAR")] if paths else []
    start = t.select(named(column(key, "e"), column(key, "e"), column(parent, "e"), _int(t.lit(0)), *path(*met("e"))), of(table, "e"), t.not_(t.is_null(column(key, "e"))))
    step = t.select(named(column(NODE, "u"), column(key, "p"), column(parent, "p"), _int(t.plus(column(DISTANCE, "u"), t.lit(1))),
                          *path(column(PATH, "u"), *met("p"))), t.table(up, "u"),
                    t.and_(t.compare(column(DISTANCE, "u"), "<", t.lit(h.max_levels - 1)), t.compare(column(key, "p"), "<>", column(ANCESTOR, "u")),
                           t.compare(column(key, "p"), "<>", column(NODE, "u")),
                           *([t.compare(t.func("strpos", column(PATH, "u"), t.concat(*met("p"))), "=", t.lit(0))] if paths else [])),
                    joins=[t.join(of(table, "p"), t.compare(column(key, "p"), "=", column(PARENT, "u")))], distinct=not paths)
    top = t.or_(t.is_null(column(key, "r")), t.compare(column(key, "r"), "=", column(ANCESTOR, "u")))
    pairs = t.select([column(NODE, "u"), column(ANCESTOR, "u"), _as(t.agg("min", column(DISTANCE, "u")), DISTANCE), _as(t.agg("max", _flag(top)), ROOTED)],
                     t.table(up, "u"), joins=[t.join(of(table, "r"), t.compare(column(key, "r"), "=", column(PARENT, "u")), "LEFT")],
                     group_by=[column(NODE, "u"), column(ANCESTOR, "u")])
    return t.with_(pairs, t.named_cte(up, cols, t.union_all([start, step])), recursive=True)


def _folded(h: Hierarchy, rel: Rel) -> exp.Expr:
    """The same rows without recursion: a map of each node's parents, and per node an array of the levels above it, the
    first the node itself, each next one the parents of the last not met before."""
    table, key, parent = rel(h.table), h.key, str(h.parent)
    linked = t.select([_as(column(key, "e"), "k"), _as(t.func("array_agg", exp.Distinct(expressions=[column(key, "p")])), "ps")], of(table, "e"),
                      t.compare(column(key, "p"), "<>", column(key, "e")), group_by=[column(key, "e")],
                      joins=[t.join(of(table, "p"), t.compare(column(key, "p"), "=", column(parent, "e")))])
    above = t.select([_as(t.func("map_agg", column("k", "l"), column("ps", "l")), "m")], t.subquery(linked, "l"))
    nodes = t.select([_as(column(key, "e"), NODE)], of(table, "e"), t.not_(t.is_null(column(key, "e"))), distinct=True)
    # element_at of a key the map has not is empty, and so is one of a map over no rows
    parents = "coalesce(element_at({}.m, {}), ARRAY[])"
    level = f"array_except(flatten(transform(element_at(s, -1), x -> {parents.format('a', 'x')})), flatten(s))"
    # a level added by flatten: `||` of arrays would be read as that of texts
    levels = (f"reduce(sequence(1, {h.max_levels - 1}), ARRAY[ARRAY[n.{NODE}]], "
              f"(s, i) -> IF(cardinality(element_at(s, -1)) = 0, s, flatten(ARRAY[s, ARRAY[{level}]])), s -> s)")
    held = t.select([column(NODE, "n"), _as(t.piece(levels), "__levels"), column("m", "a")], t.subquery(nodes, "n"), joins=[t.join(t.subquery(above, "a"), None, "CROSS")])
    return t.piece(f"SELECT h.{NODE}, x.{ANCESTOR}, CAST(v.pos - 1 AS INTEGER) AS {DISTANCE}, "
                   f"CASE WHEN cardinality({parents.format('h', f'x.{ANCESTOR}')}) = 0 THEN 1 ELSE 0 END AS {ROOTED} "
                   f"FROM ({t.duckdb_text(held)}) AS h CROSS JOIN UNNEST(h.__levels) WITH ORDINALITY AS v(nodes, pos) "
                   f"CROSS JOIN UNNEST(v.nodes) AS x({ANCESTOR})")


def _levelled(pairs: exp.Expr) -> exp.Expr:
    """The pairs with the ancestor's level and whether it is a leaf: a node's level is the steps to the root of its way
    up, read on the row of each ancestor with itself."""
    def over(x: t.Piece, by: str, of: str) -> exp.Window:
        return t.window(t.agg("max", x), [column(by, of)])
    own = t.case([(t.compare(over(column(ROOTED, "p"), NODE, "p"), "=", t.lit(1)), t.plus(over(column(DISTANCE, "p"), NODE, "p"), t.lit(1)))])
    known = t.select([column(NODE, "p"), column(ANCESTOR, "p"), column(DISTANCE, "p"), _as(own, OWN)], t.subquery(pairs, "p"))
    level = over(t.case([(t.compare(column(DISTANCE, "o"), "=", t.lit(0)), column(OWN, "o"))]), ANCESTOR, "o")
    under = over(_flag(t.compare(column(DISTANCE, "o"), ">", t.lit(0))), ANCESTOR, "o")
    return t.select([column(NODE, "o"), column(ANCESTOR, "o"), column(DISTANCE, "o"), _as(level, DEPTH), _as(t.minus(t.lit(1), under), IS_LEAF)],
                    t.subquery(known, "o"))


def _from_closure(h: Hierarchy, closure: str, rel: Rel) -> exp.Expr:
    """The pairs of a closure table, each once. A node's level is one more than the nodes above it (the longest distance,
    where the table has distances); an ancestor with no row of its own as a node has none above it: a root."""
    table, node, up = rel(closure), str(h.node), str(h.ancestor)
    kept = t.and_(t.not_(t.is_null(column(node, "c"))), t.not_(t.is_null(column(up, "c"))))
    steps = [] if h.distance is None else [_as(t.agg("min", column(h.distance, "c")), DISTANCE)]
    pairs = t.select([_as(column(node, "c"), NODE), _as(column(up, "c"), ANCESTOR), *steps], of(table, "c"), kept, group_by=[column(node, "c"), column(up, "c")])
    others = (t.agg("count", t.case([(t.compare(column(up, "c"), "<>", column(node, "c")), column(up, "c"))]), distinct=True) if h.distance is None
              else t.agg("max", column(h.distance, "c")))

    def levels() -> exp.Select:
        return t.select([_as(column(node, "c"), NODE), _as(t.plus(others.copy(), t.lit(1)), OWN)], of(table, "c"), kept.copy(), group_by=[column(node, "c")])
    above = t.func("coalesce", column(OWN, "a"), t.lit(1))
    joins = [t.join(t.subquery(levels(), "a"), t.compare(column(NODE, "a"), "=", column(ANCESTOR, "p")), "LEFT")]
    if h.distance is None:
        joins.append(t.join(t.subquery(levels(), "n"), t.compare(column(NODE, "n"), "=", column(NODE, "p"))))
        distance: exp.Expr = t.minus(column(OWN, "n"), above.copy())
    else:
        distance = column(DISTANCE, "p")
    leaf = t.minus(t.lit(1), t.window(t.agg("max", _flag(t.compare(column(NODE, "p"), "<>", column(ANCESTOR, "p")))), [column(ANCESTOR, "p")]))
    return t.select([column(NODE, "p"), column(ANCESTOR, "p"), _as(_int(distance), DISTANCE), _as(_int(above), DEPTH),
                     _as(leaf, IS_LEAF)], t.subquery(pairs, "p"), joins=joins)
