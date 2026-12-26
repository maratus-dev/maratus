# Changelog

Versions follow [semantic versioning](https://semver.org). Before 1.0 a minor version may change names and meanings; every such change is listed here.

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
