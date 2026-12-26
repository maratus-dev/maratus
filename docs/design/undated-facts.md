# Design: a fact without a date

The rules are
in SEMANTICS.md, section 1 (facts), section 4 (the rows a measure counts) and section 8 (what is refused); the keys in
docs/reference.md (`facts`); tests in `tests/test_undated_facts.py` and the differential test.

## How others do it

| Tool | What it does | What we take |
|---|---|---|
| MetricFlow | a semantic model with measures needs a primary time dimension (`agg_time_dimension`); a table without one is a dimension table, or a mart is built upstream that brings a date over (the guide's products and supplies) | nothing: the constant date upstream is the gap itself |
| Cube | a cube needs no time dimension; a query with a time dimension or a date range on a cube that cannot reach it fails ("can't find join path") | a measure of an undated table, in a request without dates |
| DAX | a table without a relationship to the date table is not filtered by a date slicer: its measure repeats the same total on every month | not taken: a total repeated on each month looks like data of that month; we say it has no link |
| This engine, rows without a date | a fact's row whose date is empty counts in an answer without `period`, `cohort`, life window or step of life, in the empty calendar row, and is never cut by `as_of` | the rule, for a fact all of whose rows are so |

## Decisions

1. A fact may leave out `date` (and `from`): `accounts: {table: account, entity: client_id}`. Its rows are on no day.
2. `as_of` does not cut its rows: what it reads is as the table is (as the tables without a date are, SEMANTICS 13).
   A dimension from a measure of it counts all its rows, for the entities that have come by as_of (as any dimension
   from a measure: an entity's value is known from its anchor on).
3. A request without `period` and `cohort` counts all of its rows, broken down by any dimension it reaches.
4. What reads the row's date has no meaning for it, and the measure is empty there with the note `NO_LINK`, as for a
   dimension it does not reach (`... has no link to month (it has no date)`), while the other measures of the request
   are counted: a calendar key and a part of a date of `by`, a cohort key, a step of life, a stage, a key of an
   entity's axis, `period` (its rows are in no period: `@ignore(period)` reads them all) and `cohort`; a dimension of
   a state (the row in force at the row's time: a row on no day has no time).
5. A modifier of the measure itself that reads the row's date is refused with a message: a life window, a shift, a
   window over dates (`last`, `to_date`), `before` / `after`. The model refuses what cannot be read without a date:
   `time`, `dates`, `previous` / `next`, `watermark` and `loaded_at`, `needs_period`, a funnel or a first or last
   value on it, a rollup of it, a dimension from a measure of it with a `period` (the request's or its own dates).
6. A total, a share and a formula work as on any measure: the empty rows are empty, the total row has the value.

## Not built

- A date for an undated fact from another table (the account's opening day in another table): a join and `date:` on
  the joined column, when a model asks (`date` reads a column of the fact's table today). The Ossie import reads a
  dataset with metrics and no time field as an undated fact with a note (docs/design/osi.md), since the
  engine has no date through a join (as MetricFlow).

## The bench models

A bank's clients were dated by birth so that they could be a fact; they are a fact without a date now, and the control
q15 (clients by sex and age band) agrees. The hospital's tables keep their dates: they have one (a stay's admission), which their questions read.

*Where this page names a bank without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*
