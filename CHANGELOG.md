# Changelog

Versions follow [semantic versioning](https://semver.org). Before 1.0 a minor version may change names and meanings; every such change is listed here.

## 0.0.2

What two readers of 0.0.1 stumbled over. No number of a complete model changes.

- **A forgotten `entity` is told.** A fact whose rows belong to a customer, written without `entity`, was counted by calendar days in a cohort and in a life window (`revenue@D30`), and
  nothing said so. Now `check` and the answer do (note `ENTITY_NOT_DECLARED`), with the line to write; `entity: null` says that it is meant, as for ad spend.
- An answer is printed whatever the encoding of the output: `python ask.py > out.txt` on Windows stopped at a name such as Łódź.
- Clearer refusals: a model's file that is not there, a DuckDB file another process holds, a misspelt measure in a formula of the model, a measure without `agg`, a price list no fact reaches.
- A recipe for a price list in [docs/measures.md](docs/measures.md).
- The survey of other tools corrected in four places, with a section on where they are ahead; the README says when to stay with dbt or Cube.

## 0.0.1

The first public version.

- A model in YAML (tables, facts, dimensions, measures, modifiers) and requests in JSON or Python, compiled to one SQL statement.
- Life windows, cohorts, trims, states, funnels, sessions, comparisons, subtotals, nested measures, forecasts, intervals and experiments. What each means is in [SEMANTICS.md](SEMANTICS.md).
- DuckDB, PostgreSQL, pg_duckdb, ClickHouse, SQL Server, Trino and Oracle.
- `check`, `reconcile`, `invariants` and `contracts` for a model; `difference` and `change_by` for a number.
- An MCP server and a skill for assistants, a PostgreSQL endpoint, saved requests as views, tables, Excel and Parquet, and import and export of OSI documents.
- Columns no request may read, and names out of a spreadsheet.
- `demo`: five traps of a small shop in one command. A first draft of a model from a log of queries or from a dbt project.
- Packs of ready measures to build a model on.
