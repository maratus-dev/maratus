# Design: forecasts along a date

The rules are in SEMANTICS.md (section 5, "Calculations over the answer"); the functions in docs/formulas.md
("Formulas in a request") and docs/reference.md (`formulas`, the column `is_forecast`, the note `FORECAST`). The code is `calcs_forecast.py`.

The need: a plan for the next months next to the actual ones, from the same request and the same statement, marked as
an estimate so that nobody mistakes it for data.

## How others do it

| source | methods | horizon and the last period | interval | how estimates are marked |
|---|---|---|---|---|
| Tableau | exponential smoothing (Holt-Winters: trend and season each none, additive or multiplicative), the best of up to 8 models by AIC, the season length from the grain of the view | "forecast length" (automatic, n units, until a date); "ignore last N periods", one by default ("the default is to trim one period"): the last, incomplete period is forecast, not fitted | prediction interval 90, 95 (default) or 99 %, closed form or simulated | the Forecast Indicator: "Actual" or "Estimate"; result types Actual & Forecast, Trend, Upper / Lower Prediction Interval |
| Power BI (analytics pane) | not described in the docs | forecast length | a confidence interval | a shaded band on line charts |
| Looker | forecasting in visualizations (`can_create_forecast`); the method page is not in our copy; `slope` and `intercept` table calculations, a forecast "with table calculations" | — | — | — |
| Snowflake `ML.FORECAST` | `best`: an ensemble of Prophet, ARIMA, exponential smoothing and gradient boosting; `fast`: boosting | n periods | `prediction_interval`, 0.95 by default | its own rows: `FORECAST`, `LOWER_BOUND`, `UPPER_BOUND` |
| Databricks | AutoML forecasting (no SQL function in our copy) | | | |
| MetricFlow, Cube | none (Cube: Python in notebooks) | | | |
| SQL | `regr_slope`, `regr_intercept` (DuckDB, PostgreSQL, Snowflake; ClickHouse since 26.9, and `simpleLinearRegression`) | | | |

Every BI tool that forecasts puts the estimate on the same axis as the actual values, after them, marks it as an
estimate, and shows an interval; the most common model is exponential smoothing, the simplest one a straight line.

## What we took

1. A calculation over the rows of the answer, as `running`: `forecast(x, n, method, ...)` goes along the date key of
   `by` (the first one; a cohort or a step of life is refused), each value of the other keys a series of its own.
2. Four deterministic methods with their parameters given: `moving, k` (the average of the last k values, carried
   flat), `smooth, alpha` (simple exponential smoothing, flat), `holt, alpha, beta` (Holt's linear trend: level plus h
   times trend), `linear` (the least-squares line through the periods, SQL's `regr_slope` and `regr_intercept`).
   Tableau picks the model and its parameters by AIC; a choice by a grid of parameters would need the one-step errors
   of every period of every candidate in the statement: is left open with the seasons (Holt-Winters).
3. The periods fitted are the whole periods of `period` before the first one that is not whole; that one is the
   first forecast (Tableau's "ignore last 1 period", its default): as of 10 April, April holds 10 days, and fitted it
   would read as a fall. Its actual value stays in x's own column. "Whole" is decided below.
4. The value of `forecast(...)` is x itself before the first period forecast and the estimate in the n periods from
   it (Tableau's "Actual & Forecast"): one line to draw. The rows of those periods are flagged in the column
   `is_forecast` (Tableau's Forecast Indicator), after the measures, false in the total rows.
5. The bounds are functions of their own, `forecast_low(x, n, linear[, level])` and `forecast_high`, empty before
   the periods forecast (Tableau's Upper and Lower Prediction Interval, Snowflake's `LOWER_BOUND` and `UPPER_BOUND`), at
   95 % by default (Tableau, Snowflake), or 80, 90 or 99 %. The interval is that of a new value of the line,
   ŷ ± t(n − 2) · s · √(1 + 1/n + (x − x̄)² / Sxx), with Student's t. Smoothing has closed-form intervals too
   (Hyndman: σ²[1 + (h − 1)α²] for simple smoothing), but σ² is the variance of the one-step errors of every period,
   which needs each period's own level: left open.
6. The rows are made: `fill` adds the rows of the periods forecast past the end of `period` (a note says so); a
   forecast needs `period` (the periods fitted) and `fill` (every period a row). `period` itself is not extended: every
   measure counts its days only, so a measure next to a forecast has the value it has alone, and in a row added after
   as_of it is empty (Tableau extends the axis, not the view's date filter; a DAX measure's value in a cell depends on
   its filter context, never on the other measures of the visual). Extending `period` for every measure (until 9 Dec
   2026) made a measure count days the request left out (a share by fiscal quarter counted April next to a forecast,
   up to 21 March alone): found by the property "alone = together".

## Decisions

- Window functions, not a recursive CTE. Every database of the suite has `WITH RECURSIVE`, but a recursion runs one
  step per period (a thousand days: a thousand joins), over a CTE of the series of its own joined back by the keys of
  the answer. Smoothing is linear in the values instead: the last level is a weighted sum of the values fitted, each
  weight a closed form in k, the number of values after it. Simple smoothing: α(1 − α)^k (the first value (1 − α)^k).
  Holt's (level, trend) follows s_t = A s_(t−1) + c y_t with a 2 × 2 matrix A, so the weights are A^k c; by
  Cayley-Hamilton A^m u = p_m A u − det(A) p_(m−1) u, where p_m = (λ1^m − λ2^m) / (λ1 − λ2) over A's eigenvalues
  (r^(m−1) sin(mθ) / sin θ when they are complex, m λ^(m−1) when they are one). The constants are computed in Python
  from α and β; SQL computes `power` and `sin` of each row's k. One pass of window functions in the same statement, on
  every database; the tests compare it with a recursive CTE run row by row.
- The first state of Holt's is the first two values (l2 = y2, b2 = y2 − y1), of simple smoothing the first value,
  as the textbook's simple initialisation (Hyndman and Athanasopoulos); Tableau and statsmodels estimate them, which
  is a search again.
- A period whose value is empty (an average over no rows) is skipped by the smoothing and the moving average, which
  go over the values there are; the line puts each value at its period's place, so a gap stays a gap. With `fill` a
  sum or a count is 0 in a period without rows, which is a value.
- The line's sums are written out (count, Σx, Σy, Σx², Σxy, Σy²) rather than `regr_*`: every database has `sum` over
  a window, ClickHouse has `regr_slope` only since 26.9. x is the row's place among the rows of its series (every
  period, fitted or not, counts), so the line at a period forecast is the line at its place.
- Student's t is written out for 1 to 60 degrees of freedom (computed when the statement is compiled, from the
  incomplete beta function), a Cornish-Fisher series in 1/df after (closer than 1e-10 there). A line needs two values,
  its interval three.
- The estimates are a calculation over the answer, so they are empty in the totals row and in a subtotal level
  without the date, with a note, and refused with the merged small groups (`min_group`).

## Which rows are fitted

A review found three ways a part of a period, or no data at all, was fitted as a value:

| request | what was fitted | what it gave |
|---|---|---|
| `period` to 28 February, as of 30 April, by month | the rows `fill` adds for March and April, 0 orders each (real: 1690 and 1060) | May −341, June −698 |
| orders loaded to 9 May (`watermark`), as of 30 June | May's nine days as a month, and the forecast started in July | 321 and 151 where the whole months give 1563 and 1694 |
| `revenue@D30`, as of 30 April | April, where only the cohort of 1 April has lived 30 days (`complete` false) | April's 8 405 averaged with March's 248 760 |

Tableau's and Power BI's answer is a number the user sets: "ignore last N periods", "to trim off unreliable or partial
trailing periods which could mislead the forecast" (Tableau's default is 1). Snowflake's forecast function fits
the rows it is given. Here the engine knows which rows are parts, so it does not ask:

- A row is **whole** for a measure when every day it counts is known and it counts every day of the row
  (builder/observed.py): its period ends by the last day counted (the end of `period`, as_of, the fact's last day of
  data), does not start before `period` does, and over a life window every cohort of the row has lived it
  (`complete`). `average` and `survival` already left incomplete rows out; a forecast and a score did not.
- A forecast starts at the first period that is not whole and is fitted on the whole rows before it. So it starts after
  the last day counted, not after as_of. With `period` ending before as_of the choice was: (a) start after as_of and
  fit the gap, which is the bug; (b) refuse a `period` that ends before as_of; (c) start after `period`. Taken: (c).
  It is what "ignore last" does by hand, and it gives a backtest for free: the months forecast have happened, and a
  request with a longer `period` has their actual values.
- The rows `fill` adds past `period` are only those a forecast fills (the statement knows the last one only once the
  fact's last day of data is read: the others are dropped at the end), and every measure is empty there, not 0: those
  days are not in `period`.
- `zscore` and `anomaly` read the same rows: a part of a period is not scored, and a score that would read it is
  empty. A series (`engine.series`) leaves such rows out with the note `SERIES_CUT`.
- `is_forecast` is true in the rows one of the request's forecasts fills (two forecasts over measures with different
  last days start in different periods).
- `forecast(x, n, moving, k)` with fewer than k values fitted averages those there are, as before; with none, empty.

## Seasons, factors chosen, intervals

Three things Tableau has beyond the closed forms above, and one way to compute all three: the smoothing **runs** over
the rows of its series, a step per period, in the same statement (calcs_smooth.py).

- **How it runs.** A recursive CTE on DuckDB, PostgreSQL, pg_duckdb, Oracle and SQL Server: its anchor is the first
  state of each series (and each set of factors), its recursive member joins the state at t to the value at t + 1
  (`WITH RECURSIVE`; Oracle has no such word, SQL Server none either and `MAXRECURSION 0` lifts its limit of 100).
  ClickHouse re-runs a recursive CTE over the whole statement and stops at 1 000 steps, Trino at 10 (its
  `max_recursion_depth`): there the values of a series go into an array (in the order of the date) and a fold carries
  the state over it (`arrayFold`, `reduce`). DuckDB can fold too (`list_reduce`); the tests run both forms there and
  compare them. The state is a row of numbers: the level, the trend, the m seasons, the sum of the squared one-step
  errors and their number. A recursion is a step per period, which the closed forms avoided; a series of a thousand
  days is a thousand steps of a small join, and a grid multiplies the rows of each step by its size (below), not the
  steps.
- **Holt-Winters** (`winters`, `winters_mul`): Hyndman and Athanasopoulos' component form, the same recursion as
  statsmodels' `ExponentialSmoothing` (the season updated by the value less the previous level and trend; over them
  for the multiplicative one). The first state as Makridakis, Wheelwright and Hyndman (1998) give it, Hyndman's
  "simple" initialisation: the mean of the first season the level, (the second season's sum − the first's) / m² the
  trend, each value of the first season less (over) that level its season; the state is at period m and the
  recursion runs from m + 1, the one-step errors from there. Tableau and statsmodels' default estimate the first state
  with the factors, which is a search; this one is a formula, so two seasons at least are needed (refused with fewer,
  "give a longer `period`").
- **The season from the grain**, one length each, as Tableau takes one natural length per grain: a day 7, a month 12
  (and a retail month), a quarter 4 (fiscal and retail too), a week 52 (a retail week too). Tableau takes 13 for a
  week (a quarter); a week's season here is a year, as for a month and a quarter: the weeks of a year (52.18 a year:
  the nearest whole number; a retail year of 53 weeks shifts its last week by one, which a season of 52 absorbs in its
  next update). A year has no season inside it: refused, "forecast a year with holt".
- **A value at or below 0** leaves the multiplicative seasons nothing to divide (Tableau offers no multiplicative model
  then): the series' estimate is empty from that period on, and the note says so. An empty period inside a seasonal
  series (an average over no rows) makes its estimate empty too: a season must follow every period; smoothing without
  seasons skips it as before.
- **Factors chosen**: the word `auto` in place of the factors, `forecast(x, n, holt, auto)` (Tableau's model type
  "Automatic"; a word of the calculations cannot name a measure or a definition, and `best` names some). Tableau minimises the AIC
  over its models with factors estimated by optimisation; statsmodels minimises the sum of the squared one-step errors
  (SSE) by L-BFGS. An optimiser is iterative (one statement cannot run one), so the factors here are a fixed grid:
  0.1, 0.2, ..., 0.9 each (9 for `smooth`, 81 for `holt`; for `winters` gamma at most 1 − alpha, Hyndman and
  Athanasopoulos' restriction: 405), every set run over each series in the same CTE, the set with the smallest SSE
  kept. The SSE are compared to 9 places of their share of the series' largest (their last bits differ between
  databases, which add in other orders), ties to the smallest alpha, then beta, then gamma, a series whose SSE is
  empty last. The factors chosen differ by series: each is in a column of its own, `<measure>__alpha` (`__beta`,
  `__gamma`) after the measures (on every row of the series), and the note `FORECAST_FACTORS` says them (up to 12
  series). Two forecasts with `auto` in one measure would need two sets of columns of one name: refused, "give each
  its own formula".
- **Intervals of smoothing** (`forecast_low`, `forecast_high` with smooth, holt, winters): Hyndman and
  Athanasopoulos' closed forms of the variance of the error h periods ahead, σ² times v_h, σ² the mean of the squared
  one-step errors over the periods fitted: v_h = 1 + α²(h − 1) for simple smoothing; 1 + (h − 1)[α² + αβh +
  β²h(2h − 1)/6] for Holt's, β the trend's factor of the innovations form, α times Holt's β; Holt-Winters additive adds
  γk[2α + γ + βm(k + 1)], k = floor((h − 1)/m). The normal quantile, as Hyndman (and statsmodels' simulation is about
  the same), not Student's t: σ is estimated from many errors. The multiplicative seasons have no closed form (Hyndman
  simulates): refused until 22 Dec 2026 ("Intervals of the multiplicative seasons" below); a moving average is no model of its errors: refused. A test draws 300 series from each model,
  fits 140 days and forecasts 12: the 95 % interval holds the value drawn 94.8 % of the time for simple smoothing,
  96.2 % for Holt's, 96.9 % for Holt-Winters'. Wider than 95 % because σ² holds the errors of the first periods too,
  where the first state is a formula of the first values rather than the model's (and most so for the seasons, read
  from one season of values); Hyndman's σ² is the same mean, over a state estimated with the factors.

`auto` and intervals of `smooth` and `holt` run too (the closed forms give no errors to add up), the value of
`smooth` and `holt` with factors given stays a closed form (its SQL unchanged).

## Cheap forecasts and a damped trend

The benchmarks every model is measured against in Hyndman and Athanasopoulos' "Forecasting: Principles and Practice"
(3rd ed., sections 5.2 and 7.4), the methods statsforecast lists beside them (`Naive`, `RandomWalkWithDrift`,
`SeasonalNaive`, `Theta`, `CrostonClassic`, `CrostonSBA`, `Holt(damped)`), the damped trend of statsmodels and
Tableau. Each is a closed form over the rows of its series: window functions in the same three steps as the line and
smoothing (`pre`, `hidden`, the row's expression; calcs_simple.py), no recursion. Where an interval has a standard
closed form it is given; where it has none, it is refused with the reason.

| method | estimate h periods ahead | interval (95 % by default, 80, 90, 99) | prior art |
|---|---|---|---|
| `naive` | the last value | ± z σ √h, σ² the mean squared step from one period to the next | fpp3 5.2, table 5.2; statsforecast `Naive` |
| `drift` | the last value + h times the average step from the first value to it (the line through the two) | ± z σ √(h (1 + h / (T − 1))), σ² the squared steps less that average over their number less one | fpp3 table 5.2; `RandomWalkWithDrift` |
| `snaive` | the value of the same period of the last season (m from the grain, as `winters`) | ± z σ √(k + 1), k the whole seasons ahead, σ² the mean squared difference from a season before | fpp3 table 5.2; `SeasonalNaive` |
| `linear_season` | the least-squares fit of a slope and a level for each period of the season (seasonal dummy variables) | the regression's interval of a new value, t(n − p − 1) s √(1 + 1/nᵢ + (x − x̄ᵢ)² / Sxx), p the periods of the season with values | fpp3 7.4, `TSLM(y ~ trend() + season())` |
| `log_linear` | exp of the least-squares line of ln y (a constant rate of growth) | the line's interval of ln y, its bounds through exp | fpp3 7.7 (log-linear trend), Excel's `GROWTH`, Tableau's exponential trend line |
| `theta, alpha` | simple smoothing + b/2 (h − 1 + (1 − (1 − α)ⁿ)/α), b the line's slope | simple smoothing's, around it | Hyndman and Billah (2003); R's `thetaf`; statsforecast `Theta` |
| `croston, alpha`, `croston_sba, alpha` | smoothed sizes over smoothed gaps, flat; SBA times 1 − α/2 | refused | Croston (1972), Syntetos and Boylan (2005); statsforecast `CrostonClassic`, `CrostonSBA` |
| `damped, alpha, beta, phi` | the level + (φ + φ² + ... + φʰ) times the trend | Hyndman's closed form of ETS(A,Ad,N) | Gardner and McKenzie (1985); fpp3 8.2; statsmodels `damped_trend` |

Decisions:

- **σ of the benchmarks** is fpp3's residual standard deviation, the sum of the squared residuals over T − K − M (K the
  parameters estimated: 0, the drift for `drift`; M the residuals missing: the first period, or the first season, and
  a step next to a period whose value is empty). The quantile is the normal one, as fpp3 and fable (σ from many
  residuals); the lines take Student's t, as `linear` (their interval is the regression's, exact under normal errors).
- **Places.** naive and drift count h from the last period with a value; drift's T − 1 is the periods from the first
  value to the last. snaive counts the places in the season back from the last period fitted, every period counting:
  where that period's value is empty, so is the estimate (and the seasonal naive method needs one season fitted;
  fewer is refused, as two are for `winters`).
- **The line with seasons is fitted in one least squares, not as a line and then its mean residuals.** The brief named classical decomposition, "the least-squares line, then each season's mean residual added". That
  two-step fit leaves the season in the slope whenever the periods fitted are not whole seasons, or the seasons do
  not average to 0 over the window: a flat series with one high week day in seventeen days gets a slope. The joint fit
  is fpp3's `TSLM(y ~ trend() + season())`, its slope the one within each period of the season, and it has the
  regression's interval of a new value (in the two-step fit the uncertainty of the seasons is not in the line's
  interval). Computed with window functions only: the place in the season is a window in `pre` (no subquery there),
  each period's mean place and mean value windows by it in `hidden`, the slope and its sums in the row's expression.
  Two seasons fitted at least, as `winters` (with one, each level rests on one value).
- **The line of the logarithm** is the median of the forecast, exp of the line of ln y; fpp3's fable adds a bias
  adjustment by default (the mean, exp(μ)(1 + σ²/2)); Excel's `GROWTH` and Tableau's exponential trend line give the
  median, the constant rate of growth a CAGR states, and their bounds are the quantiles of the line's through exp
  without an adjustment. A series with a value at or below 0 has no estimate (as `winters_mul`, the note says so); an
  estimate past exp(700) (a double overflows at 709.8) is empty, not infinite.
- **Theta** is the standard theta method as Hyndman and Billah show it (R's `thetaf`, statsforecast's `Theta` without
  its seasonal adjustment: our series are not deseasonalised first; a seasonal series has `winters` and
  `linear_season`). Simple smoothing starts from the first value as `smooth` does (statsforecast and thetaf estimate
  the first level), b is the slope of the least-squares line over the places, n the values fitted. With `auto`, α is
  the grid's smallest sum of squared one-step errors of simple smoothing (as thetaf takes α from fitting `ses`), its
  interval simple smoothing's around the theta estimate, as thetaf: the drift's estimate adds no width.
- **Croston** smooths the values other than 0 (compared at 9 places) and, apart, the periods from one to the next (the
  first: its place), each with one α, the first of each its first level (statsforecast's `CrostonClassic`); the
  smoothing of the gaps is written as a weight on each place (the weight of a gap moved to the two places it is the
  difference of). `croston_sba` multiplies by 1 − α/2. No interval: Croston's method is the forecast of no model of
  intermittent values that fits them (Shenstone and Hyndman 2005), and statsforecast gives none either. `auto` was
  refused before ("Croston's factors" below).
- **The damped trend** is Holt's with φ: ℓ = αy + (1 − α)(ℓ + φb), b = β(ℓ − ℓ₋₁) + (1 − β)φb, the forecast ℓ + φ(1 −
  φʰ)/(1 − φ) b. With its factors given, its value is the closed form of the weights (A = [[1 − α, (1 − α)φ], [−αβ,
  φ(1 − αβ)]] in the Cayley-Hamilton form of `holt`); its interval and `auto` run over the rows (calcs_smooth.py), the
  variance Hyndman, Koehler, Ord and Snyder's (2008, table 6.1) closed form of 1 + Σ_(j<h) (α + αβ(φ + ... + φʲ))².
  `auto` runs α and β over 0.1 to 0.9 and φ over 0.8, 0.85, 0.9, 0.95 and 0.98 (Hyndman's `ets` and statsmodels'
  `ETSModel` bound φ to [0.8, 0.98]): 405 sets, the column `<measure>__phi`. φ = 1 is `holt` (refused, "phi 1 is holt").

A test draws 300 series from the model of each method, fits 140 days and forecasts 12: the 95 % interval holds the
value drawn naive 95.5 %, drift 95.0, snaive 94.8, linear_season 95.1, log_linear 95.0, theta 95.0, damped 95.9 % of the time (tests/test_forecast_simple.py holds each to 93.5 to 97.5 %). The damped trend's is
wider for the reason Holt's is: its first state is the first two values, not the model's.

## A backtest: which method to trust

The need: with fifteen methods, a request should see which one forecasts this series well, from the series' own past,
before trusting one.

How others do it:

| source | what is held out | errors | shape of the answer |
|---|---|---|---|
| Tableau (Describe Forecast) | the model's one-step errors in the sample | RMSE, MAE, MASE, MAPE, AIC; "Quality" = 100 max(1 − MASE, 0), MASE over the naive one-step forecast's errors | a row per series in a dialog; the column `Quality` per row of the view |
| fable (`accuracy`), fpp3 5.8 | a test set: the last h observations, the model fitted on the rest | ME, RMSE, MAE, MPE, MAPE, MASE (scaled by the in-sample naive, or seasonal naive, errors), RMSSE | a row per series and model, a column per measure |
| statsforecast (`cross_validation`, `evaluate`) | one or more windows of the last h, refitted each time | mae, mse, mape, smape, mase (`utilsforecast.losses`), each a fraction | rows per series, cutoff and date, a column per model; then a row per series and metric |
| Snowflake `FORECAST` | `evaluation_config`: a rolling window of folds | MAE, MAPE, MSE, SMAPE, coverage of the interval | rows per series, fold and metric |

What we take (the shape: a calculation over the rows, a column per method, as `forecast`):

1. `backtest_mae(x, h, method, ...)`, `backtest_mase(...)` and `backtest_mape(...)`, the method and its numbers as in
   `forecast` (`auto` too). Each holds out the last h whole periods before the first period forecast (fable's test
   set, one fold), fits the method on the whole periods before them with the same rules as `forecast` (an empty value
   skipped, the season from the grain, the factors of `auto` chosen on the part fitted), forecasts the h periods, and
   compares the estimates with their values (those whole and not empty).
2. Its value is the error of the series, on every row of the series (as `<measure>__alpha`), so that it stands beside
   the forecast it judges; empty in the total rows and in subtotal rows without the date, as every calculation along
   the rows. No rows are added (the periods held out are in `period`), no row is flagged `is_forecast`.
3. MAE: the mean absolute error. MASE: the MAE over the mean absolute step from one period to the next among the
   periods fitted (Hyndman and Koehler 2006; Tableau's quality is 100 max(1 − MASE, 0)): below 1 the method beats the
   naive one-step forecast, comparable across series. The scale is the one-step naive's, as Tableau's, not the seasonal
   naive's fable takes for seasonal data: a season of 52 weeks would leave a short series no scale. MAPE: the mean of
   |error / value|, a fraction (0.12 is 12 %, as utilsforecast's and scikit-learn's); empty for a series with a value
   held out at 0 (to 9 places): the error over 0 has no value (Hyndman: "infinite or undefined"); the note says so.
4. Several methods side by side are several formulas (`{"n": "backtest_mase(revenue, 3, naive)", "h": "backtest_mase(revenue,
   3, holt, auto)"}`): a column per method, a row per period of each series, the error of the series in each.
5. One fold unless asked for more ("Folds" below): each fold is the whole statement's work again (statsforecast refits
   per window). With few periods a fold's error is noisy; the note says how many periods were compared.

The SQL: the forecast of the method with its first period moved back h periods (the cut: SQL's `shift` of the first
period forecast by the grain, or the date itself when the request's dates decide it), its estimate in the periods held
out a step after the windows that make it (the CTE `wb`: an error is an average of estimates that are themselves
windows), the error a window over them in the row's expression.

**The method chosen** (`forecast(x, n, auto)`): by the backtest's error, not by AIC. Tableau chooses among its
eight exponential smoothing models by AIC, which needs each model's likelihood with its first state estimated; the
benchmarks, the lines, theta and Croston are of other classes, and AIC does not compare models across classes (fpp3
9.10: information criteria do not compare models of different classes, whose likelihoods are computed differently),
nor models whose first states are formulas rather than estimates.
The error held out compares any two methods on the same periods (fpp3 5.8, the M competitions, statsforecast's
`cross_validation`). Built, below.

## The method chosen for each series

`forecast(x, n, auto)`: each series gets the method whose backtest error is the smallest, its forecast fitted again on
all the whole periods.

How others do it:

| source | candidates | chosen by | what is held out |
|---|---|---|---|
| Tableau (model type "Automatic") | up to 8 exponential smoothing models (trend and season none, additive, multiplicative) | AIC | nothing: in-sample likelihood |
| fable (`model(...)` then `accuracy`), fpp3 5.8, 13.x | the models given by name (`MEAN`, `NAIVE`, `SNAIVE`, `RW(~drift())`, `TSLM`, `ETS`, ...) | the analyst reads `accuracy` on a test set (RMSE, MAE, MASE, RMSSE) | the last h observations, or the folds of `stretch_tsibble` |
| statsforecast (`cross_validation`, then `evaluate`) | the models given (`Naive`, `SeasonalNaive`, `RandomWalkWithDrift`, `AutoETS`, ...) | the best per series by a loss (`mae`, `mase`, ...), a step the user writes | windows of h, refitted for each |
| Snowflake `FORECAST` | an ensemble (`best`) | its own | `evaluation_config` folds |

What we take:

1. **The word**: `auto` in the method's place, `forecast(x, n, auto)` (Tableau's model type "Automatic"). After a
   method it still chooses that method's factors (`forecast(x, n, holt, auto)`): the place says which, and neither
   changes. Not `best`: a word of the calculations cannot name a formula of a request, and people name formulas `best`. `forecast_low(x, n, auto[, level])` and `forecast_high` bound the method chosen.
2. **The candidates** (option (a)): the methods without factors to search, in this order:
   `naive`, `snaive`, `drift`, `linear`, `log_linear`, `linear_season`, the simplest first (no parameter; the
   values of the last season; one slope; a line; a line of the logarithm; a line with a level for each period of the
   season). The smoothing grids (smooth, holt, damped, winters with `auto`) are not candidates: each would be its grid
   run twice, on the part fitted and on all; the word `smoothing` puts them in ("The smoothing methods in the race" below).
3. **The periods held out**: the forecast's own n (statsforecast's `cross_validation(h=...)`; fpp3 5.8: "the test set
   should ideally be at least as large as the maximum forecast horizon required"), at most half of the whole periods
   of `period` before the first period forecast, so the part fitted is never shorter than the part held out (fpp3's
   usual test set is a fifth of the data; with n of 12 months over 18 months, 9 are held out, not 12). With fewer than
   two whole periods it is refused ("give a longer `period`"). One fold, as the backtests. The periods are counted on
   the request's dates: a series that starts later has fewer, and the candidates that cannot run on its part leave the
   race for it (point 5).
4. **The error**: the mean absolute error of the h estimates against the values held out (those whole and not
   empty). Within one series it orders the candidates exactly as MASE does: MASE is the MAE over one scale per series,
   the same for every candidate (and MASE is empty where the part fitted is flat, its scale 0, while the MAE still
   orders). Not MAPE: empty with a value held out at 0 (an intermittent series would choose nothing), and it weighs an
   error above the value less than one below it (fpp3 5.8). Not RMSE: a few large errors decide it; the MAE is the error
   a median forecast minimises (fpp3 5.8), and `log_linear` gives the median. The MAEs are compared as shares of the
   series' largest absolute value before the periods forecast, rounded to 9 places (their last bits depend on the order in which each
   database adds; an error past 10¹² of that value counts as 10¹²): ties go to the earlier candidate in the order of
   point 2, the simpler one.
5. **A candidate leaves the race**:
   - for every series when it cannot run on the request: `snaive` and `linear_season` along a year (no season), or
     when the periods fitted before those held out hold fewer seasons than it needs (one for `snaive`, two for
     `linear_season`); the note `FORECAST` names those left out and why;
   - for one series when its estimate is empty in a period held out that has a value, or in a period forecast: fewer
     values than it needs (naive one, drift and linear two), an empty period of the last season (`snaive`), a value at or
     below 0 (`log_linear`), an estimate past exp(700). A series where none runs, or with no value held out, has no
     estimate and no method; the note says so.
6. **The answer**: the value is the forecast of the method chosen, fitted on all the whole periods (fpp3: a model chosen
   on the test set is estimated again on all the data); its bounds are that method's interval (each candidate has one:
   table 5.2 for the benchmarks, the regression's for the lines). The method chosen is in a column
   `<measure>__method` after the measures and their intervals (as `<measure>__alpha`), the same on every row of the
   series, empty in total rows; the note `FORECAST_METHOD` says it for each series (up to 12). Two `auto` in one measure
   are refused as two factor sets are (their columns would have one name).
7. `backtest_mae(x, h, auto)` is refused: the choice is a backtest itself; holding out periods for it again would
   hold out the periods twice. The candidates side by side (`backtest_mase(x, h, naive)`, ...) show what it compares.

The SQL, in the same statement: each candidate's forecast of the h periods held out (its first period moved back h,
as `backtest_*`) and of the n periods forecast, both columns of `wb` (the estimates are windows over the step before);
a step `wc` after it holds each candidate's error and whether it runs on the series (windows over `wb`); the row's
expression picks the column of the smallest error with a CASE. Six candidates, two forecasts each (three with a bound),
all closed forms (window functions, no recursion).

## Croston's factors, folds, the smoothing methods in the race

**Croston's factors.** statsforecast's `CrostonOptimized` smooths the demand and the intervals with a factor each, found
by a golden section over 0.1 to 0.3 on the mean squared one-step error of its own series. `croston, auto` is that on a
grid: 0.10, 0.11, ..., 0.30, two runs of simple smoothing (over the values other than 0, and over the periods between
them), each keeping the factor of its smallest sum. The columns are `<measure>__alpha` (values) and `<measure>__beta` (periods): one
factor for both, as with a number given, is a special case. A grid of tenths would have three factors; hundredths are
21 rows a step, cheaper than Holt's 81. On statsforecast 2.1.1's own runs of three series: the same forecast to 9 places
where both its searches end on a bound of the range (most short series do), 0.4 % off where one ends inside (0.116 for
our 0.12). `croston_sba` corrects by 1 − β/2: Syntetos and Boylan's bias is of the smoothing of the intervals.
statsforecast has no optimised SBA.

**Folds.** `backtest_mae(x, h, method, ..., folds, k)`: statsforecast's `cross_validation(h, step_size=h, n_windows=k)`,
Snowflake's rolling window, fpp3 5.10's time series cross-validation with steps of h. The windows lie side by side,
so every period is held out once and no error is counted twice; statsforecast's default step of 1 repeats the statement's
work for windows that share all but one period. Each fold is fitted on every period before it (an expanding window, the
default of both), its factors chosen again. The answer is the mean of the folds' errors, as `evaluate(...)` then a mean
over the cutoffs; a series where one fold has no error (it starts later) has none: the average of two folds must not
read as that of three. MASE is scaled within each fold. At most 20 folds. On 15 days, h 3, 3 folds: the errors of naive,
drift, smooth 0.4 and Croston 0.1 equal statsforecast's to 9 places. The interval (`forecast_low`) is not backtested: a coverage is
another measure, and no request asked for it.

**The smoothing methods in the race.** `forecast(x, n, auto, smoothing)`: `smooth`, `holt`, `damped` and `winters` after
the six of `auto`, in that order (fewer factors first), each with its grid. The plain `auto` keeps its six and its cost (a choice made on
16 Dec 2026); the word is the request's consent to the work: 900 sets of factors, each run on the part fitted and on the
whole. `winters_mul` and `theta` stay out: the first has no estimate for a series with a 0, the second is a smoothing with
half a line, both within reach of the others; Tableau runs up to eight models. The choice is by the same error held out,
not by the one-step errors of the grid, which are small for the method with the most factors. The columns are
`<measure>__method` and the factors of the method chosen; a bound is that of the same run.

## A season found

**The need**: the grain gives one length (a day 7, a week 52), and a series may have another: a pay cycle of 14 days, a
delivery every 4, minutes and hours, a year of four-year cycles.

| source | how the length is found |
|---|---|
| Tableau | the natural length of the grain; for minutes and seconds "a periodic regression method" over lengths, not described further |
| R `forecast::findfrequency` | the peak of the spectrum of an autoregression (rounded, may be off by one) |
| Prophet | given lengths (day, week, year), each on or off by the length of the history |
| Excel `FORECAST.ETS` | "detects seasonality automatically", the way not said |

**What we take**: Tableau's periodic regression made explicit. Every length m from 2 to a third of the whole periods (60 at
most) is a regression, a slope and a level for each place in the season (`linear_season`'s own), its residuals sums over
places: one GROUP BY of the rows crossed with the lengths. The lengths are compared by an information criterion, m + 1
parameters each, the line (m = 1) among them, so "no season" competes with the seasons.

- **Which criterion.** On 2 000 series each, the share where a season is found though there is none: AICc 10 to 49 % on white
  noise of 24 to 90 values, BIC up to 47 % on short ones, the corrected Schwarz criterion (McQuarrie 1999: k ln n / (n − k −
  2) for the price of k parameters) 2 to 8 %, and under 1 % on autocorrelated series and walks; it finds clear seasons as the
  others do. Many lengths are tried, so the price must be the high one.
- **Three seasons at least**: with two, any two bumps are a season.
- **The share of the spread left is rounded to 9 places, no less than 10⁻⁹**: the criterion takes its logarithm, and the last
  bits of a perfect fit must not choose between m and 2m. A series whose values are equal to 9 digits has no season.
- **No season**: the method is its form without one (naive from the last period, the line, Holt's trend), not refused: the
  request asks what is in the data of each of many series. The column `<measure>__season` is empty there.
- **Where**: before the windows (a CTE `wm` between `w0` and `w`), since the places of a season partition them; a smoothing run
  has a slot for each place up to the longest length tried, and moves those of its own.
- **A given number is not taken** (`season, 13`): no request needed one; Tableau has a menu for it.
- A backtest finds the length again on the periods before those held out.

## Intervals of the multiplicative seasons

The model behind `winters_mul` with an interval is ETS(M,A,M): the errors in proportion to the forecast. (With additive
errors, ETS(A,A,M), the same recursion has no known variance.) fpp3 8.7 and `forecast::ets` give for it either simulation or an approximation, class
3 of Hyndman, Koehler, Ord and Snyder (2005): the exact variance for the first season ahead, times (1 + γ²q)^k after it.

- **Exact instead of approximate.** Every forecast needs the moments of (level + trend) and of its own season only, and
  those follow a recursion of five numbers (calcs_spread.py says which). Against the whole matrix of the state's second
  moments it is equal to 9 places, and 400 000 drawn paths agree within 1 %; the approximation is 1 to 11 % short in the
  standard deviation past the first season (three sets of factors, errors of 5, 10 and 20 %). One recursive step per period ahead and place in the season, a fold on ClickHouse
  and Trino.
- **Around the value shown.** The model's mean differs from the point forecast past the first season (by the covariance of level and
  season: in those runs at most 0.5 % with errors of 5 %, 2 % with 10 %, 8 % with 20 %); the interval is centred on the forecast the answer shows, as `forecast::ets` centres it on its point forecast.
- **q** is the mean squared relative one-step error of the same run; the factors chosen stay those of the smallest squared
  errors, so the value does not depend on whether its interval is asked. A one-step forecast at or below 0 has no relative
  error: no interval there.

## Estimated initial states: measured, not built (22 Dec 2026)

"Holt and Holt-Winters with estimated initial states (Hyndman et al. 2008),
not the first two values" (the note there: the intervals are wider for it). What was designed first:

- **Which methods would get it.** Simple smoothing (`smooth`, and the simple smoothing inside `theta`), Holt's trend
  (`holt`), the damped trend (`damped`) and additive Holt-Winters (`winters`). The multiplicative seasons (`winters_mul`)
  cannot: the recursion divides by the seasonal state and by the level plus trend, so its one-step errors are not linear
  in the initial states and a least-squares state would need an iterative search (as `forecast::ets` does). It would keep
  Makridakis, Wheelwright and Hyndman's simple initialisation (the first two seasons). The closed-form benchmarks keep
  their definitions.
- **How.** For fixed smoothing factors the recursion is affine in the state at time 0: `x_t = F x_(t-1) + g e_t`, so
  every one-step error is `e_t = a_t + b_t · x0`. All `n` errors `e_1..e_n` are used (the simple initialisation skips
  the first 1, 2 or m errors), and `x0` is the least-squares solution of a linear system of size `p0`: 1 (smooth), 2
  (holt, damped), or `m + 1` (additive winters: level, trend and m − 1 free seasonal states, the m seasons constrained to
  sum to 0). The system's normal equations are sums of the columns of `F`, one small solve per series and set of factors.
- **What `auto` would do.** The same grid (0.1, ..., 0.9; damped's phi 0.8 to 0.98; gamma at most 1 − alpha), each grid
  set fitting its own initial states. The criterion stays the smallest sum of squared one-step errors (compared to 9
  places of its share of the largest), ties to the smallest alpha, then beta, then gamma. Every set of one method has the
  same number of parameters, `k` smoothing factors plus `p0` free initial states (smooth 1, holt and damped 2, winters
  3), so the count does not reorder a method's grid; `auto, smoothing` still chooses the method by the held-out MAE.
- **How short a series would still answer.** A determined least-squares state with one residual degree of freedom needs
  `n ≥ p0 + k + 1` whole periods before the forecast (`k = 0` with the factors given; `k = 1, 2, 3` with `auto`'s
  smooth, holt or damped, winters). That is smooth 2 (3), holt and damped 3 (5), additive winters `m + 2` (`m + 5`),
  instead of today's 1, 2 and `2m`: for a 7-day season, 9 whole periods with the factors given and 12 with `auto`
  (today 14).
- **The interval.** `sigma^2 = Σ e_t^2 / (n − p0 − k)`: the residuals' squared sum over their degrees of freedom, counting
  every parameter estimated from the series (the free initial states, and the `k` smoothing factors when `auto` chooses
  them); today it is the mean over the errors (`n − 1`, `n − 2` or `n − m`). The closed forms `v_h` and the normal
  quantile stay as they are. This is not the exact variance including the uncertainty of the estimated initial state,
  which the closed forms do not carry.

**Measurement.** `bench/holt_states.py` (independent of the engine: recursions, least squares and interval variances
written from Hyndman et al. 2008) draws 400 series from each model, fits 8, 12, 24 or 60 points and forecasts 12 periods
ahead (seed 20261222; sigma 4, level 100, trend 0.5, alpha 0.3 for smooth, alpha 0.4, beta 0.12 innovations and phi 0.9
for the trends, gamma 0.2 and a 7-day season for winters). "now" is the engine's simple initial state and its mean squared
error over the errors; "estimated" is the least-squares initial state with `sigma^2` over `n − p0` residuals. Both use
the normal quantile. Coverage is the share of values inside the interval over all series and the 12 horizons; width is
the mean width over the same forecasts. Its "now" mode was compared with the engine on a 24-point series of each of
the four methods: the point forecast and both bounds agree to 1e-13.

| method | T | initial states | n | cover 80 % | cover 95 % | width 80 % | width 95 % | MAE |
|---|---|---|---|---|---|---|---|---|
| smooth | 8 | now | 400 | 78.3 % | 92.8 % | 12.7 | 19.4 | 3.82 |
| smooth | 8 | estimated | 400 | 76.2 % | 91.3 % | 11.9 | 18.2 | 3.83 |
| smooth | 12 | now | 400 | 78.4 % | 93.0 % | 12.7 | 19.4 | 3.95 |
| smooth | 12 | estimated | 400 | 76.8 % | 92.3 % | 12.2 | 18.6 | 3.95 |
| smooth | 24 | now | 400 | 80.2 % | 94.4 % | 12.7 | 19.4 | 3.86 |
| smooth | 24 | estimated | 400 | 79.4 % | 93.9 % | 12.4 | 19.0 | 3.86 |
| smooth | 60 | now | 400 | 79.4 % | 94.7 % | 12.5 | 19.1 | 3.97 |
| smooth | 60 | estimated | 400 | 79.0 % | 94.6 % | 12.4 | 19.0 | 3.97 |
| holt | 8 | now | 400 | 87.0 % | 95.2 % | 38.4 | 58.7 | 7.99 |
| holt | 8 | estimated | 400 | 73.2 % | 88.2 % | 22.2 | 33.9 | 7.50 |
| holt | 12 | now | 400 | 88.5 % | 97.0 % | 33.8 | 51.7 | 7.38 |
| holt | 12 | estimated | 400 | 77.8 % | 92.8 % | 23.0 | 35.1 | 7.20 |
| holt | 24 | now | 400 | 87.1 % | 96.7 % | 29.3 | 44.8 | 7.15 |
| holt | 24 | estimated | 400 | 80.3 % | 94.4 % | 23.6 | 36.1 | 7.14 |
| holt | 60 | now | 400 | 82.8 % | 96.4 % | 25.9 | 39.6 | 7.34 |
| holt | 60 | estimated | 400 | 79.1 % | 95.0 % | 23.4 | 35.8 | 7.34 |
| damped | 8 | now | 400 | 88.5 % | 96.4 % | 30.2 | 46.2 | 6.25 |
| damped | 8 | estimated | 400 | 76.8 % | 91.5 % | 20.1 | 30.7 | 6.22 |
| damped | 12 | now | 400 | 88.1 % | 96.4 % | 27.1 | 41.4 | 6.28 |
| damped | 12 | estimated | 400 | 78.0 % | 93.1 % | 20.1 | 30.7 | 6.26 |
| damped | 24 | now | 400 | 84.4 % | 95.8 % | 23.4 | 35.8 | 6.14 |
| damped | 24 | estimated | 400 | 79.2 % | 94.0 % | 20.0 | 30.7 | 6.14 |
| damped | 60 | now | 400 | 81.6 % | 95.5 % | 21.7 | 33.1 | 6.58 |
| damped | 60 | estimated | 400 | 78.5 % | 94.2 % | 20.3 | 31.0 | 6.58 |
| winters | 8 | now | — | — | — | — | — | — |
| winters | 8 | estimated | — | — | — | — | — | — |
| winters | 12 | now | — | — | — | — | — | — |
| winters | 12 | estimated | 400 | 70.0 % | 85.6 % | 22.2 | 33.9 | 7.44 |
| winters | 24 | now | 400 | 88.1 % | 97.2 % | 33.3 | 51.0 | 7.72 |
| winters | 24 | estimated | 400 | 78.4 % | 92.8 % | 23.5 | 35.9 | 7.33 |
| winters | 60 | now | 400 | 85.5 % | 96.9 % | 28.3 | 43.2 | 7.55 |
| winters | 60 | estimated | 400 | 79.2 % | 94.6 % | 23.7 | 36.3 | 7.45 |

`winters` with the simple initial state needs two seasons (14 days); estimated states need 9 days with the factors given
and have no residual degree of freedom at 8 days, so those cells have no answer.

**Decision (22 Dec 2026): measured, not built.** Estimated states are narrower everywhere, and on short series the MAE
improves a little for holt (7.99 to 7.50 at 8 points, 7.38 to 7.20 at 12), damped (6.25 to 6.22, 6.28 to 6.26) and
additive winters (7.72 to 7.33 at 24, 7.55 to 7.45 at 60), while smooth is equal or slightly worse; from 24 points the
MAE of smooth, holt and damped is the same. But coverage falls: the 95 % interval drops from 95.2 % to 88.2 % for holt
at 8 points (97.0 % to 92.8 % at 12), from 96.4 % to 91.5 % for damped at 8 (93.1 % at 12), from 97.2 % to 92.8 % for
winters at 24 (96.9 % to 94.6 % at 60) and is 85.6 % for winters at 12; the 80 % interval drops below 79 % for holt,
damped and winters. Counting the smoothing factors in the degrees of freedom too (`bench/holt_states.py
--factors-estimated`, as `auto` would) makes sigma² larger and moves coverage back toward nominal for holt, damped and
winters (95 %: holt 92.9 % at 8 points and 95.3 % from 12 on, damped 94.8 to 95.4 %, winters 95.2 to 95.4 % at 24 and
60; 80 %: damped 79.8 to 85.0 %, winters 80.8 to 82.4 % at 24 and 60), while smooth's MAE is slightly worse at 8 points (3.83 against 3.82) and its intervals are
a little wider: the bands are then not as narrow. With the factors given (the engine's direct form, and the one the
interval tests use), the coverage loss stands. The item's own warning "narrower, not more correct" holds: estimated
states are no better on short series without losing coverage, so they are not built, and the simple initial states (and
the error-count sigma) stay. A word asking for them would also need a `p0 × p0` least-squares solve per series and set
of factors (up to 53 × 53 for a weekly season, far beyond today's statement), for those small gains. The table is
reproduced by `python bench/holt_states.py`.

## Left

The AIC over several models (which method, not only which factors) is decided against above: it compares no models of
different classes.
