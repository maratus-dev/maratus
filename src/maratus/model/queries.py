"""A table given by SQL (`sql:` on an entry of `tables`): one SELECT over other tables of the model, read as any table is, for what
neither a table of groups nor a union can say. Cube's `sql`, LookML's `derived_table: {sql}` and a Snowflake semantic view's query
are the same thing. The rules in SEMANTICS.md, section 1, and docs/design/sql-tables.md."""
from __future__ import annotations

import difflib
import re
from collections.abc import Mapping
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

from ..formula import AS_OF, READ, fill_tables, placeholders
from .objects import Fact, ModelError, TableQuery

# what a table given by SQL cannot have: its rows are the query's
NOT_ON_QUERY = ("table", "source", "hierarchy", "groups", "union")
STUB = "__maratus_t_"                                 # {orders} as a name the parser reads
STUBBED = re.compile(rf'"{STUB}([A-Za-z_][A-Za-z0-9_]*)"')
DRAWN = (exp.Rand, exp.Randn, exp.Uuid, exp.TableSample)            # other rows at each reading; a statement may read the table twice
SERIES = (exp.GenerateSeries, exp.GenerateDateArray, exp.GenerateTimestampArray)       # functions of FROM that read no data: a calendar
# with one of these a row is made of several rows of the tables, some maybe after a request's as_of
GATHERING = (exp.AggFunc, exp.Window, exp.Group, exp.Distinct, exp.Limit, exp.Join, exp.SetOperation)


def query_of(name: str, v: dict[str, Any]) -> TableQuery:
    """`sql: "SELECT ... FROM {orders} AS o"` of the table `name`: one SELECT in DuckDB's SQL, the tables it reads as {table}."""
    what = f"table {name}: sql"
    if given := next((k for k in NOT_ON_QUERY if v.get(k) is not None), None):
        raise ModelError(f"table {name}: `{given}` does not go with `sql`: its rows are those of the query; it takes key, bridge, joins, zoned, missing and "
                         "orphans besides")
    text = v["sql"]
    if not isinstance(text, str) or not text.strip():
        raise ModelError(f"{what}: expected one SELECT, the tables of the model it reads in braces (SELECT ... FROM {{orders}} AS o), got {text!r}")
    tree = _parsed(text, what)
    reads = _tables_read(tree, what)
    if drawn := next(tree.find_all(*DRAWN), None):
        raise ModelError(f"{what}: {drawn.sql(READ)} gives other rows each time the table is read, and one statement may read it several times")
    columns = _columns(tree, what)
    for node in tree.walk():
        node.comments = None
    one = len(list(tree.find_all(exp.Select))) == 1 and len(reads) <= 1 and tree.find(*GATHERING) is None
    return TableQuery(name, STUBBED.sub(r"{\1}", tree.sql(dialect=READ)), reads, columns, gathers=not one)


def _parsed(text: str, what: str) -> exp.Query:
    if any(t == AS_OF for _, _, t in placeholders(text)):
        raise ModelError(f"{what}: reads {{as_of}}; a request's as_of does not reach inside the query: give the rows a date and read them by a fact, "
                         "or make the table of `groups`, whose rows are those known by as_of")
    try:
        trees = sqlglot.parse(fill_tables(text, lambda t: f'"{STUB}{t}"'), read=READ)
    except (ParseError, TokenError, RecursionError) as e:
        raise ModelError(f"{what}: not valid SQL: {(str(e).splitlines() or [''])[0]}") from e
    if len(trees) != 1 or not isinstance(trees[0], exp.Query):
        raise ModelError(f"{what}: expected one SELECT statement")
    return trees[0]


def _tables_read(tree: exp.Query, what: str) -> tuple[str, ...]:
    """The tables of the model the query reads, each with an alias from here on (what stands in its place may be a subquery). A
    table of the database is refused: nothing would know it is read (a snapshot, `known_as_of`, `tables` of the engine, `check`)."""
    ctes = {str(c.alias_or_name).lower() for c in tree.find_all(exp.CTE)}
    reads: list[str] = []
    for t in list(tree.find_all(exp.Table)):
        plain = isinstance(t.this, exp.Identifier) and not t.args.get("db") and not t.args.get("catalog")
        if plain and t.name.startswith(STUB):
            reads.append(name := t.name[len(STUB):])
            if not t.alias:
                t.set("alias", exp.TableAlias(this=exp.to_identifier(name)))
        elif not (plain and t.name.lower() in ctes) and not isinstance(t.this, SERIES):
            shown = t.this.sql(READ) if not isinstance(t.this, exp.Identifier) else ".".join(p.name for p in t.parts)
            raise ModelError(f"{what}: reads {shown}, which is not in braces: a query reads the tables of the model, {{orders}} (declare the table in `tables`, "
                             "with its `source` when it has another name), its own WITH, and range()")
    return tuple(dict.fromkeys(reads))


def _columns(tree: exp.Query, what: str) -> tuple[str, ...] | None:
    """The columns the query gives, each named once; None when a star leaves them to the database."""
    given = tree.selects
    if any(x.is_star or isinstance(x, exp.Columns) for x in given):
        return None
    names = [x.output_name for x in given]
    if "" in names:
        raise ModelError(f"{what}: give the column {given[names.index('')].sql(READ)} a name (... AS total)")
    lower = [n.lower() for n in names]
    if twice := next((n for n, x in zip(names, lower, strict=True) if lower.count(x) > 1), None):
        raise ModelError(f"{what}: two columns are named {twice}")
    return tuple(names)


def check_queries(queries: Mapping[str, TableQuery], tables: Mapping[str, str | None], facts: Mapping[str, Fact], sources: Mapping[str, str]) -> None:
    """Every table a query names in braces is one of the model."""
    for q in queries.values():
        if other := next((t for t in q.reads if t not in tables), None):
            close = difflib.get_close_matches(other, list(tables), n=1)
            raise ModelError(f"table {q.table}: sql: {{{other}}} is not a table of the model" +
                             (f", did you mean {{{close[0]}}}?" if close else f": declare it in `tables` ({other}: {{}})"))
    if f := next((f for f in facts.values() if f.sample_by is not None and sources.get(f.table, f.table) in queries), None):
        raise ModelError(f"fact {f.name}: sample_by is a key a table of the database is stored by, and {f.table} is given by SQL")
