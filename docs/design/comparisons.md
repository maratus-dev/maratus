# Design: comparisons with a shifted measure, the whole previous period, the elapsed part of a period, each fact's last day of data

The rules are in SEMANTICS.md (section 3 for `@delta`, `@relative_change` and `shift(n, period)`, section 4 for
the moved rows up to as_of and the watermark); the keys in docs/reference.md (`watermark` of a model and of a fact).

## 1. The difference and the change against a shift

Month over month was a formula written by hand: `revenue - revenue@shift(-1, month)`, and the change
`(revenue - revenue@shift(-1, month)) / nullif(revenue@shift(-1, month), 0)`. An assistant writes the second one wrong
often enough (the order, the zero), and a model would need one formula per measure and per shift.

### How others do it

| tool | what it has | what we took |
|---|---|---|
| Looker `type: period_over_period` | `kind: previous` (the value of the earlier period), `difference` (current minus previous), `relative_change` ((current - previous) / previous); `period:` how far back | the two kinds next to the shift we already have; the change as a fraction, as Looker's |
| Rill comparisons | every measure gets Δ (the change in value) and Δ% (the percentage change) next to it when a comparison period is chosen; columns `_prev`, `_delta`, `_delta_perc` | the two words, one modifier each, on any measure of the request |
| Power BI quick measures | "Month-over-month change": `DIVIDE(current - previous, previous)`, the previous from `DATEADD` | blank where the previous value is 0 or blank, as `DIVIDE` |
| MetricFlow | a derived metric with an `offset_window` input, the expression written by hand | the trap to avoid: one metric per measure and per offset |
| Cube | a `time_shift` measure and a `number` measure over it, by hand | the same |

### Decisions

1. `m@…@delta(n, unit)` is `m@… - m@…@shift(n, unit)`, and `@relative_change` is that difference over
   `m@…@shift(n, unit)`: a fraction (0.25 is 25 % more), empty where the shifted value is 0 or empty (Power BI's
   `DIVIDE`), as `@share` is empty over 0. Both go down to base measures as any modifier does (`arpu@relative_change(-1, month)`
   is the change of the ratio, each side resolved as `arpu` is).
2. Like `@share(X)`, it names in its brackets what it compares with, so it may stand anywhere among the other modifiers, once, and
   they hold on both sides (`revenue@paid@relative_change(-1, month)` compares paid revenue with paid revenue). Without brackets it
   is refused (`revenue@paid@delta` would compare with what?). Before, the three words last and without
   brackets were second names of the same: what they meant hung on the modifier before them. The fraction was called `change` then, as the
   column of `engine.change_by` that is a difference; now it has Looker's word, `relative_change`.
3. A context that already has that shift (a formula shifted from outside) compares the measure with itself: always 0,
   with the note `COMPARE_SAME`, as `SHARE_ALWAYS_ONE`.
4. Both sides count the same days: the shifted side reads its moved rows up to as_of (section 3 below), so the current
   side reads its rows up to as_of too. Without it, a request as of a past day (the table already holds later rows)
   compared the whole of March with 1-20 February. Looker's `value_to_date` and Rill's comparison cut both ranges at
   the same point. The measure on its own (`revenue` next to `revenue@relative_change(-1, month)`) keeps the rule of
   section 2 of SEMANTICS: `as_of` cuts no row of it. (No longer so. A review showed the column
   next to it disagreeing: as of 10 February by month, `revenue` was the whole of February, so
   `revenue - revenue@shift(-1, month)` was not `revenue@delta(-1, month)`. Decided: `as_of` cuts
   every dated row of every fact, the rule of section 2 now; the special cut of this section and the note
   `SHIFT_TO_AS_OF` went with it, and `@delta` is the formula of its two columns again.)

## 2. The previous period of the same length: `@shift(n, period)`

"Revenue by channel this month and in the period before it" with a period chosen by the user: the shift depends on the
length of the period.

| tool | what it has |
|---|---|
| Rill | the comparison `rill-PP`, "Previous Period: compares against the immediately preceding period of same duration", next to `rill-PM` (the same time last month) and `rill-PY` |
| GoodData MAQL | `FOR PreviousPeriod(date attribute)`: the date filter moved back by its own length, counted in the attribute's unit; `FOR Previous(attribute, n)` moves by n units |
| DAX | `DATEADD(dates, -n, unit)` moves by a unit; the length of a selection is computed by hand (`DATEDIFF` and `DATESBETWEEN`) |

Decision: `@shift(n, period)` is `@shift` by n lengths of the request's `period`. A period of whole calendar months (from
a 1st to a month's last day) is counted in months, as MAQL counts in the unit of the attribute: the first quarter moves
by 3 months to the last quarter of the year before, February by one month to January, whatever the number of days.
Any other period is counted in days: 1-20 March (20 days) against 9-28 February. "The same days of last month" is
`@shift(-1, month)`, not this. Without `period` it is refused (there is no length to move by); it is resolved when the
request is compiled, so a measure of the model may use it.

## 3. The whole previous period: `@parallel(n, unit)`

"Last month's subscribers" in December's row, read on 3 December, is the close of November (114 in a music service), and "last
month's orders" in a March cut on the 10th is all of February. `@shift` moves the row's days as they are (1-3 December
to 1-3 November, 111), as DAX's `DATEADD`; the whole period needs a modifier of its own.

| tool | what it has |
|---|---|
| DAX | `PARALLELPERIOD(dates, n, unit)`: the dates in context, the first and the last moved n units, "any partial months in the result are also filled out to complete the entire interval"; units year, quarter, month (week with a calendar). `PREVIOUSMONTH`, `PREVIOUSQUARTER`, `PREVIOUSYEAR`: the whole unit before the first date in context. The per-day pattern of the guides: by day, each day of March shows all of February |
| Looker | `type: period_over_period` without `value_to_date`: the whole previous period against the current one; with it, the elapsed part (our `@shift` up to `as_of`) |
| MetricFlow | `offset_window` (a fixed length, our `@shift`) and `offset_to_grain` on a derived metric's input (the docs here give only the key) |

Decision: `@parallel(n, unit)`, DAX's name and arguments; `PREVIOUSMONTH` is `@parallel(-1, month)` (the
`PREVIOUS*` functions are the case n = -1 of the same thing, one modifier covers both).

1. The row's days are its calendar key's, cut by `period` and `as_of` as for `@shift` (without a calendar key: the
   request's `period`, or the days up to `as_of`). They move by n units as `@shift` moves them (month ends clamped), then
   fill out to whole units: from the start of the unit of the first moved day to the end of the unit of the last. A
   fiscal quarter or year is 3 or 12 calendar months from the fiscal year's start; a retail week a week of its
   `week_start`; retail months and quarters are refused as for `@shift`.
2. Events: each row of the fact moves as with `@shift`, and the condition of the row reads whole units of the moved
   date (`trunc(unit, date)` between the units of the row's first and last day). So the moved rows of a whole month
   land in the row whose days are any part of the next month. The moved rows are read up to `as_of` (the units up to
   the one `as_of` is in, whole): a row after `as_of` has nothing moved into it yet, as with `@shift`.
3. States: read on the first day of the whole units (`started`) and on their last day (`ended`, `closing`), over their days
   for `touching`, `each_day`, `average`. December read on 3 December is the close of November: 114.
4. A calendar key of the request shorter than the unit (`day` or `week` with `@parallel(-1, month)`) is refused, under
   `@total` too (a trim ranks, and the measure makes its rows, by every key of the request). DAX's per-day
   answer, the whole of February on each day of March, adds up to 31 Februaries over March: a number nobody means.
   The key must be made of whole units of the shift (month, quarter, year for a month; a week is not, a fiscal quarter
   is only when it starts on a month's first day, which it does). Refused too: a life window (cohort days, not
   calendar days), a window over dates (its days are its own), a step of life or a funnel's step in `by`, and
   `@delta` / `@relative_change` after it (a whole month against a cut one is not a like-for-like change: write the formula).
5. A unit `day` is refused: a day is whole already, `@shift(n, day)` reads the same rows.
6. `@shift` is not changed: every request without `@parallel` compiles to the same SQL as before (the sqldump of the
   suite is unchanged).

## 4. The elapsed part of the current period

As of 20 March, the March row of `revenue` by month holds 1-20 March. `revenue@shift(-1, month)` read the whole of
February there, so the change said -35 % for a month that was on track: the mistake SQLBI writes about most in time
intelligence.

| tool | default | the elapsed part |
|---|---|---|
| DAX `DATEADD` | the dates of the row moved: with a date table of whole years, the whole of February | SQLBI's pattern: mark the dates with sales (`DatesWithSales`) and keep only those in the current period, so `DATEADD` moves 1-20 March to 1-20 February |
| Looker period over period | the whole previous period | `value_to_date: yes`: the elapsed part of the current period applied to the previous one |
| Rill | the comparison range is the time range moved, and the range ends at the latest data (or the watermark): 1-20 February | default |
| MetricFlow `offset_window` | the time spine of the month moved: the whole of February | none |
| Cube `time_shift` | the query's date range moved | with `dateRange` ending on the day |

The engine already read the elapsed part where `as_of` cuts the row: a window ends on as_of and its shift ends on the
day it moves to (`@to_date(month)@shift(-1, month)`), and a state shifted by a month reads 20 February (as `DATEADD` moves 1-3 December to 1-3 November). A measure of events did not, because as_of cuts no
row of it.

Decision: a shifted measure reads its moved rows up to as_of: the row that as_of cuts is compared with the same days of
the period it is moved from (DAX's `DATEADD` over the days up to the last complete day, SQLBI's pattern; Rill's
default; Looker's `value_to_date`), and a row after as_of has nothing moved into it yet: empty, not 0. The rows of
whole periods before as_of are unchanged, and so is a request whose `period` ends on or before as_of. The note
`SHIFT_TO_AS_OF` said so whenever the moved rows could reach past as_of (until 16 Dec 2026: every measure is read up
to as_of now, and no note is needed). The whole previous period in the current row
is another modifier, `@parallel` (below).

Month ends, all in one place (each rule was there before; this is the list):

| shift | row | reads |
|---|---|---|
| `@shift(-1, month)` | March, as of 31 March or later | the whole of February |
| `@shift(-1, month)` | February | the whole of January: 29-31 January move to 28 February (31 January + 1 month is 28 February) |
| `@shift(-1, month)` | March, as of 20 March | 1-20 February |
| `@shift(-1, month)` | 30 March, by day | empty: there is no 30 February (Power BI's calendar `DATEADD` with BLANKS) |
| `@shift(-1, month)` | 28 February, by day | 28-31 January, so the days of February add up to January |
| `@shift(-1, year)` | 29 February 2028, by day | empty: there is no 29 February 2027 (28 February 2028 reads 28 February 2027) |
| `@last(1, month)@shift(-1, month)` | 30 March, by day | 1-28 February: a window ending on a month's last day moved is that month whole |
| `@shift(-1, period)` | `period` 1-31 January | the whole of December (a month) |
| `@shift(-1, period)` | `period` 1-20 March | 9-28 February (20 days) |

## 5. Each fact's last day of data: `watermark`

Ad spend loads a day later than orders. As of 20 March, the row of 20 March had revenue and a spend of 0 (no rows
yet), so ROAS was huge, `spend@last(7, day)` dropped, and a state of a table loaded on Mondays read days it did not
have. `as_of` is one literal for the whole request; what is known differs per fact.

| tool | what it has | what we took |
|---|---|---|
| Rill `watermark` | SQL per metrics view, "the latest point in time where data is considered complete", by default `MAX(__TIME)`; time ranges can be "as of watermark" | a key per fact (a model is several facts), SQL of an aggregate over its table, `true` for the day of its latest row |
| SQLBI `DatesWithSales` | a calculated column per fact table: dates up to the last date with sales; measures hide later dates, and time intelligence uses it so comparisons stop there | the same bound for every rule of the fact: windows, states, shifts, life windows, the empty rows |
| Looker | `sql_trigger` and datagroups say when data changed; no bound on what a query reads | — |
| MetricFlow, Cube | none: a cumulative metric runs to the end of the time spine | — |

### Decisions

1. `watermark:` on a fact: `true` (the day of its latest row: `max` of `date`, of `from` for a fact of intervals) or SQL
   of an aggregate over its table (`"max(loaded_at) - INTERVAL 1 DAY"`: the last complete day, Rill's example).
   `watermark: true` at the top of a model gives every fact without its own the first form: "as_of at the end of the
   data". `false` on a fact turns it off there.
2. It is read in the statement, once (a CTE per fact, `wm_<fact>`), never before it: a saved view stays right after
   the next load, and the engine keeps no state.
3. For an instance of such a fact, every place where as_of bounds what is read is bounded by the earlier of as_of and
   that day: the end of a window and the rows after it, the days a state is read on, the moved rows of a shift, the
   cohorts old enough for a life window (and their days of life up to it for `DAY<n>+`), the cells of the triangle
   lived through, a funnel's start whose window is over. Its rows dated after that day are not read at all (nothing is
   known there), and a row of the answer whose date key starts after it is empty, not 0, for its measures (as after
   as_of). Rows of other facts there keep their values: revenue on 20 March, an empty spend and ROAS.
4. The note `WATERMARK` names the facts read so; the day itself is known only to the database, so the notes that name
   as_of still name as_of.
5. Not here yet: relative periods (`"last 7 days"`) counted back from the end of the data rather than from
   as_of (their days are literals of the statement; Rill counts them `as of watermark`), and the day itself in the
   answer's `dates`.

### One notion of "known"

A review found the rule of decision 3 applied in half of the engine: with the orders loaded up to 9 May and a request
as of 30 June, 62 of 296 drawn requests differed from the same request as of 9 May. The cells of a triangle, the
survival curve and the projection read as_of (a cohort's months after the load were lived, with 0 buyers: customers
lost), `complete(x)` was true for cohorts not lived by the load, a forecast started after as_of and fitted the nine
days of May as a month, a series kept that month, and a cohort after the load showed 0. All of them now read one
thing, the last day known of the instance's fact (`known()` in builder/watermarks.py), and the differential test has a
model with watermarks (tests/test_differential.py, `MARKS`) whose reference evaluator knows the same day. The 296
requests agree now. What had to be decided:

6. `{as_of}` in a condition is that day too. SEMANTICS said both: "every rule that reads as_of reads the earlier of
   as_of and W" and "`{as_of}` is the request's day".

   | reading | `late_orders` (`order_date > {as_of} - 20`), orders loaded to 9 May, as of 30 June |
   |---|---|
   | the request's day | 0: the 20 days before 30 June hold no order. A store that stopped selling |
   | the last day known | 302: the latest 20 days the orders have |

   Taken: the last day known. It is what the rule of decision 3 says, and what the tools that have a watermark do with
   it: Rill resolves a relative range `as of watermark`, SQLBI's patterns compare against a "reference date", the last
   date with data, not `TODAY()`. The cost: the answer of a saved request moves when the fact loads, not when as_of
   does; that is what a watermark is for, and a request as of a day before the load is not touched. A model's
   `Model.at(day)` leaves the placeholder for the builder where a watermark may decide it.
7. A triangle over facts with different last days (orders to 14 April, events to 11 April). A cell is a row of the
   answer once one of the facts counted by the step has lived it (the latest of their last days known), and a
   measure is empty in a cell its own fact has not lived. The other way, a cell only when every fact has lived it,
   would hide what the orders know because the events load later; rows by date already work as taken here (a day is a
   row when one fact has it, the others are empty there). A cell is an estimate's (`is_estimate`) once one of the
   facts `projected(...)` reads has not lived it: a projection of a ratio needs both sides.
8. A measure counted by an inner statement (a nested measure over a formula, one of another anchor) reads the
   earliest last day of the facts under it, for the rules applied outside that statement (too young, complete, the
   rows after it); inside, each instance reads its own.
9. A row is empty when `period` (or `cohort`, for a life window) starts after the last day known, as it was when it
   starts after as_of; a funnel is empty in a row after its fact's last day, as every other measure (it read 0).

## 6. A shift with no days to move

`revenue@relative_change(-1, month)` by country, without `period`, was 0.0 for every country and no note said why: both sides are every row up to
as_of, and the shift leaves out only the rows of the last month before as_of, of which data that ended earlier has none.
By the month column of a joined table of dates February stood beside itself: a dimension is read from the row's own date.

| tool | no date in the question | a column of the table of dates |
|---|---|---|
| DAX | `DATEADD` moves "the dates in the current context": with none chosen, all the dates of the table, "only dates that exist in the dates column"; the change is 0 where the table goes on after the data | the table is the calendar: its month is moved as the date is |
| MetricFlow | "You must include the `metric_time` dimension when querying a derived metric with an offset window" | a dimension like any other, not moved |
| Cube | a `time_shift` moves the time dimension of the query | a cube with `calendar: true` says how its own columns move |

Refused or said? A refusal, as MetricFlow's, is taken by the request alone, and the request does not tell the wrong answers from the right ones:

| request, as of 20 March | the answer |
|---|---|
| `revenue@delta(-1, month)` by country, data up to yesterday | what the last month added to each country's total: 240 - 150 = 90, right |
| the same, data that ended on 9 May, as of 30 December | 0: nothing was added since, and the reader takes it for month over month |
| `@shift(-1, month)` of a dimension's measure (docs/dimensions.md) | the customer as it was a month ago: right, and used so |
| a state, `@last(7, day)`, `@to_date(month)`, `@after(d)` | read on days of their own, which the shift moves: right |

Decisions:

1. No refusal, for `@delta` and `@relative_change` as for `@shift`: an answer that is right would go with the wrong one, and which it is hangs on where the
   data ends, so a saved request would be refused on some days and answered on others. The note `COMPARE_SAME` says it: "a comparison that is always 0" is what it meant already.
2. Said when the data makes it true: the latest row of the fact (the data profile), moved, is not after as_of; over a life window the latest cohort, moved, has lived the
   window. A shift ahead leaves nothing out whatever the data. Not from the numbers: `buyers@delta(-1, month)` is a true 0 where every buyer of March had bought before. The numbers only
   take the note back (a comparison that is not 0: rows were loaded after the profile was read), and stand in where no profile read the fact: 0 in every row, said with what was compared.
3. A column told by the row's own date: `date` of the fact is the key it is joined by, or is read in the dimension's expression. Said when its values in the answer are times that do not come back
   (dates, 2026-03, 2026), two of them or more. A holiday or a season, or one quarter that holds both months, has both sides in its row: March's holidays against February's is the question asked. A filter
   on such a column is said when it starts after the first day the shift reads.
4. The cohort over a life window (`arpu@D7@delta(-1, month)` with `cohort`, or by `cohort_month`) is the same case: the shift moves `period` and keeps the cohort (SEMANTICS section 4).
5. The total row beside a calendar key has no days either: `@relative_change` is 0 there. Its `@delta` is 0 as the sum of the rows is, and is not said.

A model that declares its table of dates (Cube's `calendar: true`, DAX's date table) could have its columns moved; that is a calendar of the model, not a note.

*Where this page names a music service without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*
