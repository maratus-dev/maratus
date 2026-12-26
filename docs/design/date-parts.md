# Design: parts of a date as keys

The
rules are in SEMANTICS.md, section 5 (the key, the filter, the fill) and section 8 (what is refused); the keys in
docs/reference.md (a request's `by` and `filters`); tests in `tests/test_date_parts.py`, `tests/test_zones.py` and the
differential test. The hour of one day, a point in time and not a part of the date, is the key `hour`: docs/design/hours.md.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| Looker, `dimension_group` of `type: time` | timeframes listed per dimension group: `hour_of_day` (0-23), `day_of_week` (a name), `day_of_week_index` (0 = Monday, following `week_start_day`), `day_of_month`, `month_num`, `month_name`; `allow_fill` fills the missing values of a date dimension | the names `hour_of_day`, `day_of_week`, `day_of_month`; parts as keys of the date, not columns of a table; a part is not filled beyond what the days of the period have |
| Tableau, `DATEPART` and the date parts of a pill | discrete date parts (weekday, day, month, hour) of any date field; `DATEPART('weekday', d, [start_of_week])` counts from the start of the week | parts as keys of any date; the hour of a date alone is 0 |
| MetricFlow (`metric_time__extract_dow`, `date_part`) | parts of the time dimension in a query; the docs state that `dayofweek` gives the ISO values 1 (Monday) .. 7 (Sunday) whatever the warehouse's session says | ISO numbering, fixed |
| Malloy, `day_of_week(t)` | 1 .. 7, 1 = Sunday | not taken (two tools, two numberings: ISO is the one a standard names) |
| DAX, `WEEKDAY(d, return_type)` | 1 = Sunday by default, `return_type` 2 gives 1 = Monday; a Date table's columns otherwise | parts read the date a calendar key reads, as a Date table's columns read the date its relationship gives (USERELATIONSHIP, DATEADD move it) |

## Decisions

1. Four keys, of every dated fact, with nothing in the model: `hour_of_day` (0 .. 23), `day_of_week` (1 Monday ..
   7 Sunday), `day_of_month` (1 .. 31), `month_of_year` (1 .. 12). Whole numbers: they sort as the cycle goes and
   compare in `filters` and `having`; a name (Monday) is a label of a client. `week_of_year` and `quarter_of_year` are
   not built: no model asked, and the week of a year is itself ambiguous (ISO's or the calendar's).
2. `day_of_week` is ISO 8601, fixed: it does not follow `calendar.week_start` (as MetricFlow; Looker's
   index follows `week_start_day` and starts at 0, Tableau's follows `start_of_week`). A number that changes with a key
   of the model would make a saved request mean another weekday after the model changes; `week` still starts where the
   calendar says.
3. A part reads the date a calendar key of the instance reads, no other: the row's date, or the measure's own `date`
   (`refunds` by the weekday of the refund); moved by a shift (`revenue@shift(-1, day)` by weekday: yesterday's revenue
   in today's weekday, as `month` reads a shifted row); over a life window the cohort date (`arpu@D7` by the weekday
   the customers came on, as `month` reads there). `hour_of_day` reads the row's moment (`time`, else `date`; a date
   alone is hour 0, as an axis in hours reads it; so is, now, a row with a date and an empty `time`,
   which was in an empty hour until then). Every part reads the model's zone, or the request's.
4. Written with the dialect's own date arithmetic: `day_of_week` from the days since a Monday (2001-01-01) modulo 7,
   `day_of_month` from the days since the start of the month, the hour from the seconds since the midnight of the
   moment's day. No function whose numbering a session changes: SQL Server's `DATEPART(weekday)` follows `DATEFIRST`,
   Oracle's `TO_CHAR(d, 'D')` the territory; and no `EXTRACT(HOUR)` of a DATE, which PostgreSQL, Oracle, Trino and SQL
   Server refuse. The remainder is taken twice (`(x % 7 + 7) % 7`): a database may give a negative one for a day
   before the Monday.
5. Filters: whole numbers within the range (`{"day_of_week": [6, 7]}`, `between`, `gt`, `lt`, `not`, `empty`), applied
   per instance on the same value as the key (a shifted row by the day it lands on). A value outside the range is
   refused, not answered empty: a Sunday written 0 (Looker's index of a Monday, Snowflake's legacy numbering) would keep
   nothing and look like no sales. `starts_with` and `every` have no meaning on a number of one date. `@ignore(part)`
   lifts it, as for a dimension.
6. Fill: with `period`, the values the days of `period` up to `as_of` have (every hour of each for `hour_of_day`), and
   next to the calendar keys of the same date only the combinations a day makes: by `month` and `day_of_month`, no 30
   February; by `week` and `day_of_week`, seven rows per week, fewer at the ends of the period. Not past `as_of`: a
   weekday not lived yet is no row with 0 (a row with rows of a measure keeps them, as every key's). A filter on a part
   cuts the days `fill` adds for the calendar keys of the date: by `day`, weekends only, no Monday with 0. Without
   `period`, only the values found (as a dimension).
7. Refused, with the reason: a state (`read: closing`, `opening`, `touching`, `each_day` ...) by a part or under a filter on one: a
   state is read on days of a period (its last day), and the Mondays of a quarter are no period with a last day;
   `hour_of_day` of a life window (a cohort starts on a day, which has no hour) and of `read: ended` (an end is read on
   its day). Such a measure under `@total` that drops the part is answered, as for an axis key. A model dimension named
   like a part is refused at load (it would shadow the key). A trim ranked by a state is not refused: the state is
   ranked on the day it is read, labelled by that day's parts, hour 0 for `hour_of_day` (the statement
   read the time of the state's rows, which carry none).
8. `min_group` does not merge a part (it merges dimensions and stages, not keys of time). Rollups: `hour_of_day` reads
   the rows (a rollup holds days); the other parts are read from a rollup of days, `month_of_year` from a monthly one
   too.

## Calendar keys in filters

`filters: {month: ["2026-01", "2026-03"]}` keeps two months that are no range, which `period` cannot say. It is the
filter of a part with another function of the date (the start of the period): the same date is read (shift, cohort),
`@ignore` lifts it, `fill` adds only what passes, a state is refused. As MetricFlow filters on a time grain
(`Dimension('metric_time').grain('month')`), LookML on a timeframe field and DAX on a column of the date table. A value
is the period's first day or its short form; a relative period only of the same unit and only in a list (`in`, `not`):
"this month" counts to `as_of`, and no row after `as_of` is read anyway. Not built: a state cut by it (which days a
state is read on is `period`'s to say); `or` and `and` over calendar keys.

## In a model's own SQL

A model's SQL is DuckDB's on every database, and a part of a date can be written there in any of DuckDB's ways. sqlglot translates some of them,
some it passes on, and some it passes on to a function of the same name that counts otherwise. So every way of writing a part is brought to one
(`dialect_parts.py`), and each database has one table, unit to SQL, written by hand from its documentation (`dialect_parts_tables.py`). A unit that
follows from others (a decade from the year, milliseconds from microseconds) is written once, in DuckDB's SQL. A unit with neither is refused when
the request is compiled (`CONFLICT`); no name goes to a database that has it not. `tests/test_model_parts.py` compares each with DuckDB.

What gave another number without an error before (found on Trino and in DuckDB, or in a database's documentation; the tests have run on all seven
databases since 25 Dec 2026):

| written | database | gave |
|---|---|---|
| `extract(week FROM x)`, `date_trunc('week', x)` | SQL Server | the week of the session's `DATEFIRST` (Sunday in English) |
| `date_diff('week', a, b)` | SQL Server, ClickHouse; PostgreSQL | the Sundays or Mondays between; the weeks rounded (27 days: 4). DuckDB 2.0 counts whole weeks of days |
| `epoch(x)` | Trino | the instant of the session's zone, off by its offset |
| `CAST(x AS TIMESTAMP)` | Trino | a time rounded to the millisecond |
| `extract(second FROM x)`, `date_part('millisecond', x)` | PostgreSQL | the fraction with it |
| `date_trunc('century', x)`, `'millennium'` | PostgreSQL | 2001, where DuckDB starts them at 2000 |
| `last_day(x)` of a time | Oracle | the last day with the time of day |
| `last_day(x)` before 1970 | ClickHouse | 1970-01-31 |
| `epoch_ms(n)` | Oracle | seconds for milliseconds |
| `dayname(x)`, `monthname(x)` | SQL Server, Trino | the name in the session's language |

Decisions. `epoch_ms(x)` is two functions in DuckDB, the time of a number and the number of a time; the engine does not know the type of a column,
so it asks for a cast. `date_sub` by months and longer is the months begun, one fewer where the last has not passed,
counted from the earlier end, whose day a shorter month cuts (31 January to 29 February is a month), as DuckDB counts. Two instants (`TIMESTAMPTZ`) a day apart are subtracted
by what passed, as in PostgreSQL (row-zones.md), where DuckDB counts by the calendar of its session.

## Not built

- A part of the cohort date as its own key (`cohort_day_of_week` next to `day_of_week` of the row): with a life window
  the part already reads the cohort date; a model that needs both asks first.
- Parts of an entity's axis or of a funnel step's time: an axis has its own keys; a funnel's rows are read on the date
  of its first step, as a calendar key reads them.
- Names (Monday, January) as values: a client labels the numbers.

## On the other databases

The SQL is the dialect's `days`, `trunc` and `seconds` with an integer cast, the same methods the calendar keys and the
axes use, so the risks are theirs: ClickHouse's `%` keeps the sign (handled by the second remainder); the hour of a
DATE in ClickHouse goes through `toDateTime64` in UTC; SQL Server's `DATEDIFF` counts boundaries, which for days is the
difference of the dates. Compiled on the seven dialects; the drawn requests have run on each since 25 Dec 2026.
