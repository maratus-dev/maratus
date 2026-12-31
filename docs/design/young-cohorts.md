# Design: cohorts too young for a life window

The rule is in SEMANTICS.md,
section 4 (after the windows over a life window); the notes `AFTER_AS_OF` and `LIFE_MIXED` in docs/reference.md.

## What was wrong

`"buyers@life(1, 89) / nullif(new_customers, 0)"` by `cohort_month`, `as_of` 2003-01-08: November 2002 (213 new
customers, none has lived 90 days) gave 0.0. The life window kept no row of November, and a count over no rows is 0, so
the measure read as "nobody came back", where nothing is known yet. Asked alone, `buyers@life(1, 89)` had no row for
November; next to `new_customers` (which has rows there) it had 0. A window over a life window
(`retention@D30@last(7, day)`) already gave empty after the last cohort day old enough, with a note: the plain life
window did not.

## How others do it

| tool | what it does with a cohort that has not lived the interval yet | what we took |
|---|---|---|
| Amplitude retention | the cell is not shown (incomplete data is marked); the average over cohorts counts only those that completed the interval | empty, not 0 |
| Mixpanel retention | an incomplete period is drawn apart (dashed) and left out of the weighted average | empty, not 0; a note |
| DAX (SQLBI, "hiding future dates") | a measure returns BLANK for periods with nothing known yet, not 0 | empty, as `AFTER_AS_OF` already does for windows and states |
| MetricFlow | a metric has no value without rows (0 only with `fill_nulls_with`) | — |

## Decisions

1. A life window without a window over dates is empty in an answer row whose cohorts are all too young: its cohort key
   or calendar key (the cohort date over a life window) starts after `as_of` − (b − 1), or `period` or `cohort` does.
   The same day as the windowed case, so the two agree.
2. A row partly old enough (a cohort month whose first days are old enough) keeps its value over the old enough days:
   The tour's "only cohorts that have lived the window" (docs/tour.md) is unchanged.
3. The note `AFTER_AS_OF` names the day, when rows of other measures (or of the date spine of `period`) may be there;
   a request with the life-window measures alone has no such rows, and decision 5 speaks.
4. A formula of the request whose measures have different life windows (or one and none) gets the note `LIFE_MIXED`:
   in a row with cohorts too young for the longest window, its sides count different cohorts (October 2002 above:
   16 buyers among the 43 who lived 90 days, divided by all 145). The formula is still computed: putting the window on
   both sides is the analyst's choice, and some mixes are meant (cost of every day against revenue of old cohorts).
   Only request formulas: a model's derived measure is written once, by its author.
5. What is left out is said even where no row stands empty. `spend@D30` alone by `cohort_month` ended with
   the last month old enough, and without a cohort key it was a number of the older customers alone, both without a word;
   before, a request of the life-window measures alone had no note. The note is `YOUNG_COHORTS`, whose meaning (cohorts too young for
   the window are left out) covers it, not `AFTER_AS_OF`: that one says a measure is empty in rows of the answer, and the MCP
   server and the worked examples act on it as on an answer without a value. One note per last day old enough; an instance that `AFTER_AS_OF`
   or `PARTLY_LIVED` speaks of is not named again (when `run` drops a `PARTLY_LIVED` because the answer has no row it names,
   this note takes its place). But for the cohorts after the row `PARTLY_LIVED` names: `retention@life(1, 30)` alone by
   `cohort_month` as of 20 April ends with March, named as a part, and April had neither a row nor a word. Where the answer has no row
   after the one named, this note says who came after that month.
   A note on every `@D30` would say nothing, so `run` keeps it only when a life starts after that day by the data profile
   (the last day of a fact on the entity's table dated by the anchor). Filters are not looked at. Without such a fact, without a
   connection or in `compile` the note is the rule. A feature table has none: it would be a note for each of its dates.
