# Design: the physical table behind a model table (`source:`)

The key is in docs/reference.md (`table`, `fact`); its validation and quoting are in
`model/sources.py`; OSI import writes it (docs/design/osi.md). Before it, a model table was read by the model's own
name and a physical table with another name had to be given to the engine in Python (`Engine(..., tables={...})`), so an
imported Ossie model could not run from the command line without that Python code.

## How others do it

| tool | how it names the physical table | what we took |
|---|---|---|
| dbt `source()` / `ref()` | a source is a YAML entry with a schema and a table name (`sources:`), a model is a file named by `ref()`; dbt resolves both to a relation with the project's quoting policy; a model can also read a raw table through `source()` | one name in the model, resolved by the engine, not a SQL expression; a source key is like a dbt source's table (one to three identifier parts), and a model's own name stays the name requests use |
| LookML `sql_table_name` | names the table (or view) of a view: `orders`, `analytics.orders`, `database.schema.table`; by default the view's name; Looker writes it in FROM with the view as the alias. It also accepts a derived-table SQL expression or Liquid | the default (the model table's own name), up to three parts, dialect quoting, and the alias the model's name; not the SQL expression or Liquid: a derived table is a view upstream |
| Cube `sql_table` | the table of a cube (`orders`, `public.orders`), while `sql` is a whole query or a subquery; `sql_table: public."Orders"` keeps a quoted identifier | the plain table name, not a query (`sql` stays for an `Engine` `tables` override or a view upstream) |
| MetricFlow `node_relation` | the semantic model's dbt model resolves to a relation: database, schema, identifier (or a manifest `relation_name`); users do not write a physical query in the semantic model | the resolved name, its parts checked and quoted for each database; a model name is the alias requests name |
| OSI (Apache Ossie) | a dataset's `source` is a table/view name (or, by its spec, a query); this library writes the table and reads only a table name untrusted | a dataset's table source becomes `source:`; a role's source is its table's |

## Decisions

1. **Where `source:` sits.** On a `tables` entry only: a fact reads its table's (its `table`, or the fact's
   own name when `table` is absent; before, a fact could say it too, and had to agree). Two roles of one table
   giving different sources are refused at load; a role inherits its base table's source. The model's own names stay in
   requests, notes and errors.
2. **A table's name, never SQL.** One to three parts separated by dots, each `[A-Za-z_][A-Za-z0-9_$]*` (letters,
   digits, underscore, dollar not first): `orders`, `sales.orders`, `lake.sales.orders`. A query, a table function, a
   path (`../x`, `a/b`), a comment, a line break or more than three parts is a `ModelError` at load. Now a part may stand in double quotes (`"Sales 2024"`), with no dot or slash inside
   (names-from-outside.md). Each part
   is quoted in the SQL the compiler writes (the dialect's `finish()` writes the database's own quoting; SQL Server
   `[schema].[table]`, the others `"schema"."table"` as their dialect reads it). For a file, a subquery or a custom
   table expression in Python `Engine(tables={...})` is still the override and is not parsed as a name.
3. **Everything that names a table goes through it.** The builder's FROM and joins (all statements: answers, features,
   series, rows, difference, split, revision), the data profile and `check_keys`, `check`, contracts, `rollup_sql`,
   invariants and reconcile (the control query's `{table}` placeholders), the `extends` of packs (a plain source tracked
   by `map` is renamed with its table; an explicit physical source is kept), and `describe`/catalog (which keep the
   model's names for an assistant). An answer's note still names the model's table.
4. **The model's names in requests.** A request, a note, an error and a suggestion name the model's table, dimension,
   fact and measure: `source` changes only the physical relation. `Model.source(table)` is still the role's base model
   table; `model.sources` still maps a role to its table; `Model.physical` maps a model table to its explicit physical
   name.
5. **Imported models run without Python.** Ossie import writes `source:` when a dataset's source is not its name, so
   the YAML loaded by `python -m maratus` reads its tables. `Imported.tables` is empty for such a document;
   it remains only for a trusted document whose source is not a table's name (a query), which the model cannot hold.

## Not built

- A physical query or derived table as `source:`: write a view upstream, or give `Engine(..., tables={...})` in Python.
- A source on a rollup's own `table` (a rollup already names the table it is stored in) or on an experiment's `table`
  (a model table, with its `source` if any).
