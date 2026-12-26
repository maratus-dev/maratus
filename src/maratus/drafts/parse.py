"""One statement of the log read for the draft (sqlglot): its fact, joins, grouping keys, measures and conditions, or
the reason it is not read.

A query is read when it is one SELECT over tables by name, joined by equal columns, with WHERE, GROUP BY and select
items that are grouping expressions or arithmetic over aggregates (docs/design/drafts.md, "What a query must look
like"). It is untrusted text: anything a model read untrusted may not hold (osi/sql.py's list) is refused, and what
the draft writes is SQL sqlglot generates from the tree, never the log's own text.
"""
from __future__ import annotations

from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from ..osi.sql import ALLOWED, ALLOWED_CALLS, NAMED
from . import answer
from .anchors import Life, anchor_view, day_level, life_of
from .answer import Having
from .exprs import Agg, Col, Nest, PerKey, Unread, aggregate, bound, cols, grain, unqualified
from .log import Entry
from .nested import read_nested
from .query import PLACE, Cond, Edge, Key, Out, Query, filters_of
from .semi import Semi, needs_row, negated_filter, source, take
from .tables import Tables
from .views import inline

__all__ = ["PLACE", "Cond", "Edge", "Key", "Out", "Query", "filters_of", "read_query"]

STRUCTURE: frozenset[type[exp.Expr]] = frozenset({
    exp.Select, exp.From, exp.Join, exp.Table, exp.TableAlias, exp.Alias, exp.Group, exp.Order, exp.Ordered, exp.Where,
    exp.Identifier, exp.DataType, exp.Var, exp.Column, exp.Distinct, exp.Filter, exp.Star, exp.Literal, exp.Null,
    exp.Boolean, exp.TsOrDsToDate, exp.Date, exp.Quantile,
})
REFUSED_ARGS = {"with_": "a WITH", "with": "a WITH", "having": "HAVING", "limit": "LIMIT", "offset": "OFFSET",
                "qualify": "QUALIFY", "windows": "a WINDOW", "distinct": "SELECT DISTINCT", "into": "SELECT INTO"}
EXTENDED_REFUSED = {"offset": "OFFSET (the request's limit counts from the first row)", "qualify": "QUALIFY", "windows": "a WINDOW clause",
                    "distinct": "SELECT DISTINCT", "into": "SELECT INTO"}
VIEWS: frozenset[type[exp.Expr]] = frozenset({exp.With, exp.CTE, exp.Subquery, exp.Having, exp.Limit, exp.Fetch, exp.LimitOptions})


def read_query(entry: Entry, tables: Tables, dialect: str = "duckdb", *, extended: bool = False) -> Query:
    """The query of a log entry; Unread with the reason when it is not one the draft reads. `extended`: read also CTEs
    and subqueries of FROM as inline views, HAVING, ORDER BY with LIMIT and window functions (the fields `calcs`,
    `having`, `sort`, `limit`); a caller that does not use those fields keeps the default, and such queries are
    refused, never read without them."""
    try:
        trees = [t for t in sqlglot.parse(entry.text, read=dialect) if t is not None]
    except SqlglotError as e:
        raise Unread(f"not valid SQL ({dialect}): {str(e).splitlines()[0][:100]}") from e
    if len(trees) != 1:
        raise Unread("several statements in one entry" if trees else "no statement")
    tree = trees[0]
    if not isinstance(tree, exp.Select):
        raise Unread("a UNION, INTERSECT or EXCEPT" if isinstance(tree, exp.SetOperation) else f"not a SELECT ({tree.key.upper()})")
    for arg, words in (EXTENDED_REFUSED if extended else REFUSED_ARGS).items():
        if tree.args.get(arg):
            raise Unread(f"{words} (not read in this stage)")
    semis: list[Semi] = []
    if extended:
        tree, semis = take(tree)
        for s in semis:
            _allowed(s.select)
    _allowed(tree, extended)
    notes: list[str] = []
    if extended:
        anchor = anchor_view(tables)
        nested = read_nested(tree, tables, lambda t, n: _Reader(entry, t, tables, True, n), anchor)
        if nested is not None:
            if semis:
                raise Unread("a subquery in a condition of a query over a view that aggregates (not read)")
            return nested
        tree, notes = inline(tree, tables, anchor)
        day_level(tree)
    return _Reader(entry, tree, tables, extended, notes, semis).read()


def _allowed(tree: exp.Expr, extended: bool = False) -> None:
    views = {id(s) for s in _view_nodes(tree)} if extended else set()
    for node in tree.walk():
        kind = type(node)
        if extended and (id(node) in views or kind in (exp.With, exp.CTE)):
            continue
        if extended and isinstance(node, exp.Select) and isinstance(node.parent, (exp.CTE, exp.Subquery)) and id(node.parent) in views | {
                id(c) for c in tree.find_all(exp.CTE)}:
            for arg, words in EXTENDED_REFUSED.items():
                if node.args.get(arg):
                    raise Unread(f"{words} in a view (not read in this stage)")
            continue
        if kind in (exp.Subquery, exp.Exists, exp.Union, exp.Intersect, exp.Except) or (isinstance(node, exp.Select) and node is not tree):
            raise Unread("a subquery (not read in this stage)" if not extended else
                         "a subquery outside FROM, JOIN and the conditions of WHERE (x IN (SELECT ...), EXISTS) (not read)")
        if extended and kind in VIEWS:
            continue
        if kind in (exp.Window, exp.WindowSpec) and not extended:
            raise Unread("a window function (not read in this stage)")
        if kind in (exp.GroupingSets, exp.Rollup, exp.Cube):
            raise Unread("GROUPING SETS, ROLLUP or CUBE (not read in this stage)")
        if kind is exp.Table and not isinstance(node.this, exp.Identifier):
            raise Unread(f"a table function ({node.sql('duckdb')[:60]}): a query reads tables by name")
        if kind is exp.Anonymous:
            if node.name.upper() not in ALLOWED_CALLS:
                raise Unread(f"the function {node.name.upper()}, which a model read untrusted may not call")
        elif kind not in ALLOWED and kind not in STRUCTURE:
            raise Unread(f"{'the function ' + node.sql_name() if isinstance(node, exp.Func) else NAMED.get(kind, kind.__name__)}, "
                         f"which a model read untrusted may not hold")


def _view_nodes(tree: exp.Expr) -> list[exp.Subquery]:
    """The subqueries that are a source of FROM or JOIN (views, read with `extended`)."""
    out = []
    for s in tree.find_all(exp.Subquery):
        if isinstance(s.parent, (exp.From, exp.Join)):
            out.append(s)
    return out


def _table_name(t: exp.Table) -> str:
    return ".".join(p.name.lower() for p in t.parts)


class _Reader:
    def __init__(self, entry: Entry, tree: exp.Select, tables: Tables, extended: bool = False, notes: list[str] | None = None,
                 semis: list[Semi] | None = None):
        self.entry, self.tree, self.db, self.extended, self.semis = entry, tree, tables, extended, semis or []
        self.notes = list(notes or [])
        self.aliases: dict[str, str] = {}            # alias (or name) -> table
        self.order: list[str] = []                   # tables in the order of FROM and JOIN
        self.outs: list[Out] = []
        self.keys: list[Key] = []
        self.select: list[exp.Expr] = []
        self.life: Life | None = None

    def read(self) -> Query:
        pairs = self._tables()
        edges, fact = self._orient(pairs)
        self.tree = self.tree.copy()
        select = self.select = [self._resolved(e) for e in self.tree.expressions]
        groups = self._groups(select)
        same = {e.one: e.many for e in edges if e.many.table == fact}
        self.fact, self.same = fact, same
        where = self.tree.args.get("where")
        conds: list[Cond] = []
        self.life = None
        for c in _conjuncts(self._resolved(where.this)) if where is not None else []:
            life = life_of(c, fact, self._day_kind) if self.extended else None
            if life is not None:
                self.life = life.both(self.life)
            else:
                conds.append(self._cond(c))
        for s in self.semis:
            conds += self._semi(s, edges)
        keys, outs = self.keys, self.outs
        windows: list[tuple[int, str | None, exp.Expr]] = []
        for i, item in enumerate(select):
            alias = item.alias if isinstance(item, exp.Alias) else None
            inner = item.unalias()
            if isinstance(inner, exp.Star):
                raise Unread("SELECT *: a query that is read names its columns")
            text = inner.sql("duckdb")
            if text in groups:
                keys.append(self._key(i, alias, inner))
            elif self.extended and inner.find(exp.Window):
                windows.append((i, alias, inner))
            else:
                outs.append(self._out(i, alias, inner, fact, same))
        if len(groups) != len(keys):
            raise Unread("groups by an expression it does not select: its rows cannot be told apart")
        if not outs and not windows:
            raise Unread("no aggregate: nothing to count")
        calcs = tuple(answer.calc(i, alias, inner, self._measure, self._key_of, self._is_aggregate, self._moving) for i, alias, inner in windows)
        having = self._having()
        if having and calcs:
            raise Unread("HAVING next to a window function: SQL computes the window over the groups HAVING keeps, the request's "
                         "calculations over every group")
        sort, limit = self._order()
        return Query(self.entry, fact, tuple(edges), tuple(keys), tuple(outs), tuple(conds), tuple(self.order), calcs, having, sort, limit,
                     tuple(self.notes))

    # HAVING, ORDER BY, LIMIT and window functions (extended)

    def _measure(self, node: exp.Expr) -> int:
        """The position of the measure item an aggregate expression is: a selected one, else a hidden one past the select list."""
        o = self._out(-1, None, self._resolved(node), self.fact, self.same)
        for x in self.outs:
            if x.formula == o.formula and x.aggs == o.aggs and x.lives == o.lives:
                return x.position
        position = len(self.select) + sum(1 for x in self.outs if not x.shown)
        self.outs.append(Out(position, None, o.formula, o.aggs, shown=False, lives=o.lives))
        return position

    def _moving(self, node: exp.Expr, agg: str, along: int) -> int:
        """The measure item a moving frame of `agg` reads: the sum of a sum or a count itself (`revenue@last(7, day)`), else
        the nested measure of `agg` per the key it goes along (the average of a day's revenue, `@last(7, day)` of it)."""
        o = self._out(-1, None, self._resolved(node), self.fact, self.same)
        if o.lives:
            raise Unread(f"a moving frame over a measure with a life window ({node.sql('duckdb')[:60]}): not read")
        if agg == "sum" and o.formula == f"{PLACE}0" and o.aggs[0].agg in ("sum", "count") and o.aggs[0].of is None:
            return self._measure(node)
        k = next(k for k in self.keys if k.position == along)
        nest = Nest(o.formula, o.aggs, (PerKey(k.table, k.expr, k.column, k.grain),), None)
        found = Out(-1, None, f"{PLACE}0", (Agg(self.fact, agg, None, None, nest),))
        for x in self.outs:
            if x.formula == found.formula and x.aggs == found.aggs:
                return x.position
        position = len(self.select) + sum(1 for x in self.outs if not x.shown)
        self.outs.append(Out(position, None, found.formula, found.aggs, shown=False))
        return position

    def _key_of(self, node: exp.Expr) -> int | None:
        """The position of the grouping item an expression is (by its SQL or its alias), None for none. A number is a
        constant in a window's ORDER BY and PARTITION BY, not a select position (DuckDB and PostgreSQL read it so)."""
        if isinstance(node, exp.Column) and not node.table:
            for k in self.keys:
                if k.alias and k.alias.lower() == node.name.lower():
                    return k.position
        text = self._resolved(node).sql("duckdb")
        return next((k.position for k in self.keys if self.select[k.position].unalias().sql("duckdb") == text), None)

    def _is_aggregate(self, node: exp.Expr) -> bool:
        if isinstance(node, (exp.Filter, exp.WithinGroup)):
            return True
        return isinstance(node, exp.AggFunc) and not isinstance(node.parent, (exp.Filter, exp.WithinGroup))

    def _aliased(self, tree: exp.Expr) -> exp.Expr:
        """A tree of HAVING or ORDER BY with each select alias of a measure item written as its expression."""
        items = {e.alias.lower(): e.unalias() for e in self.select if isinstance(e, exp.Alias)}

        def put(node: exp.Expr) -> exp.Expr:
            if isinstance(node, exp.Column) and not node.table and node.name.lower() in items:
                inner = items[node.name.lower()]
                if inner.find(exp.Window):
                    raise Unread(f"HAVING or ORDER BY on {node.name}, a window function (not read)")
                if not inner.find(exp.AggFunc):
                    return node
                return inner.copy()
            return node
        return tree.transform(put)

    def _having(self) -> tuple[Having, ...]:
        node = self.tree.args.get("having")
        if node is None:
            return ()
        conds = _conjuncts(self._aliased(node.this))
        return answer.having(conds, self._measure, lambda n: None)

    def _order(self) -> tuple[tuple[int, str] | None, int | None]:
        if not self.extended:
            return None, None
        order = self.tree.args.get("order")
        items = list(order.expressions) if order is not None else []
        found, limit, note = answer.order(items, self.tree.args.get("limit"), self._position)
        if note:
            self.notes.append(note)
        return found, limit

    def _position(self, node: exp.Expr) -> int | None:
        """The select position an ORDER BY item names: a position, an alias, or an expression the query selects."""
        if isinstance(node, exp.Literal) and not node.is_string and str(node.this).isdigit():
            i = int(node.this) - 1
            return i if 0 <= i < len(self.select) else None
        if isinstance(node, exp.Column) and not node.table:
            for i, e in enumerate(self.select):
                if isinstance(e, exp.Alias) and e.alias.lower() == node.name.lower():
                    return i
        try:
            text = self._resolved(node).sql("duckdb")
        except Unread:
            return None
        return next((i for i, e in enumerate(self.select) if e.unalias().sql("duckdb") == text), None)

    def _semi(self, s: Semi, edges: list[Edge]) -> list[Cond]:
        """A semi-join as the join of its table (a bridge where its key repeats) and the conditions it puts on the rows."""
        table = _table_name(source(s.select))
        text = f"{'NOT ' if s.negated else ''}{'EXISTS' if s.exists else 'IN'} (SELECT ... FROM {table} ...)"
        if self.db.columns(table) is None:
            raise Unread(f"{text}: the table {table} is not in the database")
        x = Col(self._table_of(s.outer), s.outer.name.lower())
        key = s.key.name.lower()
        if key not in (self.db.columns(table) or {}):
            raise Unread(f"{text}: {table} has no column {key}")
        same = [e for e in edges if e.many == x and self.db.physical(e.one.table) == table and e.one.name == key]
        if same:
            node = same[0].one.table
        elif table in self.order:
            raise Unread(f"{text}: the table {table} is in the query already, joined otherwise")
        else:
            node = table
            self.order.append(node)
            edges.append(Edge(x, Col(node, key), True, not self.db.unique(table, key)))
        own = (source(s.select).alias_or_name or table).lower()

        def put(n: exp.Expr) -> exp.Expr:
            if isinstance(n, exp.Column):
                if n.table and n.table.lower() != own:
                    raise Unread(f"{text}: a column of the query ({n.sql('duckdb')}) in the subquery's conditions other than the link")
                if n.name.lower() not in (self.db.columns(table) or {}):
                    raise Unread(f"{text}: {table} has no column {n.name}")
                return exp.column(n.name.lower(), table=node)
            return n
        trees = [c.copy().transform(put) for c in s.conds]
        if not s.negated:
            out = [self._cond(t) for t in trees]
            if needs_row(trees):
                out.append(self._cond(exp.Not(this=exp.Is(this=exp.column(key, table=node), expression=exp.Null()))))
            return out
        pairs = [(Col(node, c.name), t) for t in trees for c in [next(iter(t.find_all(exp.Column)), exp.column(key))]]
        col, value = negated_filter(pairs, Col(node, key), text)
        found: list[tuple[Col, Any]] = [(col, value)]
        if not s.exists:
            where = " AND ".join(t.sql("duckdb") for t in trees)
            if self.db.empty_keys(table, key, where):
                raise Unread(f"{text}: the subquery gives an empty {key}, and x NOT IN a list with an empty value is never true: the query keeps no row")
            found.append((x, {"empty": False}))
        sql = (f"{x.sql()} {'NOT EXISTS' if s.exists else 'NOT IN'} ({node}.{key}"
               + (f" WHERE {' AND '.join(t.sql('duckdb') for t in trees)}" if trees else "") + ")")
        tree = exp.Not(this=exp.In(this=exp.column(col.name, table=col.table), query=exp.Subquery(this=s.select.copy())))
        return [Cond(sql, tree, tuple(c for c, _ in found), None, tuple(found))]

    def _tables(self) -> list[tuple[Col, Col, bool]]:
        """The tables of FROM and JOIN, and each join's equalities (earlier table's column, joined table's, left)."""
        frm = self.tree.args.get("from_") or self.tree.args.get("from")
        if frm is None or not isinstance(frm.this, exp.Table):
            raise Unread("no table in FROM")
        self._add(frm.this)
        pairs: list[tuple[Col, Col, bool]] = []
        for j in self.tree.args.get("joins") or []:
            if not isinstance(j.this, exp.Table):
                raise Unread("a join of a subquery")
            side, kind = (j.side or "").upper(), (j.kind or "").upper()
            if side not in ("", "LEFT") or kind not in ("", "INNER", "OUTER"):
                raise Unread(f"a {(side + ' ' + kind).strip()} JOIN: only inner and left joins are read")
            earlier = list(self.order)
            table = self._add(j.this)
            found = self._join(j, table, earlier)
            if not found:
                raise Unread("a join without ON or USING (every row with every row)")
            pairs += [(a, b, side == "LEFT") for a, b in found]
        return pairs

    def _add(self, t: exp.Table) -> str:
        name = _table_name(t)
        if self.db.columns(name) is None:
            raise Unread(f"the table {name} is not in the database")
        alias = (t.alias or t.name).lower()
        if alias in self.aliases:
            raise Unread(f"the alias {alias} twice")
        node = name
        if name in self.order:                       # a second occurrence: `campaigns~a` until the draft names its role
            if not self.extended:
                raise Unread(f"the table {name} twice (a self-join: a role the draft does not guess)")
            node = f"{name}~{alias}"
        self.aliases[alias] = node
        self.order.append(node)
        return node

    def _join(self, j: exp.Join, table: str, earlier: list[str]) -> list[tuple[Col, Col]]:
        if using := j.args.get("using"):
            out = []
            for ident in using:
                col = ident.name.lower()
                have = [t for t in earlier if col in (self.db.columns(t) or {})]
                if len(have) != 1 or col not in (self.db.columns(table) or {}):
                    raise Unread(f"USING ({col}): the column must be in the joined table and in exactly one table before it")
                out.append((Col(have[0], col), Col(table, col)))
            return out
        on = j.args.get("on")
        if on is None:
            return []
        out = []
        for c in _conjuncts(self._resolved(on)):
            if not (isinstance(c, exp.EQ) and isinstance(c.this, exp.Column) and isinstance(c.expression, exp.Column)):
                if "~" in table:
                    raise Unread(f"the table {table.split('~')[0]} joined to itself on {c.sql('duckdb')[:60]}: each row against other rows of the "
                                 f"same table; a model relates a row to its entity's dates (a life window: an order after the customer's first "
                                 f"is @DAY1+), and to another row only by its key (a role)")
                raise Unread(f"a join on {c.sql('duckdb')[:60]}: only equal columns are read")
            a, b = Col(c.this.table, c.this.name), Col(c.expression.table, c.expression.name)
            if a.table == table:
                a, b = b, a
            if b.table != table or a.table not in earlier:
                raise Unread(f"a join on {c.sql('duckdb')[:60]}: an equality of the joined table's column and an earlier table's")
            out.append((a, b))
        return out

    def _orient(self, pairs: list[tuple[Col, Col, bool]]) -> tuple[list[Edge], str]:
        """Each join pointed from the table with many rows to the one whose column is unique (checked in the data), and
        the fact: the table every join leads away from."""
        edges: list[Edge] = []
        for earlier, joined, left in pairs:
            if self.db.unique(joined.table, joined.name):
                edges.append(Edge(earlier, joined, left))
            elif self.db.unique(earlier.table, earlier.name):
                if left:
                    raise Unread(f"a LEFT JOIN of {joined.table}, which has many rows per row of {earlier.table}: its rows without one count as one")
                edges.append(Edge(joined, earlier, False))
            elif "~" in joined.table:
                raise Unread(f"the table {joined.table.split('~')[0]} joined to itself by {earlier.name} = {joined.name}, unique on neither side: each "
                             f"row against other rows of the same table, which a model relates only by a key (a role)")
            else:
                raise Unread(f"a join of {earlier.sql()} and {joined.sql()}, unique on neither side: it repeats rows of both")
        if len({(e.many.table, e.one.table) for e in edges}) != len(edges):
            raise Unread("two tables joined by more than one column (a composite key the draft does not guess)")
        ones = {e.one.table for e in edges}
        roots = [t for t in self.order if t not in ones]
        if len(roots) != 1 or len(ones) != len(self.order) - 1:
            raise Unread("the joins do not lead away from one table: no table holds the rows that are counted")
        if "~" in roots[0]:
            raise Unread(f"the table {roots[0].split('~')[0]} twice, once as the rows counted (a self-join of the fact: a row against "
                         "another row of the same table, which no join of a model is)")
        return edges, roots[0]

    def _resolved(self, tree: exp.Expr) -> exp.Expr:
        """The tree with each column written with its table's name (exp.column(name, table=<table>))."""
        def put(node: exp.Expr) -> exp.Expr:
            if not isinstance(node, exp.Column) or isinstance(node.this, exp.Star):
                return node
            return exp.column(node.name.lower(), table=self._table_of(node))
        return tree.transform(put)

    def _table_of(self, c: exp.Column) -> str:
        name = c.name.lower()
        if c.table:
            table = self.aliases.get(c.table.lower())
            if table is None and c.table.lower() in self.order:          # resolved already: the table's own name
                table = c.table.lower()
            if table is None:
                raise Unread(f"the column {c.sql('duckdb')}: no table {c.table} in FROM")
            if name not in (self.db.columns(table) or {}):
                raise Unread(f"the column {c.sql('duckdb')}: {table} has no column {name}")
            return table
        have = [t for t in self.order if name in (self.db.columns(t) or {})]
        if len(have) != 1:
            raise Unread(f"the column {name} is in {'none' if not have else 'several'} of the tables {', '.join(self.order)}")
        return have[0]

    def _groups(self, select: list[exp.Expr]) -> set[str]:
        group = self.tree.args.get("group")
        if group is None:
            return set()
        if group.args.get("all"):                      # GROUP BY ALL (DuckDB): every select item without an aggregate
            return {e.unalias().sql("duckdb") for e in select if not e.find(exp.AggFunc)}
        aliases = {e.alias.lower(): e.unalias() for e in select if isinstance(e, exp.Alias)}
        out: set[str] = set()
        for g in group.expressions:
            if isinstance(g, exp.Literal) and not g.is_string and str(g.this).isdigit():
                i = int(g.this) - 1
                if not 0 <= i < len(select):
                    raise Unread(f"GROUP BY {g.this}: no such column")
                out.add(select[i].unalias().sql("duckdb"))
            elif isinstance(g, exp.Column) and not g.table and g.name.lower() in aliases:
                out.add(aliases[g.name.lower()].sql("duckdb"))
            else:
                out.add(self._resolved(g).sql("duckdb"))
        return out

    def _key(self, i: int, alias: str | None, inner: exp.Expr) -> Key:
        if inner.find(exp.AggFunc):
            raise Unread("an aggregate in GROUP BY")
        found = cols(inner)
        tables = {c.table for c in found}
        if len(tables) != 1:
            raise Unread(f"a grouping expression over {'no column' if not tables else 'several tables'} ({inner.sql('duckdb')[:60]})")
        table = tables.pop()
        g = grain(inner, lambda c, day: self._is_date(c, day))
        if g is not None:
            return Key(i, alias, table, unqualified(inner), g[0].name, g[1])
        column = found[0].name if isinstance(inner, exp.Column) else None
        return Key(i, alias, table, unqualified(inner), column, None)

    def _is_date(self, c: Col, day: bool) -> bool:
        kind = (self.db.columns(c.table) or {}).get(c.name, "")
        return kind == "DATE" if day else self.db.is_date(c.table, c.name)

    def _out(self, i: int, alias: str | None, inner: exp.Expr, fact: str, same: dict[Col, Col]) -> Out:
        aggs: list[Agg] = []
        lives: list[Life | None] = []

        def put(node: exp.Expr) -> exp.Expr:
            life = None
            if self.extended and isinstance(node, exp.Filter):
                node, life = self._filter_life(node, fact)
            found = aggregate(node, fact, same)
            if found is None:
                return node
            aggs.append(found)
            query = getattr(self, "life", None)
            lives.append(life.both(query) if life is not None else query)
            return exp.column(f"{PLACE}{len(aggs) - 1}")
        formula = inner.copy().transform(put)
        if not aggs:
            raise Unread(f"a column outside GROUP BY and outside an aggregate ({inner.sql('duckdb')[:60]})")
        if stray := [c for c in formula.find_all(exp.Column) if not c.name.startswith(PLACE)]:
            raise Unread(f"a column outside an aggregate ({stray[0].sql('duckdb')})")
        return Out(i, alias, formula.sql("duckdb"), tuple(aggs), lives=tuple(lives) if any(x is not None for x in lives) else ())

    def _filter_life(self, node: exp.Filter, fact: str) -> tuple[exp.Expr, Life | None]:
        """An aggregate's FILTER without its life window conditions, and the life window they make."""
        where = node.expression.this if isinstance(node.expression, exp.Where) else node.expression
        life: Life | None = None
        rest: list[exp.Expr] = []
        for c in _conjuncts(where):
            found = life_of(c, fact, self._day_kind)
            if found is not None:
                life = found.both(life)
            else:
                rest.append(c)
        if life is None:
            return node, None
        if not rest:
            return node.this, life
        return exp.Filter(this=node.this.copy(), expression=exp.Where(this=exp.and_(*rest))), life

    def _day_kind(self, c: Col) -> bool | None:
        """True for a DATE column, False for a moment (TIMESTAMP), None for no date."""
        kind = (self.db.columns(c.table) or {}).get(c.name, "")
        return True if kind == "DATE" else False if self.db.is_date(c.table, c.name) else None

    def cond(self, tree: exp.Expr) -> Cond:
        """A condition over the query's columns, written with their tables' names (a nested query's, on the view's keys)."""
        day_level(tree)
        return self._cond(tree)

    def _cond(self, tree: exp.Expr) -> Cond:
        if tree.find(exp.AggFunc):
            raise Unread("an aggregate in WHERE")
        b = bound(tree, lambda c, day: self._is_date(c, day))
        return Cond(tree.sql("duckdb"), tree, tuple(cols(tree)), b)


def _conjuncts(tree: exp.Expr) -> list[exp.Expr]:
    while isinstance(tree, exp.Paren):
        tree = tree.this
    if isinstance(tree, exp.And):
        return _conjuncts(tree.this) + _conjuncts(tree.expression)
    return [tree]
