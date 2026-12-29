# What other semantic layers do: a survey for this library

Read from the tools' own documentation, source and issue trackers on 5 Dec 2026. The cohort report of
[README.md](README.md) was written in two of them (MetricFlow, Cube); the rest is from their documentation, with a link
for every claim.

## The tools

| group | tools |
|---|---|
| Python and YAML libraries | [sqlctx](https://github.com/sidequery/sqlctx) (renamed from Sidemantic in Nov 2026, AGPL), [Boring Semantic Layer](https://github.com/boringdata/boring-semantic-layer) (MIT, on Ibis), [OrionBelt](https://github.com/ralforion/orionbelt-semantic-layer) (BUSL), [SLayer](https://github.com/MotleyAI/slayer) (MIT), [semlay](https://pypi.org/project/semlay/) (Apache, early) |
| semantic layers | [dbt MetricFlow](https://docs.getdbt.com/docs/build/metrics-overview), [Cube](https://docs.cube.dev/docs/data-modeling/measures), [Malloy](https://docs.malloydata.dev/documentation/language/ungrouped-aggregates) |
| BI models | [DAX calculation groups](https://learn.microsoft.com/en-us/analysis-services/tabular-models/calculation-groups), [LookML](https://docs.cloud.google.com/looker/docs/aggregate_awareness), [Tableau LOD and Pulse](https://help.tableau.com/current/online/en-us/pulse_insights_platform_insight_types.htm), [Holistics AQL](https://docs.holistics.io/reference/aql/metric-function.md), [Omni](https://docs.omni.co/modeling/measures/parameters/level-of-detail.md), [Lightdash](https://docs.lightdash.com/references/metrics), [ThoughtSpot](https://docs.thoughtspot.com/cloud/latest/formulas-aggregation-flexible) |
| in the warehouse | [Snowflake semantic views](https://docs.snowflake.com/en/sql-reference/sql/create-semantic-view), [Databricks metric views](https://docs.databricks.com/aws/en/metric-views/window-measures), [GoodData MAQL](https://www.gooddata.ai/docs/cloud/create-metrics/maql/maql-and-multidimensionality), [Rill](https://docs.rilldata.com/reference/time-syntax), [AtScale SML](https://github.com/semanticdatalayer/sml), [Apache Ossie](https://github.com/apache/ossie) (formerly OSI) |
| product analytics | [PostHog](https://posthog.com/docs/product-analytics/retention), [Amplitude](https://amplitude.com/docs/analytics/charts/retention-analysis/retention-analysis-interpret), [Mixpanel](https://docs.mixpanel.com/docs/reports/retention) |

## Where this library stands

Not found in what we read of them (their public documentation, 5 Dec 2026; a closed product may have more): life windows
with cohort maturity as of a date as a modifier of any measure, trimming or capping
outliers per group, small-sample guards, a minimum group size merged into "other", a request mixing cohort, funnel and
plain measures in one statement, controls written by hand in SQL as a feature of the model. The nearest are sqlctx
(retention, cohort and conversion metrics, but one per query and not mixed with other measures) and the product
analytics tools (retention and funnels, but not over a semantic model or in SQL of one's own database).

[ostrict](https://github.com/noscn/ostrict) (0.8.3, Apache-2.0) is the closest project to this one: a YAML model compiled into
one SQL statement, facts of different grain kept apart, and a refusal with a reason instead of a doubtful number. It supports
databases this library does not: MySQL, MariaDB, SQLite, BigQuery (used on a real project, by its README) and, as an experiment, Snowflake; and its CI compares
the numbers on nine live engines at every run, where ours runs DuckDB and the other databases by hand. It keeps its language small on purpose; previous periods, cohorts and
per-customer calculations are prepared in SQL or dbt first. On 60 of our own questions every number it returned was right
(25 Dec 2026, the models written by us); here such calculations are part of the request, and an answer carries notes about the data.

Three neighbours of what this library says about a number (read on 25 Dec 2026):

- [whydiff](https://github.com/theammarngp-makes/whydiff) (MIT) takes two SQL queries of one metric and splits their gap by the
  differences of the queries with Shapley values, the rule `engine.difference` uses too. It takes any two queries of its form,
  without a model; `difference` takes two requests over a model, and splits every row of a breakdown.
- [SLayer](https://github.com/MotleyAI/slayer) returns warnings with a kind beside its rows (rows that overlap, a value repeated
  on every row). The notes here have the same form; they also speak of the data of the request: a cohort too young, a period not
  over, rows without a key.
- [Datadrift](https://github.com/data-drift/data-drift) keeps snapshots of a metric and reports what changed in its past.
  `engine.revision` keeps none: it needs the time a row was loaded, so it sees late rows and not those rewritten in place.

The issues of the others touch two choices made here. Parameters of a measure at query time (`@D7`, `@last(7, day)`) are
an open request to MetricFlow ([#1553](https://github.com/dbt-labs/metricflow/issues/1553)); control of which
filters reach which measure is open in both MetricFlow ([#1998](https://github.com/dbt-labs/metricflow/issues/1998)) and
Cube ([#8804](https://github.com/cube-js/cube/issues/8804), cohort retention). And silent wrong answers happen to everyone (a
conversion metric of MetricFlow dropped its filters until August 2026, [#2119](https://github.com/dbt-labs/metricflow/issues/2119); Cube's cross join of
multi-stage inputs "without an error"; here, before 0.0.2, a fact whose `entity` was forgotten), which argues for notes instead of silence.
Apache Ossie's draft says the same: "must not return a silently wrong answer".

## Where they are ahead

- **Cloud warehouses.** MetricFlow and Cube run on Snowflake, BigQuery, Databricks and Redshift; this library on none of them yet.
- **A service.** dbt's Semantic Layer and Cube are served to many tools over their own APIs, with users, access rules and caching; this is a library that a program calls.
- **Who may see which rows.** Cube has access policies for rows and members; here a model hides columns, and rows are the business of the database's role.
- **Age and company.** Years of production use, paid support, many contributors, integrations with BI tools. This library is new, and few people have used it.
- **If your metrics already live in dbt** and MetricFlow answers what you ask, stay there: nothing here is worth a second set of definitions.

## What each does well, by theme

Read as a list of what to learn. Much of it has been built here since, such as conditions on a measure's value, the lifecycle of customers and a model built on another
([the reference](../../docs/reference.md) says what there is).

**Retention and funnels** (product analytics, MetricFlow, sqlctx):
- retention "on day N" (ours, `@DAY30`) next to "on day N or after" (unbounded) and custom brackets; Mixpanel's
  default is "on or after", so users will ask which one a number is;
- incomplete cells marked rather than only emptied, averages over complete cells weighted by cohort size, retention
  relative to the previous step;
- lifecycle per period: new, returning, resurrecting, dormant (PostHog);
- funnels: a property held constant across steps (the same product viewed, carted, bought: Mixpanel, MetricFlow
  `constant_properties`), exclusion steps, time to convert as a median, strict and any order.

**Request**:
- a condition on a measure's value at the request's own grain (HAVING; MetricFlow
  [#2161](https://github.com/dbt-labs/metricflow/issues/2161), Snowflake, OrionBelt);
- calculations over the answer: running total along `by` (cumulative LTV by step of life, payback), percent of the
  previous row, of the first column, rank (Lightdash, Holistics, sqlctx, Malloy `calculate:`);
- period comparisons as difference or change, comparing only the elapsed part of the current period, explicit
  month-end rules (Looker, DAX 2025), the previous period of the same length as `period` (Rill `-1P`, MAQL
  `PreviousPeriod`);
- subtotals with non-additive measures recomputed per level (Malloy group sets, OrionBelt `grouping: rollup`);
- relative periods ("last 7 days", "last complete month") and `as_of` at the data's end (Rill's watermark).

**Model**:
- semi-additive measures, with the three answers made explicit: the period's last day, the last day with data, each
  entity's last row (Snowflake, Lightdash, DAX, MetricFlow);
- calendars: fiscal year, 4-5-4 weeks, the first day of the week (DAX 2025, Cube, Rill);
- which date of a fact a measure follows (order date or refund date: DAX `USERELATIONSHIP`);
- chains of many-to-one links (product, category, brand) and many-to-many as a separate fact (Databricks, SLayer);
- a model built on another (`extends`, LookML refinements): the mechanism for packs.

**Trust and agents**:
- a stable code on every note and error, with a suggestion (Apache Ossie, semlay, Snowflake's reasons);
- checks of a model without hand-written SQL: expected values with a tolerance (sqlctx `test`, LookML `test`) and
  invariants generated from the model, total = sum of groups, month = sum of days, a derived measure = its formula
  (OrionBelt);
- a JSON Schema of the model for editors, errors with the line of the YAML (sqlctx, OrionBelt);
- synonyms, known values and example questions on measures and dimensions; MCP tools for a dimension's values and for
  compiling without running (Omni, Snowflake, dbt MCP, Malloy); a log of refused requests for the model's owner
  (OrionBelt);
- the rows behind one cell of an answer (Lightdash, Looker), the members that explain a change (Tableau Pulse).

**Speed**: rollups whose choice explains itself — "did not use X: missing dimension" (Looker, Snowflake); only sum,
count, min and max roll up, anything else needs an exact match; a filter of a rollup must not narrow the request.

## Not to copy

- Symmetric aggregates (`sum(distinct hash(key) + value)`, LookML, sqlctx): our facts are projected separately and
  stacked, so rows are never multiplied, for medians and quantiles too. (Looker has `median_distinct` and `percentile_distinct` for such joins, on some databases.)
- Request values pasted into SQL by templates (Liquid, `FILTER_PARAMS`): values reach SQL only as escaped literals.
- A join that takes "the first matching row" when a key is not unique (Databricks), a rollup that answers only inside
  its build range (Cube): silent wrong answers.
- One measure per request for cohort metrics (sqlctx): our point is one statement for the whole report.
