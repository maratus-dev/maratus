# States, intervals, order of rows

Subscriptions, balances, stays; counters and changes; the rows before and after a row. [Back to the README](../README.md).

## States and intervals

A subscription, a job, a hospital stay or a balance holds from one moment until another. Such a fact has `from`
instead of `date`, and ends at `to` (not included), on its `last_day`, or where the entity's next row starts (`until_next`):

```yaml
facts:
  subscriptions: {table: subscriptions, entity: customer_id, from: started_on, to: ended_on}     # empty: still open
  jobs: {table: dept_emp, entity: emp_no, from: from_date, to: to_date, open: "9999-01-01"}       # a sentinel for open
  wallet: {table: wallet, entity: customer_id, from: changed_at, until_next: customer_id}                # until the next change
  registrations: {table: registrations, entity: student_id, from: registered_on, to: left_on, latest_end: run_end}
measures:
  subscribers: {fact: subscriptions, agg: count_distinct, expr: customer_id}                    # read: closing (the default)
  subscribers_at_start: {fact: subscriptions, agg: count_distinct, expr: customer_id, read: opening}
  subscription_days: {fact: subscriptions, agg: count, read: each_day}
  new_subscriptions: {fact: subscriptions, agg: count, read: started}
  ended_subscriptions: {fact: subscriptions, agg: count, read: ended}
  withdrawals: {fact: registrations, agg: count, read: ended, ended_by: itself}       # left before the run was over
  completions: {fact: registrations, agg: count, read: ended, ended_by: latest_end}       # still registered when it was
  subscription_age: {fact: subscriptions, agg: avg, expr: "date_diff('day', started_on, {day})"}   # {day}: the day read
dimensions:
  plan_then: {fact: subscriptions, expr: plan}                    # the plan in force at the time of any row of the customer
  plan_before: {fact: subscriptions, expr: plan, before: true}    # ... just before it: the plan a change left
  tier_then: {fact: subscriptions, table: plans, expr: tier}      # ... a column of a table the subscription joins
```

`read` says how a measure reads the rows of an answer row's days: those that hold at the end of its last day (`closing`,
MRR, headcount), at the end of the day before its first (`opening`, as DAX's opening balance), on any of its
days (`touching`, each row whole: the time inside the days is `read: duration`), the days they hold (`each_day`: bed-days, payroll spread over the days with `sum` of `salary / 365.0`; with
`count_distinct`, each value once a day: two overlapping orders of one drug are one agent-day), their
average over the days (`average`), and the rows that start (`started`) or end (`ended`, on the day of `to`) in it: on its
days up to `as_of`, as the states. Of a count, `opening` + `started` − `ended` = `closing` in every row.
A `latest_end` stops a row at the end of its day (a course run is over): `ended_by: latest_end` counts the ends it made (completions),
`ended_by: itself` those that came first on their own (withdrawals), a tie at that midnight being the row's own.
`at: "07:00"` reads a state at that time of each day instead (the patients in the unit at the morning handover;
`"00:00"` with `read: each_day` counts patient-days at midnight, once a day). The
opening plus the starts minus the ends is the close, in every row. By month, `subscribers` is the count on each month's last day, and
on `as_of` in the current month; by quarter it is the quarter's last day, never the sum of three months. Every period
in which something holds has its row, even with no start or end in it. Before the data starts and after `as_of` a
state is empty, not 0 (`observed_from: 1993-01-01` on the fact moves the start of what is known to a day before its
first row, or after rows a log keeps only because they lasted); without a calendar key it is read on one day and a note names it (read over days without
`period`: from the first day of the data to `as_of`, and a note says so). With `cohort` or a cohort key, a state read
over days counts a customer's days from the anchor on (a ticket opened a week before the first order: the ticket-days
since that order), so the days add up over any split of the period, as the rows of a fact dated before the anchor
are in no cohort. The flows of a cohort add up too: its opening is the close of the day before (of the customers
already in the cohort then), and a ticket still open on the day of its customer's first order arrives in the cohort
that day, counted among the starts (a note says so).

`@shift(-1, month)` reads the state a month earlier (the end of the previous month); a window over a state counts its
days (`subscription_days@to_date(year)`) or who held at any time in it (`subscribed@last(30, day)`, with
`count_distinct`). In a life window a state is read on each customer's own days of life: `subscribers@DAY30`, those
still subscribed at the end of the day 30 days after their first, by cohort; by `life_week` the survival curve (each customer's own weeks),
by `stage_month` new and returning subscribers (a state over several days, such as `subscription_days`, puts each day
under the customer's stage on that day, so its days by day add up to its month in each stage). `mrr@no_whales` leaves the month's outliers out of the MRR, a trim by
`mrr` ranks customers by their MRR at the end of each month (in a window such as `@to_date(year)`, at the end of the
window's last day: the closing balance, never the MRR of its days added up), and `mrr@ignore(period)` reads whole
months however `period` cuts them. `{measure: mrr}` as a dimension is each customer's MRR on `as_of`. A dimension of a state labels rows of
other facts by the row in force at their time, the latest started when several hold: orders by the plan the customer
was on that day, songs played on the paid level; a state read on one day reads it on that day too, broken down or filtered by it (salaries
in force on 31 December by the department in force on 31 December), and one read on several days reads it on each day:
payroll by the department in force on each day splits a salary's days at a transfer. With `before: true` it is read just
before the row's time: cancellations by the plan they left, upgrades by the plan they came from. The end of a row
(`read: ended`) is labelled when it ends: paid stretches by what ended them, a downgrade or a cancellation. With `agg:
count` it is how many rows are in force then: `tickets_open: {fact: tickets, agg: count}`, the customer's tickets open at
the moment of an event; per another key than the entity, a student's course runs at once (`per: student`). `{day}` in a
measure's `expr` is the day the state is read on (each day, for `each_day` and `average`): tenure, age, what is outstanding
that day, with no table of days built upstream. `from` may be SQL over the fact's table, as `to` is. A `to` written as
a date (`day + 7`, a date plus days; `CAST(x AS DATE)`) is known to be a midnight, and its last day is the day
before it with no test of the time of day on every row: weekly stock snapshots are read faster with `to: day + 7` than with `day + INTERVAL 7 DAY`, a timestamp.

A `sum` or `count` read on one day (`closing`, `opening`) is computed as the running total of the rows' starts minus their
ends, read on the day of each row of the answer, as one would write it by hand: a daily line over 17 years of 2.8
million salary rows takes 0.2 s (41.7 s before), assignments by day and department 0.27 s (23 s). A `sum` or `count`
read over days (`each_day`, `average`) sums the rows per first and last day held before it meets the days, and rows that
end before the first day read are not read: a year of weekly stock snapshots does not read the years before it. A
`count_distinct` still meets every row on every day it holds (headcount by day for a year: 4.5 s); where the counted
value never has two rows in force at once, `check` says that a `count` gives the same number, faster.

With `before: true` on a dimension of a state whose fact starts on days (`from: CAST(started_at AS DATE)`), the value is
the one just before the day of the row, not its time.

A fact with an entity reads values of the entity's previous row (by date, then `time`) under names of its own, for its
measures: the dbt mrr-playbook's `lag(mrr)`, DAX's OFFSET in a calculated column, computed over the fact's whole table,
so a filter of the request does not change which row is the previous one:

```yaml
facts:
  subscriptions: {table: subscriptions, entity: customer_id, from: started_on, to: ended_on,
                  previous: {previous_mrr: mrr, previous_end: ended_on}, next: {next_plan: plan}}
measures:
  expansion_mrr: {fact: subscriptions, agg: sum, expr: mrr - previous_mrr, read: started,
                  where: "previous_end = started_on AND mrr > previous_mrr"}
```

`next` reads the entity's next row the same way (SQL's LEAD): `next_plan` is the plan a subscription was followed by,
empty for the last one. (`until_next` is another key: it ends an interval at the next row.)

### Time the intervals hold, and counters

`read: duration` with a `unit` is the time the rows of a fact of intervals hold inside each row of the answer: cut to its
day, week or month, an open row to the end of `as_of`, 23 hours on the day the clocks go forward. `merge_overlaps: turbine` counts
the time two stops of one turbine overlap once; `agg: max` is the longest stretch ([why](design/durations.md)).

```yaml
measures:
  stop_hours:   {fact: stops, agg: sum, read: duration, unit: hours}
  down_hours:   {fact: stops, agg: sum, read: duration, unit: hours, merge_overlaps: turbine}
  longest_down: {fact: stops, agg: max, read: duration, unit: hours, merge_overlaps: turbine}
```

An energy meter or an odometer is a running total read now and then. `counters` gives each row what it grew by since the
last reading of the same key that has a value, and measures add it up:

```yaml
facts:
  readings: {table: meter_log, date: read_at, previous_per: meter_id, counters: {energy: {of: total_kwh, reset: restart}}}
```

What a reading below the one before means is always said (`restart`, `ignore`, `refuse`), and the answer says how many
there were (`COUNTER_FELL`). The level itself, the last value known at the end of a period, is a measure with
`read: closing` (`opening`).

### Stocks, flows and rates

Not every number adds up over time. Revenue does: January plus February is the revenue of both. A balance does not: the
balances of 31 days added up are no balance. A rate (a price, an exchange rate) adds up over nothing. A base measure
says which it is with `kind`:

```yaml
facts:
  balances: {table: daily_balances, date: day, entity: account_id}     # a snapshot: a row per account and day
measures:
  balance: {fact: balances, agg: sum, expr: amount, kind: stock}       # a level on a day
  avg_balance: {fact: balances, agg: avg, expr: amount, kind: stock}
  price: {fact: order_items, agg: avg, expr: unit_price, kind: rate}   # a value per unit
```

By day, `balance` is the day's total. By month it is refused, with what to do instead: the average or the largest level
of the days (`avg`, `max`), the average of the days' totals (`{agg: avg, of: balance, per: day}`), or the snapshot made a
fact of intervals (`from: day, until_next: account_id`) and read `closing`, the balance at the end of each month. The same holds
for a window over dates (`balance@last(7, day)`), a running sum (`running(balance)`) and a nested sum per month. A sum of
a rate is refused at load. A state read `closing`, `opening` or `average` (above) is a stock already, and is read right by
itself. Under a nested measure per the stock's own period a window only chooses the periods:
`avg_headcount@last(5, quarter)` over `{agg: avg, of: headcount, per: quarter}` is the mean of five quarter ends, for a
year the opening one and its own four. A summed snapshot is the first error of models of real data (a retailer's inventory a thousand times too large in
the Cube benchmark of 2026): the engine refuses it rather than answer it. A snapshot declared without `kind` is caught
by the data profile: a fact with one row per entity and day, on nearly every day, read with `sum` over rows of several
days gets the note `SNAPSHOT_SUMMED` (a note: a table of daily activity looks the same).

### A state from a column of events

When only the events carry the value (the price a page showed, the plan on each event of a user), the engine derives the
change table itself, as dbt's snapshot with the `check` strategy does: a **fact of changes**, a row per key at each
moment the value seen changes, holding until the key's next change. Of several values at one moment `pick` says which counts (`max`: the greatest
value, an empty one below every other; `min`); `where` keeps the rows that carry a value. `previous_per` reads the
previous row of the same key instead of the same entity:

```yaml
facts:
  price_tags: {table: price_tags, date: seen_at, joins: {products: product_id}}
  prices:
    changes: {of: price_tags, key: product_id, value: price, where: "price > 0", pick: max}
    joins: {products: product_id}
    previous: {previous_price: price}
    previous_per: product_id                       # the product's price before this one
dimensions:
  price_then: {fact: prices, expr: price, per: product_name}      # the price in force when an event happened
measures:
  avg_price: {fact: prices, agg: avg, expr: price, read: closing}
  price_cuts: {fact: prices, agg: count, read: started, where: "price < previous_price"}
```

The derived table has the columns of the key, `valid_from` and the values; every reading of a state works on it, and
its entity is the key when the key is the events' entity (a user's plan).

## The order of a fact's rows

A fact says how its rows of one moment follow each other, reads the rows around a row, and numbers them:

```yaml
facts:
  log:
    table: incident_log
    date: changed_at
    entity: ticket
    ties: [version, state]                  # the rows of one moment, in this order (each maybe `desc`)
    previous:
      group_before: assignment_group
      last_known: {expr: assignment_group, skip_empty: true}    # past the rows that say nothing
    row_number: {nth_event: ticket}         # 1, 2, 3 ... within a key, or within several columns: [user_id, campaign]
dimensions:
  from_group: {table: incident_log, expr: group_before}
  to_group: {table: incident_log, expr: assignment_group}
  nth_event: {table: incident_log, bins: [1, 2, 5]}
```

`"by": ["from_group", "to_group"]` counts the handovers; `"filters": {"nth_event": [1]}` takes the first events, numbered
before any filter. `ties` is read by `previous`, `next`, first and last values, facts of changes and tables of
groups ([why](design/order-of-events.md)).

**The nearest row that fits, and pairs of rows.** `previous`, `next` and `row_number` take a `where`: the next emergency
visit whatever stands between, the n-th outpatient visit among the outpatient ones ([why](design/nearest-row.md)).
`pairs` gives a row what it has of the other rows it pairs with, a plain column the other row's and `this.column` its
own ([why](design/pairs-of-rows.md)):

```yaml
tables:
  visits: {key: visit}                      # a pair is never a row with itself
facts:
  visits:
    table: visits
    date: came
    entity: patient
    next: {next_emergency: {expr: came, where: "class = 'emergency'"}}
    row_number: {nth_outpatient: {per: patient, where: "class = 'outpatient'"}}
    pairs: {soon: {agg: count, where: "patient = this.patient AND came >= this.left_at AND came < this.left_at + INTERVAL 72 HOUR"}}
measures:
  back_in_72h: {fact: visits, agg: count, where: "next_emergency < left_at + INTERVAL 72 HOUR"}
  followed: {fact: visits, agg: count, where: "soon > 0"}
```

`previous_per` takes several columns; with the date among them the row before is one of the same day.
