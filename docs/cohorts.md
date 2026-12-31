# Cohorts

The cohort triangle, survival, a second time axis, new and returning, other anchors and entities. [Back to the README](../README.md).

## The cohort triangle

`life_day`, `life_week` and `life_month` break a measure down by the step of life its rows fall in: day of life
0, 1, 2…, or weeks of 7 and months of 30 days counted from the entity's anchor (`life_month` 0 is `@D30`, `life_week` 1 days 7 to 13, as
Mixpanel's Week 1). Next to a
cohort dimension they give the triangle of every cohort in one query:

```python
engine.show({"measures": ["retention", "arpu", "revenue@no_whales"], "by": ["cohort_month", "life_month"], "as_of": "2026-04-30"})
```

- A cell is shown once its whole cohort has lived through it by `as_of`: the January cohort has its months 0, 1 and 2 on
  30 April, February two, March its month 0. Nothing half-lived looks like a drop.
- A lived cell is there even with no rows: a week nobody came back in shows 0, not a gap. The steps are every step from
  0 to the largest found in the answer (a bracket up to the last one found), so `previous` goes to the step before;
  the cohorts are every period of `cohort` (else `period`), or those found without either.
- Measures of the entity table itself (cohort size, `new_customers`) are not split by a step of life: an entity is in
  every step it has lived, so the cohort size repeats in each cell and `retention` and `arpu` work as they are.
- Outliers are ranked per cohort over its whole life: a whale is left out of every cell of its cohort, from the
  revenue and from the cohort size alike.
- A measure over all cohorts (`revenue@total(cohort_month)`, for a cohort's share of a month of life) adds up the
  cohorts that have lived that step: the column of the triangle, without the half-lived months of the younger ones.
- As with life windows, `period` and `cohort` pick the cohorts, not the days of the events. A fact without an entity
  (ad spend) has no day of life: it is empty with a note.

`life_calendar_month`, `life_calendar_quarter` and `life_calendar_year` are steps of life by the calendar: 0 is the month
the customer came in, 1 the next one, whatever the day (31 January and 1 February are steps 0 and 1).

```python
engine.show({"measures": ["revenue", "mrr"], "by": ["cohort_month", "life_calendar_month"], "as_of": "2026-03-31"})
```

A cell is there once its month is over for the whole cohort. The first month is a part of one for most customers;
`life_month` gives everybody 30 days.

`life_quarter` is 90 days. Steps of other sizes, and brackets of days for retention (day 0, days 1–6, 7–29, 30 and
later in one column, as Amplitude's and Mixpanel's custom brackets), are named on the entity:

```yaml
entity:
  ...
  steps: {life_fortnight: 14, life_bracket: [0, 1-6, 7-29, 30+]}
```

`life_fortnight` is numbered 0, 1, 2… like `life_week`; a bracket is named by its first day (0, 1, 7, 30), a day in no
bracket is left out (`[1, 7, 30]`: days 1, 7 and 30 only), and the open one (`30+`) counts the rows up to `as_of` once
the cohort has lived day 30, as `@DAY30+`. Days before the anchor are in no step: life starts at the anchor
([why](design/life-steps-and-windows.md)); time before it goes on an axis (below). The rows keep the first day, so they sort and `running` goes along
them; people read the bracket as written, "1-6" and "30+": in `result.text()`, in the column's `labels` of
`result.json()`, in Excel (the cell holds 1 and shows "1-6"), in the catalog (`steps`) and in `describe`.

A life window by a cohort key is different: a row's value counts the customers who have lived the window, and in the
row of the cohort month that `as_of` cuts through that is a part of the cohort (as of 31 August, June's customers up to
3 June for `@D90`). The answer says so in a note (`PARTLY_LIVED`, naming the row and the day), `complete(x)` is false in
that row (as Amplitude's and Mixpanel's asterisk), and the share of the cohort behind the value is `lived(x, w)`, the
word that writes out `new_customers@D90 / nullif(new_customers, 0)` (Amplitude's "n of N users"): `lived(arpu@D90,
new_customers)`. Where the answer has no row for the younger customers, or no cohort key at all (`arpu@D90` alone, or by country), the note
`YOUNG_COHORTS` says after which day they are not counted; it stands beside `PARTLY_LIVED` where the months after the row it names have no row. Amplitude and Mixpanel average a step of the triangle over the
complete cohorts, weighted by their size; `average` does the same in every cohort's row, over every cohort key of `by`
(by `cohort_month` and `cohort_week` at once, over the cells of both keys):

```python
engine.show({"formulas": {"ltv": "average(arpu@D90, new_customers@D90)", "bottom": "average(retention, new_customers)"},
             "measures": ["arpu@D90", "ltv"], "by": ["cohort_month"], "as_of": "2026-08-31"})
```

([why](design/cohort-triangle.md))

That average compares different cohorts at each step: week 3 is the oldest cohort alone, week 1 every cohort, and a
curve of such averages may even rise (Amplitude's documentation shows one). `survival(x, n)` is the Kaplan-Meier curve
instead: at each step the share of x kept from the step before, summed over the cohorts that have lived the step (a
younger cohort is censored there, not counted as lost), and the curve the product of the shares so far; n is x before
the first step. What "still active" means is x's: buyers of the step, or subscribers at the end of each customer's step
(a state, exactly Kaplan-Meier when a subscription ends once). `projected(x)` fills the cells the young cohorts have not
lived, up to the largest step found, with the same shares (the chain-ladder of the actuaries): the cohort's last lived
cell times the older cohorts' growth from step to step. Those rows are marked `is_estimate`, every other measure is
empty there, and a note says so:

```python
engine.show({"formulas": {"still_buying": "survival(buyers, new_customers)",
                          "ltv": "projected(running(revenue)) / nullif(projected(new_customers), 0)"},
             "measures": ["retention", "still_buying", "ltv"], "by": ["cohort_month", "life_week"], "as_of": "2026-03-20"})
```

The curve is per value of the other keys of `by` (by channel: a curve each); a finer cohort key (`cohort_day`) censors
each day's customers at their own age ([why](design/survival.md)).

How sure they are: `survival_low(x, n)` and `survival_high(x, n)` bound the curve's 95 % band, Greenwood's variance
through the log(-log) transform, as lifelines and SciPy give it (the same numbers as SciPy's `ecdf` on the same
customers); the band is empty from a step that keeps more than the step before (buyers who come back: no share of the
ones at risk). `projected_low(x)` and `projected_high(x)` bound the estimates: ± 1.96 Mack's standard error of the
chain-ladder (Mack, 1993: on his triangle the engine gives his errors to the unit), in the rows `is_estimate` only. A
level after the arguments (`projected_high(x, 0.8)`) takes 80, 90 or 99 %.

In a total or subtotal row `projected(x)` is the sum of the cells under it, lived and estimated, as the actuaries' Total
row (a formula of projections is computed over their sums: the lifetime value of all cohorts at a step), `is_estimate`
when one of them is; its band is Mack's error of a total, with the covariance of the cohorts that share the factors and,
where the row adds up steps (the whole life of a cohort), of each cohort's cells that share an error. Past the largest
step found, `projected(x, tail, n)` adds n more steps as rows `is_estimate`, the growth past the last step with a factor
from a straight line of ln(f − 1) over the step (the actuaries' tail factor, as Mack's and ChainLadder's `tail = TRUE`
fit it; empty where that fit says no); `projected_low(x, tail, n)` and `projected_high` read their errors there off lines
fitted the same way, as ChainLadder does:

```python
engine.show({"formulas": {"ltv": "projected(running(revenue), tail, 4) / nullif(projected(new_customers, tail, 4), 0)"},
             "measures": ["ltv"], "by": ["life_week", "cohort_month"], "subtotals": ["life_week"], "as_of": "2026-03-20"})
```

## Where the data ends before the window

A cohort is old enough for `@D90` when `as_of` is 90 days past its anchor, not when its rows are loaded. If a fact's
data ends before `as_of`, the cohorts whose days reach past the end are shown as whole and are not: the note `DATA_ENDS`
says from which day on, for measures in days of life (`arpu@D90`, a breakdown by `life_month`), with a `period` or
without. `"as_of": "data"` shows only the steps the data holds whole.

## A retention that counts the start

`players@D7 / new_players` is 1 in every row: day 0 of a life is the day it starts, and whoever started is counted
there. The note `START_COUNTED` says so (with the window on both sides too, as `retention@D7` writes it) and names the
window without that day, `players@life(1, 6)`. For a sum, such as what a customer paid in the first week, day 0 belongs
in the window and no note is given.

## A second time axis

Time can count from another date of the entity than its anchor, and go below zero: clicks by week of the course from
week -3, lab tests by hour of a hospital stay. The entity names the axis and its date (a column of its own table, or a
name of `anchors`), as Looker's duration dimension groups:

```yaml
entity:
  ...
  axes: {account: {since: signup_at, units: [hour, day, week]}}   # short form: `course: course_start` (day and week)
```

Its keys `account_hour`, `account_day` and `account_week` go in `by` on any fact of the entity, with any measure and
modifier: whole days since the date of `since`, weeks floored (days -7..-1 are week -1), hours since its moment (from
the fact's `time`; a state read at its end, from the moment it ends). A shift does not move a row on the axis; a fact
without the entity is empty there, with a note. They go in `filters` too, as whole numbers:
`"filters": {"account_week": {"between": [-3, 0]}}` keeps the three weeks before the date and its first one, on
every measure of the entity (`@ignore(account_week)` lifts it). A week nobody had rows in, between weeks that have,
is a row of the answer; with a filter bounded on both sides, every week of it is (`"fill": false`: only the weeks
found; next to `day`, a step of life or another axis key, only those found too).

The [cohort triangle](#the-cohort-triangle) goes along an axis too, when the lives are counted from the axis's own date (a
request's `anchor`, a name of `entity.anchors`): `{"measures": ["s"], "formulas": {"s": "survival(buyers)"}, "by":
["cohort_week", "account_hour"], "anchor": "signed"}` with `anchors: {signed: signup_at}` is the curve by the hour since
the sign-up. A cohort's cell is lived once its last day plus the step is over; `period` is refused there (`cohort`
chooses the cohorts), and so is an axis of another date than the anchor.

A state by an axis key reads each entity on its own days of each step: `{"measures": ["subscribers", "mrr"], "by":
["account_week"]}` is the subscribers at the end of each customer's own week since signing up (week -2: two weeks
before it), as a step of life reads each customer's own week of life. A week a customer has not lived by `as_of` is not
counted for that customer, `period` cuts the days read, and a filter on the axis goes with the key in `by`
([why](design/time-axes.md)).

## New and returning

`stage_day`, `stage_week`, `stage_month`, `stage_quarter` and `stage_year` split any measure of a fact with the entity
into `new` (a row in the period of the entity's anchor: the customer's first month) and `returning`, in one column:

```python
engine.show({"measures": ["revenue", "buyers", "revenue@total(stage_month)"], "by": ["month", "stage_month"]})
```

A row without a cohort (an unknown customer, a row before the anchor) is in the empty group; the cohort size is all new;
ad spend has no stage and is empty with a note.

`lifecycle_day` … `lifecycle_year` split `returning` further, as PostHog's lifecycle: `new` (the period of the anchor),
`returning` (the entity has a row of the same fact in the period before) and `resurrecting` (it has none). Who was
active is read from the fact's rows up to `as_of`, not only those the filters keep: a refund of a customer who bought
last month is returning.

`dormant`, those of the period before who did not come back, have no row of the period of their own: a filter on the
lifecycle key that lets `dormant` through asks for their rows (`"filters": {"lifecycle_week": {"in": ["returning",
"dormant"]}}`, `{"not": ["new"]}`), with the period key of that grain in `by` next to the lifecycle key:

```python
engine.show({"measures": ["buyers", "orders", "revenue"], "by": ["week", "lifecycle_week"],
             "filters": {"lifecycle_week": {"in": ["returning", "dormant"]}}, "period": ["2026-03-02", "2026-03-30"]})
```

A dormant row is one row per dormant entity and period (active in the period before, not in this one): a count
(`orders`) and a count of the entity (`buyers`) count the dormant entities, a sum of a column (`revenue`) is empty; the
first period of the data has no dormant entity (0 with `fill`). The filter does not change who was active, as for
`returning`; `@total(lifecycle_week)` sees the week without it, a total or subtotal row forms no dormant row. A fact of
intervals is not broken down by the lifecycle (refused). ([why](design/cohort-triangle.md))

## Another anchor

A life can start on more than one day: the sign-up, the first order, the start of a subscription. The entity names
them, as columns of its own table (computed upstream, by dbt), and keeps one as the default:

```yaml
entity:
  table: customers
  key: customer_id
  anchor: first_order                                       # the default: a name of `anchors`, or a column
  anchors: {first_order: first_order_date, signup: signup_date}
facts:
  customers: {table: customers, date: first_order_date, entity: customer_id}   # the size of a first-order cohort
  signups:   {table: customers, date: signup_date, entity: customer_id}        # the size of a sign-up cohort
```

A request picks one with `"anchor"`, for every measure in it: cohort dimensions, `cohort`, life windows, steps of life,
stages, trims and dimensions from measures all count from that day.

```python
engine.show({"measures": ["signed_up@D7", "new_customers@D7", "conversion@D7"], "by": ["cohort_month"], "anchor": "signup"})
```

is the sign-up cohorts old enough for a week, those who placed their first order in that week, and the share. The
entity table dated by the chosen anchor is the cohort size (`signed_up` here); dated by another column it is an ordinary
fact, so `new_customers@D7` counts first orders within seven days of signing up. An order placed as a guest before the
sign-up belongs to no sign-up cohort. The answer's `dates` say which anchor it counted from.

One measure can count from another anchor than the rest of the request, as DAX's `USERELATIONSHIP` inside one
measure: `@anchor(name)`.

```python
engine.show({"measures": ["revenue@D7", "revenue@D7@anchor(signup)", "conversion@D7@anchor(signup)"], "by": ["cohort_month"]})
```

is each month's first week after the first order next to the first week after signing up, and the sign-up conversion.
The cohort month of a measure is that of its own anchor; a formula takes the anchor down to its measures; a dimension
from a measure takes it too (`first_d7: {measure: orders@D7@anchor(first_order)}` in a report by sign-up cohorts).

## Several entities, or an entity without a life

A model of organisations and their users counts the lives of either: `entities` declares the others, a fact names a
column for each, a request picks one (Amplitude's and Mixpanel's group type of a report).

```yaml
entity: {table: organizations, key: id, anchor: signed_up_on}
entities:
  users: {table: users, key: id, anchor: joined_on, joins: {organizations: organization_id}}
facts:
  events: {date: occurred_at, entity: organization_id, entities: {users: user_id}}
```

`{"measures": ["active_users", "events@D30"], "by": ["cohort_month"], "entity": "users"}` is the cohorts of the users,
their first thirty days. Trims, medians per entity, intervals and dimensions from measures follow the picked one, and a
note names it; what it cannot have is refused with the reason ([why](design/entities.md)).

`anchor` is optional: an entity without a day its life starts on (a survey's respondents) has distinct counts, nested
measures, trims, intervals and dimensions from measures; a life window, a cohort or a stage is refused with what to
declare ([why](design/no-anchor.md)).
