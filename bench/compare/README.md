# One cohort report in three tools

The same report, on the same data, written in this library, in dbt MetricFlow and in Cube, each the way a user of that
tool would write it, using the tool's own features wherever they fit. The question: how much has to be written by hand,
and do the numbers agree. They do: all three give the same numbers for both dates tried, up to the last bits of a
floating-point sum.

## The report

One row per cohort month (the month of a customer's first order), cohorts from January to March 2026, for a date
`as_of` (what is known that day). Day of life of an order: its date minus the first order's date, plus one.

| column | definition |
|---|---|
| `new_customers` | customers of the cohort month |
| `arpu_d7` | over the customers with first order on or before `as_of` − 6: their revenue in the first 7 days of life, divided by their number |
| `arpu_d30` | the same with days 1–30 and `as_of` − 29 |
| `arpu_d30_no_whales` | as `arpu_d30` without the customers whose revenue on days 1–30 is above the 0.99 quantile (interpolated) of their cohort month: out of both the revenue and the count |
| `retention_day30` | among the customers with first order on or before `as_of` − 29, the share with an order on exactly day 30 |

Maturity is per customer: in March, days 1–7 count for the customers who came by 14 March.

## Result

`as_of` = 2026-03-20, every tool:

| cohort month | new_customers | arpu_d7 | arpu_d30 | arpu_d30_no_whales | retention_day30 |
|---|---|---|---|---|---|
| 2026-01 | 110 | 430.513 | 1148.94 | 1131.17 | 0.0363636 |
| 2026-02 | 128 | 1134.79 | 2705.27 | 2128.15 | 0.0595238 |
| 2026-03 | 135 | 910.970 | — | — | — |

`as_of` = 2026-04-30, this library and Cube (MetricFlow needs its model edited for another date, see below):
February 2569.41 / 1741.93 / 0.0390625, March 639.931 / 1852.99 / 1174.89 / 0.0666667 (`arpu_d7` / `arpu_d30` /
`arpu_d30_no_whales` / `retention_day30` as in the table; January as above).

## How each column is written

| column | this library | MetricFlow 0.214 | Cube 1.8.37 |
|---|---|---|---|
| `new_customers` | `new_customers` | `simple` metric | `count` measure |
| `arpu_d7`, `arpu_d30` | `arpu@D7`, `arpu@D30` (`arpu` is `revenue / new_customers`) | a `ratio` of two `simple` metrics whose filters compare the order date with the first order date: day of life and maturity in SQL, twice per ratio | a `number` measure over a filtered `sum` and a filtered `count`; day of life a dimension in SQL; maturity a boolean dimension built with `FILTER_PARAMS` |
| `arpu_d30_no_whales` | `arpu@D30@no_whales` (`no_whales: {trim: {measure: revenue, drop_above: 0.99}}`) | a dbt model in SQL for the per-customer score; the quantile a `percentile` measure; the trim a `{{ Metric(…) }}` filter, which needs the cohort month declared as an extra entity | five multi-stage measures (`grain.include` / `grain.exclude`): quantile per customer grain, the threshold spread back with `max`, `SUM(CASE …)` and `COUNT(CASE …)`, a ratio |
| `retention_day30` | `retention@DAY29`, the 30th day (`retention` is `buyers / new_customers`) | a `ratio` with a filtered `count_distinct`: day 30 and maturity in SQL | a `number` measure over a filtered `count_distinct` |

Written by hand for this report (non-blank lines):

The MetricFlow model is written in the spec of version 0.214, with `measures`. dbt has since replaced them by simple metrics; written in the new spec the model would be
shorter, by how much was not measured.

| | this library | MetricFlow | Cube |
|---|---|---|---|
| model | 10 lines of `examples/shop/model.yaml` (entity, two facts, five measures, one modifier), none of them only for this report | 160 lines of semantic YAML (58 of them for the trim, 42 helper metrics) + 7 lines of SQL in a dbt model + 6 of pass-through models and the time spine | 100 lines of model JS, with 15 SQL expressions in them |
| request | one request of 5 measures | one `mf query` | one query (35 lines of JSON) |
| `as_of` | a key of the request | written into 5 metric filters and a dbt variable; changing it means editing the model and rebuilding | a query filter on a dimension that exists only to carry the value (`FILTER_PARAMS`); left out, every customer counts as mature and the numbers are wrong without an error |
| generated SQL | 1 statement, 7.1 KB | 1 statement, 10.2 KB | 1 statement, 10.7 KB |

## What we learned from the others

- MetricFlow compares two time dimensions of different semantic models in a metric filter, joined through the entity:
  the day of life is expressible without a model of its own. Its conversion metric has the right window but takes
  only counts (not a revenue), and a window has no lower bound (no "exactly day 30").
- Cube's multi-stage measures with `grain` are a general tool: a trim per group can be assembled from them. The first
  attempt (the threshold stage as `type: number`) gave the untrimmed numbers without an error; `type: max` is the
  working form. Its DuckDB driver compares dates with `…Z::timestamptz` under the session time zone: on a machine
  outside UTC the date range shifted and a row of an April cohort (7 customers) appeared until `run.js` set
  `TimeZone = 'UTC'`.
- Neither has a notion of a customer's life: the anchor, the day of life and the maturity are written in SQL in every
  measure that needs them, and kept in step by hand (MetricFlow's day-30 revenue lives in a YAML filter and again in the
  dbt model of the trim). That is the part this library takes from the model, once.

## Running it

```bash
python bench/compare/ours.py [AS_OF]       # writes ../data/shop/*.parquet and prints this library's report
# MetricFlow: a venv in bench/compare/metricflow with dbt-metricflow[dbt-duckdb] (0.16.0 / metricflow 0.214.0, dbt-core 1.12.8, dbt-duckdb 1.11.1)
bash bench/compare/metricflow/run_report.sh                 # MF_BIN=… points to another venv's commands
# Cube: npm install in bench/compare/cube (1.8.37; no server is started: run.js compiles the query and runs the SQL)
node bench/compare/cube/run.js [AS_OF]                      # CUBE_MODULES=… points to another node_modules
```

Both read the Parquet files of `ours.py` (`SHOP_DATA` overrides the folder). The data has to come from this
repository's DuckDB 2.0.1: `examples/shop/data.sql` uses `hash()`, whose values differ between DuckDB versions (Cube's
driver carries DuckDB 1.5.6). `generated/` holds the SQL each tool wrote. Measured 5 Dec 2026 on Windows 11, DuckDB 2.0.1
for this library and MetricFlow.
