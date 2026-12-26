# Design: states in the context of an entity and of the request

A state (`read: closing`, `opening`, `touching`, `each_day`, `average` on a fact of intervals, `intervals.md`) used
to be refused in a life window, by a step of life or a stage, trimmed or capped, as a trim's `measure`, as a dimension from a
measure, with `@ignore(period)`; a funnel could not count a fact of intervals, and a fact's `latest_end` could not read a
`{dimension}` when the fact has a dimension of a state. The rules are in SEMANTICS.md, section 10.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| Mixpanel and Amplitude retention ("On" day N, "On or After" day N), the subscription survival curve (ChartMogul, Baremetrics: subscribers by cohort and month of life) | a state of each user read on that user's own day N, or from day N on; cohorts by the first day | `@DAY30` reads the state at the end of each entity's day 30; `@DAY30+` from day 30 to `as_of`; a step of life reads each entity's own days of the step |
| DAX `CLOSINGBALANCEMONTH` / `OPENINGBALANCEMONTH` under `REMOVEFILTERS('Date')` / `ALL('Date')` | the closing balance of the whole month when the date filter is removed, the last date of the model otherwise | `@ignore(period)` reads the whole period of each calendar key (not cut by `period`, still not after `as_of`); without a key, on `as_of` |
| DAX `RANKX(ALL(Customer), [Closing balance])`, `TOPN` over a semi-additive measure | customers ranked by the measure in the row's filter context | a trim or a cap by a state ranks the entities by their state on the row's day (MRR at the end of the month) |
| DAX `TOPN` by a measure over `LASTDATE` / `CLOSINGBALANCEYEAR` inside `DATESYTD` (and `DATEADD` of it); MetricFlow `non_additive_dimension` with `window_choice: max`; Snowflake `NON ADDITIVE BY` | a semi-additive measure over a set of dates is read on the last date of the set, never added up over them | a trim by a state read `closing`, in a window over dates, ranks on the window's last day (shifted: the day the shift reads) |
| MetricFlow metrics as dimensions (`group_by_metrics`, the metric per entity) | a metric computed per entity, joined as a dimension | a dimension from a measure of a state: its value per entity on `as_of` (or over the data start to `as_of` for a state over days) |
| ClickHouse `windowFunnel`, Amplitude funnels on any event | a funnel's steps are timestamps | a funnel on a fact of intervals reads its rows at their start (F, `time`), as events dated by `from` |
| dbt snapshots joined through another model | the end of a version read from another table | a `latest_end` reading `{dimension}`s is computed on each row, with the tables they reach, also for a dimension of a state |

## Decisions

1. A state in a life window is read on days of each entity's own life, not on the calendar: `@DAY30` at the end of day
   30, `@D7` over days 0..6 (`opening`: the end of the day before day 0), `@DAY30+` and `@life(a, b)` alike; an open
   window ends on `as_of`. As for events, only cohorts that have lived the window are there (empty, not 0, for the
   others), and `period` and the calendar keys read the cohort date (the anchor), not the day read.
2. A step of life (`life_week`, brackets such as `[0, 1-6, 7-29, 30+]`) reads each entity's days of each step (an open
   bracket up to `as_of`); a cell is there once its whole cohort has lived it, as for events. A stage (`stage_month`)
   is read on the day read: the opening on the first day of the period, the closing on its last day, so a customer
   whose first order is later than that day has no stage then. Read on several days, each day by its own stage
   (below, 16 Dec 2026; before, the last day's stage labelled every day of the piece).
3. A trim or a cap of a state ranks the entities in the row (a step of life left out, as for events) by the trim's
   `by`, read as itself; a trim by a state (`trim.measure: mrr`) ranks them by their state on the row's day. A ranked state
   is read row by row (not as running totals over every entity), so that each entity has its own score. In a window
   over dates (`revenue@no_top_mrr@to_date(year)`, 12 Dec 2026) a ranking state read `closing` is read on the window's
   last day, the closing balance of the window: before, it was added up over every day of the window (the MRR of
   each day of the year, summed), which no tool does with a balance and which the rule "a state is never summed over
   time" excludes; a customer who paid much in January and left was an outlier of the year to date in May. A ranking
   state read over days (`each_day`, `average`) is added up over the window's days, as over a row's.
4. `@ignore(period)` on a state lifts `period` from the days read; a calendar key still sets them, `as_of` still ends
   them; with no calendar key the state is read over the data start .. `as_of` and the note names the day. On a
   funnel's step, every start up to `as_of` counts (each entity's furthest start of all time).
5. A dimension from a measure of a state is computed by an inner statement per entity, with no `period`: on `as_of`
   (`closing`, `opening`), or over the data start .. `as_of` (the others); the notes say so.

Refused (no model needs them yet): a state by two steps of life, by a step of life and a calendar
key (a step's days may lie in two periods: a cohort key is the way), by a step of life in a life window or with a
shift; a state in a life window with a shift or a window over dates (they would move calendar days, not days of life);
a trim or a cap of a state in a window over dates; a trim by a state read `opening` or `touching` in a window over dates (the
opening balance of a window is a day before it; which day `touching` ranks on has no prior art), and by a state read over
days in a window shifted by months, quarters or years (the window ends on the day the shift reads and has the rows of
their own dates from there, while each day read a month away would count a month's last day several times); a `latest_end`
reading a dimension of a state on a fact with a dimension of a state (states that end each other).

## How the SQL reads them

Days of life take the place of the pieces of the calendar (`sg_*`): each row of the fact joins the days it may be read
on, as SQL over its entity's anchor (one pair of days for a life window; the steps from the one of the row's first day
to the one after its last, from `__n`, for a step of n days; a constant list of brackets). The rest of `state_cte`
reads them as it reads pieces. A ranked state or one broken down by the entity is never summed across entities before
it meets its days (`together()`), so the outliers CTEs see one score per entity. A funnel's starts take
`span(i)` (none with `@ignore(period)`) for `period`. The `latest_end` of a dimension of a state through dimensions is computed
in a subquery over the fact's table with the joins its dimensions need (`__capv`). No statement of a request without
these shapes changes (`tests/sqldump.py`: the 1352 statements of the controls and every test request are the same).

## A stage read on several days (16 Dec 2026)

A stage (`stage_month`: `new` in the period of the entity's anchor, `returning` after it, none before the anchor) is
a value of the entity that changes over time, as a dimension of a state does. A state read on one day (`closing`,
`opening`) has one stage, the one on that day. A state read on several days (`touching`, `each_day`, `average`) labelled every
day of a piece by the stage on its last day: by month a customer whose first order is on 20 March had all the ticket
days of March `new`, those before the 20th too, and by day those days had none; by `stage_week` the days of the
anchor's week and the later ones of the same month were all `returning` by month, `new` and `returning` by day. So
`ticket_days` by month and stage did not add up to the same by day (the property "month = sum of its days" left a
stage out for it), and the same days counted under another stage by another calendar key.

What the others do with a measure over days by an attribute that changes inside the period:

| tool | a value of days (a daily snapshot, a balance over days) by a slowly changing attribute | for a month in which it changed |
|---|---|---|
| DAX, Power BI (SQLBI's slowly changing dimensions; Kimball's type 2) | the fact's row (each day of a daily snapshot) is keyed to the version of the attribute valid at its date | the month's days split by version: each day under its own; a distinct count of customers counts one in each version it had |
| MetricFlow, SCD type II (`validity_params`) | the join is on the row's own time within `valid_from` .. `valid_to` (the docs' SQL) | the docs add that a metric asked at a coarser grain takes the version valid at the start of that window, by default |
| this engine, a dimension of a state (`plan_then`) | read on several days, a row is split where the value changes, each part labelled by the value in force on its days (`split_days`) | each day under its own value |

Decision: each day by its own stage, as DAX and Kimball key each row of a snapshot to the version of its day, as
MetricFlow's join on the row's own time does, and as this engine labels each day by a dimension of a state. A row of
the state is cut where its stage changes (at the anchor, and at the first day after the anchor's period of each stage
grain of `by`), each part with the stage of its own days and the weight of its own days (`each_day`: the days, `average`:
its days over the row's days, `touching`: 1 in each part). Then the days by day add up to the days by month in each stage,
the halves of `period` to the whole, the rows of a stage to the totals (for `each_day` and `average`; `touching` counts an
entity in each stage it was in during the row, as a distinct count by a changing dimension does). MetricFlow's other
rule (the version at the start of the coarser window) would label all of March's days by the stage on 1 March, which
the days by day do not add up to either; it is the alternative.

Not changed: a state in a life window, by a step of life or a key of an axis (it reads days of the entity's own life,
the stage of the cell's day read), shifted (the stage stays the answer row's, as a cohort key does: SEMANTICS section
10) or in a window over dates (the window's days end on the row's day read). The SQL: `split_stages` (builder/
moments.py) joins each row read with the three parts of each stage grain (`__n`'s 0, 1, 2) and keeps the parts with a
day; the stage key reads the part's last day (`__sd`) instead of the piece's.
