# Design: cumulative measures and payback

The rules are in SEMANTICS.md, section 5 ("Calculations over the answer"); the key in
docs/reference.md (`formulas`); docs/formulas.md, "Formulas in a request".

## What was there

Cumulative measures needed nothing new. Two kinds exist and cover what the other tools have:

| tool | cumulative measure | here |
|---|---|---|
| MetricFlow `type: cumulative`, `window: 7 days` | a trailing window of the base measure, counted from the rows | `@last(7, day)` |
| MetricFlow `grain_to_date: month`, no window (all time) | from the start of the grain (of the data) | `@to_date(month)`, `@to_date` |
| Cube `rolling_window: {trailing: unbounded}`, `{type: to_date, granularity: month}` | the same | the same |
| Amplitude's revenue LTV, a cohort report's cumulative LTV | the sum of the steps so far, along days of life | `running(arpu)` by `life_week` |
| DAX `DATESYTD`, `TOTALYTD` and a running total over the visual (`WINDOW`, visual calculations) | both kinds | both |

A window counted from the rows is right for distinct counts (buyers so far); `running(x)` adds the values of the rows of
the answer, right for sums and ratios with a repeated denominator (cumulative revenue per customer of a cohort). A
measure of the model can be either (`ltv: {expr: "revenue@to_date"}`, or `running(...)` in a formula). MetricFlow's
`period_agg` (which day of a coarser row a cumulative metric is read on, `first` by default) has no counterpart: a
window here always ends on the row's last day, as Cube's and DAX's do.

## Payback: how others do it

| source | definition |
|---|---|
| ChartMogul, The SaaS CFO | CAC payback = CAC / (ARPA × gross margin), in months: a ratio of measures, expressible already as a derived measure |
| Equals, Point Nine, Ordergroove (cohort method) | for each acquisition cohort, the first month at which the cumulative gross profit per customer reaches the cohort's CAC; captures ramp-up that the ratio misses |
| Amplitude, Mixpanel | no payback; Amplitude's LTV chart shows the cumulative revenue per user by day of life, payback is read off it by eye |
| MetricFlow, Cube, Looker, Malloy | nothing built in; a running total is computed, the crossing is found outside |

## What we took

The cohort method, as a calculation over the rows of the answer next to `running`, `first` and `rank`:
`payback(x, target)` is the first value of the key the calculations go along (the step of life of `by`, else its first
date or cohort) at which `running(x)` reaches the target of that row (`>=`, both known), for each value of the other keys; it
repeats in every row of the series, as `first(x)` does, and is empty when no row reaches it.

```python
{"formulas": {"payback_month": "payback(arpu, cac@total(life_month))"}, "measures": ["payback_month"], "by": ["life_month", "cohort_month"]}
```

Decisions:

1. "Reaches" is `>=`: a cohort whose running revenue equals its cost has paid back (0 >= 0: a channel without cost pays
   back on its first step).
2. The target is a value of each row, not a constant of the series: a number, a cost repeated over the steps
   (`cac@total(life_month)`), or a running cost (`running(spend) * 3`), so "the day the revenue so far covers the spend
   so far" is the same function.
3. The first crossing, not the last: a series that crosses and falls back still paid back on the first step.
4. `x` may not hold `running`, `first`, `rank` or `payback` (it is summed along the rows itself); the target may.
5. The value is the key's own value: a step of life (3: the third month of life) or the date of the period (2026-01-23).
6. As for the other calculations: refused without a date, cohort or step of life in `by`; empty in the totals row and in
   `is_other`, with the note `CALC_NOT_IN_TOTALS`.
7. The key the calculations go along is the step of life of `by` wherever it stands (the first one, with two), else
   the first date or cohort (now the finest date, else cohort: calculations-over-rows.md). Decided for payback; `running`, `first` and `rank` follow the
   same key, so that a running LTV next to a payback is the series the payback was read on. Before, it was the first date, cohort or step of life, so `by: [cohort_month,
   life_month]` went along the cohorts (the running revenue of the cohorts of each month of life) and only
   `[life_month, cohort_month]` gave a cohort's payback. A cohort's life is what a running total, a payback, a first step
   and a rank by step are read along in every retention and LTV report (Amplitude, Mixpanel, the cohort method of
   payback), whatever the order of the columns; the order of `by` is about how rows are shown, not what they mean. Tools
   with general calculations over a table let the user pick the direction (Tableau's "compute using", DAX visual
   calculations' axis, Looker's table calculations go down the rows, across a pivot with `pivot_` functions); there is
   no key for it here until a model asks for one (a running total along the cohorts of a step of life).

The SQL: a window cannot read another, so the running sums and the targets are columns of a CTE over the answer's rows
(`w`), and the payback is `min(CASE WHEN running >= target THEN key END) OVER (PARTITION BY the other keys)` over it.
Still one statement.

## Payback in `having`, and as a measure of the model (15 Dec 2026)

`having` on a payback

"Paid back by March" and "within 6 months of life" are conditions on a payback's value. Until now a payback along a
date or a cohort took only `empty` in `having` (its value is a date, and `having` compared numbers), and one along a
step took numbers without a test saying so. Now the value of the other kind is what is compared:

| payback goes along | its value | `having` compares it with | example |
|---|---|---|---|
| a step of life or of an axis (`life_month`, `course_week`) | the step, a number (0: the first month of life) | numbers | `{"between": [null, 5]}`: within 6 months of life, the months 0 to 5 |
| a date or a cohort key (`month`, `cohort_month`, `day`) | the period's first day, a date | dates, `YYYY-MM-DD` | `{"lt": "2026-04-01"}`: paid back before April |

As in `filters` on a dimension whose values are dates, a date is the text `YYYY-MM-DD` (JSON has no date) and reaches
SQL as a DATE literal (`_lit`), which each dialect writes its own way (Oracle `TO_DATE` with its format, Trino a typed
literal: it compares no DATE with a VARCHAR). The value is the key's own: a month is its first day, so "by March, March
included" is `{"lt": "2026-04-01"}` or `{"between": [null, "2026-03-01"]}`. Any day may be given (`{"lt":
"2026-03-15"}` keeps the paybacks in months that start before the 15th): a plain comparison of dates, no rounding to the
key's period. A value of the other kind is refused with what to write instead (a number against a month, a date against
a step), as `filters` refuses a value that is not of the dimension; the kind is known only once `by` is (the same
formula goes along a step in one request and along a month in another), so the request reads both kinds and the
statement refuses the wrong one. SQL's HAVING and DAX's FILTER compare a
date with a date, as here.

### A payback per cohort, whatever `by` is

`payback(x, target)` in `formulas` goes along the step of life of `by`: the request must break down by `life_month`
to get it, and the row of a cohort repeats it in every month. A pack wants "the month of life a cohort pays back" as a
measure, in a report by cohort month only, by channel, or in a totals row.

| tool | a value read along a series inside a measure |
|---|---|
| DAX | an iterator over the steps: `MINX(FILTER(ADDCOLUMNS(VALUES(LifeMonth), "ltv", [Running ARPU]), [ltv] >= [CAC]), LifeMonth)`: the measure walks the steps itself, in any visual |
| Tableau | not possible: table calculations work at the level of detail of the view only, and a level-of-detail expression cannot hold one |
| Looker, MetricFlow, Cube | none: a running total is a query's, the crossing found outside |

DAX's way is what this project already has as a nested measure: `per` names the groups an inner answer is broken down
by, and `agg` reads them. A payback per cohort is a nested measure per the step of life over a formula with `payback`:

```yaml
measures:
  payback_curve: {expr: "payback(arpu, cac@total(life_month))", description: "along the months of life of each row of a request by life_month"}
  cac_payback_month: {of: payback_curve, per: life_month, agg: max, description: "the month of life a cohort's revenue per customer covers its CAC"}
```

In each row of the answer the inner answer is broken down by the row's keys and `life_month`; `payback_curve` there goes
along the months of life (the step of the inner `by`) and repeats the first one that reaches the target in each of them;
`max` reads it (`min` too: one value). So the measure in a row R is the payback of the request whose `by` is R's keys
and `life_month`: by `cohort_month`, each cohort's month; by `channel`, the payback of all the customers a channel
brought (their running revenue per customer against their CAC, the cohorts pooled); in the totals row, the payback of
everybody. That is the formula's own definition read in the row's context, nothing new to learn; a row whose series
never reaches the target is empty, as the formula is.

What it needed:

1. **The model check of `per` a step of life** refused a base measure without a day of life anywhere under `of` (here
   `spend`, under `cac`), since its groups would be empty. A reference that takes the step out of its breakdown
   (`cac@total(life_month)`, `@total`, `@by(...)` without it) is the row's value repeated over the steps, not counted by
   them: such base measures are left out of the check now. When every base measure under `of` is taken out, there is
   no group at all, and the model is refused.
2. **A breakdown by another step or axis** would make the inner statement go along that one (its first step), not
   `per`: a nested measure per a step over a formula that goes along the rows (running, payback, ...) is refused then,
   with the key to leave out. By the same step it goes along, the inner answer is the request's own and the value is
   the formula's.
3. Nothing in the inner statement: it already computed calculations over its rows (the same compiler), and young
   cohorts, `cohort`, `period`, `as_of`, filters and min_group's merge apply as in any nested measure. As with the
   formula, a series by a key that is not a cohort (`channel`) needs `cohort` (the anchors followed) to have steps every
   cohort has lived: without it the youngest cohort is `as_of` itself and the answer says so (`LIFE_UNBOUNDED`).

The pack `acquisition` has the two measures (and keeps the saved request `cac_payback`, which shows the curve).

Not built: a fractional payback (7.5 months, interpolated between the steps).
