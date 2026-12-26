# Design: a table given by SQL

The rules are in SEMANTICS.md, section 1; the key in docs/reference.md (`table`, `sql`). For what neither a table of groups
nor a union says: the net of an order after its refunds, a calendar, a pair of rows matched by a condition. Before it, a model named a view built upstream.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| Cube `sql` | a cube over a SELECT; other cubes named by `{orders.sql()}`; `sql_table` preferred for a plain table | the key's name; tables of the model named in braces |
| LookML `derived_table: {sql}` | a CTE or a subquery in the statement; a primary key declared; "prefer the native one", names of tables repeated outside the model | read inside the statement; the native forms (`groups`, `union`) first |
| Snowflake semantic view, a logical table over a query | a `PRIMARY KEY` declared; every column needs an alias | the key declared, each column named once |
| Databricks metric view, Malloy `duckdb.sql(...)` | a query as the source | nothing |

## Decisions

1. **Tables of the model in braces, `{orders}`, and no others**, as in a control's `sql`. A table the model does not know is refused: a snapshot, `known_as_of`, the
   tables given to the engine, a pack's `map` and `check` would all pass it by, silently.
2. **A subquery where the table is read**, as groups and unions are, not one WITH at the top: the database pushes a filter into it, and `check`, contracts
   and the profile read the same text. A query that gives other rows each time (`random()`, a sample) is therefore refused; a LIMIT without an order,
   or rows picked by `row_number()` over ties, is the author's to avoid.
3. **DuckDB's SQL**, as every expression of a model, written for the other databases by sqlglot. A function only one database has is passed on as it
   is written: such a model works on that database alone.
4. **as_of and period do not reach inside.** The engine cannot know which of the query's dates is the one to cut. The rows it gives are cut when a fact dates
   them; a sum made inside holds what came after as_of too. An answer as of a day before the last complete one says so (`SQL_AS_OF_NOW`),
   unless the query takes the rows of one table as they are. `{as_of}` inside is refused: a table of groups is what is made as of a day.
5. **The key is declared and checked** as any table's: a join that repeats an order is found by `check`, read one row per
   key and said by `KEY_READ_ONCE`; a query that makes its key unique by itself is not counted (safe-join.md).
6. **The columns are known** when the query names them (a column the model reads and the query does not give is an error of the model); with a star, `check` asks the database.
7. **`zoned` and `missing` of the tables it reads do not apply inside**: the query reads the columns as they are stored. Both can be said of its own columns.
8. **An untrusted Ossie document never brings one in**, whatever the SELECT: the table is left out, and with it what reads it, down to the joins and the entity, so
   that nothing falls back on a table of that name in the database.

## Not built

- Parameters in the query (`{report_currency}`), `{dimension}`s, and `map` of a column it reads (refused: the SQL is not taken apart).
- The query materialized once per statement (a CTE marked so): a bench decides it, later.
