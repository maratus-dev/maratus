# Roadmap

What works, what comes next, and what is not planned. No dates: a thing is done when its numbers are checked.

## Works

- **Measures with context**: aggregates, formulas, nested measures, filters and modifiers on any measure (`revenue@D30@no_whales`), life windows of cohorts that say which cohorts are old
  enough, trims and caps per group, comparisons with another period, subtotals and shares.
- **More than one fact in one statement**: facts of different grain never multiply each other's rows; bridges with and without weights, hierarchies, dimensions made from measures.
- **States, funnels, sessions, streaks**, stocks and flows, facts dated ahead (plans), several calendars and time zones.
- **How sure a number is**: intervals by customers, experiments, survey weights, forecasts with their error, survival curves.
- **Why a number is what it is**: what changed between two periods, why two numbers differ, the rows behind a cell, notes where an answer may mislead.
- **Checks**: controls against SQL written by hand, invariants made from the model, contracts on live data.
- **Seven databases** from one model: DuckDB, PostgreSQL, pg_duckdb, ClickHouse, SQL Server, Trino, Oracle.
- **Ways in**: Python, the command line, an MCP server for assistants, a PostgreSQL endpoint for BI tools, files and tables on a schedule, import and export of Apache Ossie (OSI) documents.

## Next

1. **Cloud warehouses**: Snowflake, BigQuery, Databricks, Redshift.
2. **Power BI**: a tested connection.
3. **Older versions of the databases**: Trino, SQL Server and Oracle (PostgreSQL 14 to 18 and ClickHouse 26.8 are done). [The databases](docs/databases.md) say which version each is tested on now.
4. **A model written in Python**, with classes and methods an editor completes, beside YAML.
5. **Assistants**: descriptions and units an assistant can rely on, and a measurement on questions asked the way people ask them, without the definitions.
6. **Speed**: fewer scans of a fact where a database reads a part of the statement twice, rollups chosen more often, faster compiling for databases other than DuckDB.
7. **Joins by several columns** without a column made of them.
8. **A stable interface.** Names of keys, methods and notes settle; after that a change of a name comes with a version that still reads the old one.

## Not planned

- A query service, a scheduler or a store of results: the engine sends one statement to your database and hands back the rows; your tools schedule and keep them.
- A chart or dashboard tool.
- Automatic removal of repeated rows: facts are counted apart instead, so nothing needs removing.
- An option for every taste. A feature is added when a real model cannot be written without it.

Something you need is missing? Open an issue with the question you want to ask of your data, a few rows and the answer you expect.
