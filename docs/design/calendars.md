# Design: calendars and the date a measure follows

The keys are in docs/reference.md (`calendar`, `retail calendar`, a fact's `dates`, a base
measure's `date`); the rules in SEMANTICS.md, sections 2-5.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| Looker | `week_start_day` on the model; `fiscal_month_offset` adds `fiscal_quarter`, `fiscal_year`, `fiscal_month_num` to every date dimension group | `calendar.week_start`; `fiscal_year_start` (the month, rather than an offset from January) and the keys `fiscal_quarter`, `fiscal_year` |
| Tableau | a fiscal year start per date field; ISO-8601 week-based years as an option | the fiscal year per model, not per field: one calendar for every fact |
| Snowflake | `WEEK_START` per session | a week start per model: the session's would make one request give two answers |
| DAX, Power BI (calendar-based time intelligence, 2025) | calendars of a date table: Gregorian, fiscal, 4-4-5 / 4-5-4 / 5-4-4, week-based; `DATEADD` by a period of the calendar moves to the same position in the other period, `PARALLELPERIOD` and `SAMEPERIODLASTYEAR` too; SQLBI's week-based calendar takes `FirstDayOfWeek`, `WeeklyType` (Last / Nearest), `QuarterWeekType` (445 / 454 / 544) and the fiscal year's first month | the retail calendar's four keys (`week_start`, `year_ends: last / nearest`, `weeks`, `year_end`); a shift by a retail year is by position (the same day of the retail year n years away) |
| NRF retail calendar | 4-5-4; the year ends on the Saturday nearest 31 January; the 53rd week, when there is one, goes into January | the defaults of `retail` |
| MetricFlow (dbt) | the time spine table carries custom granularities (`fiscal_quarter`, `retail_month`) as columns; `agg_time_dimension` per measure says which date column of the semantic model a measure is aggregated by | calendar keys as values of the first day of the period; the measure's `date` |
| Cube | custom granularities (`interval` + `offset` or `origin`) on a time dimension; a measure aggregated by another date means another time dimension and a join | the date chosen by the measure, not by the request |
| DAX `USERELATIONSHIP` | one active and several inactive relationships between a fact and the date table; a measure turns an inactive one on | `dates:` on the fact (the inactive ones), `date:` on the measure (the one it turns on) |

## Decisions

1. **The calendar is the model's.** One calendar (`calendar:`) for every fact: a week cannot start on Monday for one
   measure of a request and on Sunday for another (Snowflake's session parameter answers one request two ways).
   `week_start` moves `week` everywhere: its key, its spine, `last(n, week)`, `to_date(week)`, relative periods.
2. **A calendar key's value is the first day of its period**, as `month` is: `fiscal_quarter` 2026-02-01,
   `retail_month` 2026-04-05: the date sorts and joins. Its label (`FY2027-Q1`, `2026 P04 W2`) travels beside it, made once the
   rows are read (key_labels.py), so the SQL is the same. Tools differ in the year's name: Looker names a fiscal year by the calendar year it
   starts in, Power BI's samples and dbt's fiscal calendar by the one it ends in, the NRF its retail year by the start. One key, `year_named`; absent, the
   end for a fiscal year and the NRF's for a retail one.
3. **Fiscal periods are months.** A fiscal quarter is three months from the fiscal year's first month; a shift by a
   fiscal quarter or year is a shift by 3 or 12 months (a month end stays a month end), as Looker and Tableau.
4. **Retail periods are weeks.** A retail year has 52 or 53 whole weeks and ends with the week that ends nearest (or
   last on or before) the last day of `year_end`; four quarters of 13 weeks; each quarter's months have `weeks` weeks;
   the 53rd week is in the last month (the NRF's rule). A retail week is shifted by 7 days. A retail year is shifted by
   position: the same day of the retail year n years away, that year's last day where it is shorter (DAX's
   calendar-based `DATEADD`; the 53rd week has no counterpart in a 52-week year, so it reads the last day).
5. **Shifts and `last(n, unit)` by retail months and quarters are refused** (`CONFLICT`): their lengths differ (4 or 5
   weeks, 13 or 14), so a position-based shift written in SQL takes the year, the quarter and the month of the date
   apart and together again, several kilobytes per date. A retail year shift is enough for the common question (this
   week against the same week last year); `to_date(retail_month)`, keys, `period` and the spine work in every unit.
6. **A unit of a calendar the model has not is refused** with the key that adds it (`fiscal_quarter: the model has no
   fiscal year (calendar: {fiscal_year_start: april})`): nothing is guessed.
7. **The date a measure follows is the measure's**, as MetricFlow's `agg_time_dimension` and DAX's `USERELATIONSHIP`
   inside a measure, not a modifier of the request: the other date is part of what the measure means (refunds are
   counted when they happen). A fact lists its other dates (`dates: {refunded: refunded_on}`); a base measure names
   one (`date: refunded`), and then `period`, the calendar keys, windows, shifts, days of life and the spine read it.
   Two measures of one fact on two dates in one request are two projections of the same rows in the one statement's
   UNION ALL, each dated by its own column. A modifier `@date(refunded)` per request is an open item: no model
   needed it yet.
8. **A row without the other date is in no period**, like a row of any fact without its date: a measure that follows
   it usually says so in its `where` (`refunded_on IS NOT NULL`).
9. **Not on a fact of intervals**: its rows hold from `from` to `to`; another date of such a row is a state's
   question, not a measure's.

## How the SQL does it

- `dialect.trunc(grain, x)` writes a calendar key from the date: a week from its first day is the Monday week of the
  date moved by the difference; a fiscal quarter is the calendar quarter of the date moved back by the fiscal year's
  offset in months, moved forward again; a retail year starts on the first day of the week that holds the 3rd day
  after (with `nearest`) the first day of the month after `year_end`, of the year whose such day comes on or before the
  4th day of the date's week (its last day with `last`; each written once in SQL, no lookup table); a retail month adds 7 days times the weeks
  before it in its quarter.
- The end of a period (a window's last day, the last day of a state's piece) is `period_last(start, grain)`: for a
  retail grain the day before the period that holds start + the longest such period (42, 98, 371 days), so no SQL is
  nested in a shift by a retail period.
- The expressions are long and deep (a state by retail month: 65 KB, some 50 parentheses deep, as the end of a
  retail month is the start of the month after its start); the days added to a date are folded into one step, and
  sqlglot gets a higher recursion limit while it translates the statement for PostgreSQL and ClickHouse.
- `dates.py` holds the same arithmetic in Python (the spine of `fill`, relative periods, the bounds a statement reads);
  a scratch check compared the two (every key, every period's last day, shifts by retail years) on every third day of
  1995-2034 for four calendars of different week starts, patterns, year ends and `last` / `nearest`: no difference. The reference evaluator
  (tests/reference/) writes the retail calendar a third way, year by year from the rule.
- A measure that follows another date reads a fact of the model's own making, `orders__refunded`: the same table,
  joins and entity, dated by the other column. It is no fact of the model (the catalog shows `orders` and the
  `date`), and a measure cannot name it.

## Not built

Shifts and windows by retail months and quarters; a calendar table of the model (MetricFlow's time spine with custom
columns, holidays, a 13-period calendar); `@date(name)` in a request.
