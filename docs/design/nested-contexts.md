# Design: what was left of nested measures (a state, a funnel's step, a step of life, the merged row, a window over dates, a cohort key)

`docs/design/nested.md` and `docs/design/period-anchors-and-per.md` left four shapes of a
nested measure refused, "until a model asks". Each got a meaning here, taken from the
tools that have the shape. The rules are in SEMANTICS.md (section 5, and section 8 for what is refused); the keys in
docs/reference.md (a nested measure's `of` and `per`).

## How others do it

| tool | what it has | what we took |
|---|---|---|
| DAX, `AVERAGEX(VALUES(Customer[Id]), [Balance])` over a semi-additive measure (`LASTDATE`, `CLOSINGBALANCEMONTH`) | the measure is evaluated per customer in the report's filter context: each customer's closing balance of the period, then the average; a customer whose measure is BLANK is skipped | a state under a nested measure is read per group exactly as in a row of an answer (on the row's last day, or over its days), a group with no interval in force having no value |
| Cube, multi-stage measures (`add_group_by`) | a stage sits over any measure of the stage below, whatever its kind; the inner stage is the same query with more dimensions | one rule for every kind of measure under `of`: a row of the inner answer |
| Tableau, `{INCLUDE [Country] : [conversion]}` | the inner expression is any aggregate calculation at the finer level of detail | a funnel's step or a formula of steps per group: the funnel of each group |
| Amplitude and Mixpanel, a funnel "grouped by" a property | each value of the property has its own funnel; a user is counted in the group of the event that starts their path | the group of a funnel's step is the value of `per` on the start's row (the rule of a funnel broken down in `by`) |
| Tableau, `{INCLUDE [week of life] : SUM([Sales])}` with a calculated field for the week since the first purchase | the step of life is a calculated dimension as any other | `per: life_week` |
| Amplitude and Mixpanel retention, "average over the days of life"; the cohort triangle (docs/design/cohort-triangle.md) | a cell a cohort has not lived yet is left out of an average over the cells (shown as incomplete) | the groups of `per: life_week` are the cells every cohort of the row has lived |
| Snowflake, aggregation policies; Tableau, Looker and Power BI, "Other" | the remainder group is a group as any other: its aggregates are computed over its rows, a distinct count or a level-of-detail expression again, not added up | the row `is_other`: the nested measure over the rows of the merged groups, its groups found again there |
| DAX, an iterator under a period: `CALCULATE([Median customer], DATESINPERIOD('Date'[Date], MAX('Date'[Date]), -28, DAY))` with `MEDIANX(VALUES(Customer[Id]), [AOV])`; the reference's own "3-day Average Price", `AVERAGEX` over the dates of a `WINDOW` | the period replaces the filter on dates, and the iterator runs inside it: its rows are found again in the window (a customer whose measure is BLANK there is skipped), each value counted over the window; over dates, the rows are the days of the window | a window on a nested measure: the groups of each row's window, each counted over the window; `per: day` by day is the days of the window, a moving average |
| Cube, `rolling_window` (`trailing`, an `offset` of `end`) and multi-stage measures | a rolling measure is joined to a series of the query's time dimension: one window per period, ending on its last day, whatever else the query has | the windows end on the answer's rows; the inner statement reads their calendar keys |
| Tableau, a level-of-detail expression in a view with a relative date filter, or a table calculation `WINDOW_AVG(SUM([Sales]), -6, 0)` | an `{INCLUDE}` is computed after the date filter; a moving table calculation runs over the marks of the view, so it needs a row for each day | the groups come from the fact's rows, not from the answer's: a day without a row of the answer still counts in a later row's window |
| DAX, `AVERAGEX(VALUES(Customer[Cohort month]), [ARPU D30])` | the measure is evaluated per cohort of the filter context, then averaged, each cohort weighing the same; a cohort whose measure is BLANK is skipped (the usual pattern returns BLANK for a cohort too young) | `per: cohort_month`: the average cohort; a cohort without a value is no group |
| Cube, a multi-stage measure with `add_group_by` of a cohort dimension; Tableau, `{INCLUDE [Cohort month] : [ARPU]}` or `{FIXED [Cohort month] : ...}` under `AVG` | the cohort is a dimension as any other: the inner stage is the same query by it too | a cohort key in `per` is the cohort key of a request's `by`: an inner answer broken down by it |
| Amplitude and Mixpanel retention, the overall row ("All Users", the weighted average) | a cohort's cell that is not complete (asterisked) is left out of the overall row until its time frame is over; the overall is weighted by the cohorts' sizes | a cohort is a group of a life window or a step of life once the whole of it has lived it; the weighted average is the plain measure (`arpu@D30`), this one is the unweighted |
| dbt MetricFlow | a derived metric is computed at the grain of the query only; a cumulative metric (`window: 7 days`) is one aggregate over the window's rows | nothing: no level of detail inside a metric |

## Decisions

0. **A guard on the measure in `of`** (23 Dec 2026). `{agg: avg, of: reading, per: meter}` over a `reading` guarded by `readings >= 2` left the guard out, while the
   same measure per day, or over a formula of `reading`, asked it in each group: a base measure's rows were grouped without an inner answer, and the guard was
   lost on that path. The text has one rule, a guard is applied where its measure is referenced; so does DAX, whose measure `IF([Readings] >= 2, SUM(...))` is
   evaluated whole for each row of `AVERAGEX(VALUES(Meter[Id]), [Reading])`, its BLANK left out of the average. So a measure with a guard goes through the inner answer
   for every `per`. The nested measure's own guard is asked in the answer's row, as before. `@same_entities` on such a nested measure is refused, as on
   one over a formula; `"guards": false` gives the old number, with the note.
1. **A state under a nested measure** (`{agg: median, of: mrr_per_subscriber, per: entity}`). No new rule: the inner
   answer is a request broken down by `per` as well, and a state in it is read as a state in any answer (section 10 of
   SEMANTICS: on the row's last day, at most `as_of`; `read: each_day` over the row's days). So the median over customers
   of the MRR each holds at the end of the month is DAX's `MEDIANX` over the customers of a closing balance. What a
   state refuses in an answer it refuses here, with the same words (by a step of life and a calendar key, by an axis).
2. **A funnel's step under a nested measure**, straight in `of` (`{agg: max, of: purchase.bought, per: channel}`) or in
   the formula (`cart_rate` per country). The inner answer is the funnel broken down by `per`: an entity is counted
   once, in the group of the start that got furthest, the dimension read on the start's row. A step straight in `of`
   goes through the inner answer too (a funnel has no rows to regroup in the outer statement). `per: entity` is each
   entity's own funnel: a step is 0 or 1 there, so an average of a rate per entity is the rate with every entity
   weighing the same.
3. **A step of life as `per`** (`{agg: max, of: revenue, per: life_week}`: the best week of life). The inner answer is
   broken down by the step, with everything a breakdown by a step of life means (section 4): a row's step is counted
   from the entity's anchor (the request's, or the measure's `@anchor`), `period` and `cohort` pick cohort days, and
   **a group is a cell lived through**: a step every cohort of the row has lived by `as_of`. A cohort month that is
   still arriving has no week of life yet, so the measure is empty in its row, not the maximum of the weeks its oldest
   customers happen to have. Without a cohort key, `cohort` or `period` the youngest cohort is `as_of` itself and no
   step is lived: empty, with the note `LIFE_UNBOUNDED` an answer by a step of life has. A step of the model's own
   (`steps`), brackets included, is a step as any.
   Checked when the model is loaded: every base measure under `of` needs a day of life (a fact with the entity, not a
   funnel's step, not `life: false`); otherwise the measure would be empty in every request.
   What a breakdown by a step of life refuses in a request, the measure refuses in that request (a state by a step of
   life and a calendar key; a window over dates).
4. **The row `is_other` of `min_group`.** The rule of that row is one for every measure: counted again over the rows
   of the merged groups (a distinct count is not added up). A nested measure over a formula was empty there, and refused
   when it alone made the rows, only because its groups come from an inner statement that knew nothing of the merge.
   Now the inner statement merges as the answer does: it reads the answer's small groups (the CTE `small`, by the
   answer's keys, its first keys), its rows of a small group take the empty merged keys and keep `per`, and every
   measure under it is counted again over them, a trim's outliers left out in each small row first, a measure broken
   down by fewer keys empty, exactly as in the answer's own row. So a group of the row `is_other` is a value of `per`
   over all the small groups: the median customer of the merged channels counts a customer with orders in two of them
   once, with the formula over both. A nested measure under it merges the same way, level by level.
   A merged key that is a key of `per` too (`per: [country, day]` by country) keeps its values inside: the groups of
   the row are each small country's days, since the measure is defined per country whatever the row; the part empties
   the key afterwards.
   Oracle refuses the inner statement reading the answer's `small` in some shapes (ORA-32036, a state's days under the
   nested measure): on Oracle the inner statement writes `small` again (`Dialect.outer_small`), from the answer's
   request, keys and `fill`: a group that only a filled row tells small (no buyer that day) is small inside too.
   Left as it was: a measure counted from another anchor (`@anchor`, alone or under a nested measure) is empty in the
   row, with the note, and refused when nothing else makes the rows. Its inner statement is a request of its own under
   that anchor, and which rows it makes with a merge was left open earlier.
5. **A cohort key as `per`** (`{agg: avg, of: arpu@D30, per: cohort_month}`: the average cohort, each cohort weighing
   the same, where `arpu@D30` weighs each customer the same). Left on 11 Dec as an idea, built 12 Dec 2026 when it was asked for. A cohort key in `per` reads as a calendar grain does: the inner answer is broken down by it as a request's
   `by` is (the period of the entity's anchor date, of the request's anchor or the measure's `@anchor`; `cohort_day` …
   `cohort_year`; `cohort` and `period` pick cohort days as for any breakdown by a cohort key), a row without a cohort
   date is in no group, and several keys make their combinations (`per: [cohort_week, country]`). Nothing else is new
   for a measure without a life window: every cohort with rows is a group, the one still arriving too, as the current
   month is a group of `per: month`.
   - **A step of life in the answer's rows** (`by: [life_month]`: the average cohort's curve). The inner answer is the
     cohort triangle, and its cells follow the triangle's rule with no rule added: a cohort is a group of a step once
     the whole of it has lived the step by `as_of`. So the first month of life averages three cohorts and the second
     two; the note `YOUNG_COHORTS` says that a later step counts fewer cohorts. The note `LIFE_UNBOUNDED` (no step is
     lived without `cohort`) is not for such a measure: its cohorts are those of `per`.
   - **A life window** (`of: arpu@D30`). **A cohort is a group once the whole of it has lived the window**: its last
     cohort day (the end of its period, of `period`, of `cohort`, or `as_of`) is old enough, by `as_of` or the fact's
     own last day of data. A cohort a part of which has (March for `@D30` as of 20 April) is no group yet. This is the
     one place where the inner answer differs from an answer by the cohort key, whose row shows the part old enough
     with the note `PARTLY_LIVED`. Why: in an average where each cohort weighs one, the customers of the first days of
     a month would weigh as much as a whole month, and their value moves every day until the month is old enough;
     Amplitude and Mixpanel leave an incomplete cell out of the overall row for the same reason; and it is the rule of
     a cell of the triangle, so `x@D30` per cohort and the first `life_month` of `x` per cohort count the same cohorts.
     The note `YOUNG_COHORTS` names the last cohort day old enough. With `cohort` (or `period`) ending on a day old
     enough, the cohort of that day is its days up to it, all old enough: a group.
     The other reading, a part old enough counted as a cohort (as the row shows), is one condition less.
   - **In a row of the cohort key itself** (`by: [cohort_month]`) the cohort is the row's only group: the cohort's own
     value, and empty where only a part of the cohort has lived the window (`complete(x)` is false in that row).
   - **Total rows, `@total`, `@by`, filters, trims, shifts, anchors, windows** go as for any `per`: a total row is the
     measure without the key (the average over the cohorts, not over the rows), a modifier goes down to the base
     measures, a window over dates finds the cohorts with rows in each row's window.
   - Checked when the model is loaded: every fact under `of` has the entity (a fact without one has no cohorts); a
     period of a fiscal or retail calendar is not a key of `per`, as its calendar grain is not.
   - **How it is built.** The inner statement knows which of its keys are cohorts of `per` (`Query.mature`, kept through
     the statements under it); a life-window instance broken down by one adds one condition to its rows, the end of the
     row's cell (`cell_end`, shared with the step of life's `lived`) against the last day old enough. No new CTE, no
     second read. On a model with watermarks the answer's statement empties a measure by a step of life in a row its
     facts have not lived (the row's cohorts together); not such a measure (`cohorts_inside`), whose cohorts are each
     judged in their own cell inside: left to that rule it was empty in every row of a breakdown by a step of life alone.
6. **A window over dates on a nested measure over a formula, and in its formula** (`median_aov@last(28, day)`;
   `{agg: median, of: aov_28, per: entity}` with `aov_28: revenue@last(28, day) / orders@last(28, day)`). Refused until
   now for a reason of construction: "the inner statement has no row of the answer to end the window on". The meaning
   was never in doubt: a modifier on a nested measure goes down to its base measures (the rule of the design), and
   every tool with the shape finds the groups again inside the period (the table above). So:
   - **The groups are those of each row's window.** For an answer row, a group is a value of `per` that a base measure
     of the formula has rows for: one with the window, on the days of the row's window; one without (a formula may read
     both), in the row itself. Each measure has its value over those rows, a sum without rows 0 as everywhere.
     `@ignore(period)` moves the end of the window (to `as_of`) and the groups stay the window's: elsewhere a measure
     with it makes no rows, because the answer's rows are those of `period`; here the rows are those of the window.
     For the same reason a measure without a window that lifts only `period` makes groups here (22 Dec 2026): the silent
     customers, `live@ignore(period) > 0` and no event in the last 30 days, have no row in the window, and were left out
     as soon as the request had a `period` (0 for 635 of them). Without a window it still makes none: what the customers
     of a period paid in all their life is a question of its own, and the groups are the period's.
     A value of `per` without any row is no group either way. DAX counts it: `SUMX(VALUES(Customer[Id]), IF([Orders] = 0, 1))`
     goes over the customers' own table. Here that table has to be in the formula (`customers > 0 AND orders = 0`), and a formula
     that asks for such values without it gets the note `NO_ROWS_NO_GROUP` (zero_groups.py): it is worked out
     over no rows, so a guard against a division by zero, which gives 0 or empty there, gets none.
   - **One rule wherever the window is written**: on the nested measure, in `of`, in the formula, in a nested measure
     under it. They are the same measure once the modifiers have gone down. (Now not under a calendar grain in `per`:
     decision 7.)
   - **A period of `per` is a period of the window.** `daily_revenue@last(7, day)` by `day` would be one group per row
     if the day of `per` were the row's day, and the window would mean nothing. The day of `per` is the day of each
     fact row; the row's day is where the window ends. Inside, the two are different keys (`__per_day`).
   - **It makes the rows its windows hold groups for (since 23 Dec 2026, `window-rows.md`) and is empty after the last day
     read**, as any windowed measure: its value is there in every row, 0 or empty with no group, empty after `as_of` (the end of `period`, the facts' last
     day of data) with the note `AFTER_AS_OF`. Empty in the row `is_other`, as a window.
   - **How it is built.** The inner statement of such a measure comes before the answer's rows when it makes some, and reads the periods its
     windows can end in; one that only gives values (`@total`) comes after the rows (`g`), as a windowed
     part does, and gets their calendar keys (`Query.frame`, a CTE of the distinct keys the measure keeps). In it a
     windowed measure is not a lookup over the inner rows but a part that makes them: the fact's rows joined to those
     keys by the window's condition, grouped by them and by `per`. One statement still; the fact is read once per
     windowed measure of the formula, each row repeated once per window it is in (as a windowed measure's rows are).
     Oracle refuses an inner statement that reads a CTE of the statement around it in two shapes (ORA-32034 when it
     names a CTE of its own the same, ORA-32036 when the rows it reads come from another inner statement): such a
     statement is written for Oracle with one WITH, every CTE under a name of its own (`dialect_oracle.py`).
   - **Still refused**, with the window's own words: a step of life in `by` or as `per` (a window and a day of life
     both choose the days of an entity: not built for any measure), a funnel's step and a state not read on days under
     it, a second, different window.

7. **A window written inside, under a calendar grain in `per`, ends at each group's period** (`{agg: avg, of: revenue@last(7, day), per:
   day}`). Decision 6 gave it the meaning of a window on the measure: one window up to the row's last day, cut into its days. So the days before
   the row were never read and each day saw itself alone: a count of the flights late five months running
   (`late@last(5, month) = 5` per flight and month) was 0 for 1 on the US flights of 2024, and nothing said so.
   - **DAX.** `AVERAGEX(VALUES('Date'[Date]), [Revenue 7d])` with `[Revenue 7d] = CALCULATE([Revenue], DATESINPERIOD('Date'[Date], MAX('Date'[Date]),
     -7, DAY))`: a model measure in a row context has its context transition by itself (the reference, `CALCULATE`, Remarks), so
     `MAX` is the day of the iteration, and `DATESINPERIOD` replaces the filter on dates, the report's month too. The same `CALCULATE` written out inside
     `AVERAGEX`, without the measure, reads `MAX` before the transition, the last day of the month, for every day: a known trap, and not what `of:
     revenue@last(7, day)` says, which names a measure. `CALCULATE(AVERAGEX(VALUES('Date'[Date]), [Revenue]), DATESINPERIOD(...))` is the window ON the
     nested measure. DAX has the two meanings by where the window is written; so has the engine now, without a new word.
   - **By hand** (tests/test_windows_per_period.py): 70 on 28 January, 35 on the 31st, 14 on 2 February, 7 on the 4th; February up to the 5th.

     | day | 1 | 2 | 3 | 4 | 5 | February |
     |---|---|---|---|---|---|---|
     | the 7 days up to it | 105 | 119 | 119 | 56 | 56 | **91** |
     | before: the day itself, in the window of the 5th | (31 Jan: 35) | 14 | | 7 | | 18.67 |

   - **The groups** are the rows of an ordinary answer by the row's keys and `per`: a day without a sale whose week has some is a group (DAX: its
     measure is not BLANK), a day whose window is empty is none.
   - **Which `per`.** The nearest one with a calendar grain around the window. A nested measure per entity between them has the frame of
     decision 6 inside, its rows being the days.
   - **A trim** ranks in the window of the group. Left as for any key of `per` (not ranked within a group) the ranking had the window of the row's last
     day, and its outliers were left out of windows they are no outliers of.
   - **A second window on it** (`avg_week@last(28, day)`: the average over 28 days of their weeks) has a plain meaning in DAX and is refused until a
     model asks: the inner answer would need days that a window chooses and windows that end on them. The same window twice was one window; it is refused
     too, as its number would be that of another question.
   - **A shift by months** of such a measure over days: DAX's `DATEADD` gives the measure the days of the month before; the engine moves
     rows, and 28 days moved into March leave three days without a day before them, each of which would repeat the window of the 28th. So the days
     are counted before the shift (decision 8). By weeks, and per month by any number of months, a period has one it is moved to.
   - **How it is built.** `Inst.rolling` beside `Inst.framed`: no frame is given to the inner statement, whose windowed measures make its rows as
     in any answer (window-rows.md). No new SQL.

8. **Under a shift the groups of a calendar grain are the periods of the rows' own dates**. The engine moves rows: 28 to 31 January all get the
   date 28 February, so that a month's days add up to the month before (SEMANTICS section 4). A sum does not mind; an average, a median, a maximum or a number of days did:
   sales of 70 on 28 January and 35 on the 31st gave February's row a "day" of 105 for January's average of 52.5, and no note. Weeks too: a week moved by a
   month lies in two others.
   - **DAX.** `CALCULATE([Average day], DATEADD('Date'[Date], -1, MONTH))` with `[Average day] = AVERAGEX(VALUES('Date'[Date]), [Revenue])`: the filter on dates becomes January,
     and `VALUES` lists January's dates. The shift decides which days are shown; the iterator goes over the days themselves.
   - **Where.** The answer's own keys stay the moved ones (28 February shows four days of January, as before). Only the keys `per` adds are read from the date
     before the move, and only when the shift cuts or merges periods of the grain (`dates.splits`); otherwise the moved periods are the same groups and the SQL is what it was.
   - **Written inside** (`of: cost@shift(-1, month)`) the shift is the group's: each day of February asks for the day a month before it, and the 28th has what the
     measure has by day, 105. As in DAX, where it is written tells.
   - **How it is built.** A key of the inner statement, `__own_day` (`PER_OWN`), read from `__date0`, which the moved copy of the rows has already.
   - **A state per day, and a window that ends at each day (decision 7).** Both are read on the days of the answer's calendar, not on moved rows. The inner statement
     counts them on their own days, without the shift and with `period` moved back; the outer one shows each day in the row it moves to
     (`moved_groups.py`), as DAX evaluates the measure on DATEADD's dates. So the average MRR of a day, a month back, goes over January's 31 days, not over 28 readings.
     Refused where the row must be known inside: a trim (ranked in the row), merged small groups; and per week or a longer period that the shift cuts in two.

## Speed

REES46 (411 M events, 15.6 M users; DuckDB 2.0.1, 16 threads, best of 3, `bench/rees46/nested.py`): the table is in
`docs/design/nested.md`, Speed. In short: a window on a nested measure over a formula takes about twice the measure
without it (`median_aov` by month 610 ms, `median_aov@last(28, day)` 1155 ms); a funnel's step, a step of life and
the row `is_other` take what the nearest request without the nested measure takes (18.3 s and 17.9 s; 270 and
314 ms; 262 and 293 ms).

A cohort key as `per` (12 Dec 2026, the same script, `--only cohort`): the average cohort month's `arpu@D30` takes what
the answer by `cohort_month` takes, plus the regrouping: `arpu@D30` by `cohort_month` 404 ms, `cohort_arpu` 480 ms,
553 ms with the pooled `arpu@D30` beside it (a second read of the purchases). The average cohort's curve, `cohort_curve`
by `life_month`, 358 ms; the triangle it averages, `arpu` by `cohort_month` and `life_month`, 369 ms.

## Tests

`tests/test_nested_contexts.py` (and `tests/test_cohort_groups.py` for a cohort key as `per`) compares each shape with SQL
written by hand on the raw tables; the differential test draws them (`NESTED_STATES`, `NESTED_LIFE`, `NESTED_COHORT`,
`NESTED_WINDOWS` in `tests/test_differential.py`, and a window on any nested measure) with every modifier, on every database, and the reference evaluator computes them by its own rule
for an inner answer (for a window: an inner answer per end of a window, `Evaluator.frame`).
