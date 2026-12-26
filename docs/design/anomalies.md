# Design: anomalies over a window

The rules are in SEMANTICS.md (section 5, "Calculations over the answer"); the functions in docs/formulas.md
("Formulas in a request") and docs/reference.md (`formulas`, the note `ANOMALY`). The code is `calcs_anomaly.py`.

The need: a flag on the day a measure jumps, from the same request, with the rule written down, so that an alert or an
assistant can say "unusual" without a model outside the database.

## How others do it

| source | expected value and spread | window | the point itself in its window | flag |
|---|---|---|---|---|
| Power BI (anomaly detection on line charts) | not described; "sensitivity", an "expected range" band | the chart | — | a marker per point |
| Amplitude | a Prophet forecast and its confidence interval (95 % "agile", 99 % for automatic monitors) | trained on the 120 days before the chart (daily) | no: trained before | outside the interval |
| Mixpanel | a forecast's "expected range", a confidence interval you set | past dates | no | outside the range |
| PostHog | alerts "cross a threshold or show an anomaly" (no method in our copy) | | | |
| Snowflake `ML.ANOMALY_DETECTION` | a boosting forecast; `DISTANCE` is "the multiple of the standard deviation from the forecast (z-score)"; `prediction_interval` 0.99 by default | the training data | no | `IS_ANOMALY` |
| Tableau | `WINDOW_STDEV` (sample; `WINDOW_STDEVP` the population's), `WINDOW_AVG` over the window you give, standard deviation bands | as given | as given | a calculated field |
| ClickHouse | `seriesOutliersDetectTukey` (the interquartile range, K = 1.5) over an array | the array | yes | a score |
| DuckDB | `mad(x)` = median(\|x − median(x)\|); a median over a window frame | | | |
| statistics | the modified z-score (Iglewicz and Hoaglin): 0.6745 (x − median) / MAD, threshold 3.5; MAD × 1.4826 estimates σ | | | |

Datadog's and Grafana's bands, named in the brief, are not in our copies of the docs. What every tool shares: a point
is judged against what the points before it lead one to expect, by a number of deviations, with a threshold the user
sets; the forecasting tools never put the point in its own training data.

## What we took

1. Calculations over the rows of the answer, as `running`: `zscore(x, n)` and `anomaly(x, n, k)` go along the step
   of life or the axis of `by`, else its finest date or cohort (calculations-over-rows.md, "Along which key"), each value of the other keys a series of its own.
2. The window is the n rows before the row, not the row itself. A point inside its own window pulls the mean towards
   itself and widens the deviation: with n values its z-score can never pass (n − 1) / √n (1.79 for five), so a
   threshold of 3 over a week would never fire. This is how the forecasting tools judge a point (trained before it).
3. The deviation is the sample standard deviation (n − 1): Tableau's `WINDOW_STDEV`, SQL's `stddev`, pandas' rolling
   `std`. `zscore(x, n, mad)` is the robust one: x minus the median of the window over 1.4826 times its median
   absolute deviation (the modified z-score; an outlier in the window moves neither).
4. The score needs the whole window (n rows with values, as pandas' rolling functions by default), and is empty where
   the window does not vary (a deviation of 0: a week of zeros), rather than infinite.
5. `anomaly(x, n, k)` is true where the score is above k or below −k, false where it is not, empty where there is no
   score: a flag (a boolean), as `complete(x)` is, that `having` keeps or drops (`"having": {"spike": true}`). A note
   (`ANOMALY`) says how it was decided: the window, mean or median, the threshold.

## Decisions

- The mean and the deviation are window functions over `ROWS BETWEEN n PRECEDING AND 1 PRECEDING`, on every database;
  the window holds the rows of the answer, so with `fill` (the default) every period counts, a period without rows as
  0, and with `"fill": false` the periods with data.
- A window that does not vary is found by its maximum equal to its minimum, not by a deviation of 0: ClickHouse's
  `stddevSamp` sums squares, and over equal values can leave a tiny non-zero deviation.
- The median of a window: DuckDB and ClickHouse have it over a frame, PostgreSQL has none (an ordered-set aggregate
  is not a window function there); the median absolute deviation needs each row's own median inside its window, which
  no window function gives. So the robust score is grouped from pairs: each row with the n rows before it (by its place
  among its series' rows, an equi-join on a number from 1 to n), the median with the interpolated quantile every
  database has (`PERCENTILE_CONT`, `quantileExactInclusive`), then the median of the distances from it, joined back to
  the rows by their other keys and place. One statement, the same on every database. The pairs are each row's value
  given to the n places after it in its series (its other keys, its place plus 1 .. n), grouped by the place they
  land on: the rows of the answer read once, not joined to themselves. ClickHouse plans a CTE again where it is read,
  and the self-join (the rows read twice, then the pairs read by the median and the deviation) passed its limit of
  optimizations on a request with a nested measure and totals (error 572, `query_plan_max_optimizations_to_apply`,
  after 9 s): 4.1 s now (11 Dec 2026). A place past the last row of a series makes a group no row joins.
- The note is per formula and says the rule, not the rows flagged: the rows are in the answer.

## The band and one side

A chart of anomalies draws the expected value and a range around it, and marks the points outside: Power BI's anomaly
detection shows an "expected value" and an "expected range", Snowflake's `ANOMALY_DETECTION` returns `FORECAST`,
`LOWER_BOUND` and `UPPER_BOUND` next to `IS_ANOMALY`, Tableau's reference bands are `WINDOW_AVG` ± k `WINDOW_STDEV`.
Here:

- `expected(x, n[, mad])` is the mean of the window (the median with `mad`), `expected_low(x, n, k[, mad])` and
  `expected_high` that minus and plus k deviations (the sample standard deviation, or 1.4826 MAD): the same numbers the
  score is made of, so the band is exactly the flag's rule drawn. They have a value exactly where `anomaly(x, n, k)`
  has one, and the flag is true exactly where x is outside the band (the score is rounded to 9 places first: one equal
  to k is not beyond it, and a window of doubles gave 1.5000000000000004 for 1.5). Where the window does not vary the flag is empty,
  and so is the band (a band of width 0 would call every other value unusual, which the flag does not). Where x is
  empty, or a part of a period, the band is empty too: one rule for the three, and no band next to a partial value
  that would read as below it.
- `anomaly(x, n, k, above)` is true where the score is above k, false where it is not (also far below), empty where
  there is no score; `below` the other way. A spike in refunds or errors is news, a quiet day is not; Amplitude's and
  Mixpanel's alerts have the same choice ("above", "below", "above or below"). `mad` and the side may come in either
  order after k.
- The names are words of their own (`expected`, not `anomaly_low`): the band is a number, the flag true or false, and
  one function name means one type of value.
