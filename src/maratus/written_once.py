"""The rows a statement reads several times written once, for DuckDB (docs/design/written-once.md).

An inner statement (the groups of a nested measure, the answer for one value of a parameter, a total row) is compiled by itself, so it writes the
CTEs it reads again: four measures over the months of a customer wrote, and DuckDB computed, the same rows of the fact four times. Here the CTEs
that say the same thing move into the outermost WITH, once, and every place that read a copy reads that one.

Two CTEs are the same when they are written alike and the CTEs they read are the same ones. The CTEs of a fact's rows (`f_...`) that differ in
nothing but the columns they keep become one that keeps the columns of all; the join of a table of groups by its key, which finds a row or none, is
such columns too (the total row does not read the name of each department). The tables of groups several joins read are written once too.
Nothing else of the statement changes.

A CTE moves with everything it reads, or stays. After the move every name read in every scope is looked up again (`_resolved`) and must be the CTE it
was before (or the one that took its place), or no CTE where it was none: a statement for which that does not hold is left as it was."""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TypeAlias, TypeVar

from sqlglot import exp

from . import sqltree as t
from .savings import saves
from .sqltree import Relation, Text

E = TypeVar("E", bound=exp.Expr)

WORD = re.compile(r"\w+")
GROUPED = re.compile(r"\((SELECT .* GROUP BY .*)\) AS (\w+)", re.DOTALL)        # a table of groups in FROM, as the builder writes it
ROWS_ONLY = {"expressions", "from_", "joins", "where"}       # what a CTE of a fact's rows is made of
READS_ROWS = (exp.Query, exp.From, exp.Join, exp.CTE, exp.With)      # the way from a statement to a query it reads in FROM

STRICT = False           # set by the tests: a statement that fails the check is an error there, not left as it was

Same: TypeAlias = int           # what a CTE says, numbered: how it is written, and what the CTEs it reads say


@dataclass(slots=True)
class _Rows:
    """The rows of a fact CTEs keep columns of: each column by its name, of any of them, and the tables of groups joined for them, by alias."""
    columns: dict[str, exp.Expr]
    joins: dict[str, exp.Join]

    def take(self, columns: dict[str, exp.Expr], joins: dict[str, exp.Join]) -> bool:
        """Those of one more CTE, unless a name is another column in it, or another table."""
        if any((mine := self.columns.get(name)) is not None and mine != x for name, x in columns.items()) or \
                any((there := self.joins.get(name)) is not None and there != j for name, j in joins.items()):
            return False
        self.columns = {**columns, **self.columns}
        self.joins = {**joins, **self.joins}
        return True


@dataclass(slots=True)
class _Said:
    """A CTE of the statement."""
    node: exp.CTE
    says: Same
    outer: bool              # it stands in the outermost WITH
    movable: bool            # it may stand there: every CTE it reads does, or may
    reads: tuple[exp.CTE, ...] = ()
    rows: _Rows | None = None


@dataclass(slots=True)
class _Scopes:
    """The CTEs of a statement and which of them each table named in it is."""
    repeated: frozenset[str]                                        # the names several CTEs have
    whole: frozenset[str]                                           # those read with every column they have (`SELECT *`)
    in_texts: frozenset[str]                                        # the names of CTEs that stand in a text of the model too
    groups: Mapping[str, frozenset[str]]                            # the CTEs that are tables of groups, each with its key
    ctes: dict[int, _Said] = field(default_factory=dict)            # by the id of the CTE's node: each after those it reads and those in it
    tables: list[tuple[exp.Table, exp.CTE | None]] = field(default_factory=list)
    rows: dict[Same, list[_Rows]] = field(default_factory=dict)     # of the CTEs of facts' rows, by what they are read from
    said: dict[tuple[object, ...], Same] = field(default_factory=dict)

    def number(self, *said: object) -> Same:
        return self.said.setdefault(said, len(self.said))


def written_once(tree: exp.Expr) -> exp.Expr:
    """The statement with each group of equal CTEs written once; the tree is changed in place. A CTE of the outermost WITH keeps its name."""
    names: Counter[str] = Counter()
    grouped: dict[str, list[tuple[Relation, str]]] = {}
    texts: list[str] = []
    for n in tree.walk():
        if isinstance(n, exp.CTE):
            names[n.alias] += 1
        elif isinstance(n, Text):
            texts.append(n.this)
            if isinstance(n, Relation) and (m := GROUPED.fullmatch(n.this)):
                grouped.setdefault(m[1], []).append((n, m[2]))
    many = {body: nodes for body, nodes in grouped.items() if len(nodes) > 1}
    if not saves("written_once") or not many and all(n == 1 for n in names.values()):
        return tree
    words = {w for x in dict.fromkeys(texts) for w in WORD.findall(x)}        # a CTE the model's own SQL may name is left where it is
    many = {body: nodes for body, nodes in many.items() if names.keys().isdisjoint(WORD.findall(body))}
    groups = _tables_of_groups(tree, many, words | set(names)) if many else {}
    scopes = _read(tree, frozenset(n for n, k in names.items() if k > 1 and n not in words), frozenset(words & names.keys()), groups)
    copies = Counter(x.says for x in scopes.ctes.values() if x.movable)
    again = _with_what_they_read(scopes, {says for says, n in copies.items() if n > 1})
    if again:
        before = _resolved(tree)
        moved = _Moved()
        _move(tree, scopes, again, words, moved)
        if not moved.keeps(before, _resolved(tree)):
            if STRICT:
                raise AssertionError(f"a name of this statement is another table after its CTEs moved:\n{t.duckdb_text(tree)}")
            moved.back()
    return tree


def _with_what_they_read(scopes: _Scopes, again: set[Same]) -> set[Same]:
    """What moves: `again`, and the CTEs of inner statements those read, though there is one copy of them (two equal CTEs of one WITH read the same one)."""
    out = set(again)
    todo = [x for x in scopes.ctes.values() if x.movable and not x.outer and x.says in out]
    while todo:
        for said in (scopes.ctes[id(c)] for c in todo.pop().reads):
            if not said.outer and said.says not in out:
                out.add(said.says)
                todo += [x for x in scopes.ctes.values() if x.movable and not x.outer and x.says == said.says]
    return out


# ---- what a name is, before and after -----------------------------------------------------------------------------------

Found: TypeAlias = dict[int, tuple[exp.CTE | None, ...]]         # by the id of a table, or of a text: the CTEs its names are, None for a name of none


def _resolved(tree: exp.Expr) -> Found:
    """What each table of the statement is where it stands, by the rules of SQL alone: the nearest WITH around it that has the name; a CTE sees those
    before it in its WITH, and itself in a recursive one. For a text of the model, what each of its words would be."""
    out: Found = {}
    stack: list[tuple[exp.Expr, dict[str, exp.CTE]]] = [(tree, {})]
    while stack:
        node, seen = stack.pop()
        if (w := node.args.get("with_")) is not None:
            for c in w.expressions:
                stack.append((c.this, {**seen, c.alias: c} if w.args.get("recursive") else seen))
                seen = {**seen, c.alias: c}
        if isinstance(node, exp.Table):
            out[id(node)] = (None if node.args.get("db") else seen.get(node.name),)
        elif isinstance(node, Text) and not seen.keys().isdisjoint(words := WORD.findall(node.this)):
            out[id(node)] = tuple(seen[x] for x in words if x in seen)
        stack += [(child, seen) for child in node.iter_expressions() if child is not w]
    return out


@dataclass(slots=True)
class _Moved:
    """What was moved: how to undo it, and which CTE stands for one that was taken out."""
    undo: list[Callable[[], object]] = field(default_factory=list)
    stands: dict[int, exp.CTE] = field(default_factory=dict)            # by the id of a CTE's node
    copies: dict[int, int] = field(default_factory=dict)                # by the id of a copied table: the id of the table it was copied from

    def set(self, node: exp.Expr, key: str, value: object) -> None:
        """node.set(key, value), to be undone."""
        old = node.args.get(key)
        self.undo.append(lambda: node.set(key, old))
        node.set(key, value)

    def copy(self, node: E) -> E:
        """A copy to stand in another CTE, whose tables are to be what those of `node` were."""
        out = node.copy()
        for old, new in zip(node.walk(), out.walk(), strict=True):
            self.copies[id(new)] = self.copies.get(id(old), id(old))
        return out

    def keeps(self, before: Found, after: Found) -> bool:
        """Whether every name left in the statement is what it was; a name of no CTE is a table of the database, before and after."""
        def now(c: exp.CTE | None) -> int | None:
            return None if c is None else id(self.stands.get(id(c), c))
        return all(tuple(map(now, before.get(self.copies.get(n, n), ()))) == tuple(None if c is None else id(c) for c in found) for n, found in after.items())

    def back(self) -> None:
        """The statement as it was."""
        for step in reversed(self.undo):
            step()


def _tables_of_groups(tree: exp.Expr, many: Mapping[str, list[tuple[Relation, str]]], taken: set[str]) -> dict[str, frozenset[str]]:
    """The tables of groups read in several places, each a CTE of the statement; their names, each with its key."""
    made, keys = [], {}
    for body, nodes in many.items():
        name = _free(f"t_{nodes[0][1]}", taken)
        keys[name] = _key_of(body)
        made.append(t.cte(name, body))
        for n, alias in nodes:
            n.replace(t.table(name, alias))
    w = tree.args.get("with_")
    if w is None:
        tree.set("with_", exp.With(expressions=made))
    else:
        w.set("expressions", [*made, *w.expressions])
    return keys


def _key_of(body: str) -> frozenset[str]:
    """The columns a table of groups has one row for each value of (derived_groups.groups_sql: `... GROUP BY __b.code, __b.year`)."""
    return frozenset(x.strip().removeprefix("__b.") for x in body.rpartition(" GROUP BY ")[2].split(","))


def _free(name: str, taken: set[str]) -> str:
    """A name of the statement's own nothing has yet, `name` if it is free; it is taken then."""
    out, n = name, 1
    while out in taken:
        n += 1
        out = f"{name}_{n}"
    taken.add(out)
    return out


# ---- what each CTE says ------------------------------------------------------------------------------------------------


def _read(tree: exp.Expr, repeated: frozenset[str], in_texts: frozenset[str], groups: Mapping[str, frozenset[str]]) -> _Scopes:
    """What each CTE of the statement says."""
    whole = frozenset(x.name for s in tree.find_all(exp.Select) if any(e.is_star for e in s.expressions) for x in _from(s)) if repeated else frozenset()
    out = _Scopes(repeated, whole, in_texts, groups)
    if repeated:
        _visit(tree, tree, {}, True, out, [])
    return out


def _from(s: exp.Select) -> Iterator[exp.Table]:
    """The tables a SELECT reads in FROM and its joins."""
    for x in (s.args.get("from_"), *(s.args.get("joins") or [])):
        if x is not None and isinstance(x.this, exp.Table):
            yield x.this


def _visit(root: exp.Expr, tree: exp.Expr, seen: dict[str, exp.CTE], of_rows: bool, out: _Scopes, read: list[exp.CTE | None]) -> None:
    """The CTEs and the tables under `root`, with the CTEs seen from there; `read` gets which CTE each table is. `of_rows`: the query is read in FROM,
    not in an expression of a row, whose query may read that row."""
    stack = [(root, of_rows)]
    while stack:
        node, rows = stack.pop()
        if isinstance(node, exp.Table):
            c = None if node.args.get("db") else seen.get(node.name)
            out.tables.append((node, c))
            read.append(c)
        w = node.args.get("with_")
        if w is None or node is not root:
            if w is not None:           # a query of its own: what its WITH names is seen in it only
                _visit(node, tree, seen, rows, out, read)
                continue
        else:
            seen = _with(w, tree, seen, rows, out, read)
        for child in node.iter_expressions(reverse=True):
            if child is not w:
                in_from = isinstance(child, READS_ROWS) and (not isinstance(child, exp.Subquery) or isinstance(node, (exp.From, exp.Join)))
                stack.append((child, rows and in_from))


def _with(w: exp.With, tree: exp.Expr, seen: dict[str, exp.CTE], of_rows: bool, out: _Scopes, read: list[exp.CTE | None]) -> dict[str, exp.CTE]:
    """The CTEs of a WITH; what is seen after it."""
    for c in w.expressions:
        inner: list[exp.CTE | None] = []
        before = len(out.ctes)
        _visit(c.this, tree, {**seen, c.alias: c} if w.args.get("recursive") else seen, of_rows, out, inner)     # it may read itself
        own = {id(x.node) for x in list(out.ctes.values())[before:]}
        others = [x for x in inner if x is not None and id(x) not in own]
        out.ctes[id(c)] = _said(c, out, others, w.parent is tree, of_rows)
        read += others
        seen = {**seen, c.alias: c}
    return seen


def _said(c: exp.CTE, scopes: _Scopes, others: list[exp.CTE], outer: bool, of_rows: bool) -> _Said:
    """What the CTE says; `others`: the CTEs its tables are, but for those in it."""
    if c.alias not in scopes.repeated or not of_rows or any(x is c for x in others):
        return _Said(c, scopes.number(c.alias, id(c)), outer, outer)           # like no other
    reads = [scopes.ctes[id(x)] for x in others]
    movable = outer or all(x.movable for x in reads) and (not scopes.in_texts or not any(
        isinstance(n, Text) and not scopes.in_texts.isdisjoint(WORD.findall(n.this)) for n in c.this.walk()))         # nor does a text in it read one
    how, sources = c.args.get("materialized"), tuple(x.says for x in reads)
    if (columns := _columns(c, scopes)) is None:
        return _Said(c, scopes.number(how, hash(c.this), sources), outer, movable, tuple(others))
    s = c.this
    spare = _joined_groups(s, scopes)
    named = [x for j in spare.values() if (x := next((o for o in others if isinstance(j.this, exp.Table) and o.alias == j.this.name), None)) is not None]
    sources = tuple(scopes.ctes[id(x)].says for x in others if all(x is not y for y in named))
    kept = tuple(hash(j) for j in s.args.get("joins") or () if all(j is not x for x in spare.values()))
    says = scopes.number("rows", how, hash(s.args.get("from_")), kept, hash(s.args.get("where")), sources)
    found = scopes.rows.setdefault(says, [])
    n = next((n for n, x in enumerate(found) if x.take(columns, spare)), len(found))
    if n == len(found):
        found.append(_Rows(columns, spare))
    return _Said(c, scopes.number(says, "of columns", n), outer, movable, tuple(others), found[n])


def _columns(c: exp.CTE, scopes: _Scopes) -> dict[str, exp.Expr] | None:
    """The columns a CTE of a fact's rows keeps, by name; None for any other CTE."""
    s = c.this
    if not c.alias.startswith("f_") or c.alias in scopes.whole or not isinstance(s, exp.Select) or any(v for k, v in s.args.items() if k not in ROWS_ONLY):
        return None
    if not all(isinstance(e, exp.Alias) and e.find(exp.AggFunc) is None for e in s.expressions):
        return None
    return {e.alias: e for e in s.expressions}


def _joined_groups(s: exp.Select, scopes: _Scopes) -> dict[str, exp.Join]:
    """The tables of groups joined to a fact's rows for their columns alone, by alias: by the whole key, so that each row meets one row or none, and read by
    no condition and no other join."""
    joins = s.args.get("joins") or []
    out = {}
    for j in joins:
        if isinstance(j.this, exp.Table):
            alias, key = j.this.alias, scopes.groups.get(j.this.name)
        elif isinstance(j.this, Relation) and (m := GROUPED.fullmatch(j.this.this)) is not None:
            alias, key = m[2], _key_of(m[1])
        else:
            continue
        if key is None or j.side != "LEFT" or not key <= _equal(j.args.get("on"), alias):
            continue
        others = [x for x in (*joins, s.args.get("where")) if x is not None and x is not j]
        if not any(alias in WORD.findall(t.duckdb_text(x)) for x in others):
            out[alias] = j
    return out


def _equal(on: exp.Expr | None, alias: str) -> set[str]:
    """The columns of `alias` a join's condition holds equal to something of another table."""
    out: set[str] = set()
    for x in t.tree_of(on.copy()).flatten() if isinstance(on, exp.And) else () if on is None else (t.tree_of(on.copy()),):
        if isinstance(x, exp.EQ):
            sides = [y.unnest() for y in (x.this, x.expression)]
            for mine, other in (sides, sides[::-1]):
                if isinstance(mine, exp.Column) and mine.table == alias and all(c.table and c.table != alias for c in other.find_all(exp.Column)):
                    out.add(mine.name)
    return out


# ---- each once -------------------------------------------------------------------------------------------------------------


def _move(tree: exp.Expr, scopes: _Scopes, again: set[Same], words: set[str], done: _Moved) -> None:
    """The first of the CTEs that say each of `again` into the outermost WITH, before the CTE it stood in; the others out of the statement."""
    said_by: dict[str, set[Same]] = {}
    for x in scopes.ctes.values():
        said_by.setdefault(x.node.alias, set()).add(x.says)
    outside = words | {x.name for x, c in scopes.tables if c is None}
    kept: dict[Same, str] = {}              # those with a CTE in the outermost WITH, whose name stays
    for x in scopes.ctes.values():
        if x.outer and x.says in again:
            if len(said_by[x.node.alias]) > 1 or x.says in kept:      # its name is another CTE's too, somewhere: it stays, and the others are one beside it
                x.says = scopes.number(x.node.alias, id(x.node))
            else:
                kept[x.says] = x.node.alias
    taken = outside | set(said_by)
    placed: dict[Same, str] = {}
    first: dict[Same, exp.CTE] = {}
    out: list[exp.CTE] = []
    for x in scopes.ctes.values():
        moved = x.movable and x.says in again
        if not x.outer and not moved:
            continue
        if not x.outer:
            _take_out(x.node, done)
        if x.says in placed:
            done.stands[id(x.node)] = first[x.says]
            continue
        if moved:
            name = x.node.alias
            first[x.says] = x.node
            placed[x.says] = kept.get(x.says) or (name if len(said_by[name]) == 1 and name not in outside else _free(name, taken))
        out.append(x.node)
    for table, c in scopes.tables:
        if c is not None and (new := placed.get(scopes.ctes[id(c)].says)) is not None and new != table.name:
            if not table.alias:
                done.set(table, "alias", exp.TableAlias(this=t.name(table.name, False)))
            done.set(table, "this", t.name(new, False))
    for c in out:
        x = scopes.ctes[id(c)]
        if x.says not in placed:
            continue
        done.set(c, "alias", exp.TableAlias(this=t.name(placed[x.says], False)))
        if x.rows is not None:
            have = {e.alias for e in c.this.expressions}
            done.set(c.this, "expressions", [*c.this.expressions, *(done.copy(e) for n, e in x.rows.columns.items() if n not in have)])
            there = c.this.args.get("joins") or []
            if missing := [j for j in x.rows.joins.values() if j not in there]:
                done.set(c.this, "joins", [*there, *(done.copy(j) for j in missing)])
    w = tree.args.get("with_")
    if w is None:
        done.set(tree, "with_", exp.With(expressions=out))
    else:
        done.set(w, "expressions", out)


def _take_out(c: exp.CTE, done: _Moved) -> None:
    """The CTE out of its WITH, and the WITH out of its query when it was the last."""
    w = c.parent
    assert isinstance(w, exp.With)
    left = [x for x in w.expressions if x is not c]
    if left:
        done.set(w, "expressions", left)
    elif w.parent is not None:
        done.set(w.parent, "with_", None)
