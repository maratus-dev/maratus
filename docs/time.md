# Dates, calendars, time zones

The two date cuts, facts without a date, grain and versions, calendars, clocks. [Back to the README](../README.md).

## Two dates

`period` cuts the dates of the facts. `cohort` cuts the anchor dates of the entities: "which customers to count".
For a fact without an entity (ad spend) the cohort window cuts the fact's own date, so cost and the customers it
bought stay in the same window. Life-window measures are about cohorts: `period` picks cohort days for them.

Both take two dates or a period counted back from `as_of`, so an assistant does not compute dates: `"last 7 days"`
(the 7 days up to `as_of`), `"last 3 months"` (the three complete months: as of 20 March, December to February),
`"this month"` (from the 1st to `as_of`), with `day`, `week` (from Monday, or the model's `week_start`), `month`,
`quarter`, `year` and the periods of the model's calendar (`"last 2 fiscal quarters"`, `"this retail_month"`). The answer's
JSON says which dates it counted: `"dates": {"as_of": "2026-03-20", "period": ["2025-12-01", "2026-02-28"], "cohort": null}`.

A row belongs to no cohort when its entity is unknown or its date is before the entity's anchor. Such rows are left out
of a cohort breakdown (`cohort_month` …), of the cohort window and of life windows, and stay in every other answer.

### A fact without a date

Some tables are counted but have no date: the accounts of a bank by district, the versions of an item, the plans on
offer. A fact may leave `date` out (`accounts: {table: account, entity: client_id}`); its rows are on no day. A request
without `period` and `cohort` counts them all, by any dimension the fact reaches, and `as_of` does not cut them (the
table is as it is). What reads a row's date has no link to it, as a dimension it does not reach: by `month`, a part of
a date, a cohort key or a step of life, or with `period` or `cohort`, its measures are empty with the note `NO_LINK`,
while the other measures of the request are counted (`accounts@ignore(period)` counts them all next to the orders of
the period); a life window, a shift, a window over dates, `before` and `after` on them are refused. Cube counts such a
table the same way; MetricFlow asks for a date; Power BI repeats the total on every month, which looks like data of
that month ([why](design/undated-facts.md)).

### A period a row stands for, and a period not loaded

```yaml
facts:
  budget: {date: month, grain: month}              # a row stands for its whole month (dated on the 1st)
  usage:  {table: usage, date: day, gaps: empty}
```

With `grain: month` the fact has a value by month, quarter and year and none by day; a period that cuts a month gives no
number but a note; a month counts once it is over. With `gaps: empty` a period without any row of the fact was not
loaded, so its measures are empty there, not 0; without the key the numbers stay and the note `DATA_GAP` names the
periods, for each part of a `union` and each table made of a log too. Yearly files that follow one another, and regular snapshot dates, are no gap
([why](design/no-data.md)).

### Versions of a record

A budget published twice, a statement restated, forecasts of one month made in different months: say what tells the
versions apart and what one record is, and they are never added up.

```yaml
facts:
  budget:
    date: month
    versions: {version: published, per: [month, account]}
```

`spend` reads the last version of each record (one not published again keeps its last value), `spend@version(first)` and
`spend@version(previous)` another; a filter on a dimension over `published` picks among the versions it keeps, `by` of
it shows each, and `spend - spend@total(published)` there is each against the last value of the same months. `lines` names
what tells the rows of one version of a record apart; without it a record with more than one row is said by every answer
(`VERSION_ROWS`) and by `check`. The note `VERSIONS` says which was read ([why](design/versions.md)).

### Totals stored beside their parts

A published table often holds totals among its rows, "All Grades" beside each grade. A measure never adds them to the
rows they are totals of:

```yaml
facts:
  scores: {table: scores, date: year, stored_totals: {grade: All Grades}}
  lines:  {table: lines, date: day, needs_one: measure_name}
```

By `grade` it reads the grades, without it the published total (the only right one for a distinct count or an average;
`default: parts` adds the parts up where totals are not always there). `needs_one` refuses a request that would add up
rows of different kinds. When the model says nothing, the data profile finds a value named as a total, and the answer that
counts it twice has the note `TOTALS_LIKELY` ([why](design/stored-totals.md)).

## Calendars

A model's `calendar` says where its weeks start and adds a fiscal year and a retail calendar of whole weeks:

```yaml
calendar:
  week_start: sunday                  # `week` from Sunday (Monday when absent)
  fiscal_year_start: february         # fiscal_quarter (Feb-Apr, May-Jul, ...) and fiscal_year
  retail: {weeks: 4-5-4, year_end: january}   # the NRF's: retail_week, retail_month, retail_quarter, retail_year
```

Their names are keys of `by` (with `cohort_` and `stage_`: `cohort_fiscal_quarter`, `stage_retail_month`), units of a
relative `period` and of `@shift(n, unit)`, `@last(n, unit)` and `@to_date(unit)`, and `fill` writes a row for each of
their periods. A key's value is the first day of its period, as `month`'s: the retail month of 10 April 2026 is
2026-04-05. The answer names it too: `2026-02-01 FY2027-Q1`, `2026-05-10 2026 P04 W2` (`year_named: start` names the fiscal year
from February 2026 FY2026; the NRF's names are the default of a retail one), and a filter takes the name. A fiscal quarter or year is shifted by 3 or 12 months; a retail week by 7 days; a retail year by
position, the same day of the retail year before (364 or 371 days back, its last day when that year is shorter): this
week against the same week last year. A shift or a rolling window by retail months and quarters (4 or 5 weeks, 13 or
14) is refused. A unit of a calendar the model has not (`fiscal_quarter` without `fiscal_year_start`) is refused with
the key that adds it ([why](design/calendars.md)).

### Parts of a date

`day_of_week`, `day_of_month`, `month_of_year` and `hour_of_day` are keys of every dated fact, with nothing to write
in the model (Looker's timeframes, Tableau's date parts): orders by weekday, events by hour of the day, weekends only.

```python
engine.show({"measures": ["orders", "carts"], "by": ["day_of_week"], "filters": {"hour_of_day": {"between": [9, 17]}},
             "period": "last 3 months", "as_of": "2026-04-30"})
```

Each is a whole number: `day_of_week` 1 Monday .. 7 Sunday (ISO 8601, whatever `week_start` says), `day_of_month`
1 .. 31, `month_of_year` 1 .. 12, `hour_of_day` 0 .. 23. They read the date `month` reads: the row's date (or the
measure's `date`), moved by a shift (yesterday's revenue lands in today's weekday), the cohort date under a life
window (`arpu@D7` by the weekday customers came on); the hour reads the row's `time` (a date alone is hour 0), all in
the model's zone or the request's. In `filters` they take whole numbers of their range (`{"day_of_week": [6, 7]}`;
a 0 for Sunday is refused, not answered empty), and `@ignore(day_of_week)` lifts such a filter. With `period`, `fill`
writes a row for every value the days of the period up to `as_of` have, and only the combinations a day makes with the
calendar keys next to it (by `month` and `day_of_month`, no 30 February). A state (`subscribers`) by a part, and the
hour of a cohort or of an end, are refused: a state is read on days, a cohort starts on a day
([why](design/date-parts.md)).

**By hour, by minute.** `hour` and `minute` are calendar keys too, on every dated fact:

```python
engine.show({"measures": ["orders", "carts"], "by": ["hour"], "period": ["2026-03-01", "2026-03-02"], "as_of": "2026-05-01"})
```

The value is the start of the hour, a timestamp on the clock of the model's zone (or the request's): the row's day at
the hour of the fact's `time`, so the hours of a day add up to the day. Hours without rows are filled with 0, up to
now when `as_of` is today; the hour the clocks skip in spring is no row, the one that comes twice in autumn is one row
and the answer says so. A fact whose date column holds dates alone lies at 00:00, which the answer says as well. What is
read on days (a balance, `@D7`, `@last(7, day)`, a forecast) is refused by an hour, with the reason
([why](design/hours.md)).

**Points for a chart.** Five days by the minute are 7 200 rows, more than a plot 800 pixels wide can show. `chart` keeps
the rows the picture needs:

```python
engine.show({"measures": ["carts"], "by": ["minute"], "period": ["2026-03-02", "2026-03-06"], "as_of": "2026-05-01",
             "chart": {"width": 800}})
```

For each line and each pixel column the first, the last, the smallest and the largest row stay (M4, Jugel et al. 2014):
the line is drawn with the same pixels from at most 3 200 rows (around an empty value inside a pixel column a few may be
missing). Nothing is averaged: every row kept is a row of the answer. The column `chart_rows` and a note say how many rows
stood behind the points, so nobody adds them up; an answer that is already small comes back whole; `limit` with it is
refused ([why](design/sketches.md)).

### The date a measure follows

A fact can have other dates than its `date`, and a measure can be counted by one of them: refunds in the month they
happen, not in the month of the order (DAX's inactive relationship that `USERELATIONSHIP` turns on, MetricFlow's
`agg_time_dimension`):

```yaml
facts:
  orders: {table: orders, date: order_date, dates: {refunded: refunded_on}, entity: customer_id}
measures:
  refunds: {fact: orders, date: refunded, agg: count, where: refunded_on IS NOT NULL}
```

`period`, the calendar keys, windows, shifts, days of life and the spine of `fill` read `refunded_on` for `refunds`
and `order_date` for every other measure of `orders`, in the same request and the same statement.

`date`, `dates` and `time` of a fact take SQL over its columns too (`date: coalesce(resolved_at, updated_at)`), so no
column has to be computed upstream.

## Time zones

Columns of instants (TIMESTAMP WITH TIME ZONE, ClickHouse's DateTime64 with a zone) are listed in their table's
`zoned`, and the model says whose clock its days follow:

```yaml
timezone: Europe/Berlin               # an IANA name; UTC when absent
tables:
  events: {zoned: [event_time]}
```

Everything that reads `event_time` reads its wall-clock time in Berlin: the day of a row, `period` and `as_of`, life
windows, hours and axes, weeks, a state's days, funnels, the watermark, and the model's SQL over it (`hour(event_time)`).
An event at 23:30 UTC on 31 January is on 1 February, on every database and whatever the session's zone; the months
of a year add up to the year. Today (for a request without `as_of`) is the day in that zone. A request can read
another zone, `"timezone": "America/New_York"`: its days, hours and today are New York's (a rollup, built in the
model's zone, then does not answer it). The period is cut on the column itself, by the instants the days start at,
so an index or a partition on `event_time` is used. Days stay those of the clock, durations are elapsed time: across
the night the clocks go forward, a buy 50 minutes after a view is within a funnel's hour, and the hours of an axis
count the hours that passed (as PostgreSQL subtracts `timestamptz` values and Amplitude counts its windows). Columns not
listed (DATE, TIMESTAMP) are read as they are; met with an instant in a duration, as the time of the zone. SQL Server knows only the zones of Windows: a zone it cannot convert as the
IANA zone does (Australia/Sydney) is refused there ([semantics](../SEMANTICS.md#15-time-zones)).

A column can be on a clock of its own, read off the row or a table it joins: a flight leaves by the time of its origin
and lands by that of its destination.

```yaml
tables:
  airports: {key: code}
  dest_airport: {table: airports, key: code}
  flights: {zone: {dep_at: "{origin_zone}", arr_at: "{dest_zone}"}}     # the wall clocks of the two places
facts:
  flights: {table: flights, date: dep_at, joins: {airports: origin, dest_airport: dest}}
dimensions:
  origin_zone: {table: airports, expr: tz}
  dest_zone: {table: dest_airport, expr: tz}
```

Days, hours, `period` and `as_of` are those of each row's place. Between moments whose zone the engine knows (`zoned`,
`zone`, a value of `previous`, `next` or `pairs`), `date_diff` in hours or finer, subtraction and comparison count the time
that passed (23:10 in Los Angeles to 07:25 in New York in the night the clocks go forward is 4 h 15 min); what is read by
the clocks is named by `BY_CLOCKS` ([why](design/row-zones.md)).
