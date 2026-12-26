"""The names a translated statement defines: every CTE under a name of its own, and names past a database's limit
shortened (dialect.py's `finish`)."""
from __future__ import annotations

import hashlib
import itertools

from sqlglot import exp

from .walks import find


def unique_ctes(tree: exp.Expr) -> exp.Expr:
    """Every CTE under a name of its own. An inner statement (a nested measure, a dimension from a measure) has its own
    WITH with the names the outer one uses too (p0, g); SQL reads the nearest, but ClickHouse 26.11 does not always find
    it ("Unknown table expression identifier 'g'"). A reference without an alias keeps the old name as its alias, so that
    the columns qualified by it still read it."""
    count = itertools.count()

    def walk(node: exp.Expr, names: dict[str, str]) -> None:
        if isinstance(node, exp.Table) and not node.args.get("db") and node.name in names:
            if not node.alias:
                node.set("alias", exp.TableAlias(this=exp.to_identifier(node.name)))
            node.set("this", exp.to_identifier(names[node.name]))
            return
        with_ = node.args.get("with_") if isinstance(node, exp.Query) else None
        if with_:
            names = dict(names)
            for cte in with_.expressions:           # a CTE reads the ones before it, and the outer ones (a recursive one itself)
                if reads_itself(cte):
                    names[cte.alias] = f"{cte.alias}_{next(count)}"
                    walk(cte.this, names)
                else:
                    walk(cte.this, names)
                    names[cte.alias] = f"{cte.alias}_{next(count)}"
                cte.set("alias", renamed(cte, names[cte.alias]))
        for key, value in node.args.items():
            if key != "with_":
                for child in value if isinstance(value, list) else [value]:
                    if isinstance(child, exp.Expr):
                        walk(child, names)

    walk(tree, {})
    return tree


def unique_tables(tree: exp.Expr) -> exp.Expr:
    """No table alias that is a column's alias too: a derived table (or a reading of a table) `__t` in a statement with a column
    `... AS __t` is `__t__1`, and the columns read of it follow. In SQL the two are apart, but ClickHouse 26.11 puts a CTE in
    place where it is read and looks names up through the queries around it: there `__t.price` is a part `price` of the column
    `__t`, or a column of another query. It says "Unknown expression identifier" of a column that is there, or "Correlated
    subqueries are not supported in the left side of JOINs" where nothing is correlated."""
    columns = {a.alias for a in find(tree, exp.Alias)}
    if columns.isdisjoint(a.name for a in find(tree, exp.TableAlias)):
        return tree
    count = itertools.count(1)

    def children(node: exp.Expr, *without: str) -> list[exp.Expr]:
        return [c for k, v in node.args.items() if k not in without for c in (v if isinstance(v, list) else [v]) if isinstance(c, exp.Expr)]

    def walk(node: exp.Expr, names: dict[str, str]) -> None:
        """`names`: the aliases in sight that were renamed."""
        if isinstance(node, exp.Column):
            if node.table in names:
                node.set("table", exp.to_identifier(names[node.table]))
            return
        if not isinstance(node, exp.Select):
            for c in children(node):
                walk(c, names)
            return
        from_, joins = node.args.get("from_"), node.args.get("joins") or []
        read = [*([from_.this] if from_ else []), *(j.this for j in joins)]
        own = dict(names)
        for r in read:                       # a derived table sees the names around the query, not those beside it
            if isinstance(r, exp.Subquery):
                walk(r.this, names)
            if not r.alias_or_name:
                continue
            own.pop(r.alias_or_name, None)
            if r.alias in columns:          # a table of the model too: a measure is often named as its table (impressions of impressions)
                own[r.alias] = new = f"{r.alias}__{next(count)}"
                r.args["alias"].set("this", exp.to_identifier(new))
        for r in read:
            if not isinstance(r, exp.Subquery):
                walk(r, own)
        for j in joins:
            for c in children(j, "this"):
                walk(c, own)
        for c in children(node, "from_", "joins"):          # with it the CTEs, which see the names around only
            walk(c, names if isinstance(c, exp.With) else own)

    walk(tree, {})
    return tree


def shared_ctes(tree: exp.Expr) -> exp.Expr:
    """Every CTE of the statement in one WITH at its top, the equal ones written once. The statement of each level of
    total rows (where GROUPING SETS cannot give them: `one_scan = False`) repeats the inner statements' CTEs (Oracle:
    21 copies of the parts of a nested measure, a plan of 7 800 lines, each copy computed again). Two CTEs are equal
    when their queries are, once the CTEs they read are named as here. Each keeps its name, or gets one of its own when an
    earlier CTE has it (`p0_9`; the rules that look for a CTE by its name, as Oracle's `__n`, still find it); a
    reference without an alias keeps the old name as its alias. The tree as it was when no two CTEs are equal, or when
    a CTE reads a column of a query around it (correlated: it cannot be moved out of that query)."""
    count = itertools.count()
    seen: dict[tuple[exp.Expr, bool], str] = {}    # a CTE's query, with the names of the CTEs it reads as here -> its name
    taken: set[str] = set()
    hoisted: list[exp.CTE] = []
    recursive: list[bool] = []
    work = tree.copy()

    def walk(node: exp.Expr, names: dict[str, str]) -> None:
        if isinstance(node, exp.Table) and not node.args.get("db") and node.name in names:
            if not node.alias:
                node.set("alias", exp.TableAlias(this=exp.to_identifier(node.name)))
            node.set("this", exp.to_identifier(names[node.name]))
            return
        with_ = node.args.get("with_") if isinstance(node, exp.Query) else None
        if with_:
            names = dict(names)
            for cte in with_.expressions:           # a CTE reads the ones before it, and the outer ones
                old = cte.alias
                if reads_itself(cte):               # a recursive CTE: a name of its own, which its body reads
                    name = old
                    while name in taken or name in originals - {old}:
                        name = f"{old}_{next(count)}"
                    taken.add(name)
                    names[old] = name
                    walk(cte.this, names)
                    cte.set("alias", renamed(cte, name))
                    hoisted.append(cte)
                    recursive.append(True)
                    continue
                walk(cte.this, names)
                key = (cte.this, bool(cte.args.get("materialized")))
                if key not in seen:
                    name = old
                    while name in taken or name in originals - {old}:
                        name = f"{old}_{next(count)}"
                    taken.add(name)
                    seen[key] = name
                    cte.set("alias", renamed(cte, seen[key]))
                    hoisted.append(cte)
                names[old] = seen[key]
            node.set("with_", None)
        for value in node.args.values():
            for child in value if isinstance(value, list) else [value]:
                if isinstance(child, exp.Expr):
                    walk(child, names)

    ctes = find(tree, exp.CTE)
    originals = {c.alias for c in ctes}
    if not ctes or any(_correlated(c.this) for c in ctes):
        return tree
    walk(work, {})
    if len(hoisted) == len(ctes):
        return tree
    work.set("with_", exp.With(expressions=hoisted, recursive=bool(recursive) or None))
    return work


def reads_itself(cte: exp.CTE) -> bool:
    """Whether a CTE is recursive: its query reads its own name (calcs_smooth.py's run of a series), not that of a CTE
    of a WITH inside it that has the same name."""
    def shadowed(t: exp.Table) -> bool:
        node: exp.Expr | None = t.parent
        while node is not None and node is not cte:
            with_ = node.args.get("with_") if isinstance(node, exp.Query) else None
            if with_ and any(c.alias == cte.alias for c in with_.expressions):
                return True
            node = node.parent
        return False
    return any(not t.args.get("db") and t.name == cte.alias and not shadowed(t) for t in find(cte.this, exp.Table))


def renamed(cte: exp.CTE, name: str) -> exp.TableAlias:
    """The CTE's alias under a new name, with the list of columns it has (a recursive CTE's, which Oracle needs)."""
    return exp.TableAlias(this=exp.to_identifier(name), columns=[c.copy() for c in cte.args["alias"].columns])


def _correlated(body: exp.Expr) -> bool:
    """Whether a CTE's query reads a column of a table it does not name itself (one of a query around it)."""
    own = {t.alias_or_name for t in find(body, exp.Table)} | {a.name for a in find(body, exp.TableAlias)}
    return any(c.table and c.table not in own for c in find(body, exp.Column))


def reads_outer(tree: exp.Expr) -> bool:
    """Whether an inner statement (a subquery with a WITH of its own) reads a CTE of a statement around it: the answer's
    rows that the windows under a nested measure end on (Query.frame), a fact's first day of data."""
    def walk(node: exp.Expr, around: frozenset[str], visible: frozenset[str]) -> bool:
        if isinstance(node, exp.Table) and not node.args.get("db"):
            return node.name in around
        with_ = node.args.get("with_") if isinstance(node, exp.Query) else None
        if with_:              # the names of the statements around that this one does not define again
            own = frozenset(cte.alias for cte in with_.expressions)
            around, visible = visible - own, visible | own
        return any(walk(child, around, visible) for value in node.args.values() for child in (value if isinstance(value, list) else [value])
                   if isinstance(child, exp.Expr))

    return walk(tree, frozenset(), frozenset())


def short_name(name: str, limit: int) -> str:
    """A name longer than `limit` bytes of UTF-8 as its first bytes and 8 hex digits of its SHA-1; a shorter one as it is."""
    if len(name.encode("utf-8")) <= limit:
        return name
    head = name.encode("utf-8")[:limit - 9].decode("utf-8", errors="ignore")      # not inside a character
    return f"{head}_{hashlib.sha1(name.encode('utf-8')).hexdigest()[:8]}"


def short_names(tree: exp.Expr, limit: int) -> exp.Expr:
    """Every name the statement defines (a column's alias, a CTE, a subquery's alias) longer than `limit` bytes of UTF-8,
    and every reference to it, as its first bytes and 8 hex digits of its SHA-1: unique, the same at every reference, and
    still readable, as SQLAlchemy shortens a long label. The answer's columns keep their full names in `Compiled.columns`;
    a name of the model's tables, which the database has already cut on its own, is left as it is."""
    defined: set[str] = set()
    for a in find(tree, exp.Alias, exp.TableAlias):
        defined.update([a.name, *(c.name for c in a.columns)] if isinstance(a, exp.TableAlias) else [a.alias])
    long = {n for n in defined if len(n.encode("utf-8")) > limit}
    if not long:
        return tree
    names = {n: short_name(n, limit) for n in long}
    for ident in find(tree, exp.Identifier):
        if ident.name in names:
            ident.set("this", names[ident.name])
    return tree
