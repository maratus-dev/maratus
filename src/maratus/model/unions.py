"""A union (`union:` on an entry of `tables`): a table that holds the rows of several tables under one another, each row
with the name of its part, instead of a view built upstream. DAX's UNION as a calculated table is the same thing. The
SQL that writes it is in `derived_union.py`; the rules in SEMANTICS.md, section 1, and docs/design/unions.md."""
from __future__ import annotations

import difflib
from collections.abc import Iterator, Mapping
from typing import Any

from ..formula import FormulaError, dimensions_of, qualify
from .keys import MODEL_KEYS, _ident, _mapping
from .objects import Fact, Groups, ModelError, TableQuery, TableUnion, UnionPart
from .refs import IDENT
from .tables import _own_table

PART = "source"         # the column that names a row's part when the model does not name it
# what a union cannot have: its rows are those of its parts, each said where the part's table is
NOT_ON_UNION = ("table", "source", "hierarchy", "groups", "zoned", "missing", "sql")


def union_of(name: str, v: dict[str, Any]) -> TableUnion:
    """`union: {column: service, columns: [picked, fare], parts: {yellow: {table: yellow_trips, columns: {picked: pickup_at}}, green:
    {...}}}` of the table `name`. A column a part does not map is the column of that name in its table; `null`: it has none."""
    what = f"table {name}: union"
    if given := next((k for k in NOT_ON_UNION if v.get(k) is not None), None):
        raise ModelError(f"table {name}: `{given}` does not go with `union`: " + (
            "its columns hold instants where those of its parts do; say `zoned` on the tables of the parts" if given == "zoned" else
            "say the codes of a column on the tables of the parts that have them" if given == "missing" else
            "its rows are those of the tables in `union.parts`; it takes key, bridge, joins and orphans besides"))
    u = _mapping(v["union"], what, MODEL_KEYS["table union"])
    column = PART if u.get("column") is None else _ident(u["column"], f"{what}: column")
    names = u.get("columns")
    if not isinstance(names, list) or not names:
        raise ModelError(f"{what}: columns lists the columns of the table, those each part gives a value for: [at, user_id, amount]; got {names!r}")
    columns = tuple(_ident(c, f"{what}: columns") for c in names)
    if twice := next((c for c in (column, *columns) if (column, *columns).count(c) > 1), None):
        raise ModelError(f"{what}: columns: {twice} is written twice" + (" (it is the column that names the part: `column` gives that one another name)" if twice == column else ""))
    of = _mapping(u.get("parts"), f"{what}: parts")
    if len(of) < 2:
        raise ModelError(f"{what}: parts names the parts, two or more: {{web: {{table: web_events}}, app: {{table: app_events}}}}")
    parts = tuple(_part(n, p, columns, f"{what}.{n}") for n, p in of.items())
    if none := next((c for j, c in enumerate(columns) if all(p.columns[j][1] is None for p in parts)), None):
        raise ModelError(f"{what}: columns: no part has a value of {none}; leave the column out")
    return TableUnion(name, column, columns, parts)


def _part(name: Any, value: Any, columns: tuple[str, ...], what: str) -> UnionPart:
    p = _mapping(value, what, MODEL_KEYS["table union part"])
    _ident(name, what)
    table = _ident(p.get("table", name), f"{what}: table")
    given = _mapping(p.get("columns"), f"{what}: columns")
    if other := next((c for c in given if c not in columns), None):
        close = difflib.get_close_matches(str(other), columns, n=1)
        raise ModelError(f"{what}: columns: {other} is not in the union's `columns` ({', '.join(columns)})" + (f", did you mean {close[0]}?" if close else ""))
    where = p.get("where")
    return UnionPart(str(name), table, tuple((c, None if c in given and given[c] is None else _sql(given.get(c, c), table, f"{what}: columns.{c}", "a column or SQL")) for c in columns),
                     None if where is None else _sql(where, table, f"{what}: where", "a condition"))


def _sql(text: Any, table: str, what: str, kind: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ModelError(f"{what}: expected {kind} over the columns of {table}, got {text!r}")
    if read := dimensions_of(text):
        raise ModelError(f"{what}: reads {{{read[0]}}}; it reads the columns of {table} only")
    try:
        qualify(text, table)
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    _own_table(text, table, what, "put the column on the part's table upstream")
    return text.strip()


def instants(unions: Mapping[str, TableUnion], sources: Mapping[str, str], zoned: Mapping[str, frozenset[str]]) -> dict[str, frozenset[str]]:
    """The columns of each union that hold instants: those every part (that has them) gives as a column of instants of its
    table, named alone. Where one part gives something else, the instants of the others are read as local times in the parts."""
    def of(table: str, seen: tuple[str, ...]) -> frozenset[str]:
        base = sources.get(table, table)
        if (u := unions.get(base)) is None:
            return zoned.get(table) or zoned.get(base, frozenset())
        if base in seen:                    # a circle: refused by check_unions
            return frozenset()
        own = [(p, of(p.table, (*seen, base))) for p in u.parts]
        return frozenset(c for j, c in enumerate(u.columns)
                         if all(x is None or (IDENT.fullmatch(x) and x in held) for p, held in own for x in [p.columns[j][1]]))
    return {n: found for n in unions if (found := of(n, ()))}


def check_unions(unions: dict[str, TableUnion], queries: dict[str, TableQuery], groups: dict[str, Groups], facts: dict[str, Fact], sources: Mapping[str, str]) -> None:
    """No union and no table given by SQL holds its own rows, straight or through the tables it is made from."""
    derived = {f.table: f.changes.of for f in facts.values() if f.changes is not None}

    def made_of(table: str) -> Iterator[str]:
        if table in unions:
            yield from (sources.get(p.table, p.table) for p in unions[table].parts)
        elif table in queries:
            yield from (sources.get(t, t) for t in queries[table].reads)
        elif (fact := groups[table].of if table in groups else derived.get(table)) is not None:
            yield sources.get(facts[fact].table, facts[fact].table)

    def visit(table: str, path: tuple[str, ...]) -> None:
        if table in path:
            raise ModelError(f"table {path[0]}: {'union' if path[0] in unions else 'sql'}: made of itself ({' -> '.join([*path, table])}); name the tables whose rows it holds")
        for t in made_of(table):
            visit(t, (*path, table))
    for n in (*unions, *queries):
        visit(n, ())
