# Design: windows over life windows and trims, steps of life of other sizes

The rules are in SEMANTICS.md (sections 2, 4, 5, 6 and 8); the keys in docs/reference.md
(`entity.steps`, `last` and `to_date` with a life window or a trim).

## 1. A window together with a life window or a trim

`buyers@D30@last(7, day)` was refused. Two readings were possible: a window over the dates of the events (orders of the
last 7 days that fall in some customer's first 30 days), or a window over the cohort dates (the first 30 days of the
customers who arrived in the last 7 days).

### How others do it

| tool | what a time window does to a cohort measure | what we took |
|---|---|---|
| DAX (`CALCULATE(..., DATESINPERIOD('Date'[Date], MAX('Date'[Date]), -7, DAY))`) | a time-intelligence function replaces the filter on the date table; a measure follows the date through its own relationship, and a cohort measure follows the first-purchase date (`USERELATIONSHIP` to the anchor). So the window cuts cohort dates. Outliers computed inside the `CALCULATE` (a `TOPN` or `PERCENTILEX` over the customers) are ranked in the window's filter | the window reads the date the measure follows: the cohort date for a life window; a trim ranks inside the window |
| Amplitude retention, Mixpanel retention | the date range picks the start (birth) dates; a line over time of "Day N retention" averages the cohorts of each interval weighted by their size, over the complete ones only; incomplete cells are marked (`*`) and left out of the average | a window of cohort days, the ratio of sums (a weighted average); a day whose cohorts are not old enough is empty |
| PostHog retention | cohorts by the start event's period; "on or after" is the cumulative reading | (`@DAY<n>+` already) |
| MetricFlow cumulative metrics, Cube rolling windows | a window over the metric's time dimension; no cohort measures, so no answer | — |

### Decisions

1. Over a life window, the window reads **cohort dates**, as `period` already picks cohort days for a life-window
   measure. Every other condition stays: the days of life, `cohort`, the cohort old enough.
2. The window ends on the row's last day, not after the end of `period` and not after the last cohort day old enough
   (`as_of` − (b − 1)). A row that starts after that day is **empty, not 0** (the note `AFTER_AS_OF` names the day), as
   a row after `as_of` is for a plain window, and as Amplitude leaves an incomplete bucket out of its average. A row by
   month that holds the last cohort day old enough reads its month up to that day, as `arpu@D30` by month already does.
3. A trim with a window ranks the entities on the ranking measure **in each row's window** (the ranking instance gets
   the window, also when the trim is inherited by a formula), as DAX computes outliers inside the window's filter. A cap
   the same.
4. A window with a life window or a trim **and a time shift** stays refused: a shift by months reads the window on the
   rows' own dates while the life window and the ranking read moved ones. No question has needed it.
   Built since, 7 Dec 2026: `docs/design/time-axes.md`, section 3.

How the SQL does it: a windowed part already crosses the instance's rows with the answer's calendar keys; it reads the
cohort date instead of the date for a life window, and the cap moves to the last cohort day old enough. With a trim the
daily pre-aggregation is skipped (the entity is needed), the rows in each window are joined to the outliers of that
window, which come from the ranking instance's rows crossed with the same keys (a CTE after the answer's rows, `g`).

## 2. Steps of life of other sizes, and brackets

### How others do it

| tool | steps | what we took |
|---|---|---|
| Amplitude | day, week, month; "Return On (Custom)": brackets the user defines (Day 0, Day 1–3, Day 4–6 …, up to 100), each measured on its own, not a running total; saved in the metrics module | brackets as a named step of the model |
| Mixpanel | rolling day (24–48 h after birth), week (7–14 days), month; "Custom" brackets of a chosen size; "on or after" by default | a size in days; the open last bracket as `@DAY<n>+` |
| PostHog | any number of hours, days, weeks or months per period | a custom size |
| Looker (`dimension_group: type: duration`), Tableau (`DATEDIFF`) | a duration between two dates of a row as a dimension, any interval; negative when the first date is later | (see 3) |

### Decisions

1. `life_quarter` is 90 days, as `life_month` is 30: every cohort's step has the same length.
2. Other sizes and brackets are **named in the model**, on the entity (`entity.steps`), as Amplitude saves custom
   brackets as a metric: `life_fortnight: 14`, `life_bracket: [0, 1-6, 7-29, 30+]`. A request names them in `by` like
   `life_week`. The name starts with `life_` so that every rule of steps (the triangle, `@total(life_…)`, totals, the
   invariants) knows it. A request cannot invent a size: like a guard's threshold, it is part of what the report means.
3. A step of n days is numbered 0, 1, 2… as `life_week` (from 1 before, below). A **bracket is named by its first day** (0, 1, 7, 30): a
   number keeps the order of the columns and `running` and `first` go along it; the label `1-6` would sort after `30+`.
4. Brackets go up and do not overlap; gaps are allowed (`[1, 7, 30]`: days 1, 7 and 30, the classic N-day retention in
   one column) and a day in no bracket is left out, as a row of no cohort. Only the last bracket may be open (`30+`):
   lived once the cohort has lived its first day, its rows up to `as_of`, as `@DAY30+` ("on or after").
5. A cell is lived when the cohort's last day + the step's last day of life ≤ `as_of`; the invariant
   "step = sum of life_day" now covers every step of the model except an open bracket (whose cell reads days a
   `life_day` breakdown does not show yet).

### The label of a bracket

The key of a bracket stays its first day (1), and people read the bracket as it is
written in the model, `1-6` (the last one open, `30+`).

| tool | what the row holds | what people see |
|---|---|---|
| Tableau bins | the bin's lower bound | the lower bound as the bin's name |
| Looker `type: tier` | the tier, sorted in the order of the tiers | its rendered label ("10 to 19"); the JSON with details has a value and a `rendered` text per cell |
| Power BI | a text column and a number column to sort it by ("Sort by column") | the text, sorted by the number |
| Amplitude custom brackets, Mixpanel custom buckets | — | "Day 2-7" as the column's header |

What we took: the value is the number (as Tableau's bin, so the rows, `running` and `first` go in order and a filter
reads a number), and the label travels next to it, as Power BI's sort-by column and Looker's `rendered`, in every place
people read: the column's `labels` in the answer (`[{"value": 1, "label": "1-6"}, …]`, only on a key of brackets),
`result.text()`, the Parquet and Arrow metadata (`labels`), the Excel cell, the catalog (`steps`: each step's days, or
its brackets with their labels) and `describe`. In Excel the cell holds 1 and its number format is the label (`"1-6"`):
it shows "1-6", and sorting and the filter go by the number, so the sheet's rows are the answer's rows without an extra
column. A step of n days has no label: its value is the step's number (the second fortnight), as `life_week`.

## 3. Steps before the anchor (OULAD)

The OULAD analyst asked for `life_week` with steps below 0: registrations from day −322, clicks before the course
starts. **Not built**, decided: no steps before the anchor; a separate axis instead. In
Amplitude, Mixpanel and PostHog retention starts at the birth event and nothing before it belongs to the cohort; here too a row before the anchor has no cohort date (SEMANTICS, section 1), and a cohort
breakdown, the cohort window, life windows, stages and trims all lean on that. Steps below 0 would make the same row
belong to its cohort in one breakdown and to none in the next. What the analyst needs is a relative time axis that is
not a life: "days since a date of the entity" as a dimension of the row, which may be negative, as Looker's duration
dimension groups and Tableau's `DATEDIFF` give, and as event studies use (leads and lags around an event). That is a second time axis per entity (docs/design/time-axes.md); for an event fact OULAD's
course day is already such a column (`student_vle.day`, the day relative to the course start, negative before it), so a
dimension over it answers the click questions today, and a state by it is another item.

## Counted from 0

Before, the anchor's day was day 1 of life, the first week week 1.

| tool | the day of the start | the week after it |
|---|---|---|
| Amplitude, Mixpanel, PostHog (retention) | Day 0 | Day 7 of Amplitude, Week 1 of Mixpanel start 7 days later |
| DAX `DATEDIFF`, Looker's duration dimensions, the keys of `entity.axes` here | 0 | 7 days, 1 week |

Why: `retention@DAY7` was a day less than everybody's Day 7 and said nothing (33 buyers for 37 on the shop), the keys of an axis already counted
from 0, and `date − anchor` needs no 1 added or taken away. One rule for every number of a life:

- **a position** is the number of days (hours, steps) since the anchor: `DAY<n>`, `DAY<n>+`, both numbers of `life(a, b)` and `life(a, b, hour)`, the
  days written in a bracket, the value of every `life_…` key, so the value of a `payback` along one too (a payback on the anchor's day is day 0; "within 6 months"
  is months 0 to 5);
- **a length** is a count of days or steps and did not move: `D<n>` (`D7`: the first 7 days, 0 to 6, as a window of 7 days in dbt), the size of a step (`life_fortnight: 14`), an
  experiment's `cuped: 14`, the n of `projected(x, tail, n)`, `previous(x, n)`, `last(n, unit)` and `shift(n, unit)`, "cohorts that lived 7 days" in a note.

`complete(x)`, `lived(x, w)` and `survival(x, n)` take measures, no number of a life. A window has one name: `W4` and `M3`, second names of `D28` and `D90`, are gone.

## Steps of life by the calendar

A finance cohort table asks for the revenue of the customers who came in January in January, February,
March; `life_month` is 30 days, and `@D90` 90. A subscription business, a bank (months on book) and an insurer
(development months) count so.

| tool | months between two dates | 31 January to 1 February |
|---|---|---|
| DAX `DATEDIFF(…, MONTH)`, Mixpanel's retention by calendar intervals | the boundaries crossed | 1 |
| Looker's duration dimension group, PostgreSQL's `age` | complete months, by the day of the month | 0 |
| Mixpanel's rolling retention, `life_month` here | days since the start, by 30 | 0 |

### Decisions

1. The boundaries crossed, as DAX does and as Mixpanel's calendar mode: a cell of the triangle is then a month of the
   calendar for the whole cohort, and the triangle's diagonals are the months of the report.
2. Built-in **steps of life**, `life_calendar_month`, `life_calendar_quarter`, `life_calendar_year`, not a unit `month` of `entity.axes`.
   What such a table needs is what a step of life has: a cell only once its cohort has lived it, `fill`, the cohort's size
   repeated along it, `survival` and `projected`, `per` of a nested measure, levels read at the end of each step, any
   anchor by `anchor`. An axis has no cohort to wait for. An axis by months of another date stays unbuilt: nobody asked.
3. Numbered from 0, as every step of life and as DAX and Mixpanel do: the calendar in the name tells it from
   `life_month`, and `describe` says what 0 is. The first step is a part of a month for most customers: a revenue per
   customer in it is lower than in the next one for that reason alone.
4. The quarters and years are the calendar's, not a fiscal or retail year's.
5. The number of a month is read from the year and the month of the date (year × 12 + month), on every database: their own
   functions disagree as the table does.
