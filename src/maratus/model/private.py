"""`private` of a table (`customers: {private: [email, phone]}`): the columns no request may read. Their values are in no answer, filter, list of values, row
behind a cell, feature table, profile or error; the model is refused when something of it would show one or pick rows by one. What stays: to count them
(`count`, `count_distinct`), to join by them, to tell rows apart by them (an entity's key, `row_number`), and to ask whether there is one (`IS NOT NULL`).
Whatever is made of a private column (`columns`, `groups`, `union`, `sql`, a session's key) or joined to one holds its values, so it is private too.
The rules in docs/tables.md; what others do and why this is so in docs/design/private-columns.md."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, fields, is_dataclass
from functools import lru_cache
from typing import Any

import sqlglot
from sqlglot import exp

from ..formula import READ, _parse, columns_in, fill, fill_tables
from .keys import _ident
from .objects import Fact, Hidden, Measure, Model, ModelError
from .own_columns import bare_name
from .queries import STUB
from .reads import Read, reads_of

Private = dict[str, dict[str, Hidden]]       # a table (home) -> its private columns, by their names in lower case
COUNTS = ("count", "count_distinct")
KEPT = "a private column is counted (agg: count_distinct), joined by, or asked whether it is there (IS NOT NULL), and shown by nothing"


def private_of(t: str, v: Mapping[str, Any]) -> tuple[str, ...]:
    """`private: [email, phone]` of the table `t`."""
    said = v["private"]
    if v.get("table") is not None and v["table"] != t:
        raise ModelError(f"table {t}: private: {t} is a role of {v['table']}, whose rows it reads: write it on {v['table']}")
    if not isinstance(said, list) or not said:
        raise ModelError(f"table {t}: private: a list of its columns (private: [email, phone]), got {said!r}")
    return tuple(dict.fromkeys(_ident(c, f"table {t}: private") for c in said))


def home(model: Model, table: str) -> str:
    """The table by which its private columns are kept: two tables of the model with one `source` are one."""
    base = model.source(table)
    return model.physical.get(base, base).lower()


def is_private(model: Model, table: str, column: str) -> bool:
    return bool(model.private) and column.lower() in model.private.get(home(model, table), {})


def named_private(model: Model) -> list[tuple[str, str]]:
    """(table, column) of those the model itself names, as it writes them."""
    return [(t, x.name) for t in model.tables if t not in model.sources for x in model.private.get(home(model, t), {}).values() if not x.why]


def every_name(model: Model) -> frozenset[str]:
    """The names of all private columns, in lower case."""
    return frozenset(c for columns in model.private.values() for c in columns)


PATTERN = re.compile(r"\bCOLUMNS\s*\(|\w+\.\*(?!\s*\w)", re.IGNORECASE)


# what an expression tells of the columns it reads

@lru_cache(maxsize=4096)
def told(sql: str, counted: bool = False) -> frozenset[str]:
    """The columns (in lower case) whose values an expression gives, or decides by: those of `x IS NULL` are not among them; nor, of an expression that is
    `counted`, those it only hands on (lower(email), CASE WHEN paid THEN email END)."""
    return frozenset(c.name.lower() for c in _parse(sql).find_all(exp.Column) if c.name and not _null_test(c) and not (counted and _handed_on(c, None)))


def _null_test(c: exp.Expr) -> bool:
    node: exp.Expr | None = c.parent
    while isinstance(node, exp.Paren):
        node = node.parent
    return isinstance(node, exp.Is) and isinstance(node.expression, exp.Null)


def _handed_on(c: exp.Expr, to: tuple[type[exp.Expr], ...] | None) -> bool:
    """Whether the value reaches the whole expression (`to` None), or an aggregate of `to`, without being compared on the way."""
    node, up = c, c.parent
    while up is not None:
        if to is not None and isinstance(up, to):
            return True
        if isinstance(up, (exp.Predicate, exp.Connector, exp.Not, exp.Query, exp.Window)) or (isinstance(up, (exp.If, exp.Case)) and node.arg_key == "this"):
            return False
        node, up = up, up.parent
    return to is None


# which columns are private: the model's lists, and what holds the same values

@dataclass(frozen=True, slots=True)
class _Pass:
    """The columns of a table whose values another column holds."""
    table: str
    columns: frozenset[str]
    to: str
    column: str
    why: str                                     # "made of" or "joined to"


def private_columns(model: Model, said: Mapping[str, tuple[str, ...]]) -> Private:
    """The private columns of every table: those the model names, and those that hold their values."""
    out: Private = {}
    for t, columns in said.items():
        out.setdefault(home(model, t), {}).update({c.lower(): Hidden(c) for c in columns})
    passes, grown = list(_passes(model)), True
    while grown:
        grown = False
        found = [(p.to, p.column, f"{p.why} {p.table}.{c}") for p in passes for c in sorted(p.columns & out.get(home(model, p.table), {}).keys())]
        found += [(t, c, "made by its sql") for t, q in model.queries.items() for c in _query_gives(model, q.sql, out)]
        for t, c, why in found:
            mine = out.setdefault(home(model, t), {})
            if c.lower() not in mine:
                mine[c.lower()], grown = Hidden(c, why), True
    return {t: columns for t, columns in out.items() if columns}


def _passes(model: Model) -> Iterator[_Pass]:
    def both(a: str, x: str, b: str, y: str) -> Iterator[_Pass]:
        yield _Pass(a, frozenset({x.lower()}), b, y, "joined to")
        yield _Pass(b, frozenset({y.lower()}), a, x, "joined to")
    for t, columns in model.columns.items():
        for n, sql in columns:
            yield _Pass(t, told(sql), t, n, "made of")
            if (bare := bare_name(sql)) is not None:              # one column under two names
                yield _Pass(t, frozenset({n.lower()}), t, bare, "the same as")
    for t, joined in model.joined.items():
        for x in joined:
            dim = model.dimensions[x.dimension]
            yield _Pass(dim.table, told(dim.expr), t, x.name, "read through a join from")
            if (own := bare_name(dim.expr)) is not None:
                yield _Pass(t, frozenset({x.name.lower()}), dim.table, own, "the same as")
    for t, g in model.groups.items():
        src = model.facts[g.of].table
        for n, c in zip(g.per, g.read, strict=True):
            yield _Pass(src, frozenset({c.lower()}), t, n, "made of")
        for made in g.columns:
            if made.expr is not None and made.agg not in COUNTS:
                yield _Pass(src, told(made.expr), t, made.name, "made of")
    for t, u in model.unions.items():
        for part in u.parts:
            for n, text in part.columns:
                if text is not None:
                    yield _Pass(part.table, told(text), t, n, "made of")
    for f in model.facts.values():
        if (ch := f.changes) is not None:
            src = model.facts[ch.of].table
            yield _Pass(src, frozenset({ch.key.lower()}), f.table, ch.key, "made of")
            for n, sql in ch.values:
                yield _Pass(src, told(sql), f.table, n, "made of")
        for s in f.sessions if f.of is None else ():
            yield _Pass(f.table, frozenset({s.per.lower()}), f.table, s.name, "made of")
    for m in (model, *model.entities.values()):
        for h in dict.fromkeys(h for routes in m.routes.values() for hops in routes.values() for h in hops):
            yield from both(h.frm, h.column, h.to, h.key)
        for f in m.facts.values():
            if m.entity is not None and f.entity and f.table != m.entity.table:
                yield from both(f.table, f.entity, m.entity.table, m.entity.key)
    for tree in model.hierarchies.values():
        for held, column in ((tree.table, tree.parent), (tree.closure, tree.node), (tree.closure, tree.ancestor)):
            if held is not None and column is not None and tree.table is not None and tree.key is not None:
                yield from both(tree.table, tree.key, held, column)


# a SELECT: a table given by SQL, or a query from outside

@dataclass(frozen=True, slots=True)
class Selected:
    """What a query does with private columns: the first thing it may not (`wrong`, in words; "": nothing), and those of its own columns that hold one."""
    wrong: str
    gives: frozenset[str]


def selected(tree: exp.Expr, of: Callable[[exp.Table], frozenset[str]]) -> Selected:
    """`of`: the private columns of a table the query names. A private column may be handed on under its own name, counted, grouped by, joined by and asked
    whether it is there; what would hide where it went (another name, a whole row as a value) is refused."""
    ctes = {str(c.alias_or_name).lower() for c in tree.find_all(exp.CTE)}
    held: dict[str, frozenset[str] | None] = {str(x.alias_or_name).lower(): None for x in tree.find_all(exp.Subquery, exp.CTE) if x.alias_or_name}
    every: set[str] = set()
    for t in tree.find_all(exp.Table):
        mine = None if t.name.lower() in ctes and not t.args.get("db") else of(t)
        held[str(t.alias_or_name).lower()] = mine
        every |= mine or set()
    if not every:
        return Selected("", frozenset())

    def of_name(alias: str) -> frozenset[str]:
        found = held.get(alias.lower())
        return frozenset(every) if found is None else found
    wrong, handed = "", set[int]()
    for c in tree.find_all(exp.Column):
        name = c.name.lower()
        if not c.table and name in held and of_name(name):
            wrong = wrong or f"reads {c.name}, a whole row with private columns, as a value"
        elif name in (of_name(c.table) if c.table else every) and not isinstance(c.this, exp.Star):
            if _projected(c):
                handed.add(id(c))
            elif not (_null_test(c) or _handed_on(c, (exp.Count, exp.ApproxDistinct)) or isinstance(c.parent, exp.Group) or _joins(c)):
                wrong = wrong or f"reads {c.name}, a private column, in {_around(c)}"
    if wrong := wrong or _hides(tree, every):          # looked for last: what is named above is the plainer reason
        return Selected(wrong, frozenset())
    return Selected("", frozenset(n for s in _tops(tree) for x in s.selects for n in _given(x, of_name, every, handed)))


def _projected(c: exp.Expr) -> bool:
    """A column of the SELECT list under its own name."""
    node = c.parent if isinstance(c.parent, exp.Alias) and c.parent.alias.lower() == c.name.lower() else c
    return isinstance(node.parent, exp.Select) and node.arg_key == "expressions"


def _joins(c: exp.Expr) -> bool:
    up = c.parent
    return isinstance(up, exp.EQ) and isinstance(up.this, exp.Column) and isinstance(up.expression, exp.Column)


def _around(c: exp.Expr) -> str:
    return (c.parent or c).sql(READ)[:80]


def _tops(tree: exp.Expr) -> list[exp.Select]:
    """The SELECTs whose rows are the query's own."""
    if isinstance(tree, exp.SetOperation):
        return [*_tops(tree.this), *_tops(tree.expression)]
    if isinstance(tree, exp.Subquery):
        return _tops(tree.this)
    return [tree] if isinstance(tree, exp.Select) else []


def _given(x: exp.Expr, of_name: Callable[[str], frozenset[str]], every: Iterable[str], handed: set[int]) -> Iterable[str]:
    """The private columns an item of a SELECT list gives: `*` those of every table, `o.*` those of its own."""
    if x.is_star:
        star = x if isinstance(x, exp.Star) else x.find(exp.Star)
        left_out = {str(n.name).lower() for n in (star.args.get("except_") or star.args.get("except") or ())} if star is not None else set()
        return [n for n in (of_name(x.table) if isinstance(x, exp.Column) and x.table else every) if n not in left_out]
    c = x.this if isinstance(x, exp.Alias) else x
    return [c.name.lower()] if id(c) in handed else []


def _hides(tree: exp.Expr, every: set[str]) -> str:
    """What gives a private column another name where the names of the columns do not tell it."""
    for star in tree.find_all(exp.Star):
        if any(str(n.name).lower() in every or str(n.this.name).lower() in every for n in star.args.get("rename") or ()):
            return "gives a private column another name in * RENAME"
        node = star.parent if isinstance(star.parent, exp.Column) else star
        if not isinstance(node.parent, (exp.Select, exp.Count)):
            return f"reads a whole row with private columns in {_around(node)}"
    if (found := next(tree.find_all(exp.Columns, exp.Pivot), None)) is not None:
        return f"reads its columns by {found.sql(READ)[:80]}, which does not say whether a private one is among them"
    if any(a.args.get("columns") for a in tree.find_all(exp.TableAlias)):
        return "names the columns of a table or a WITH again (AS t(a, b)), which hides whether a private one is among them: name them in its SELECT"
    for union in tree.find_all(exp.SetOperation):
        names = [["*" if x.is_star else x.output_name.lower() for x in s.selects] for s in _tops(union)]
        if any(n != names[0] for n in names) and any(n == "*" or n in every for ns in names for n in ns):
            return "puts SELECTs of different columns under one another: give each the same columns, by the same names"
    return ""


def _query_gives(model: Model, sql: str, private: Private) -> frozenset[str]:
    return _query(model, sql, private).gives


def _query(model: Model, sql: str, private: Private) -> Selected:
    """A table given by SQL, whose tables stand in braces."""
    tree = sqlglot.parse_one(fill_tables(sql, lambda t: f'"{STUB}{t}"'), read=READ)
    return selected(tree, lambda t: frozenset(private.get(home(model, t.name.removeprefix(STUB)), {})) if t.name.startswith(STUB) else frozenset())


# what the model may not do with one

def made_columns(model: Model, table: str) -> frozenset[str] | None:
    """The columns of a table the engine makes, in lower case; None for one of the database, and for a query with a star."""
    if (g := model.groups.get(table)) is not None:
        return frozenset(n.lower() for n in g.names)
    if (u := model.unions.get(table)) is not None:
        return frozenset(n.lower() for n in u.names)
    q = model.queries.get(table)
    return None if q is None or q.columns is None else frozenset(n.lower() for n in q.columns)


def check_private(model: Model, said: Mapping[str, tuple[str, ...]]) -> None:
    """Nothing of the model shows a private column or picks rows by one; those it names (`said`) are there, in a table whose columns the model says."""
    for t, columns in said.items():
        names = made_columns(model, t)
        if odd := next((c for c in columns if names is not None and c.lower() not in names), None):
            raise ModelError(f"table {t}: private: {odd} is no column of it (it has {', '.join(sorted(names or ()))})")
    everywhere = every_name(model)
    for t, q in model.queries.items():
        if wrong := _query(model, q.sql, model.private).wrong:
            raise ModelError(f"table {t}: sql: {wrong}: {KEPT}; in a table given by SQL it keeps its name")
    if model.private:
        _no_pattern(model)
    for r in (*reads_of(model), *_more_reads(model)):
        if r.use in ("link", "made") or r.column.lower() not in everywhere:
            continue
        if r.sql is not None and r.column.lower() not in told(r.sql, r.use == "counted"):
            continue
        inside = r.sql is not None and _parse(r.sql).find(exp.Query) is not None          # a subquery reads columns of other tables
        if inside or is_private(model, r.table, r.column):
            it = model.private.get(home(model, r.table), {}).get(r.column.lower(), Hidden(r.column))
            raise ModelError(f"{r.who}: reads {r.column}, a private column of {model.source(r.table)}{f' ({it.why})' if it.why else ''}: {KEPT}")


    for mod in model.modifiers.values():             # its condition reads the table of whichever fact it is put on
        if mod.where and (found := sorted(everywhere & told(fill(mod.where, lambda _: "NULL")))):
            raise ModelError(f"modifier {mod.name}: where: reads {found[0]}, a private column: {KEPT}")


def _no_pattern(model: Model) -> None:
    """No expression reads its columns without naming them: COLUMNS('ema.*'), a whole row as `customers.*`."""
    for what, entries in (("dimension", model.dimensions), ("measure", model.measures), ("modifier", model.modifiers), ("fact", model.facts), ("funnel", model.funnels),
                          ("table", model.columns)):
        for name, entry in entries.items():
            for text in _texts_of(entry):
                if found := PATTERN.search(re.sub(r"'[^']*'", "''", text)):
                    raise ModelError(f"{what} {name}: reads columns by {found[0].strip()}, which does not name them, in a model with private columns: {KEPT}; name the ones it reads")


def _texts_of(x: object) -> Iterator[str]:
    """The texts of an entry of the model that may be SQL: every one but its name and what is said of it."""
    if isinstance(x, str):
        yield x
    elif isinstance(x, Mapping):
        for v in x.values():
            yield from _texts_of(v)
    elif isinstance(x, (tuple, list, frozenset)):
        for v in x:
            yield from _texts_of(v)
    elif is_dataclass(x) and not isinstance(x, type):
        for f in fields(x):
            if f.name not in ("name", "description", "label", "synonyms", "caveat"):
                yield from _texts_of(getattr(x, f.name))


def _more_reads(model: Model) -> Iterator[Read]:
    """The columns of a fact's table read by what does not make a row's value: conditions, the order of rows, the day data ends."""
    def read(table: str, who: str, *texts: str | None) -> Iterator[Read]:
        for text in texts:
            if text:
                sql = fill(text, lambda _: "NULL")
                yield from (Read(table, c, who, sql=sql) for c in columns_in(sql))

    def of(f: Fact) -> Iterator[Read]:
        for key, text in (("watermark", f.watermark), ("loaded_at", f.loaded_at), ("latest_end", f.latest_end)):
            yield from read(f.table, f"fact {f.name}: {key}", text)
        yield from read(f.table, f"fact {f.name}: ties", *(sql for sql, _ in f.ties))
        if f.changes is not None:
            yield from read(model.facts[f.changes.of].table, f"fact {f.name}: changes.where", f.changes.where)
    for f in model.facts.values():
        yield from of(f) if f.of is None else ()
    for fn in model.funnels.values():
        table = model.facts[fn.fact].table
        for step, text in fn.steps:
            yield from read(table, f"funnel {fn.name}: steps.{step}", text)
        for x in fn.exclude:
            yield from read(table, f"funnel {fn.name}: exclude.{x.name}", x.where)
    for d in model.dimensions.values():
        if d.take:
            yield from read(model.facts[d.take_fact].table, f"dimension {d.name}", d.take_where, *(sql for sql, _ in d.ties))
    for t, zones in model.row_zones.items():
        for z in zones:
            yield from read(z.hops[-1].to if z.hops else t, f"table {t}: zone.{z.column}", z.zone)
    if (trial := model.trial) is not None:
        yield from read(trial.table, f"experiment {trial.name}", trial.variant, trial.exposed, trial.where, trial.loaded_at)


def counts_private(model: Model, m: Measure) -> bool:
    """Whether the values a measure counts are private: its number is shown, a value of it is not."""
    if not model.private or not m.base or m.expr is None or m.fact is None:
        return False
    return any(is_private(model, model.facts[m.fact].table, c) for c in told(fill(m.expr, lambda _: "NULL")))


def entity_private(model: Model) -> bool:
    """Whether the entity's key is private: entities are counted and cohorts made, and none is listed."""
    return model.entity is not None and is_private(model, model.entity.table, model.entity.key)


# what is said in words

STANDS_FOR = "private_column"            # what stands for its name in a text people and assistants read


def veiled(model: Model, table: str, sql: str) -> str:
    """SQL over a row of the table, for a text of the catalog: a private column by no name (a {dimension} keeps its own)."""
    return _without(sql, model.private.get(home(model, table), {})) if model.private else sql


def said_names(model: Model) -> frozenset[str]:
    """The private columns the engine's words may name: those the model joins by, counts or tells rows apart by, but for a name that is also one of the model's own."""
    own = {n.lower() for n in (*model.measures, *model.dimensions, *model.modifiers, *model.facts, *model.tables)}
    return frozenset(c for r in reads_of(model) if (c := r.column.lower()) not in own and is_private(model, r.table, c)) if model.private else frozenset()


def without_names(text: str, names: Iterable[str], asked: str = "") -> str:
    """The engine's words with no private column by name, but for one the reader wrote himself (`asked`)."""
    return _without(text, [n for n in names if not names_one(asked, [n])])


def names_one(text: str, names: Iterable[str]) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text, re.IGNORECASE) for n in names)


def _without(text: str, names: Iterable[str]) -> str:
    for n in names:
        text = re.sub(rf'(?<![\w{{])"?{re.escape(n)}"?(?!\w)', STANDS_FOR, text, flags=re.IGNORECASE)
    return text
