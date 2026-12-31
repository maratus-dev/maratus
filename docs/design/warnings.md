# Design: numbers that are right and read wrong

Eight fields asked 160 questions of the engine (22 Dec 2026). In several the number was right as written and a reader would take it for
another one, with no word in the answer. Each case below has a note now; no number changes.

No tool we read warns an answer's reader of these. Ties are a rule there (Power BI's TOPN returns every tied row, Cube orders by the
value); Looker documents that totals are wider than the rows; dbt's MetricFlow, Cube and Looker compute a distinct count again in a total,
as this engine does, and say nothing of the rows that do not add up to it. Lenz and Shoshani (1997) and Hyde and Fremlin (2024) say which
measures must not be summed; they tell the modeller, not the reader. So the rules here are ours, and they are narrow:

- a note states what the data of this answer holds, with its number; a construct that only might mislead has none;
- what makes a note common in ordinary requests is left out, even where a note could be true.

## A share or a rate above 1 (`SHARE_ABOVE_ONE`)

`claim_rate = claims / unlocks` was 1.78 (repeated claims, claims without an unlock), and `event_users / new_users` 171 % (users of other
cohorts). A quotient of two counts is often meant to pass 1 (orders per customer), and nothing in the arithmetic tells the two apart: the
name does. The words are listed in `row_checks.py`; "per" in the name takes the measure out. A count over the same count of another period is a growth, also
left out. `@share` is a share by construction, so it needs no name. Read from the rows of the answer in Python: no SQL.

## A retention that counts the start (`START_COUNTED`)

`dau@D7 / new_players` was 1.0 for every cohort of a game, for 0.537: the anchor is the first login, and day 0 of life is its day. The window is right for sums (what a
customer paid in the first week), so it stays; the note is said when the quotient is exactly 1 in every row, which a retention is only for this reason or in a cohort nobody left.
Before, a denominator with the window too (`dau@D7 / new_players@D7`, what `retention@D7` becomes) was left out, and that is how most people write it. A measure over itself
(`players@D3 / players@D7`) is left out still: its 1 says that nobody came later.

## Rows of a distinct count beside their total (`ROWS_ABOVE_TOTAL`)

Conversions by the week of the click: an order with clicks in two weeks is in both rows, and a reader who pastes the rows into a sheet adds it
twice. The total is computed again, as in every tool above. The note compares the two numbers of the answer itself, so customers by country,
who have one country each, have none. It is said with `totals` only: without the total there is nothing in the answer to compare with, and a
count of the whole would be a second query.

## A share multiplied, in the totals row (`SHARE_IN_TOTAL`)

`staff / staff@total(grade) * (pay - pay@shift(-1, year))` is the part of a rise in pay that each grade's own rise made: 1837.99 over the grades, 1677.3 in the
totals row, and the matching mix effect -160.7 against 0. The total stays the formula at its level, as in DAX, where the analyst who wants the sum writes
SUMX over the grades (here a nested measure with `agg: rate` or `agg: mix`, docs/design/change.md); the note compares the two numbers of the answer, as ROWS_ABOVE_TOTAL does. A share alone, or times a number, adds up to its total.

## Rounded rows beside a rounded total (`TOTAL_ROUNDED`)

Revenue in whole euros by country and channel adds up to 927,142 and its total says 927,141. Both are right (docs/design/rounding.md, decision 4), and the first reader with a calculator
reports a bug. The note is said when the two numbers of the answer differ, for a sum only: the rows of an average were never to be added up. A difference larger than the rounding of
the rows can make is something else, and is not explained by this note.

## A sum of distinct counts (`DISTINCT_SUMMED`)

Reach per day added up gave 13.3 M for 6.1 M people. `running(reach)` had its note (`RUNNING_NOT_ADDITIVE`), the nested sum had none. The sum may be
meant (player-days), so it is answered and the distinct count is said beside it. Whether the two differ is a matter of the data (a customer has one
country), so the distinct count is counted: one more statement of the same measure without `per`, beside the answer in the statement `run` sends. It costs
about what asking that measure costs, and only a request with such a sum pays it. A sketch would be cheaper and could not say "3 for 5" of small data truly.

How it is counted: `statement_warned.py` writes one sub-select of one row per count, the probe (`probe.py`) crosses them to the answer, `warned.py` says
the note. A new count of this kind is a class there and a function beside `_summed_distinct`.

## Empty values an average skips (`EMPTY_SKIPPED`)

Every tool averages the values there are, as SQL does, and none says how many rows had none. An average delivery time over the delivered orders
says nothing of the 30 % still on the way. The note is said from 5 % of the rows on: below that a mean moves little whatever the missing values are (the
rule of thumb of Schafer, 1999: a missing rate of 5 % or less is inconsequential), and most columns have a few. The share is of all the rows of the
answer, not of each: a note per row would be noise. One group is named, the least covered (23 Dec 2026): the average pay of a department was over 22 % of its staff
beside others over 90 %, and "36 % of the rows" of three departments did not say which. Groups without any value are empty in the answer and need no word. `avg(CASE WHEN paid THEN amount END)` is a filter written as a value, so it has none.

The part that computes the average counts the values too, one more aggregate in the same GROUP BY; the probe adds the counts up.

## Ties at a trim's cut (`TIED_AT_CUT`)

"The richest 1 %" of 10,834 players are 109, and 110 were kept: five hold exactly the balance the cut falls on. The rule stays (an entity at the threshold is
neither above nor below it, section 6), the note says what it did. With a score that is a small count (orders per customer) such a tie is usual and large: "the top fifth"
may leave out 5 %, which is what the reader has to know.

The condition is exact: the last unit on one side of the cut by rank and the first on the other have one score. The place of a quantile q in n scores,
q (n - 1), is compared in whole numbers (q as a fraction): 0.07 * 100 in floats is above 7. Read from the scores of the trim, a CTE the answer has already.

## Ties at `limit` (`TIED_AT_CUT` too)

"The three best rooms" where the third has as much as two others. Power BI's TOPN returns all of them, more rows than asked; SQL's LIMIT, Cube and this engine keep the
number and break the tie, here by the keys of `by`. The number of rows is what a caller of `limit` relies on, so the tie is said, not kept. The statement `run`
sends reads 1000 rows past the limit and counts there: the database's top-n sort stays one, where a window over every row of a large answer would not. A `sort`
by keys alone has no note: cutting a list in the order of its names hides no equal value. With a totals row `limit` cuts inside one of the statements
stacked: that one is asked again for the 1000 rows past its limit, over the CTEs the answer has. With subtotals, which `limit` counts the breakdown's rows among, nothing is counted.

## A like-for-like column beside a plain one (`SAME_ENTITIES_PARTLY`)

`register@same_entities(-121, day)` counts the schools that report on both days, `students@shift(-121, day)` beside it every school of the snapshot: 947,370 and
1,079,253, a gap that reads as a change. The word stands on one measure and cuts that one, as a filter argument of DAX's CALCULATE does, so nothing is cut silently in the
other. Said for another fact with entities only: two measures of one fact, one of them like for like, are the comparison itself (who is missing is their difference).

## The same days by two dates (`PERIOD_CUTS_TOO`)

"Tickets opened in April that were ever on hold", asked as `filters: {opened_on: April}` and `period: April`, is 1,366 for 1,529 on the incident log of `bench/support`:
`period` cuts the changes by the day of the change, so a ticket put on hold in May is lost. Three of three runs of an assistant wrote both. The answer is what the request
says, so no number changes. Said only when the two spans are the same days: opened in April and changed in May is a question of its own. Not said of `cohort` beside
`period`, a common question ("this April's revenue of the customers of April") whose words name both.

## The order of the notes

An answer about cohorts had up to seven notes in the order the statement was built, and a reader stopped before the one that mattered. `engine/notes.py` puts first what makes
a number wrong or loses rows (a repeated key, a sum repeated, a filter that matches nothing), then what is not final (`DATA_ENDS`, `PARTLY_LIVED`), then the rest, then how a
number is read where nothing is wrong with it (`AFTER_AS_OF`, `NOT_RANKED`, `STATE_DAY`). Within a group the order is as before.
