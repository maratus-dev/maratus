"""Views of a query written into it (docs/design/drafts.md, "WITH and subqueries in FROM"): each CTE and each subquery
of FROM or JOIN that only picks rows and columns of tables (no aggregate, no DISTINCT, no window, no LIMIT) is read as
an inline view: its tables join the query, its WHERE is the query's, and each of its columns the query reads is the
expression it stands for. A view that aggregates is read only when it is the first day of an entity (`min(date)` per a
key: drafts/anchors.py turns it into the column of the entity's table that holds it, checked in the data); any other is
named, not read.

The trees here are sqlglot's, from the parsed log; nothing of the log's text is run."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlglot import exp

from .exprs import Unread
from .tables import Tables

Anchor = Callable[[exp.Select, str], "exp.Select | None"]      # an aggregating view -> the plain view it equals, or None


@dataclass(frozen=True, slots=True)
class _View:
    body: exp.Select
    name: str


def inline(tree: exp.Select, db: Tables, anchor: Anchor | None = None) -> tuple[exp.Select, list[str]]:
    """The query with its CTEs and the subqueries of FROM and JOIN written into it; notes on what was written in."""
    notes: list[str] = []
    views: dict[str, _View] = {}
    tree = tree.copy()
    with_ = tree.args.get("with_") or tree.args.get("with")
    if with_ is not None:
        if with_.args.get("recursive"):
            raise Unread("WITH RECURSIVE: a view that reads itself")
        for cte in with_.expressions:
            name = cte.alias_or_name.lower()
            body = cte.this
            if not isinstance(body, exp.Select):
                raise Unread(f"the WITH {name} is a UNION, INTERSECT or EXCEPT (not read)")
            if cte.args.get("materialized") is not None and cte.args.get("materialized") is not False:
                pass                                      # MATERIALIZED changes how, not what
            body = _renamed(body, cte.args.get("alias"), name)
            views[name] = _View(_flat(body, views, db, anchor, notes), name)
        tree.set("with_", None)
        tree.set("with", None)
    used = _sources(tree, views)
    if views and not used:
        notes.append("its WITH is not read by the query")
    out = _flat(tree, views, db, anchor, notes)
    for name in views:
        if name not in used and not any(name in n for n in notes):
            notes.append(f"the WITH {name} is not read by the query")
    return out, notes


def _sources(tree: exp.Select, views: dict[str, _View]) -> set[str]:
    out = set()
    for t in tree.find_all(exp.Table):
        if len(t.parts) == 1 and t.name.lower() in views:
            out.add(t.name.lower())
    return out


def _renamed(body: exp.Select, alias: exp.Expr | None, name: str) -> exp.Select:
    """`WITH m(a, b) AS (SELECT x, y ...)`: the view's columns named by the list."""
    columns = alias.args.get("columns") if isinstance(alias, exp.TableAlias) else None
    if not columns:
        return body
    items = body.expressions
    if len(columns) != len(items) or any(isinstance(e.unalias(), exp.Star) for e in items):
        raise Unread(f"the WITH {name} names {len(columns)} columns for {len(items)} items")
    body = body.copy()
    body.set("expressions", [exp.alias_(e.unalias().copy(), c.name) for e, c in zip(items, columns, strict=True)])
    return body


def _flat(tree: exp.Select, views: dict[str, _View], db: Tables, anchor: Anchor | None, notes: list[str]) -> exp.Select:
    """A SELECT with every view of its FROM and JOIN written in (views read views first)."""
    sources = _source_list(tree)
    if not any(_is_view(s, views) for s, _ in sources):
        return tree
    tree = tree.copy()
    _qualify(tree, views, db)
    frm = tree.args.get("from_") or tree.args.get("from")
    assert frm is not None
    joins = list(tree.args.get("joins") or [])
    where: list[exp.Expr] = []
    new_joins: list[exp.Join] = []
    taken = {(s.alias_or_name or "").lower() for s, _ in sources}
    opened: list[tuple[str, dict[str, exp.Expr]]] = []
    first = frm.this
    if _is_view(first, views):
        body, alias = _body(first, views, db, anchor, notes)
        table, inner_joins, cond, columns = _open(body, alias, taken, db)
        frm.set("this", table)
        new_joins += inner_joins
        where += cond
        opened.append((alias, columns))
    for j in joins:
        if not _is_view(j.this, views):
            new_joins.append(j)
            continue
        body, alias = _body(j.this, views, db, anchor, notes)
        table, inner_joins, cond, columns = _open(body, alias, taken, db)
        if inner_joins:
            raise Unread(f"a join of the view {alias}, which joins tables itself: written in, its joins would come before the ON that leads to it")
        side = (j.side or "").upper()
        if cond and side == "LEFT":
            raise Unread(f"a LEFT JOIN of the view {alias}, which has a WHERE: its rows without a match would not be the same")
        if j.args.get("using"):
            raise Unread(f"a JOIN of the view {alias} with USING: the draft reads a view's join written with ON")
        j = j.copy()
        j.set("this", table)
        new_joins.append(j)
        where += cond
        opened.append((alias, columns))
    tree.set("joins", new_joins or None)
    if where:
        old = tree.args.get("where")
        parts = [*where, *([old.this] if old is not None else [])]
        tree.set("where", exp.Where(this=exp.and_(*parts) if len(parts) > 1 else parts[0]))
    for alias, columns in opened:
        _put(tree, alias, columns)
    return tree


def _source_list(tree: exp.Select) -> list[tuple[exp.Expr, exp.Join | None]]:
    frm = tree.args.get("from_") or tree.args.get("from")
    out: list[tuple[exp.Expr, exp.Join | None]] = [(frm.this, None)] if frm is not None else []
    out += [(j.this, j) for j in tree.args.get("joins") or []]
    return out


def _is_view(source: exp.Expr, views: dict[str, _View]) -> bool:
    return isinstance(source, exp.Subquery) or (isinstance(source, exp.Table) and len(source.parts) == 1 and source.name.lower() in views)


def _body(source: exp.Expr, views: dict[str, _View], db: Tables, anchor: Anchor | None, notes: list[str]) -> tuple[exp.Select, str]:
    """The view's SELECT (its own views written in) and the alias the query reads it by."""
    if isinstance(source, exp.Subquery):
        inner = source.this
        if not isinstance(inner, exp.Select):
            raise Unread("a subquery in FROM that is a UNION, INTERSECT or EXCEPT (not read)")
        alias = (source.alias or "").lower()
        if not alias:
            raise Unread("a subquery in FROM without an alias")
        body = _flat(_renamed(inner, source.args.get("alias"), alias), views, db, anchor, notes)
        what = f"the subquery {alias}"
    else:
        assert isinstance(source, exp.Table)
        view = views[source.name.lower()]
        alias = (source.alias or source.name).lower()
        body, what = view.body, f"the WITH {view.name}"
    if _plain(body) is None:
        notes.append(f"{what} read as an inline view")
        return body, alias
    found = anchor(body, what) if anchor is not None else None
    if found is None:
        raise Unread(f"{what} {_plain(body)}: a view of views, read only as nested measures (the query's aggregates over the view's measures, "
                     f"grouped by its keys) or as the first day of an entity")
    notes.append(f"{what}, the first day per {found.expressions[0].alias_or_name}, read as the column of the entity's table that holds it")
    return found, alias


def _plain(body: exp.Select) -> str | None:
    """Why a view is not a plain one (picking rows and columns of tables), None when it is."""
    if body.args.get("group") is not None or any(e.find(exp.AggFunc) for e in body.expressions):
        return "aggregates"
    for arg, words in (("distinct", "has DISTINCT"), ("having", "has HAVING"), ("limit", "has LIMIT"), ("offset", "has OFFSET"),
                       ("qualify", "has QUALIFY")):
        if body.args.get(arg):
            return words
    if body.find(exp.Window):
        return "has a window function"
    return None


def _open(body: exp.Select, alias: str, taken: set[str], db: Tables) -> tuple[exp.Table, list[exp.Join], list[exp.Expr], dict[str, exp.Expr]]:
    """A plain view taken apart: its first table and joins (their aliases made unique in the query), its WHERE, and the
    expression each of its columns stands for."""
    body = body.copy()
    sources = _source_list(body)
    if not sources or not all(isinstance(s, exp.Table) for s, _ in sources):
        raise Unread(f"the view {alias} reads no table by name")
    tables: dict[str, str] = {}
    physical: dict[str, str] = {}
    for s, _ in sources:
        assert isinstance(s, exp.Table)
        old = (s.alias or s.name).lower()
        new = _fresh(f"{alias}__{old}", taken)
        tables[old] = new
        physical[new] = ".".join(p.name.lower() for p in s.parts)
        s.set("alias", exp.TableAlias(this=exp.to_identifier(new)))

    def owner(c: exp.Column) -> str:
        if c.table:
            t = c.table.lower()
            if t in tables:
                return tables[t]
            if t in tables.values():
                return t
            raise Unread(f"the view {alias}: no table {c.table} in its FROM")
        have = [new for new, name in physical.items() if c.name.lower() in (db.columns(name) or {})]
        if len(have) != 1:
            raise Unread(f"the view {alias}: the column {c.name} is in {'none' if not have else 'several'} of its tables")
        return have[0]

    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and not isinstance(node.this, exp.Star):
            new = exp.column(node.name.lower(), table=owner(node))
            new.meta.update(node.meta)
            return new
        return node
    columns: dict[str, exp.Expr] = {}
    for item in body.expressions:
        inner = item.unalias()
        if isinstance(inner, exp.Star) or (isinstance(inner, exp.Column) and isinstance(inner.this, exp.Star)):
            which = [tables[inner.table.lower()]] if isinstance(inner, exp.Column) and inner.table else list(physical)
            for new in which:
                for c in db.columns(physical[new]) or {}:
                    columns.setdefault(c, exp.column(c, table=new))
            continue
        name = item.alias_or_name.lower() if isinstance(item, exp.Alias) or isinstance(inner, exp.Column) else ""
        if name:
            columns[name] = inner.copy().transform(put)
    for s, j in sources:
        if j is not None and j.args.get("on") is not None:
            j.set("on", j.args["on"].transform(put))
    where = body.args.get("where")
    cond = [where.this.transform(put)] if where is not None else []
    first = sources[0][0]
    assert isinstance(first, exp.Table)
    return first, [j for _, j in sources[1:] if j is not None], cond, columns


def _fresh(name: str, taken: set[str]) -> str:
    out, i = name, 2
    while out in taken:
        out, i = f"{name}_{i}", i + 1
    taken.add(out)
    return out


def _qualify(tree: exp.Select, views: dict[str, _View], db: Tables) -> None:
    """Every column of the query written with the alias of its source (a table or a view), so that a view's columns
    can be found; select aliases named in GROUP BY, ORDER BY and HAVING are left as they are."""
    sources = _source_list(tree)
    names: dict[str, set[str]] = {}
    for s, _ in sources:
        alias = (s.alias_or_name or "").lower()
        if isinstance(s, exp.Table) and not _is_view(s, views):
            names[alias] = set(db.columns(".".join(p.name.lower() for p in s.parts)) or {})
        else:
            names[alias] = _outputs(s, views, db)
    aliases = {e.alias.lower() for e in tree.expressions if isinstance(e, exp.Alias)}
    late = {id(n) for part in ("group", "order", "having") if tree.args.get(part) is not None for n in tree.args[part].walk()}

    def put(node: exp.Expr) -> exp.Expr:
        if not isinstance(node, exp.Column) or node.table or isinstance(node.this, exp.Star):
            return node
        name = node.name.lower()
        if id(node) in late and name in aliases:
            return node
        have = [a for a, cols in names.items() if name in cols]
        if len(have) != 1:
            if id(node) in late:
                return node
            raise Unread(f"the column {name} is in {'none' if not have else 'several'} of the tables and views {', '.join(names)}")
        return exp.column(name, table=have[0])
    for key in ("expressions", "where", "group", "having", "order"):
        value = tree.args.get(key)
        if isinstance(value, list):
            tree.set(key, [v.transform(put) for v in value])
        elif value is not None:
            tree.set(key, value.transform(put))
    for j in tree.args.get("joins") or []:                  # a join's ON, not the view it joins (its columns are its own)
        if j.args.get("on") is not None:
            j.set("on", j.args["on"].transform(put))


def _outputs(source: exp.Expr, views: dict[str, _View], db: Tables) -> set[str]:
    body = source.this if isinstance(source, exp.Subquery) else views[source.name.lower()].body if isinstance(source, exp.Table) else None
    if not isinstance(body, exp.Select):
        return set()
    out: set[str] = set()
    for item in body.expressions:
        inner = item.unalias()
        if isinstance(inner, exp.Star) or (isinstance(inner, exp.Column) and isinstance(inner.this, exp.Star)):
            for s, _ in _source_list(body):
                if isinstance(s, exp.Table):
                    out |= set(db.columns(".".join(p.name.lower() for p in s.parts)) or {})
        elif isinstance(item, exp.Alias) or isinstance(inner, exp.Column):
            out.add(item.alias_or_name.lower())
    return out


def _put(tree: exp.Select, alias: str, columns: dict[str, exp.Expr]) -> None:
    """The query's columns of the view `alias` replaced by what they stand for."""
    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and node.table and node.table.lower() == alias:
            if isinstance(node.this, exp.Star):
                raise Unread(f"{alias}.*: a query that is read names its columns")
            found = columns.get(node.name.lower())
            if found is None:
                raise Unread(f"the column {alias}.{node.name}: the view {alias} has no such column")
            copy = found.copy()
            return copy if isinstance(copy, (exp.Column, exp.Paren, exp.Literal, exp.Func)) else exp.Paren(this=copy)
        return node
    for key in ("expressions", "where", "group", "having", "order", "joins"):
        value = tree.args.get(key)
        if isinstance(value, list):
            tree.set(key, [v.transform(put) for v in value])
        elif value is not None:
            tree.set(key, value.transform(put))
