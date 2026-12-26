# Design: a second time axis, a period cut at a date, shifted windows over cohorts

The rules are in SEMANTICS.md (section 4 for the cut and the shift, section 3 for the axis); the keys
in docs/reference.md (`entity.axes`, `axis`, `before(date)`, `after(date)`).

## 1. A second time axis per entity

OULAD wants clicks by course week from week -3 (the course starts after the first clicks); a hospital wants lab tests by hour of a hospital stay. Both count time from a date of the entity that is not its anchor, and both need values
before that date. Decided: steps of life stay non-negative and count from the anchor; a
second time is a separate axis.

### How others do it

| tool | what it has | what we took |
|---|---|---|
| Looker `dimension_group: type: duration` (`sql_start`, `sql_end`, `intervals: [day, hour, week, ...]`) | one dimension per interval, named `<group>_<interval>`; "the duration values are floored to the nearest integer", so they may be negative | a group of keys named `<axis>_<unit>`, floored, negative before the date |
| Tableau `DATEDIFF(date_part, date1, date2)`, DAX `DATEDIFF` | "the number of interval boundaries between two dates" (a week crossed on Sunday counts 1 after one day) | not taken for weeks and hours: a boundary count depends on the start of the week and on the time of day the axis starts |
| Amplitude retention ("days since first use"), derived property "days since registration" | days since a user's own date, an X axis of a chart | the day as a calendar-date difference, like the day of life |
| MetricFlow, Cube | no axis of the entity: a dimension written by hand (`datediff(...)`) on each fact | the trap to avoid: the formula is copied into every fact and the units differ |

### Decisions

1. A model key: `entity.axes: {<name>: {since: <column of the entity table>, units: [hour, day, week]}}`, or the short
   form `<name>: <column or anchor name>` (units day and week). Its keys `<name>_<unit>` go in `by` like calendar keys,
   on every fact that has the entity.
2. `day` is the difference of calendar dates (the time of day dropped, as for the day of life); `week` is
   `floor(day / 7)` (week -1 is days -7..-1, never truncated to 0); `hour` is `floor(seconds / 3600)` between the
   moment of `since` and the row's `time` (else its `date`). All may be negative. Times are wall clocks, as DuckDB's
   TIMESTAMP: ClickHouse reads both sides in UTC (a date at its midnight there), else a date would be cast at the
   midnight of the server's time zone and every hour of a fact dated by days would be off.
3. A shift moves the period a row is counted in, not its place on the axis: the key reads the row's own date.
4. A row whose entity has no `since` is in the NULL row of the key. A fact without the entity, a funnel: NO_LINK.
5. A state by an axis key: built, below. A state under `@total` or `@by` that drops the axis key is not
   broken down by it and is answered (DAX's `CALCULATE([m], ALL(...))` never reads the column it removes).

### Built: filters, the spine, `read: ended` by hours

| question | others | decided |
|---|---|---|
| a filter on an axis key | Looker filters a duration dimension like any number (`[-3, 0]` as `-3 to 0`); Tableau a range of a measure-like field | a key in `filters` as any dimension: a list is the values in it (the grammar of `filters`), a range is `{between: [-3, 0]}`; whole numbers only (`starts_with`, `every` refused); applied on every fact of the entity, by the key `by` reads (a shifted row by its own date); a fact without the entity, a funnel: empty with `NO_LINK`; `@ignore(course_week)` lifts it; a state under it is refused (a state by an axis key is not built) |
| the spine | Tableau's "show missing values" fills between the smallest and the largest value found; Looker fills dates only; MetricFlow and Cube fill time dimensions of the calendar, not durations | for each combination of the other keys, every value between the smallest and the largest found with it (two axes, or an axis by an entity's attribute, do not multiply into empty ranges); with a filter bounded on both sides, every value it lets through, for every combination of the other keys found; more than 10 000 values: only those found, with a note; `"fill": false` turns it off. Not next to another key of
the row's time (a calendar key of its date, a step of life, another axis key): an entity's day fixes its value there, and the values between other entities' on a day
are no series (a fiscal quarter's windows by day and hour since sign-up made hundreds of thousands of empty rows). Not from `period` and `since`: for old entities and hours that range is millions of rows, nearly all empty (a question below) |
| labels (`week -3`) | Looker shows the number; the unit is in the dimension's name | not built: the key's value is its own label, the column name (`course_week`) gives the unit, and a text would sort wrongly and could not be filtered by range |
| `read: ended` by hours | — | the moment the row ends: its `to`, the midnight after its `last_day`, the next row's start (`until_next`), the midnight after the day of its `latest_end` when that is earlier, and never before the row's start; the hour is counted from the axis's moment as for any row |

Open: whether the spine of an axis key should instead come from `period` and the entities' `since` (every
week of the course from its start to `as_of`, also for weeks before the first click and after the last).

### Built: a state by an axis key

The balance on each day of a course, the subscribers in each week since the sign-up: `by: [account_week]` with a
state (`read: closing`, `opening`, `touching`, `each_day`, `average`). It follows a state by a step of life
(`docs/design/states-in-context.md`), which reads each entity's own days of each step of its life, as Mixpanel's and
Amplitude's retention read each user's own day N. No tool has a state by a duration dimension: Looker's duration
dimension group is a column of each row, and a semi-additive measure there (or DAX's `CLOSINGBALANCEMONTH`) is read on
the calendar. What we took from them is DAX's rule for a set of dates: a semi-additive measure over the dates kept is
read on the last of them (`LASTDATE`), never added up over them.

| question | decided | as a step of life? |
|---|---|---|
| the days a row of the axis reads | step k of an entity is the days S + n·k .. S + n·k + n − 1, S the day of its `since` (the time of day dropped, as the key does), n 1 for `_day`, 7 for `_week`: `closing` at the end of the step's last day, `opening` at the end of the day before its first, `touching`, `each_day`, `average` over its days; the row is dated by the last day read, so the key reads the step | the same, from the anchor: day n of life is anchor + n − 1 |
| a value before `since` | read as any other: week −2 is the two weeks before the sign-up (an axis goes below 0, as its events) | no step before the anchor |
| `as_of` | a step is counted for an entity once it has lived the whole of it by as_of (the fact's last day of data, when before): week 3 of a customer who signed up ten days ago is not read for that customer, while older customers are counted in week 3 | the same rule per cell: a cell is there once its whole cohort has lived it; an axis has no cohort, so it is per entity |
| `period` | cuts the days read, as it cuts a month of the calendar (DAX: the last date of the dates kept): a week that runs over the end of `period` is read on the last day of `period`, its eve at its first day in `period` | `period` picks the cohorts (anchors), not the days read: a life is counted from the anchor, an axis's rows by their own dates (as its events are) |
| the data start | a state before the fact's first day of data is not known: a step's days are read from the data start on, and `opening` reads the eve of a step only when that day is known (as the calendar's first piece) | not done |
| an entity without `since` | in the empty row of the key, read on the days the request reads without the key (`closing`: the end of `period` or as_of), as its events are in the empty row by their own dates | an entity without an anchor is in no cohort |
| a filter on an axis key | answered when the state is broken down by a key of the same axis whose step lies in one value of the filtered key (a filter on the key itself, a week over days): it keeps whole steps, by the day the row is dated by. Refused without such a key in `by` (each entity would be read on several days and a state is never added up over days), on a finer key (a week has seven days) and on another axis | — |
| `fill` | as for events: every value between the smallest and the largest found, and those a filter bounds on both sides; a count where no entity's step is read is 0, as a count over no rows | the spine of steps fills only cells their cohort has lived |
| `@total`, `@by` | a state that drops the axis key is read as without it, next to the state by the key that makes the rows | the same |
| a cohort key | the day read decides: before the entity's anchor it belongs to no cohort, and of a step's days only those from the anchor on are the cohort's (`touching`, `each_day`, `average`), as a state by a cohort key reads them | a step of life starts at the anchor |
| a trim, a ranking by the state | the entities in each row (a step of the axis) are ranked by their state on their own days of the step | a step of life is left out of the ranking |

Now `survival` and `projected` go along an axis key that counts from the anchor in use
(`docs/design/survival.md`, "Along a second time axis"): there, and only there, `fill` adds the steps every cohort has lived.

Not built, refused with the reason: by hours of an axis (a state is read at the end of a day or at
its time of day `at`, not of each hour), by two keys of axes, with a step of life or a life window, with a calendar key
(a week since the sign-up lies in two months: a cohort key goes with it), with a shift, in a window over dates. A state
by an axis key in a shape not built that only ranks the entities of a trim keeps the reading of the calendar.

The SQL: each row of the fact meets the steps it may be read in (from the step of its first day read to the one after
its last, numbers from `__n`), with the first and last day read of each, as columns of a subquery over the fact's
rows; the rest of `state_cte` reads them as it reads pieces of the calendar or days of life. The note `STATE_AXIS` says
how the steps are read. SQL of requests without a state by an axis key does not change (`tests/sqldump.py`).

## 2. A period split at a date in one request

A report compares sales in the 30 days before a date with the 30 days from it, per warehouse and item, in one query.
Two measures in one request need two periods.

| tool | what it has | what we took |
|---|---|---|
| Looker filters `before` / `after` | "before is not inclusive ... after is inclusive" | `@before(d)` keeps the days before `d`, `@after(d)` keeps `d` and later |
| DAX `CALCULATE([m], 'Date'[Date] < d)` | a filter on the date table inside one measure | a modifier of one measure, inside the request's period |
| MetricFlow `filter: "{{ TimeDimension('metric_time') }} < '...'"` on a metric | the same, as a metric filter | the same |

Decisions: a cut narrows what `period` keeps, and cuts what `period` cuts: the cohort days of a life window, the moved
dates of a shift, the rows a trim ranks. `after(a)@before(b)` keeps `a .. b-1`; an empty cut is refused. A cut is
refused on a funnel step, a state and in a rollup (not built yet).

## 3. A window with a life window or a trim, shifted

`buyers@D30@last(7, day)@shift(-1, month)` was refused. A shift moves rows (their dates and their anchor); a window
over dates reads the rows of its days. Built with the rules a shift already had:

- By days or weeks the moved rows are read as they are: a shift by -7 days is the same window seven days earlier.
- By months the window reads the rows' own dates (over a life window, their own cohort dates), up to the day the
  shift reads, as a window over a plain measure does: March's row of a one-month window a month back holds the
  February cohorts, not the rows moved into March. The cohorts old enough are counted on the moved
  dates, as for any shifted measure; days of life on the rows' own (23 Dec 2026: 30 and 31 January both move to 28 February, and were one day of life there).
- A trim in such a window ranks on the same rows it counts.

This is what DAX does with `CALCULATE([windowed], DATEADD('Date'[Date], -1, MONTH))` when `[windowed]` is itself a
`DATESINPERIOD` window: the shift sets the dates, the window ends on the last of them and reads the rows' own dates;
the measure is not rewritten.

## 4. Elapsed time across a change of the clocks

Before, a model with `zoned` columns read every instant as its wall
clock in the zone, durations too: in Berlin on 29 March a buy 50 minutes after a view was 1 h 50 min later by the
clock and missed a funnel's hour; on 25 October an event an hour after another was at the same hour of the axis.

| tool | a duration between two times |
|---|---|
| Amplitude | the conversion window is elapsed time: "one day (in UTC)"; the project's zone sets the days of a chart only |
| Mixpanel | events are stored in UTC; the project's zone changes only how results are shown: windows are elapsed time |
| PostgreSQL | `timestamptz - timestamptz` and `+ interval '24 hours'` count elapsed time; `+ interval '1 day'` keeps the local time of day; `timestamp - timestamp` (no zone) is the wall-clock difference; a `timestamp` met with a `timestamptz` is read in the session's zone |
| Looker `type: duration` | the database's difference of the two values, after the query's time zone conversion |

Decisions (prior art, no key: no model needs the wall clock for a duration):

1. A duration counts elapsed time when one of its two ends is an instant (a column the table lists in `zoned`,
   named alone): the axis's hours (`account_hour`, the hour a row ends by `read: ended`), a funnel's `within` and its
   times to convert. As PostgreSQL's `timestamptz` subtraction, Amplitude's and Mixpanel's windows.
2. Its other end, a wall-clock time (a column without a zone, SQL over columns, the midnight of a day), is the time
   of the zone the request reads (the model's `timezone`, or the request's), as PostgreSQL reads a `timestamp` in the
   session's zone. A time the clocks repeat is the later one, a time they skip is read with the offset before the
   change: PostgreSQL's rule ("as if it were standard time", Appendix B.2) and DuckDB's (ICU).
3. Two wall-clock times: the difference of the clocks, as PostgreSQL's `timestamp - timestamp` (the SQL of a model
   without `zoned` columns does not change).
4. The hours of an axis on a fact's rows are elapsed when one of the moments they are counted between is an instant
   (the row's time, its end, the axis's `since`), so that its start and end are on one clock. Each axis on its own:
   before, one axis's instant `since` made every axis of the request elapsed, and `wall_hour` changed when
   `account_hour` was added to `by`.
5. Days stay local: the day of a row, of life, of an axis, a week and a month, a funnel's start in the period, `as_of`;
   a funnel's window is over when its end, in local time, is before the midnight after `as_of`.
6. `within: 1 day` is 24 hours of elapsed time, as Amplitude's day (PostgreSQL's `interval '1 day'` would keep the
   time of day). The prior art does not settle it.

The SQL: an instant is read as its wall clock in UTC (`local_time(x, 'UTC')`, the conversion each database already
has), a wall-clock time is moved to UTC by `Dialect.utc_clock` (DuckDB and PostgreSQL `timezone('UTC',
timezone(zone, x))`, ClickHouse through the text of the time in the zone, SQL Server `AT TIME ZONE` twice, by the
Windows zone), and `seconds` is the difference of two such clocks. Oracle's `FROM_TZ` of a wall clock refuses a time
the clocks skip (ORA-01878: a request whose `as_of` is the eve of a change at midnight, Cairo or Santiago, would fail)
and Java's rule, which Trino's `with_timezone` follows, takes the earlier of a repeated time: on both the clock is
moved by the zone's offsets a day after and a day before it, read by conversions from UTC only, which never fail
(`dialect_zones.py`): the time less the offset after when that instant shows the time in the zone, else less the
offset before. In DuckDB's SQL it gives DuckDB's own conversion at every quarter of an hour of two years in seven zones
(tests/test_zones.py). How ClickHouse's `toDateTime64(text, zone)` and SQL Server's `AT TIME ZONE` read a skipped or
repeated time is to be checked in the final run of the databases. A fact's
CTE holds `__time` and `__tend` in UTC when the row's time or end is an instant (else on the wall clock, moved to UTC
where an axis's `since` is one), and `"__ax_at_<axis>"` beside `"__ax_<axis>"` (whose day the axis's days read).
A funnel's `__t` is the clock in UTC; the reach of its rows past the period is a day longer.

*Where this page names a hospital without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*
