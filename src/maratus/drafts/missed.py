"""What a query does that is easily missed, counted in the data (docs/design/drafts.md, "What is easily missed"): a LEFT
JOIN whose rows without a match a later condition leaves out, count(column) beside count(*), a DISTINCT that takes out
rows. Each is said with the rows it is true of, and not said where there are none: whether it was meant, only the author knows.

A query the draft refuses for one of these is looked at too. It is untrusted text: what runs here is written by sqlglot
from a tree of which every node, the DISTINCTs aside, passes the reader's list (parse.py), over tables of the database.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from .exprs import Unread
from .parse import allowed, conjuncts, table_name
from .semi import Semi, take
from .tables import Tables

PLAIN = ("group", "having", "order", "limit", "offset", "distinct", "qualify", "windows")       # what a count of the rows read leaves out
SUMS = (exp.Sum, exp.Avg)


def easily_missed(text: str, db: Tables, dialect: str = "duckdb", extended: bool = True) -> tuple[str, ...]:
    """The sentences for one statement, () when it is not one this module may run or reads nothing of the kind."""
    try:
        trees = [t for t in sqlglot.parse(text, read=dialect) if t is not None]
        if len(trees) != 1:
            return ()
        tree = trees[0]
        ctes = _ctes(tree)
        out: list[str] = []
        for leaf in _leaves(tree):
            _checked(leaf, ctes, db, extended)
            for s in _selects(leaf):
                out += _Rows(s, tree, ctes, db).said()
        for i, c in enumerate(ctes):
            for s in _selects(c.this):
                out += _Rows(s, tree, ctes[:i], db).said()
    except (SqlglotError, Unread, RecursionError):
        return ()
    return tuple(dict.fromkeys(out))


def _ctes(tree: exp.Expr) -> list[exp.CTE]:
    found = tree.args.get("with_") or tree.args.get("with")
    if found is not None and found.args.get("recursive"):
        raise Unread("WITH RECURSIVE")
    ctes = list(found.expressions) if found is not None else []
    if len(ctes) != len(list(tree.find_all(exp.CTE))):
        raise Unread("a WITH inside the query")           # its names would hide, or be hidden by, those outside
    return ctes


def _leaves(tree: exp.Expr) -> list[exp.Select]:
    """The SELECTs of a UNION ALL chain, or the one SELECT."""
    if isinstance(tree, exp.Union):
        return [*_leaves(tree.this), *_leaves(tree.expression)]
    if not isinstance(tree, exp.Select):
        raise Unread(tree.key)
    return [tree]


def _selects(tree: exp.Expr) -> list[exp.Select]:
    """The SELECT and those of its views (subqueries of FROM and JOIN), not those of its conditions."""
    if not isinstance(tree, exp.Select):
        return []
    return [tree, *(s for v in _views(tree) for s in _selects(v.this))]


def _views(s: exp.Select) -> list[exp.Subquery]:
    frm = s.args.get("from_") or s.args.get("from")
    return [x.this for x in (frm, *(s.args.get("joins") or [])) if x is not None and isinstance(x.this, exp.Subquery)]


def _checked(leaf: exp.Select, ctes: list[exp.CTE], db: Tables, extended: bool) -> None:
    """Unread unless the reader's list holds everything of the statement but its DISTINCTs, and every table is known."""
    whole = _with(leaf.copy(), ctes)
    for t in whole.find_all(exp.Table):
        if table_name(t) not in {c.alias_or_name.lower() for c in ctes} and db.columns(table_name(t)) is None:
            raise Unread(f"the table {table_name(t)}")
    for d in list(whole.find_all(exp.Distinct)):
        if isinstance(d.parent, exp.Select):
            d.pop()
        elif len(d.expressions) == 1:
            d.replace(d.expressions[0])
    semis: list[Semi] = []
    if extended:
        whole, semis = take(whole)
    for s in (whole, *(x.select for x in semis)):
        allowed(s, extended)


def _with(s: exp.Select, ctes: list[exp.CTE]) -> exp.Select:
    s.set("with", None)
    s.set("with_", exp.With(expressions=[c.copy() for c in ctes]) if ctes else None)
    return s


@dataclass(frozen=True, slots=True)
class _Left:
    """A LEFT JOIN: its place among the joins, its name in the query, a column of it that every match has (of the ON)."""
    at: int
    name: str
    key: exp.Column
    source: exp.Expr


class _Rows:
    """One SELECT, and counts of the rows its FROM and WHERE give."""

    def __init__(self, s: exp.Select, tree: exp.Expr, ctes: list[exp.CTE], db: Tables):
        self.s, self.tree, self.ctes, self.db = s, tree, ctes, db
        frm = s.args.get("from_") or s.args.get("from")
        self.joins: list[exp.Join] = list(s.args.get("joins") or [])
        self.sources = {x.this.alias_or_name.lower(): x.this for x in (frm, *self.joins) if x is not None and isinstance(x.this, (exp.Table, exp.Subquery))}
        where = s.args.get("where")
        self.conds = conjuncts(where.this) if where is not None else []
        self.left = [x for x in (self._left(i, j) for i, j in enumerate(self.joins)) if x is not None]

    def said(self) -> list[str]:
        if not self.sources or not all(j.args.get("using") or any(isinstance(c, exp.EQ) and len(list(c.find_all(exp.Column))) > 1 for c in _on(j)) for j in self.joins):
            return []                        # every row with every row: a refused query, not to be run for a count
        return [*(t for x in self.left for t in self._inner(x)), *self._counts(), *self._sums(), *self._distinct()]

    # a LEFT JOIN that works as an INNER JOIN

    def _inner(self, x: _Left) -> list[str]:
        """The rows without a match, all left out by the conditions of WHERE on the joined table, or by an INNER JOIN after it."""
        on = [c for c in self.conds if self._reads(c, x.name)]
        name = x.source.name if isinstance(x.source, exp.Table) else x.name
        if on:
            rest = [c for c in self.conds if not any(c is o for o in on)]
            kept, passed = self._count([None, exp.and_(*(c.copy() for c in on))], [self._no_match(x), *rest])
            if kept and not passed:
                return [(f"LEFT JOIN {name} keeps {_rows(kept)} without a match, and WHERE {_cut(' AND '.join(c.sql('duckdb') for c in on))} leaves out every one of them: "
                        f"it counts as an INNER JOIN; to keep them, the condition goes into ON")]
        after = next((j for j in self.joins[x.at + 1:] if not j.side and any(self._reads(c, x.name) for c in _on(j))), None)
        if after is not None:
            kept = self._count([None], [self._no_match(x)], self.joins[:x.at + 1])[0]
            if kept and not self._count([None], [self._no_match(x)])[0]:
                return [(f"LEFT JOIN {name} keeps {_rows(kept)} without a match, and the INNER JOIN {after.this.name or after.this.alias} after it, on a column of {name}, leaves out "
                        f"every one of them: it counts as an INNER JOIN; to keep them, the second join is a LEFT JOIN too")]
        return []

    # count(*) and count(column)

    def _counts(self) -> list[str]:
        out = []
        counts = self._own(exp.Count)
        both = any(n.this is None or isinstance(n.this, (exp.Star, exp.Literal)) for n in counts)          # a query that counts the rows too tells the two apart
        for n in counts:
            only = n.parent.expression.this if isinstance(n.parent, exp.Filter) and isinstance(n.parent.expression, exp.Where) else None
            if n.this is None or isinstance(n.this, (exp.Star, exp.Literal)):
                for x in self.left:
                    if isinstance(x.source, exp.Table) and table_name(x.source) not in self._names() and not self.db.unique(table_name(x.source), x.key.name.lower()):
                        alone = self._count([only], [self._no_match(x), *self.conds])[0]
                        if alone:
                            out.append(f"{n.sql('duckdb').lower()} counts as one each {_rows(alone)} for which LEFT JOIN {x.source.name} finds none; "
                                       f"count({x.key.sql('duckdb')}) counts none for them")
            elif not both and isinstance(n.this, exp.Column) and (home := self._home(n.this)) is not None and home not in {x.name for x in self.left}:
                every, some = self._count([only, exp.and_(*([only.copy()] if only is not None else []), _full(n.this))], self.conds)
                if some < every:
                    out.append(f"{_call('count', n.this)} counts the {_rows(some)} of {every:,} that have {n.this.name}; count(*) counts every row")
        return out

    # DISTINCT

    def _sums(self) -> list[str]:
        out = []
        for n in self._own(*SUMS):
            if isinstance(n.this, exp.Distinct) and len(n.this.expressions) == 1:
                x = n.this.expressions[0]
                row = self._run([exp.Count(this=x.copy()), exp.Count(this=exp.Distinct(expressions=[x.copy()]))], self.conds, self.joins)
                if row[1] < row[0]:
                    out.append(f"{n.sql_name().lower()}(DISTINCT {_cut(x.sql('duckdb'))}) takes each different value once: {row[0] - row[1]:,} of {row[0]:,} values are left out "
                               f"because another row has the same")
        return out

    def _distinct(self) -> list[str]:
        """A SELECT DISTINCT another SELECT sums over: the rows it takes out."""
        d = self.s.args.get("distinct")
        read = isinstance(self.s.parent, (exp.CTE, exp.Subquery))
        if d is None or d.args.get("on") is not None or self.s.args.get("limit") is not None or not read or self.s.find(exp.AggFunc) \
                or not any(not isinstance(n.this, exp.Distinct) and n.find(exp.Column) and n.parent_select is not self.s for n in self.tree.find_all(*SUMS)):
            return []
        some, every = self.s.copy(), self.s.copy()
        for x in (some, every):
            x.set("order", None)
        every.set("distinct", None)
        row = self._fetch(exp.select(*(exp.Subquery(this=exp.select(exp.Count(this=exp.Star())).from_(exp.Subquery(this=x, alias=exp.TableAlias(this=exp.to_identifier("r")))))
                                       for x in (every, some))))
        if row[0] == row[1]:
            return []
        return [f"SELECT DISTINCT {_cut(', '.join(e.sql('duckdb') for e in self.s.expressions))} takes out {row[0] - row[1]:,} of {_rows(row[0])}, each the same as another, "
                f"before the sum over it: " + ("rows of their own that look alike, no join repeats them" if self._one_table() else
                                               "a join may repeat them, and rows of their own that look alike go with those")]

    def _one_table(self) -> bool:
        source = next(iter(self.sources.values()))
        return not self.joins and isinstance(source, exp.Table) and table_name(source) not in self._names()

    # what the counts are made of

    def _own(self, *kinds: type[exp.Expr]) -> list[Any]:
        """The aggregates of the select list, HAVING and ORDER BY; not a window's, which counts the groups."""
        parts = [*self.s.expressions, *(p for a in ("having", "order") if (p := self.s.args.get(a)) is not None)]
        return [n for p in parts for n in p.find_all(*kinds) if n.find_ancestor(exp.Window) is None]

    def _names(self) -> set[str]:
        return {c.alias_or_name.lower() for c in self.ctes}

    def _left(self, i: int, j: exp.Join) -> _Left | None:
        if (j.side or "").upper() != "LEFT" or not isinstance(j.this, (exp.Table, exp.Subquery)):
            return None
        name = j.this.alias_or_name.lower()
        for u in j.args.get("using") or []:
            return _Left(i, name, exp.column(u.name, table=j.this.alias_or_name), j.this)
        for c in _on(j):
            if isinstance(c, exp.EQ) and isinstance(c.this, exp.Column) and isinstance(c.expression, exp.Column):
                mine = [x for x in (c.this, c.expression) if self._home(x) == name]
                if len(mine) == 1:
                    return _Left(i, name, exp.column(mine[0].name, table=j.this.alias_or_name), j.this)
        return None

    def _home(self, c: exp.Column) -> str | None:
        """The table (by its name in the query) a column is of; None when it cannot be told."""
        if c.table:
            return c.table.lower() if c.table.lower() in self.sources else None
        if len(self.sources) == 1:
            return next(iter(self.sources))
        have = [n for n, s in self.sources.items() if self._has(s, c.name.lower())]
        return have[0] if len(have) == 1 else None

    def _has(self, source: exp.Expr, column: str) -> bool:
        if isinstance(source, exp.Table) and table_name(source) not in self._names():
            return column in (self.db.columns(table_name(source)) or {})
        inner = next(c.this for c in self.ctes if c.alias_or_name.lower() == table_name(source)) if isinstance(source, exp.Table) else source.this
        names = [e.alias_or_name.lower() for e in inner.selects] if isinstance(inner, exp.Query) else ["*"]
        if "*" in names:
            raise Unread("the columns of a SELECT * are not told here")
        return column in names

    def _reads(self, c: exp.Expr, name: str) -> bool:
        return any(self._home(x) == name for x in c.find_all(exp.Column) if x.parent_select is None or x.parent_select is self.s)

    @staticmethod
    def _no_match(x: _Left) -> exp.Expr:
        return exp.Is(this=x.key.copy(), expression=exp.Null())

    def _count(self, only: list[exp.Expr | None], conds: list[exp.Expr], joins: list[exp.Join] | None = None) -> list[int]:
        """How many rows of FROM pass `conds`, and each of the conditions of `only` beside them."""
        star = exp.Count(this=exp.Star())
        return self._run([star if o is None else exp.Filter(this=star.copy(), expression=exp.Where(this=o.copy())) for o in only], conds, self.joins if joins is None else joins)

    def _run(self, items: list[exp.Expr], conds: list[exp.Expr], joins: list[exp.Join]) -> list[int]:
        s = self.s.copy()
        for a in PLAIN:
            s.set(a, None)
        s.set("expressions", items)
        s.set("joins", [j.copy() for j in joins])
        s.set("where", exp.Where(this=exp.and_(*(c.copy() for c in conds))) if conds else None)
        return self._fetch(s)

    def _fetch(self, s: exp.Select) -> list[int]:
        try:
            row = self.db.con.execute(_with(s, self.ctes).sql("duckdb")).fetchone()
        except Exception as e:
            raise Unread(str(e)) from e
        return [int(v or 0) for v in row]


def _on(j: exp.Join) -> list[exp.Expr]:
    on = j.args.get("on")
    return conjuncts(on) if on is not None else []


def _full(c: exp.Column) -> exp.Expr:
    return exp.Not(this=exp.Is(this=c.copy(), expression=exp.Null()))


def _call(name: str, arg: exp.Expr) -> str:
    return f"{name}({arg.sql('duckdb')})"


def _rows(n: int) -> str:
    return f"{n:,} row{'' if n == 1 else 's'}"


def _cut(text: str) -> str:
    return text if len(text) <= 80 else text[:77] + "..."
