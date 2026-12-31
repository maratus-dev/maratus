# A model from elsewhere

A draft from a dbt project, a draft from the queries people ran, and Apache Ossie documents. [Back to the README](../README.md).

## A draft from a dbt project

A dbt project says much of a model already: which column is a key, what joins what, which values a column takes and, with semantic models, what is summed.

```bash
python -m maratus dbt import target/manifest.json --out model.yaml
```

reads the manifest `dbt parse` (or any run) leaves; nothing of dbt is installed or run, and no database is asked. What it takes:

| in the project | in the model |
|---|---|
| a model, snapshot or seed of which something below is said | a table, its `source` the schema and the alias |
| a primary key constraint, a primary entity, a `unique` test or constraint | the table's `key`, in this order; of several, the one others point to |
| a `relationships` test, a foreign key, a foreign entity | `joins`, onto a key only; two joins to one table are two roles, named after their columns |
| `accepted_values` | a dimension's `values` (`examples` when the test only warns) |
| a semantic model with measures | a fact, dated by its `agg_time_dimension`; its other time dimensions are `dates` |
| categorical dimensions | dimensions, their SQL written from the project's database into DuckDB's |
| `simple`, `ratio`, `derived` and `cumulative` metrics | measures; a filter is a `where`, on an input of a formula a modifier; `offset_window` is `@shift`, `window` is `@last`, `grain_to_date` is `@to_date` |
| without semantic models: `event_time`, or the one column documented as a date | a fact with a count of its rows |

What the project does not say is not guessed. A join onto a column nobody tests is left out, since a key that repeats counts rows twice, and which of two dates a fact follows is
asked. Everything not taken is at the top of the file and on stderr, with the reason and what says it here: a condition on the days since a customer's first order is a
life window, a conversion a funnel, a level (`non_additive_dimension`) a state. Then `check model.yaml shop.duckdb` compares the draft with the tables.

Two numbers may differ from MetricFlow's: a sum over no rows is 0 here and empty there, and a window by month ends on the month's last day here, on its first day there
unless `period_agg` says otherwise (a note says so). From Python, `from_dbt(path)` in `maratus.dbt`: `.model`, `.notes`, `.yaml()`. A manifest is data from
elsewhere: its SQL is held to the list of a document read untrusted (below), and Jinja in it is not run. [Why so](design/dbt.md).

## A draft from the queries people ran

The definitions a team uses are in its query history already, one copy per analyst, and they do not always agree.
`python -m maratus draft queries.jsonl shop.duckdb --out draft/` reads a log of past SQL queries (Snowflake's
`QUERY_HISTORY`, BigQuery's `INFORMATION_SCHEMA.JOBS`, `pg_stat_statements`, ClickHouse's `query_log` exported as JSON
lines, JSON or CSV, or a plain `.sql` file) over the tables they read, and writes a **draft** model: the measures,
conditions, dimensions, joins and facts the queries repeat, named from their aliases, each query that could be read
turned into a control (the query itself is the reference, and `reconcile` runs both). Every entry names the queries it
came from and how sure the reading is (`high`, `medium`, `low`), in a comment above it and in `draft/report.md`:

```yaml
measures:
  # low: one of 2 definitions of revenue (see Disagreements); queries 1, 2, 4, 30, 33, 37, 39 by ALICE; 7 of 7 controls give its queries' numbers
  revenue_alice: {expr: sum_amount@status_not_refunded}
  # low: one of 2 definitions of revenue (see Disagreements); queries 5, 6, 7, 8, 23, 27, 36 by BOB; 7 of 7 controls give its queries' numbers
  revenue_bob: {expr: sum_amount}
modifiers:
  # medium: in queries 1, 2, 3, 4, 30, 33, 37, 39, 44 by ALICE; part of the definition of aov, orders_alice, revenue_alice, revenue_d7
  status_not_refunded: {where: '{status} <> ''refunded'''}
```

A condition of `WHERE` is read as a **slice** of the question (`country = 'DE'`: a member of a dimension) or a **rule** of
a definition (`status <> 'refunded'`, written in every query of an author that names the measure). A name with two
definitions is a **disagreement**: both are kept, named after their authors, none under the plain name, and the report
shows the difference between them on the data. A control that does not give its query's numbers says why. Life windows,
cohorts, anchors, roles, nested measures, shares, running totals and windows are recognised; where a query admits another
definition the report computes it next to the reading; what is not read is listed with the reason. From Python,
`maratus.drafts.draft(log, con)`; the log can be read from the database itself
(`draft(read_history(pg, "postgres"), con, dialect="postgres")`, or `draft shop.duckdb --history postgres="..."`): one fixed
SELECT, and its texts are parsed, never run as they stand. The rules: [docs/design/drafts.md](design/drafts.md).

## Apache Ossie models

*Experimental ([what that means](reference.md#the-core-and-what-is-experimental)).*

A model is written as an [Apache Ossie](https://github.com/apache/ossie) document (0.3) for other tools, and a document
another tool wrote is read as a model:

```bash
python -m maratus osi export model.yaml --out model.ossie.yaml     # --json for JSON
python -m maratus osi import model.ossie.yaml --out model.yaml      # --date DATASET=COLUMN, --core, --strict, --trust
```

What the format has (tables, joins, dimensions, the dates of facts, plain measures and the arithmetic over them,
labels, synonyms) goes into its core, so any tool reads it; what it has no form for (the entity, life windows, cohorts,
trims, modifiers, states, nested measures, the calendar, controls) is kept in the model's own extension and listed on
stderr. Read back with `--trust`, the document gives the same model. A document from another tool is read as far as
its core allows: a metric becomes base measures and a derived one (`SUM(x) FILTER (WHERE ...)` a measure with
`where`), a dataset with metrics a fact dated by its first time field (or `--date`). A dataset with metrics and no time
field of its own (sales dated only through a table of dates) is read as an undated fact, with a
note giving `--date DATASET=COLUMN` or a view as the advice and naming the date table it joins: the engine has no
date through a join, so it tells no lie; the date table's dimension still breaks the fact down through the join. A
dataset whose source is not its name gets the model's `source:` key, so the imported model runs from the command line
with no Python. A self-relationship or a second relationship from one dataset to another becomes a role of the target
table with a readable name (the relationship's name) and a note that says so; its dimensions are read as
`role__dimension`. A composite primary key is noted and no relationship onto that dataset is read (the model joins by
one column), as is a join of several columns; `STDDEV_POP`, a window function and what else a model cannot say are
refused or noted, never dropped in silence. The notes are at the top of the YAML written; `--strict` exits with 1 when
there are any. From Python, `to_osi(model)` and `from_osi(document)` in `maratus.osi`. What maps, what
does not and what to propose to the format: [docs/design/osi.md](design/osi.md).

A document comes from elsewhere, and its SQL would run on your database with your rights, so it is read **untrusted**
unless you say otherwise. Every expression of a field or a metric may hold only columns, literals, arithmetic,
comparisons, `CASE`, casts, the format's functions, a few scalar functions of DuckDB this library writes itself
(`strftime`, `epoch`, `concat_ws`, `dayofweek`), aggregates and `FILTER`; a subquery, a table, a table function
(`read_text`, `read_csv`), a file, network or setting function (`getenv`, `current_setting`), a parameter or anything
else is refused with an error naming the field or the metric, and nothing is written. A dataset's `source` must be a
table's name (`orders`, `sales.orders`, `lake.sales.orders`). This library's extension is read untrusted too: each of
its SQL keys is checked against the same list (placeholders such as `{dimension}`, `{as_of}` and a control's `{table}`
allowed), the parts that pass are kept — so an exported model keeps its entity, windows, modifiers and controls without
`--trust` — and what fails is left out with a note naming it; `extends`, `map` and `except` are not read untrusted.
`--trust` (`from_osi(..., trust=True)`) reads the document as a model file is read, its SQL as written and its
extension; give it only to a document whose SQL you would run yourself. Either way a document holds at most a million
values with its YAML aliases expanded (a few lines of aliases can stand for billions), and its names and texts reach
the YAML written quoted, or escaped in its comments: they cannot add a key to the model.
