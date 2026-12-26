# Design: the first and the last value per entity as a dimension

The rules are in SEMANTICS.md,
section 1 (a dimension's value) and section 8 (what is refused); the keys in docs/reference.md (`dimensions`, a first
or last value); the differential test for `take` and `tests/test_first_last.py` (including `where`).

## How others do it

| tool | what it has | what we took |
|---|---|---|
| DAX, `FIRSTNONBLANKVALUE(Date[Date], MIN(x))`, `LASTNONBLANKVALUE` | the value of an expression on the first (last) date of a column whose value is not blank, in the filter context; several rows on that date are aggregated by the expression (MIN, MAX) | the first non-empty value by date; on one moment the smallest value for the first and the largest for the last (MIN and MAX, the idiom) |
| Snowflake, BigQuery, DuckDB: `MIN_BY(x, t)` / `arg_min` | the value of x on the row with the smallest t; a tie at t is any of its rows | not taken as it is: a tie must give one answer on every database, so the model states the order |
| Malloy, `first_value(x) {partition_by: user_id order_by: created_at}` | a window function written per query | the value as a dimension of the model, written once, read in any request |
| MetricFlow, Cube, Looker | no such dimension: a derived table (dbt) adds the column to the user table | the column no longer has to be copied upstream |
| this engine, a dimension of a state (`plan_then`) | the value of the entity's row in force at the time of each row; a tie at one moment: the greater value | a first (last) value is one value per entity, the same on every row of the entity, as of `as_of`; the tie rule of `last` is the state's |

## Decisions

1. `{fact: F, expr: x, take: first}` (or `last`): `table` (a table the fact reaches, not through a bridge) and `ties`
   (SQL on the fact's row, or a list, each maybe `desc`) as for a dimension of a state. With `where` only the rows of the
   fact that meet the condition are read: SQL over the fact's columns and `{dimension}` placeholders of dimensions of
   tables it joins (and `{as_of}`), checked at load as a measure's `where` is; the dimensions it reads are joined to the
   fact's rows (a dimension of a table the fact does not reach, through a bridge, or a computed dimension is refused at
   load, since a row has one value or none). The value is the entity's own: the same on every row of every fact of the
   entity, as a column of the entity table would be.
2. Which row: the entity's rows of the fact up to as_of (and up to the fact's last day of data, its watermark) that meet
   `where` (all of them without it) and whose value is not empty; the earliest by the row's date (its `from` for a fact
   of intervals), then its `time`, then `ties` in their order, then the smallest value; `last` the latest, then `ties` as
   written, then the largest value. An empty value is skipped (DAX's non-blank): the category of the first product
   seen is the first category known. An entity without such a row has no value (an empty group), as with a column that
   is NULL.
3. As of which day: `as_of`. A row after as_of is not read, so the first value of an entity that had no row by then is
   empty, and the last value is the one known on that day: no answer reads the future (a feature table as of a date
   reads the last plan on that date). `period` and the request's filters do not change it: the first plan is the plan of
   the first event, whatever the period the request counts.
4. How it differs:
   - from a dimension from a measure (`{measure: orders@D30}`): that is a number aggregated over the entity's rows (a
     count, a sum, the first date with `agg: min`); this is the value of a column on one row, a text as well;
   - from a dimension of a state (`plan_then`): that is the value in force at the time of each row, so a row of
     January and a row of March of one user can have two values; this has one value per entity in a request.
5. Read on any fact of the entity, as a filter, under `or` and in conditions (`{first_plan} = 'paid'`), as a dimension
   from a measure is: a lookup per entity joined to the fact's rows by their entity. A fact without the entity has no
   link to it (empty, with a note). A rollup holds it as of the day it was built, as a dimension from a measure.

## Not built

- The first value per another key than the entity (the first price of a product): a dimension per `per`, when a model
  asks.
- The n-th value, or the value before the last: no model asked.
- A first value of a window (the first plan in the period, the last reading of a year): built 23 Dec 2026, `period` as of a dimension from a measure, and
  another window of it from a request's `define` (`docs/design/define-groups.md`).

## The bench models

A music service's `first_plan` and a staff table's `first_title` and `last_title` (with a control, `q22_hires_by_first_and_last_title`)
read the rows now. The REES46 store keeps its `first_category` a column of the prepared table: the store's queries take
the category of the earliest event's product (the smallest product id on a tie), empty or not, while `take` skips an
empty category and reads the next product's; the two answers differ on purpose, and the store's numbers are compared
with the upstream ones.

*Where this page names a music service without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*
