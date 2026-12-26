# Design: names the model cannot write, and values a table does not keep

`columns` of a table, and a `source` in quotes. The rules are in SEMANTICS.md, section 1; the keys in docs/reference.md (`table`). A table out of a spreadsheet, "Sales 2024" with a "Client ID", could
be read only from Python (`Engine(tables={...})`): a key, a join, an entity and a date are plain names in the model. And several fields asked for a value of the row where the model names a column: a class of
medicines a row is numbered within, one key made of two.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| Cube | `dimensions: {sql: '"Client ID"'}`; a join is SQL between members, so a key is any expression | the name is the model's, the SQL is the row's |
| LookML | `dimension: client_id { sql: ${TABLE}."Client ID" ;; }`; `sql_table_name: "Sales 2024"` | quotes inside, as SQL has them |
| MetricFlow | `entities: [{name: client, expr: '"Client ID"'}]`, dimensions the same | an `expr` for a key; here on the table, so that a key, a join and a date take it alike |
| OSI | a dataset's `fields`, each a name and an expression; `primary_key` and relationships name fields | the same split; `columns` are written out as fields |
| Malloy, Snowflake semantic view | a dimension or a fact of a source, SQL over it | nothing more |

## Decisions

1. **On the table, one name for every place.** `entity: '"Client ID"'` would need quotes in a key, in each join to it, in the entity, in each fact; and requests, notes and listed rows show the name.
2. **A column the engine adds** (`model/own_columns.py`), under the ones through joins and the sessions, which may read it: every reader of the table finds a column, the profile and `check` too.
3. **SQL over the row**, not only another name: the same mechanism, and it says what was asked elsewhere (a key of `row_number`, `pairs`, a join). No other row, no other table, no `{dimension}`: those are `date`, `entity`,
   measures and tables of groups.
4. **Its name is free in the table.** One that reads a column of its own name is refused at load; one the table happens to have is found by `check` and when an engine is made, as a session's is: databases disagree
   on what `x` is when a row has two.
5. **A moment read in a zone is not computed here** (`zoned`, `zone`): in which zone the SQL would read it is not said. Named alone it stays the moment (`columns: {sold_at: '"Sold At"'}`, `zoned: [sold_at]`).
6. **Quotes in `source` are SQL's**: `'"Sales 2024"'`, `'main."Sales 2024"'`. Not a dot, a slash or a backslash inside: DuckDB reads a file where a quoted name is a path. So an untrusted document may bring such a name too.
7. **A word of SQL or a name with a space read in a measure's own SQL** (`'"Net Amount"'`) is quoted wherever a statement carries it on; it used to fail in the database.

## A name's case

A plain name is written without quotes, so PostgreSQL reads `Client_Id` as `client_id` and Oracle as `CLIENT_ID`, as they read SQL by hand. A column made with capital letters there has a name of the model in `columns`,
its own in quotes.

## Not built

- `columns` on a table of groups, a union or a table given by SQL (each names its own), and `{parameter}` in them.
