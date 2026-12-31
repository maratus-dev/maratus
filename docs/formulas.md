# Formulas, forecasts, plans

Formulas of a request and the functions over its rows, a plan against fact, measures a request defines. [Back to the README](../README.md).

## Formulas in a request

A request may compose measures the model does not have, as derived measures of that request only:

```python
engine.show({"formulas": {"roas_d7": "revenue@D7 / nullif(spend, 0)", "margin": "revenue - spend"},
             "measures": ["roas_d7", "roas_d7@paid", "margin"], "by": ["cohort_month"], "sort": "margin"})
```

A formula is named in `measures`, `sort` and `having` like a measure, and a modifier on it goes down to its measures
(`roas_d7@paid`), as on a derived measure of the model. Since it comes from outside, a formula holds only arithmetic and
comparisons over measures (with modifiers), other formulas of the request and numbers, with `nullif`, `coalesce`,
`greatest`, `least`, `abs`, `round`, `power(a, b)`, `sqrt`, `ln`, `exp`, `CASE` and `BETWEEN`: no columns, casts, other
functions or subqueries, and its SQL is rebuilt from the parsed formula, not pasted. Outside their domain `power`,
`sqrt`, `ln` and `exp` give an empty value, not an error; a formula with one has no interval. The only texts are the
words a `CASE` gives, `CASE WHEN revenue > 100000 THEN 'big' ELSE 'small' END`: a label as a column, filtered by
`having` and ordered by `sort`. A model's formulas are trusted SQL and may do more.

A division in a formula (the request's or the model's) is empty where its divisor is 0 or empty, on every database, as
DAX's `DIVIDE` and MetricFlow's ratio metrics: `orders / (orders - orders@paid)` is empty in the row `paid`, where
DuckDB alone would give `inf` and PostgreSQL an error. `//` and `%` too. `nullif(b, 0)` is no longer needed, and
changes nothing where it is written.

A formula whose measures have different life windows, or a life window on one side only
(`buyers@life(1, 89) / nullif(new_customers, 0)`), divides different cohorts in a row with cohorts too young for the
window: the answer says so (`LIFE_MIXED`), for a formula of the model and a share (`revenue@share(D7)`) as well. Put the
window on every measure, or on the whole formula as on a measure of the model (`retention@life(1, 89)`).

A formula adds, subtracts and compares only like with like. A base measure may say its unit (`unit: EUR`, `unit:
items`); `revenue + items` is then refused, as `revenue_eur - revenue_usd`, while `revenue / items` is a price in EUR /
items and `price * items - revenue` is EUR again. Without units the engine still knows a count (`count`,
`count_distinct`, a funnel's step) from a value (any other aggregate): `revenue + orders` is answered with the note
`UNITS_MIXED`, since a sum of a column of ones is a count the engine cannot tell. A number fits any unit (`revenue -
100`), `@share` and `@relative_change` are pure numbers, and a funnel's times carry their unit (hours minus minutes is refused).

These functions of a formula (the model's or the request's) work over the rows of the answer, still in one statement
(DAX's visual calculations, Tableau's table calculations):

- **`running(x)`**: the sum of x so far along the step of life (or the key of an axis) of `by` wherever it stands, else its finest date, else cohort (by `[year,
  month]`, and by `[year, month_of_year]`, the months: the year is only a name of the month), for each value of the other keys: cumulative LTV by `life_week`,
  revenue to date by `month`
- **`running(x, key, ...)`**: the same, restarting only on these keys of `by` (DAX's Reset): by `[category, month, item]`, `running(revenue, category)` goes
  along the months and, within each, the items of a category; year to date by month is `running(revenue, year)` by `[year, month]`
- **`first(x)`**: x in the first row along it: `retention / first(retention)` is retention relative to the first step
- **`previous(x)`, `next(x)`**: x in the row before (after) along it, for each value of the other keys; empty in the first (last) row: month over month is
  `revenue - previous(revenue)`, retention relative to the step before is `buyers / nullif(previous(buyers), 0)`; `previous(x, 12)` is twelve rows back; keys
  after x restart them as `running`'s (and `first`'s)
- **`streak(c)`, `current_streak(c)`**: for how many periods in a row up to this one the condition has held (`streak(late_share > 0.3)`): a period without rows
  ends the run, the unfinished one is empty; `current_streak` is the run still going. The longest run per route is a nested measure over it
  ([why](design/streaks.md))
- **`rank(x)`**: 1 for the largest x among the rows of the same date or step of life along it: the place of a country in its month, of a cohort in its week of
  life; `rank(-x)` ranks the smallest first. Of the whole answer without a date, or when it is the only key of `by` (months against each other), or when the
  other keys are longer periods or parts of it, in any order (the place of a month in its quarter is `rank(x, quarter)`)
- **`rank(x, all)`**: 1 for the largest x among every row of the answer, the best (month, country) pair; in a subtotal row among the rows of its level
- **`rank(x, key, ...)`**: 1 for the largest x among the rows with the same values of these keys of `by`: `rank(margin, category)` is the place of a class
  within its category
- **`rank(x, ..., all_levels)`**: with `subtotals` or `totals`, 1 for the largest x among the rows of every level at once (SQL's `rank()` over a `GROUP BY ROLLUP`): a category's subtotal ranks with its items, a row that adds the category up with the other rows that do (not with the items of an empty
  category: `GROUPING()` in `PARTITION BY`); `having` on it keeps rows of every level; ranked before `limit` cuts the rows
- **`payback(x, target)`**: the first date, cohort or step of life along it at which `running(x)` reaches the row's target, for each value of the other keys
  (repeated in their rows; empty when never reached): the month of life a cohort's revenue per customer covers its CAC
- **`average(x)`, `average(x, w)`**: the average of x over the cohorts (the `cohort_` keys of `by`, else its calendar keys) whose row is complete, for each
  value of the other keys (by `cohort_month` and `cohort_week` at once, over the cells of both), weighted by w when given: the bottom row of a triangle,
  `average(retention, new_customers)`
- **`complete(x)`**: true in a row where every cohort has lived x's life windows whole by `as_of`, false where a part of one has ([cohorts](cohorts.md#the-cohort-triangle)); true without a life
  window
- **`lived(x, w)`**: the share of the row's cohort, counted by w, that has lived the life window of x by `as_of`: `lived(arpu@D30, new_customers)` is
  `new_customers@D30 / nullif(new_customers, 0)` written out (Amplitude's "n of N users"): 1 in a row all of whose cohort lived the window, a fraction where a
  part has ([cohorts](cohorts.md#the-cohort-triangle)); only the life windows of x are read (its other modifiers are not), and life windows of w are replaced by x's
- **`forecast(x, n, method, ...)`**: x in the periods fitted, an estimate in the n periods from the first one that is not whole (flagged `is_forecast`), along
  the date key of `by`, for each value of the other keys: `moving, k` the average of the last k values, `smooth, alpha` simple exponential smoothing, `holt,
  alpha, beta` Holt's linear trend, `winters, alpha, beta, gamma` and `winters_mul, ...` Holt-Winters' additive and multiplicative seasons (a season of 7 days,
  52 weeks, 12 months or 4 quarters), `linear` the least-squares line (below); the benchmarks `naive` (the last value), `drift` (plus the average step),
  `snaive` (the same period of the last season); `linear_season` (the line with a level for each period of the season), `log_linear` (a constant rate of
  growth); `theta, alpha` (simple smoothing plus half the line's slope); `croston, alpha` and `croston_sba, alpha` for values that are mostly 0; `damped, alpha,
  beta, phi` (Holt's trend damped); `auto` in place of the factors chooses them (`holt, auto`); `auto` in place of the method chooses it for each series by a
  backtest (`forecast(x, n, auto)`, the column `<measure>__method`)
- **`forecast_low(x, n, linear)`, `forecast_high(...)`**: the bounds of the 95 % prediction interval in those periods (`forecast_low(x, n, linear, 0.9)`: 80, 90
  or 99 % too), of the lines (Student's t), of the benchmarks (Hyndman's table 5.2) or of smoothing (`smooth`, `holt`, `damped`, `theta`, `winters`: Hyndman's
  closed forms from the one-step errors)
- **`backtest_mase(x, h, method, ...)`, `backtest_mae`, `backtest_mape`**: the error of a forecast method on the series' own last h whole periods, held out:
  fitted on the periods before them, its estimates of the h against their values; MASE scales it by the mean step from one period to the next (below 1: better
  than the naive forecast), MAPE is a fraction (empty with a 0 held out); the same in every row of the series
- **`zscore(x, n)`**: x minus the mean of the n rows before it along it (not the row itself), over their sample standard deviation, for each value of the other
  keys; empty until n rows are behind it and where they do not vary
- **`zscore(x, n, mad)`**: the same from the median, over 1.4826 times the median absolute deviation: an outlier in the window moves neither (the modified
  z-score)
- **`anomaly(x, n, k)`, `anomaly(x, n, k, mad)`**: true where that score is above k or below -k, false where it is not: `"having": {"spike": true}` keeps the
  unusual days; `anomaly(x, n, k, above)` (`below`) flags one side only: a jump in refunds, not a quiet day
- **`expected(x, n)`, `expected_low(x, n, k)`, `expected_high(x, n, k)`**: the band of that flag, for a chart: the mean (with `mad`: the median) of the n rows
  before, minus and plus k deviations; a value exactly where `anomaly(x, n, k)` has one, so the flag is true exactly outside the band
- **`survival(x)`, `survival(x, n)`**: the Kaplan-Meier curve along the step of life over the cohorts: the product, up to the row's step, of each step's share
  of x kept from the step before among the cohorts that have lived it; n is x before the first step (the cohort size); without n it starts at 1
  ([below](cohorts.md#the-cohort-triangle))
- **`projected(x)`, `projected(x, tail, n)`**: x where the cohort has lived the cell; in the cells it has not (rows the answer adds, `is_estimate`), the
  chain-ladder estimate from the older cohorts' growth; with a tail, n steps more past the largest found, from the fitted tail factor; in a total row the sum of
  the cells under it ([below](cohorts.md#the-cohort-triangle))
- **`survival_low(x[, n])`, `survival_high(...)`, `projected_low(x)`, `projected_high(x)`**: the 95 % band (a level last: 0.8, 0.9, 0.99 too) of the curve,
  Greenwood's, and of the estimates, Mack's standard error of the chain-ladder ([below](cohorts.md#the-cohort-triangle))
- **`elapsed(key)`, `elapsed(x, key)`**: the share of the row's period of a calendar key of `by` gone by `as_of`: 0 before it, 1 once it is over, in between
  evenly by its days (`elapsed(month)`: 15 / 31 on 15 March) or by x's profile a year back (`elapsed(revenue, month)`: revenue of 1-15 March last year over all
  of last March); the plan to date, the pace and the run rate are written with it ([below](#plan-against-fact))
- **`shrunk(x, n)`, `shrunk(x, n, key, ...)`, `shrunk(x, n, all)`**: the rate x / n **shrunk** towards the rate of the rows beside it (of the same date; `by` without another key: of
  every row; or of the same values of the keys named; with `all` of every row, whatever its date): a group of 5 with 3 conversions pulled most of the way to the pooled rate, a group of 5 000 left near its
  own. Beta-binomial empirical Bayes, its prior fitted to the rows by the method of moments, in closed form ([below](statistics.md#is-it-noise)); empty where n
  is 0 and in the totals row

`running` adds the values of the rows: right for sums and counts, not for distinct buyers (`buyers@to_date(year)` counts
them over the span). `previous` is the row before among the rows of the answer: with `fill` (the default) the period
before, empty or not; with `"fill": false`, the last period with data (SQL's LAG, DAX's PREVIOUS). `having` keeps rows
once these are computed. The subtotal rows of a level are computed among the rows of that level: a rank there ranks a
category among the other categories (Power BI's rank within the parent), and `running`
goes along the months of the level; in a level without the key they go along, and in the totals row, they are empty,
with a note. A rank in the totals row is 1: the one row of its level, as SQL's rank over a ROLLUP gives it.

**Forecasts.** *Experimental ([what that means](reference.md#the-core-and-what-is-experimental)).*

A forecast is fitted on the whole periods of `period`: those where every day is counted and known. As of 10 April by
month that is January to March; April holds ten days, so it is forecast, not fitted (Tableau leaves the last period out
by default), and its actual part stays in the measure's own column. The same holds for whatever else cuts a period:
`period` ending in February as of 30 April (the forecast starts in March, not in May: the rows `fill` adds in between
are not months without orders), a fact with a `watermark` loaded up to 9 March (it starts in March), a `period` that
starts on the 15th (that month is not fitted), and a life window (`revenue@D30` as of 30 April: April's cohorts have
not lived 30 days, so April is forecast). It fills the n periods from the first one that is not whole, adding their
rows past the end of `period` when it ends before (a note says so); every measure still counts the days of `period`
only, so a measure next to a forecast has the value it has alone (empty in the rows added); the column `is_forecast`,
after the measures, marks the rows a forecast fills, and a note (`FORECAST`) says which values are estimates and by
what. `zscore` and `anomaly` read the same whole rows: a part of a period is not scored, and a score that would read
it is empty. Smoothing skips a period whose value is empty (an average over no rows); the line puts each value at its period's place.

Holt-Winters takes its season from the grain of the date key: 7 days, 52 weeks (Tableau takes 13, a quarter; here a
week's season is a year, as a month's), 12 months, 4 quarters; a year has none and is refused. Its first state comes
from the first two seasons (the mean of the first the level, the change to the second the trend: Hyndman's simple
initialisation), so `period` must hold two seasons fitted. With `auto` in place of the factors, each series gets the
set among 0.1, 0.2, ..., 0.9 with the smallest sum of squared one-step errors (Tableau and statsmodels optimise; an
optimiser is no statement), in the columns `<measure>__alpha` (`__beta`, `__gamma`) and the note `FORECAST_FACTORS`.
The bounds of smoothing come from the mean squared one-step error and Hyndman's closed forms, those of the multiplicative
seasons from the variance of its model with relative errors (ETS(M,A,M), carried period by period); a moving average has
none and is refused. These run over the rows of each series, a step per period,
in the same statement (a recursive CTE, or a fold over an array on ClickHouse and Trino): docs/design/forecasts.md.

The season can be **found in the data** instead: `season, auto` after the factors of a method with a season
(`forecast(x, n, winters, auto, season, auto)`, `forecast(x, n, snaive, season, auto)`) tries every length from 2 to a third
of the whole periods (60 at most) on each series, a line with a level for each place in the season, and keeps the one of
the smallest corrected Schwarz criterion: the length is in the column `<measure>__season` and the note `FORECAST_SEASON`,
empty where the line alone fits best (the method is then its form without a season). Six whole periods at least.

The benchmarks every forecast is measured against are there too, closed forms with their intervals (Hyndman and
Athanasopoulos, "Forecasting: Principles and Practice", table 5.2): `naive`, the last value; `drift`, the last value
plus the average step from the first one; `snaive`, the value of the same period of the last season (the season from
the grain, as Holt-Winters'). `linear_season` fits a slope and a level for each period of the season in one least
squares (seasonal dummy variables, with the regression's interval); `log_linear` fits the line of the logarithm, a
constant rate of growth taken back through exp (the median; a series with a value at or below 0 has none). `theta,
alpha` is the theta method (simple smoothing plus half the line's slope, Hyndman and Billah), `croston, alpha` Croston's
method for intermittent sales (the sizes and the gaps between them smoothed apart; `croston_sba` with Syntetos and
Boylan's correction; no interval: no model has it as its forecast), and `damped, alpha, beta, phi` Holt's trend damped
(φ from 0.8 to 0.98 with `auto`, in `<measure>__phi`). `croston, auto` chooses two factors, one for the sizes and one
for the gaps, each from 0.10 to 0.30 (statsforecast's `CrostonOptimized`; the columns `__alpha` and `__beta`).

Which to trust: a **backtest** holds out the series' last h whole periods, fits the method on the periods before
them and compares its estimates with what happened (fpp3's test set, Tableau's quality from the MASE). A column per
method, the error of each series in its rows:

```python
engine.show({"formulas": {"by_naive": "backtest_mase(revenue, 3, naive)", "by_drift": "backtest_mase(revenue, 3, drift)",
                          "by_holt": "backtest_mase(revenue, 3, holt, auto)", "by_theta": "backtest_mase(revenue, 3, theta, auto)"},
             "measures": ["by_naive", "by_drift", "by_holt", "by_theta"], "by": ["week", "channel"], "period": "last 26 weeks",
             "as_of": "2026-04-30"})
```

One fold rests on h periods; `backtest_mae(x, 3, drift, folds, 4)` holds out the last 12 periods three at a time, each
fold fitted on every period before it, and averages the four errors (statsforecast's `cross_validation`).

Or let each series choose: `forecast(x, n, auto)` (Tableau's model type "Automatic") runs that backtest for `naive`,
`snaive`, `drift`, `linear`, `log_linear` and `linear_season` on the last n whole periods (at most half of them),
forecasts with the one of the smallest error, fitted again on every period, and names it in the column
`<measure>__method` (the note `FORECAST_METHOD`); ties go to the simpler method, and one that cannot run on a series (too
few seasons, a value at or below 0 for the logarithm) leaves the race. `forecast_low(x, n, auto)` and `forecast_high`
are the interval of the method chosen. `forecast(x, n, auto, smoothing)` runs `smooth`, `holt`, `damped` and `winters` in
the race too, their factors chosen by the grid (a statement of many more rows: every grid runs twice), the factors of the
method chosen in `<measure>__alpha`, `__beta`, `__gamma` and `__phi`.

```python
engine.show({"formulas": {"smoothed": "forecast(revenue, 3, holt, 0.5, 0.3)", "trend": "forecast(revenue, 3, linear)",
                          "low": "forecast_low(revenue, 3, linear)", "high": "forecast_high(revenue, 3, linear)",
                          "chosen": "forecast(revenue, 3, holt, auto)", "chosen_high": "forecast_high(revenue, 3, holt, auto)"},
             "measures": ["revenue", "smoothed", "trend", "low", "high", "chosen", "chosen_high"], "by": ["month"], "period": "last 12 months",
             "as_of": "2026-04-30"})
```

A z-score judges a row against the rows before it, never against itself: inside its own window a spike pulls the
mean up and widens the deviation (with five rows its score could never pass 1.79). A note (`ANOMALY`) says how each
score or flag was decided (docs/design/anomalies.md). The band draws the same rule as two lines around the expected
value, as the "expected range" of Power BI's anomaly detection:

```python
engine.show({"formulas": {"z": "zscore(orders, 28)", "spike": "anomaly(orders, 28, 3, mad, above)",
                          "low": "expected_low(orders, 28, 3, mad)", "high": "expected_high(orders, 28, 3, mad)"},
             "measures": ["orders", "z", "spike", "low", "high"], "by": ["day", "channel"], "period": "last 90 days",
             "as_of": "2026-04-30"})
```

CAC payback per cohort, as the cohort method of SaaS reports counts it (the first month whose cumulative revenue per
customer covers the cost of acquiring one), and the first day the revenue so far covers three times the spend so far:

```python
engine.show({"formulas": {"ltv": "running(arpu)", "payback_month": "payback(arpu, cac@total(life_month))"},
             "measures": ["ltv", "payback_month"], "by": ["cohort_month", "life_month"]})       # along the steps of life, wherever in `by`
engine.show({"formulas": {"day": "payback(revenue, running(spend) * 3)"}, "measures": ["day"], "by": ["day", "channel"], "period": "last 30 days", "as_of": "2026-04-30"})
```

The target is a value of each row: a number, a cost repeated over the steps (`@total(life_month)`), or a running total
itself. `having` compares a payback with what it is: a step along steps of life (`{"between": [null, 5]}`, paid back
within 6 months of life: the months 0 to 5), a date along months or cohorts (`{"lt": "2026-04-01"}`, paid back before April). As a measure
of the model, whatever `by` is, a payback is a nested measure per the step of life over the formula: in each row it is
the payback of the request broken down by the row's keys and the step (by cohort month alone, each cohort's month; by
channel, the channel's cohorts pooled; in the totals row, everybody's), the acquisition pack's `cac_payback_month`:

```yaml
measures:
  payback_curve: {expr: "payback(arpu, cac@total(life_month))"}
  cac_payback_month: {of: payback_curve, per: life_month, agg: max}
```

```python
engine.show({"measures": ["new_customers", "cac_payback_month"], "by": ["cohort_month"], "having": {"cac_payback_month": {"lt": 6}}})
```

A cumulative measure needs no function: `revenue@to_date` (all time), `@to_date(month)` and `@last(n, unit)` are
MetricFlow's cumulative metrics and Cube's rolling windows, counted from the rows.

## Plan against fact

A plan, a budget or bookings for next month are known before their day. `ahead: true` on such a fact says so: `as_of`
does not cut its rows (nothing else of the request changes), while `period`, the calendar keys and the filters still
do. Every other measure still reads up to `as_of`, so as of 15 March a month's plan stands next to the revenue of its
days so far, and April's plan next to an empty revenue (`AFTER_AS_OF`), not 0:

```yaml
tables:
  countries: {key: country}
facts:
  orders:     {table: orders, date: order_date, joins: {countries: country}}
  plan_month: {table: plan_month, date: month, ahead: true, joins: {countries: country}}   # a row per month and country, dated on the 1st
measures:
  revenue:      {fact: orders, agg: sum, expr: amount}
  revenue_plan: {fact: plan_month, agg: sum, expr: amount}
```

The pace of a period is the share of its plan done against the share of the period gone. `elapsed(month)` is the share
of the row's month gone by `as_of`, evenly by day; `elapsed(revenue, month)` the share by the profile of revenue a year
back, for a month whose sales come at its end (DAX Patterns' budget allocated by last year's sales; Power BI's "% of
month elapsed"; docs/design/plan-and-pace.md says why both):

```python
engine.show({"formulas": {"plan_to_date": "revenue_plan * elapsed(revenue, month)",
                          "done": "revenue / revenue_plan",                                # the share of the plan done
                          "pace": "revenue / (revenue_plan * elapsed(revenue, month))",   # 1: on plan
                          "end_even": "revenue / elapsed(month)",                         # the month's end at the current pace,
                          "end_profile": "revenue / elapsed(revenue, month)"},            # a straight line and the profile's
             "measures": ["revenue", "revenue_plan", "plan_to_date", "done", "pace", "end_even", "end_profile"],
             "by": ["month", "country"], "period": ["2026-01-01", "2026-06-30"], "as_of": "2026-03-15"})
```

January and February are gone whole, April not at all (its plan to date is 0, its pace and run rate empty). A row's
plan is spread over the row's period as one amount: by month for a monthly plan. `period` gives whole months: "this
month" ends on `as_of` and would leave out the plan's rows after it (refused, with the whole months to ask); a
request without a plan may say "this month" (`revenue / elapsed(month)`: the month's end at the current pace). A daily
plan needs no spread: a second fact over its table without `ahead` reads its days up to `as_of`. The forecasts
(`forecast(x, n, ...)`) carry a series past the period for more than a straight line.

## Measures defined in a request

A formula composes the model's measures; `define` makes a new base measure for one request, from the model's parts
only (Looker's custom fields, DAX's `DEFINE MEASURE` in a query):

```python
engine.show({"define": {"agencies": {"agg": "count_distinct", "of": "agency", "fact": "orders"},
                        "largest": {"of": "revenue", "agg": "max"},
                        "revenue_de": {"of": "revenue", "filters": {"country": ["DE"]}}},
             "measures": ["agencies", "largest", "revenue_de@D7@no_whales"], "by": ["cohort_month"]})
```

A **defined measure** is a measure's values on fewer rows or by another aggregation (`of` a base measure, with `filters`
or `agg`; its own condition stays, as in Malloy's filtered aggregate), a dimension's values on a fact's rows (`of` a
dimension, with `fact` and `agg`), a fact's rows counted (`fact` alone), or a nested measure (`per`). The aggregations
are those of the model; the condition is written as the request's `filters`; nothing is SQL. Each is built and checked as an entry
of the model's `measures:` would be, and then it is a measure like any other: modifiers, life windows, trims, formulas,
`having`, nested use, and its rows never multiply (of a dimension the fact reaches through a bridge, several values a row,
the distinct values can be counted, each once; any other aggregation of it is refused). The answer's notes say which measures the request defined (`DEFINED`): they are in no model, and no one
owns their definitions yet. `python -m maratus define MODEL --request JSON` (`Engine.define_yaml`) writes
them as entries of `measures:`, a draft for a person to add to the model. A name of the model is refused: a request
does not redefine a measure (docs/design/define.md).
