# Design: parameters, a value the request chooses (the reporting currency)

The key is in docs/reference.md (`parameters`, and `per` of a dimension of a state); the rule in
SEMANTICS.md (section 10, a state per a parameter). The evidence: a model that reports in several currencies (a retailer's
sales in many currencies, any shop selling abroad) needed one measure per reporting currency (`revenue_usd`,
`revenue_eur`, ...), each with a rate dimension of its own, since a request could choose nothing but rows.

## What others do

| tool | how a report picks its currency | the value | one or several |
|---|---|---|---|
| Looker | a `parameter` (a filter-only field: it can be filtered on, never selected), read with Liquid `{% parameter x %}` in the SQL of a join or a measure; `default_value`, `allowed_value` | escaped by Looker, or inserted raw by `{% parameter %}` | one value, `is equal to` only |
| SQLBI / Power BI | a slicer on a disconnected table of report currencies; the measure reads `SELECTEDVALUE('Report Currency'[Currency], "USD")` and divides by that currency's rate of the month | the language's own | one (several give the default or an error) |
| Power BI what-if parameter | a disconnected table of values with a measure that reads the selected one | the language's own | one |
| Cube | `FILTER_PARAMS` reads a filter's value inside a cube's SQL; no parameter object | escaped by Cube | a filter's values |
| MetricFlow, dbt | none: one metric per currency, or a Jinja variable at build time | text of the project | fixed |
| Malloy, Snowflake semantic views | none: the query is written with the currency | SQL text | fixed |

## What we took

1. **Looker's parameter, declared in the model**: `parameters: {report_currency: {of: currency, default: USD}}`. A
   parameter is a name, the dimension whose values it takes (`of`), a default, a label. It is no column: it cannot be
   under `or` and `and` (refused with where to give it), as Looker's filter-only field; in `by` now, below.
2. **Chosen in `filters`, one value**, as Looker shows a parameter among the filters and SQLBI uses a slicer: `filters:
   {report_currency: EUR}` (or a list of one). Several values, `not` or `between` are refused: a parameter chooses, it
   keeps no rows. Without it the default holds, as `SELECTEDVALUE(..., "USD")`. No `allowed_value` list: a value
   without rates gives empty values and the note `NOT_IN_FORCE`, the same as an order in a currency without rates.
3. **Read only where the model says, as a literal.** Unlike Looker's Liquid, the value is never spliced into SQL text
   of the model: a dimension of a state takes the parameter as its `per` (`report_rate: {fact: rates, expr:
   usd_per_unit, per: report_currency}`), and its rows are those of the request's value of `of` (`currency = 'EUR'`,
   an escaped literal) in force at each row's time. The measure divides by it, as SQLBI's measure does:
   `revenue_report: {fact: orders, agg: sum, expr: "amount * {usd_rate} / {report_rate}"}`. Since the value is the same
   for every row, any fact reads it, even one that reaches no currency (US-dollar ad spend: `cost / {report_rate}`).
4. **The whole request reads one value**: the inner statements of a dimension from a measure (a customer's revenue in
   bins) count in the request's currency too, as a slicer filters every measure of the report. A dimension from a
   measure keeps its own context for filters; a parameter is not a filter.
5. **Rollups hold the default.** `rollup-sql` builds a rollup without a request, so with the default; a request that
   chooses another value reads the rows, and its `rollups` say why.

## Read in the model's SQL, and a list of allowed values (15 Dec 2026)

What others do, besides the table above:

| tool | where the value is read | how a column is picked | allowed values |
|---|---|---|---|
| Looker | `{% parameter p %}` anywhere in the SQL of a dimension, a measure, a derived table; `p._parameter_value` in Liquid conditions | `type: unquoted` injects the value as SQL text (a column name: `${TABLE}.{% parameter item_to_add_up %}`), or a Liquid `{% if %}` / `CASE` over the value picks among fields the view writes | `allowed_value: {label, value}` pairs; without them any single value; the value of an allowed pair is what Liquid inserts |
| SQLBI / Power BI field parameters | a measure reads `SELECTEDVALUE` of a disconnected table | a field parameter: a table of (label, field reference, order) rows, the field picked among those it lists | the rows of the table |
| Cube | `FILTER_PARAMS.cube.dim.filter(...)` in SQL | none | none |
| MetricFlow, Malloy | none | none | none |

Decisions:

1. **`{p}` in the SQL the model writes, as a literal.** A base measure's `expr` and `where`, a filter modifier's
   `where`, a dimension's `expr` (of a table) read it: `where: "amount >= {min_amount}"`. The value is the request's
   (one value in `filters`) or the default, written as an escaped literal (`'it''s'`, `150.5`, `TRUE`), as the
   values of filters are: never SQL text. A formula over measures (until 23 Dec 2026), a cap, a dimension of a state or of facts, a funnel's
   step do not read one (refused at load, with where it is read): each is a place a model has not needed yet.
2. **A parameter needs no `of`.** A threshold (`min_amount: {default: 100}`) or a choice of breakdown is a value of
   its own: without `of` a request's value is of the default's kind (a number for a number), else refused, so a text
   never lands where the model compares numbers. Only a state per a parameter needs `of` (the rows of that value).
3. **A dynamic dimension is a CASE over the literal.** Looker's `type: unquoted` puts the request's text into the SQL
   as a name; here the value never becomes a name: `order_split: {table: orders, expr: "CASE {split} WHEN 'size' THEN
   ... ELSE status END"}` picks among the expressions the model writes, as Looker's `{% if %}` and Power BI's field
   parameters pick among the fields they list. The answer's column keeps the dimension's name; a filter on it filters
   the picked expression.
4. **`values`, Looker's `allowed_value` without labels.** `split: {default: status, values: [status, size]}`: the
   default is among them, each of its kind. The catalog lists them, `describe` writes `one of ...`, the JSON Schema of a
   request makes the parameter an enum, and a request with another value is refused with the list. Labels per value
   are left out: Looker's label-value pair maps a label to SQL text, which a literal does not need; a model's
   `description` says what the parameter means.
5. **How it is built.** The model is read once with a marker literal where `{p}` is (model/params.py), every check of
   the model reading plain SQL; the defaults are then written over the markers, so `check`, `values`, `rollup-sql`
   and every request that chooses the defaults read the model as before (the same SQL, byte for byte, as the model
   written with the default literals: a test holds this). A request choosing another value reads the model written
   with its value (in its time zone too). A rollup holds the defaults: a request choosing another value of a
   parameter its measure, modifiers or dimensions read reads the rows, and `rollups` says why.

## A row per value, and a value as a number of the model

The evidence: an ads team asks what click windows of 1, 7, 14 and 30 days, or frequency caps of 1 to 20, would have given. A
request chose one value, so the model had a measure per window and per cap, and the answer one wide row.

| tool | a row per value |
|---|---|
| Cube | a `switch` dimension: a declared list of `values`, no data behind it; the query groups by it and a `case` measure picks its SQL (its recipe of trailing 3, 6, 9 and 12 months is this case); a filter pins values; its rows multiply with the values, so it is kept out of rollups |
| DAX | the column of a disconnected table on the rows of a visual, read by `SELECTEDVALUE`: follows from the filter context, its documents show one selected value |
| Looker, Tableau, Malloy, Databricks | a parameter has one value per query |
| MetricFlow | a conversion metric has one `window`; a metric per window |

Decisions:

1. **`by: [click_window]` for a parameter with `values`**, as Cube's `switch`; no new key. The rows of a value are the answer of the
   request with that value in `filters`, so nothing new is defined for ranks, shares, fills or small groups. A filter lists
   the values to show, as Cube's does. Without `values` there is no list of rows: refused.
2. **No totals over the values.** Cube's documents do not say what a total is; a DAX total has no selected value and falls to the
   default. A total that silently is the 30 days' (or four counts of one order) is a wrong number, so `totals` and
   `subtotals` are refused, with the request that gives them for one value.
3. **One UNION ALL branch per value**, each reading the facts again (a compiled branch is about 4 ms, 50 of them 0.2 s): the values may change a row's condition, its window, a
   join's rows or a trim's threshold, which one scan would have to carry side by side. On DuckDB the branches read once the
   rows of the facts that no value changes (written-once.md): where only conditions differ, one scan.
4. **A value as a number of the model**: the length of a window in a formula (`orders@D{click_window}`), a funnel's `within`,
   the numbers of a trim or a cap. No marker literal can stand there (`D7` is a word of the grammar, `drop_largest` a number), so
   a request that chooses another value reads the model's text again with it (10 to 40 ms, without its saved requests,
   controls and experiments). Such a parameter must list its `values`: each is tried at load, so a window of 0 days is an
   error of the model, not of somebody's request. A frequency cap is a condition, read now:
   `above_cap: {where: "{exposure_no} > {cap}"}`.
5. **Life windows of different lengths count different cohorts** (only those that have lived the window by `as_of`): the
   note `LIFE_MIXED` says it of the rows, and gives the `cohort` that makes them comparable.

## Not taken

- Labels per allowed value (Looker's `allowed_value: {label, value}`): `values` are the values themselves.
- Looker's `type: unquoted` (the value as SQL text): a name from a request never reaches SQL.
- A parameter read in a guard, a fact's `latest_end`, a dimension of a state or of facts, a funnel's step: refused until a model
  needs one.
- A parameter in the SQL of a control: a control's request may choose it; its SQL is written for that value.

*Where this page names a retailer without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*
