# Design: states and intervals

The rules are in SEMANTICS.md, section 10; the keys in docs/reference.md (`from`, `to`, `last_day`,
`until_next`, `open`, `latest_end`, `read`, a dimension of a state).

## How others do it

| tool | what it has | what we took |
|---|---|---|
| dbt snapshots, MetricFlow SCD2 (`validity_params: is_start, is_end`) | a row holds on `[valid_from, valid_to)`, an empty `valid_to` is open; a fact row is joined to the dimension row that holds at its time | the half-open interval, the empty end, the state as a dimension of other facts |
| MetricFlow `non_additive_dimension` (`window_choice: min / max`, `window_groupings`), Snowflake semantic views (`NON ADDITIVE BY`) | a semi-additive measure: summed over entities, read on the first or last date of the group, not summed over it | first / last day of the answer row |
| DAX `CLOSINGBALANCEMONTH`, `LASTNONBLANK`, the "events in progress" pattern (SQLBI) | the state on the last day of the period; rows with `start <= last day AND end >= first day` for "active at any time" | the readings `closing`, `opening`, `touching` |
| Cube, Looker | no kind of fact for it: a rolling count of starts minus ends | the trap to avoid (it is what the analysts did) |

## Decisions

1. `to` excludes its moment (`[from, to)`, dbt and MetricFlow); `last_day` is the inclusive spelling.
2. `read: closing` is the default reading.
3. A row holds on every day it touches (a stay from 23:00 to 01:00 holds on two days). Refined while building: `closing`
   reads the rows that hold at the end of the day, so a ticket closed at 15:00 on the last day of a month is not open
   at the month's end, while `touching` and `each_day` count it on that day. Refined after the analysts' second round (OULAD and a bank found opening + flows ≠ close): `opening` is the close of the day before, as DAX's
   `OPENINGBALANCEMONTH`, and a row ends on the day of `to`, so `opening` + `started` − `ended` = `closing` in every row. A
   census at a fixed time of day is `at` (below).
4. With no calendar key a state is read on the end of `period` or on `as_of`, with a note naming the day.
5. A window of events whose row starts after `as_of` is empty, not 0, as a state is.

## How the SQL reads a state

The days from the fact's first `from` to the end of `period` (or `as_of`) are cut into pieces, each inside one period
of every calendar key of the answer; a piece is joined to the rows that hold on it (`closing`: at the end of its last day,
`opening`: at the end of the day before its first, `touching` and `each_day`: on any of its days, weighted by the days of overlap). The pieces
come from a numbers CTE, so one statement serves DuckDB, PostgreSQL and ClickHouse. A dimension of a state joins each
row of another fact to non-overlapping spans per entity (between every start and end of the entity's rows, the row
started latest in each), so a row is never multiplied.

Added (second pass):

- **Running totals.** A `sum` or `count` read on one day (`closing`, `opening`), not nested, without a cohort key or a
  dimension of a state, is the running total of starts minus ends, as the analysts wrote it by hand (and as SQLBI's
  "events in progress" pattern computes it on a materialised table): each row adds its value on its first day and takes
  it away on the day it ends, per group of what the keys and conditions read; the read day of every piece is put in the
  same stream per group, after that day's changes, and keeps the totals there (rows with no row held are left out).
  No range join: DuckDB joined the totals to the pieces with a piecewise merge join (2.4 s by day and department over
  17 years), while the stream is one window. A `count_distinct` cannot be a running total, and a cohort key (the anchor
  of each entity in the group) makes as many groups as anchors: both keep the old plan. bench/states.py, 4 threads,
  memory_limit 4GB, DuckDB 2.0.1, HR data (2.8 M salaries, 332 k assignments, 1985-2002), before -> after: assignments
  by day 13.55 s -> 0.06 s, by day and department 23.0 s -> 0.27 s, salary bill (sum) by day 41.7 s -> 0.19 s, paid
  people and opening by month 4.2 s -> 0.30 s (hand-written running sum: 0.25 s); headcount (`count_distinct`) by day in
  2001 4.9 s -> 4.5 s. The shop's subscriptions scaled to 91 k rows over six years: by day 1.77 s -> 0.04 s, by day
  and plan 1.95 s -> 0.06 s, MRR by day 1.62 s -> 0.04 s. The calendar of a long breakdown by day or week is counted from
  its first day instead of written out as thousands of one-row SELECTs, which DuckDB took 11 s to group (by day and
  department, 6,422 days).
- **Doubles in running totals.** Added at a row's start and taken away at its end, a DOUBLE leaves a remainder: 4.99, 9.99 and 19.99, all ended, gave
  -3.55e-15 for 0 and -281474976710656 for a ratio over `nullif(mrr, 0)` (411 of 504 orders of three prices out of nine did), and a row of 1e17 that
  ended took the 1.2 beside it away. Counting the rows in force and answering 0 where there are none would cure the first alone: not 5 and -5 held together
  beside what has ended, not the lost digits, not NaN, which never leaves a running total. So, by the type of the column in the data profile
  (number_kinds.py): whole numbers and decimals are added and taken away as before; a double of 0.01 to 10^9 (or 0) is, as a DECIMAL(38, 18): each row
  is rounded once, so what is taken away is what was added; every other value, and a column whose type nobody told, is added up in blocks of days
  (builder/state_floats.py). The days read are halved down to one day, a row lies in the one block whose middle it holds over, and a day adds up, of each
  block it is in, the rows that started by it (left half) or have not ended before it (right half): no subtraction, each row met twice as before, a day
  read once per halving (17 at most, only where the block has rows). Not taken: decimals alone (no room for 1e17 with 18 places, nor for NaN), blocks
  alone (the same rows held on two days are added in another order there, so `mrr@delta` of a month in which nothing moved was 1e-12, not 0).
  2.8 M rows over 6,422 days, 4 threads, DuckDB 2.0.1, before -> after, the machine not idle: by day, prices as DOUBLE 0.27 -> 0.48 s, values under a cent
  (all in blocks) 0.25 -> 0.59 s, the same with 2,000 lengths of rows 0.28 -> 0.94 s; by month, prices 0.27 -> 0.40 s; decimals and whole numbers: the same statement.
- **A dimension of a state on several days.** A state read on several days (`touching`, `each_day`, `average`) by a dimension of
  a state reads the dimension at the end of each day, as `closing` reads it on one: the days a row touches in a piece are
  cut at the days where the value in force changes (the spans of the dimension, gaps included, turned into the days at
  whose end each holds), each part weighted by its own days. On the HR data, payroll by the department in force on each
  day equals the `spells` helper the analyst built upstream (1999-2001, 27 rows, no difference).
- **Invariants.** `check` notes rows that end before they start and rows of an `until_next` key at the same moment (the order
  between them is not in the data); `invariants` checks opening + starts − ends = closing for every fact of intervals
  by day and by month, with four count measures it adds to the model itself, so a model without such measures (HR:
  `headcount` is a distinct count) is checked too.
- **The days of a state without `period`.** A state read over days without a calendar key and without `period` is read
  from the data start to `as_of`; the note `STATE_DAYS` names them, as `STATE_DAY` names the day of `closing` and `opening`.
- **A distinct count per day.** `count_distinct` with `read: each_day` is the sum over the days of the distinct values
  in force that day: the DAX pattern `SUMX(VALUES('Date'[Date]), CALCULATE(DISTINCTCOUNT(...)))` over events in
  progress, and the NHSN definition of antimicrobial days of therapy (one per patient, drug and day). Each (row, piece)
  is expanded into its days and the pairs (day, value) are counted once each. A hospital: 1,974 agent-days against 2,358
  order-days, as the analyst counted by hand. An average of it (`read: average`) is not built: no question asked.
- **The day a fact's data is observed from.** `observed_from` on a fact of intervals moves the data start: before it a
  state is empty, from it 0 where nothing holds (a bank: the bank's data from 1 January 1993, the first loan in July;
  a music service: a log that keeps earlier accounts only if they lasted). `started` and `ended` still count every row.
- **A state at a time of day.** `at: "07:00"` on a measure read on days reads the rows in force at that moment of each
  day (F <= the moment < T) instead of at the end of the day (`closing`) or on any part of it (`touching`, `each_day`). It is the
  hospital census: the patients in a unit at the morning handover, the patient-days of NHSN counted once a day at the
  same time (midnight, `at: "00:00"`), which a stay from 23:00 to 01:00 is counted on once, not twice. `opening` reads the
  same time of the day before. Each row is turned into the first and the last day whose moment it holds at, so the
  pieces, the running totals and a dimension of a state (read at the same moment) work on these days unchanged.
- **States over a long table, and two in one request.** A weekly inventory (snapshot rows by the million), stock on hand (`closing`) and its average over the days (`average`) by month and warehouse for
  2001. Three causes, found with DuckDB's profile:
  1. every row from the data start to the end of `period` was read, though a row that no longer holds on the first day
     read holds on none of them (and its start and end cancel out in running totals): the rows are now cut by their end
     too (the day before the first day read, moved by a shift, the eve for `opening`), on the fact's own column;
  2. `each_day` and `average` of a sum met every row with every piece of the calendar (an inequality join, most of the time). The rows are now summed first per value of what the instances' keys and conditions read and per first and
     last day held, and only these groups meet the pieces (hundreds of groups instead of millions of rows), as the hand-written query
     sums a snapshot per day before it joins the days. Only for sums (a `count` is a sum of 1), without a dimension of a
     state, a trim, a nested `per`, a window: the same conditions as the running totals of `closing` and `opening`;
  3. two readings of the fact's rows made DuckDB materialise them all; one reading was inlined, and then DuckDB pushed the conditions on the rows' ends
     down to the scan and computed the ends (a CASE over a date plus an interval) again for every row there. The
     CTE of an interval fact read as a state is now `MATERIALIZED` on DuckDB (the ends computed once, on the rows the
     bounds keep). Not on PostgreSQL (not measured there) nor ClickHouse (no such keyword).


## The flows of a cohort

By a cohort (`cohort`, a cohort key) a row of a fact belongs to the cohort from its entity's anchor day on. A row of
intervals that started before the anchor and is still held on it was in the cohort's close and among its ends, and in
no start: in the period of the anchor the opening plus the starts less the ends was not the close (the shop's March
cohort in March: 0 + 9 − 11 against 13, with 15 tickets so held).

Two decisions:

1. **Such a row is a start on the anchor day**, an arrival, as population accounting counts the people who move in
   next to the births. The opening plus the starts (9 + 15) less the ends is the close.
2. **The cohort of an opening is decided on its eve**, the day it reads: the opening balance is the previous period's
   close (the accounting convention; DAX's `OPENINGBALANCEMONTH` is the close of the month before). The rule before
   it decided the cohort on the row's first day: a ticket open from 25 March, its customer's first order on 1 April,
   was in April's opening and would arrive on 1 April too, 1 + 1 − 0 against 1. The option not taken kept that rule
   and left out the arrivals of a row's first day: every row added up, but `started` by day no longer added up to
   `started` by month.

What follows from them:

- The arrival is the fact's row once more, dated by the anchor day (`arrive_cte`: the rows crossed with two numbers,
  the second kept where the row started before the anchor and holds at the end of its eve, the test `opening` uses).
  What reads the row's date reads the anchor day: `period`, the calendar keys, the cohort, a stage, `as_of`. What the
  fact's rows carry from their own start stays: a dimension of a state, an hour of the day, a step of an axis.
- The fact's rows can no longer be cut by their start for such a measure (a row from before the cohort's first day may
  arrive in it): no lower bound, as for the ends.
- Not in a life window or by a step of life. Day 0 of a life is the anchor day and the opening of the days of life
  counts the rows held on its eve, so those flows add up without arrivals; adding them would count the rows twice.
- The stage of an opening (`new`, `returning`) is still the row's first day's (states-in-context.md): the two rules
  need not move together, because a stage key alone makes no cohort and nothing arrives without one. With both keys,
  the opening of an entity whose anchor is the row's first day is in no cohort, and its rows arrive that day, `new`.
- The answer says that its starts count arrivals (`ARRIVALS`).

*Where this page names a bank, a music service and a hospital without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*
