"""Which join of SQL Server's statement may take a HASH hint (dialect_mssql_plans.py holds the rules that rewrite the
statement): a join to a CTE on an equality, unless folding the constants would leave it no equality to hash by."""
from __future__ import annotations

import re

from sqlglot import exp

from .dialect_names import reads_itself
from .walks import find


def _unparen(e: exp.Expr) -> exp.Expr:
    while isinstance(e, exp.Paren):
        e = e.this
    return e


def _hash_ctes(tree: exp.Expr, union_keys: bool = False) -> exp.Expr:
    """A join to a CTE, or to a subquery that reads one, on an equality, as a HASH join: each side is computed once, not
    the CTE again for every row of the other (SQL Server inlines a CTE). `union_keys`: an IS NOT DISTINCT FROM with a
    side read from a UNION (the answer's keys) too, where nothing above the join filters on a value (_values_kept)."""
    ctes = {cte.alias: cte.this for cte in find(tree, exp.CTE)}
    readers = _readers(tree, ctes)
    # no hint in a recursive CTE (calcs_smooth.py): SQL Server takes none on a join that reads the recursive reference
    recursive = {id(j) for cte in find(tree, exp.CTE) if reads_itself(cte) for j in find(cte.this, exp.Join)}
    for j in find(tree, exp.Join):
        if id(j) in recursive:
            continue
        t = j.this
        reads = [t] if isinstance(t, exp.Table) else find(t, exp.Table) if isinstance(t, exp.Subquery) else []
        select = j.parent_select
        unions = union_keys and isinstance(select, exp.Select) and _values_kept(select, readers, ctes)
        if (any(not x.args.get("db") and x.name in ctes for x in reads) and _equality(j.args.get("on"))      # a CTE or a subquery of one
                and _hashable(j.args.get("on"), select, ctes, readers, unions)):
            j.set("hint", "HASH")
            if not j.args.get("side"):
                j.set("kind", "INNER")
    return tree


Readers = dict[str, list[tuple[exp.Select, str]]]     # a CTE's name -> each select that reads it, and its alias there


def _readers(tree: exp.Expr, ctes: dict[str, exp.Expr]) -> Readers:
    """The selects that read each CTE in their FROM or a join, with the CTE's alias in each."""
    out: Readers = {}
    for t in find(tree, exp.Table):
        if not t.args.get("db") and t.name in ctes and isinstance(t.parent, exp.From | exp.Join) and isinstance(s := t.parent_select, exp.Select):
            out.setdefault(t.name, []).append((s, t.alias_or_name))
    return out


def _hashable(on: exp.Expr | None, select: exp.Select | None, ctes: dict[str, exp.Expr], readers: Readers, unions: bool = False) -> bool:
    """The join's condition keeps an equality to hash by once SQL Server has folded the constants: one of its equalities
    has no side that is a column held to one value (_pinned). A request's filter on the column a trim ranks by (`@de`
    under a trim of the top countries) makes both sides of `x.__entity = r.__unit` the one country; SQL Server folds
    the equality to two constants, and the HASH hint leaves it no plan (error 8622). There the join takes no hint: one
    key, nothing to hash (the statement ran in 0.1 s). A side held by a reader of the join's select counts too
    (_held_above): SQL Server inlines the CTE into that reader and folds the same way.

    An IS NOT DISTINCT FROM takes the hint only when neither side is read from a UNION: the answer's keys are the union
    of every part's, and a condition of the answer on a part's value (`having`) makes the outer join to that part an
    inner one, so a part held to one value somewhere in its own CTEs holds the keys too, past what _pinned follows (a
    feature table on the model with watermarks, error 8622; those joins went without the hint before), or
    when `unions`: no select above the join filters on a value (_values_kept), so that the outer join stays one."""
    if on is None or select is None:
        return False
    parts = on.flatten() if isinstance(on, exp.And) else [on]

    def keeps(c: exp.Expr) -> bool:
        if not isinstance(c, exp.EQ | exp.NullSafeEQ):
            return False
        sides = [_unparen(c.this), _unparen(c.expression)]
        if isinstance(c, exp.NullSafeEQ) and not unions and any(isinstance(x, exp.Column) and _from_union(x, select, ctes) for x in sides):
            return False
        return not any(isinstance(x, exp.Column) and (_pinned(x, select, ctes) or _held_above(x, select, readers)) for x in sides)

    return any(keeps(_unparen(p)) for p in parts)


KEY = re.compile(r"k\d+")      # the engine's names of the answer's keys (k0, k1, ...): any other column is a value


def _values_kept(select: exp.Select, readers: Readers, ctes: dict[str, exp.Expr]) -> bool:
    """No select that reads the rows of `select` (the select around it as a subquery or in a UNION, the readers of its
    CTE, and theirs) filters on anything but the answer's keys: no WHERE, HAVING or join condition of theirs reads a
    column other than k0, k1, ... (or one made of them, `_key`). Such a filter (a `having`, a dimension from a measure filtered by its value) turns an
    outer join to a part into an inner one, and a part held to one key value deep in its CTEs then holds the answer's
    keys too: a hashed equality folded to two constants, error 8622. A scalar subquery (`<= (SELECT max(k1) FROM g)`)
    reads the rows without keeping them: not followed."""
    seen: set[int] = set()
    todo: list[exp.Expr] = [select]
    while todo:
        node = todo.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, exp.Select) and _filters_values(node, ctes):
            return False
        parent = node.parent
        if isinstance(parent, exp.CTE):
            todo += [r for r, _ in readers.get(parent.alias, [])]
        elif isinstance(parent, exp.SetOperation | exp.Select) and parent is not None:
            todo.append(parent)
        elif isinstance(parent, exp.Subquery | exp.From | exp.Join | exp.TableAlias | exp.Paren):
            if isinstance(parent, exp.Subquery) and not isinstance(parent.parent, exp.From | exp.Join | exp.SetOperation):
                continue                    # a scalar or IN subquery: its rows are not those of the select around it
            todo.append(parent)
    return True


def _filters_values(select: exp.Select, ctes: dict[str, exp.Expr]) -> bool:
    """The select's WHERE, HAVING or a join's condition reads a column that is not one of the answer's keys."""
    conds = [select.args.get("where"), select.args.get("having"), *(j.args.get("on") for j in select.args.get("joins") or [])]
    return any(not _key(c, select, ctes) for x in conds if x is not None for c in find(x, exp.Column))


def _key(col: exp.Column, select: exp.Select, ctes: dict[str, exp.Expr], depth: int = 0) -> bool:
    """The column, read in `select`, cannot be empty where a part's value is: one of the answer's keys (k0, k1, ...), or
    made in the source it is read from (a subquery, a CTE, each branch of a UNION, followed through `*`) of such a
    column (a nested measure's entity, `k1 AS __entity`), of a constant (the flags of total rows), or by a window
    function of such columns, whatever it is ordered by (the places of `limit` within total rows, counted over the flags
    in the order of a measure): no condition on it turns an outer join below into an inner one."""
    if KEY.fullmatch(col.name):
        return True
    f = select.args.get("from_")
    sources = [x for x in [f.this if f is not None else None, *(j.this for j in select.args.get("joins") or [])] if x is not None]
    named = [x for x in sources if x.alias_or_name == col.table] if col.table else sources if len(sources) == 1 else []
    if depth > 30 or len(named) != 1:
        return False
    src = named[0]
    body = src.this if isinstance(src, exp.Subquery) else ctes.get(src.name) if isinstance(src, exp.Table) and not src.args.get("db") else None
    branches = _branches(body) if body is not None else []
    if not branches:
        return False
    first = branches[0].expressions
    names = [e.alias_or_name for e in first]
    if col.name not in names:
        return len(branches) == 1 and any(map(_star, first)) and _key(exp.column(col.name), branches[0], ctes, depth + 1)
    at = names.index(col.name)
    forward = not any(map(_star, first[:at]))      # a branch's columns are matched by place: counted from the end after a `*`
    if not forward and any(map(_star, first[at:])):
        return False
    for b in branches:
        i = at if forward else len(b.expressions) - (len(first) - at)
        if not 0 <= i < len(b.expressions) or any(map(_star, b.expressions[:i] if forward else b.expressions[i:])):
            return False
        e = b.expressions[i].this if isinstance(b.expressions[i], exp.Alias) else b.expressions[i]
        if not (_constant(e) or isinstance(e, exp.Column) and _key(e, b, ctes, depth + 1)
                or isinstance(e, exp.Window) and all(_key(c, b, ctes, depth + 1) for c in find(e.this, exp.Column))):
            return False
    return True


def _star(e: exp.Expr) -> bool:
    """`*` or `t.*` in a select's list."""
    return isinstance(e, exp.Star) or isinstance(e, exp.Column) and isinstance(e.this, exp.Star)


def _branches(body: exp.Expr) -> list[exp.Select]:
    """The selects of a query: itself, or each branch of a UNION (empty when a branch is anything else)."""
    if isinstance(body, exp.Select):
        return [body]
    if isinstance(body, exp.SetOperation):
        left, right = _branches(body.this), _branches(body.expression)
        return [*left, *right] if left and right else []
    return []


def _from_union(col: exp.Column, select: exp.Select, ctes: dict[str, exp.Expr]) -> bool:
    """The column is read in `select` from a source (a subquery or a CTE) that is a UNION."""
    f = select.args.get("from_")
    sources = [x for x in [f.this if f is not None else None, *(j.this for j in select.args.get("joins") or [])] if x is not None]
    named = [x for x in sources if x.alias_or_name == col.table] if col.table else sources if len(sources) == 1 else []
    if len(named) != 1:
        return False
    src = named[0]
    inner = src.this if isinstance(src, exp.Subquery) else ctes.get(src.name) if isinstance(src, exp.Table) and not src.args.get("db") else None
    return isinstance(inner, exp.SetOperation)


def _pinned(col: exp.Column, select: exp.Select, ctes: dict[str, exp.Expr], depth: int = 0) -> bool:
    """The column, read in `select`, holds one value at most: a condition of the WHERE of `select`, or of a select or CTE
    it reads the column from (followed through columns projected as they are, and `r.*`), makes it equal to a constant
    (`= 'DE'`, `IN ('DE')`, `IS NULL`), or the column is a constant there (`NULL AS k0`). A condition on a twin of the
    column, the same expression under another name in its source, holds it too (`acq_campaigns.channel` shown as the
    dimension and as the filter `acq_channel` of `@acq_paid`). False when the column's source is anything else (an
    expression, a UNION, a name not found)."""
    if depth > 30:
        return False
    if (where := select.args.get("where")) is not None and any(_held(c, t) for c in _conjuncts(where.this) for t in [col, *_twins(col, select, ctes)]):
        return True
    f = select.args.get("from_")
    sources = [s for s in [f.this if f is not None else None, *(j.this for j in select.args.get("joins") or [])] if s is not None]
    named = [s for s in sources if s.alias_or_name == col.table] if col.table else sources if len(sources) == 1 else []
    if len(named) != 1:
        return False
    src = named[0]
    inner = src.this if isinstance(src, exp.Subquery) else ctes.get(src.name) if isinstance(src, exp.Table) and not src.args.get("db") else None
    if not isinstance(inner, exp.Select):
        return False
    shown = next((e for e in inner.expressions if e.alias_or_name == col.name), None)
    if shown is None:       # SELECT r.*: the column of r
        stars = [e for e in inner.expressions if isinstance(e, exp.Star) or (isinstance(e, exp.Column) and isinstance(e.this, exp.Star))]
        return len(stars) == 1 and _pinned(exp.column(col.name, stars[0].table if isinstance(stars[0], exp.Column) else None), inner, ctes, depth + 1)
    shown = _unparen(shown.this if isinstance(shown, exp.Alias) else shown)
    if _constant(shown):
        return True
    return isinstance(shown, exp.Column) and _pinned(shown, inner, ctes, depth + 1)


def _twins(col: exp.Column, select: exp.Select, ctes: dict[str, exp.Expr]) -> list[exp.Column]:
    """The other columns of the source `col` is read from in `select` (a subquery or a CTE) that are the same expression."""
    f = select.args.get("from_")
    sources = [s for s in [f.this if f is not None else None, *(j.this for j in select.args.get("joins") or [])] if s is not None]
    named = [s for s in sources if s.alias_or_name == col.table] if col.table else sources if len(sources) == 1 else []
    src = named[0] if len(named) == 1 else None
    inner = src.this if isinstance(src, exp.Subquery) else ctes.get(src.name) if isinstance(src, exp.Table) and not src.args.get("db") else None
    if not isinstance(inner, exp.Select):
        return []
    made = {e.alias_or_name: _unparen(e.this if isinstance(e, exp.Alias) else e) for e in inner.expressions}
    if (mine := made.get(col.name)) is None or _constant(mine):
        return []
    return [exp.column(n, col.table) for n, e in made.items() if n != col.name and e == mine]


def _held_above(col: exp.Column, select: exp.Select, readers: Readers, depth: int = 0) -> bool:
    """The column, read in `select`, is shown by it (as it is, or by `*`) under a name that a select reading `select` (a
    reader of its CTE, or the select around its subquery) holds to one value in its WHERE, or shows again to one that
    does: `(customers.country) AS __d_country` in a fact's CTE, read by a part `WHERE __d_country IN ('DE')` (`@de`)."""
    parent = select.parent
    if depth > 30 or not isinstance(parent, exp.CTE | exp.Subquery):
        return False
    if isinstance(parent, exp.CTE):
        outs = readers.get(parent.alias, [])
    elif isinstance(parent.parent, exp.From | exp.Join) and isinstance(above := parent.parent_select, exp.Select):
        outs = [(above, parent.alias)]
    else:
        return False

    def shows(e: exp.Expr) -> bool:
        e = _unparen(e.this if isinstance(e, exp.Alias) else e)
        if isinstance(e, exp.Star):
            return True
        if isinstance(e, exp.Column) and isinstance(e.this, exp.Star):
            return not e.table or e.table == col.table
        return isinstance(e, exp.Column) and e.name == col.name and e.table in (col.table, "")     # unqualified: only one source can show the name

    names = {col.name if isinstance(_unparen(e.this if isinstance(e, exp.Alias) else e), exp.Star | exp.Column) and e.alias_or_name in ("*", "") else e.alias_or_name
             for e in select.expressions if shows(e)}
    for reader, alias in outs:
        for name in names:
            c = exp.column(name, alias)
            where = reader.args.get("where")
            if (where is not None and any(_held(x, c) for x in _conjuncts(where.this))) or _held_above(c, reader, readers, depth + 1):
                return True
    return False


def _constant(e: exp.Expr) -> bool:
    """An expression of no column and no subquery: a literal, NULL, a cast of one."""
    return not any(isinstance(n, exp.Column | exp.Subquery | exp.Select | exp.Star) for n in e.walk())


def _conjuncts(e: exp.Expr) -> list[exp.Expr]:
    """The conditions joined by AND, in parentheses too."""
    e = _unparen(e)
    return [*_conjuncts(e.this), *_conjuncts(e.expression)] if isinstance(e, exp.And) else [e]


def _held(cond: exp.Expr, col: exp.Column) -> bool:
    """`col = constant`, `constant = col` or `col IN (constant)`, the column named as `col` is (its table, if it has one)."""
    def same(e: exp.Expr) -> bool:
        e = _unparen(e)
        return isinstance(e, exp.Column) and e.name == col.name and (not e.table or not col.table or e.table == col.table)

    match cond:
        case exp.EQ() | exp.NullSafeEQ():
            return (same(cond.this) and _constant(cond.expression)) or (same(cond.expression) and _constant(cond.this))
        case exp.In():
            values = cond.expressions
            return same(cond.this) and not cond.args.get("query") and len(values) == 1 and _constant(values[0])
        case exp.Is():
            return same(cond.this) and isinstance(cond.expression, exp.Null)
        case _:
            return False


def _equality(on: exp.Expr | None) -> bool:
    """The condition has a plain equality of two expressions of columns (`__k = concat(a, '/', b)` too) among the
    conditions it joins by AND (a hash join needs one). Not IS NOT DISTINCT FROM alone: a filter on the key outside
    (a drill's `r.k0 = 'FR'`) makes both sides one value, no equality is left for the hash join, and the hint fails
    the statement (error 8622)."""
    if on is None:
        return False
    parts = on.flatten() if isinstance(on, exp.And) else [on]
    return any(isinstance(_unparen(c), exp.EQ | exp.NullSafeEQ) and _unparen(c).this.find(exp.Column) is not None
               and _unparen(c).expression.find(exp.Column) is not None for c in parts)
