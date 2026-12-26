# Design: the survival curve of cohorts and the projection of the triangle

The rules are in SEMANTICS.md, section 5 (calculations over
the answer); the note `PROJECTED` and the column `is_estimate` in docs/reference.md; the code in `survival.py` (the CTEs
over the answer's rows) and `builder/projections.py` (which cells a cohort has lived).

## What was missing

The cohort triangle (`by: [cohort_month, life_week]`) shows each cohort only in the cells it has lived. Two questions
need the cells together:

- **How many are still active after each step?** Averaging a step over the cohorts that have lived it (`average`, the
  bottom row of Amplitude and Mixpanel) compares different cohorts at each step: week 4 is January alone, week 2 January
  and February. Amplitude's own documentation shows the artifact: an "overall" retention curve that rises over the days
  because the young cohorts drop out of its later denominators. On the shop as of 20 March, the buyers of week 4 over the
  customers of the cohorts that lived it are 0.527; the Kaplan-Meier curve is 0.514.
- **What will the young cohorts be worth?** The lifetime value of February at week 6 is not known on 20 March; the older
  cohorts' growth from week 3 to week 6 is.

## How others do it

| tool / method | what it does | what we took |
|---|---|---|
| Kaplan-Meier (1958; lifelines' `KaplanMeierFitter`, R's `survfit`) | S(t) = Π over steps i ≤ t of (1 − d_i / n_i): n_i at risk just before i, d_i lost at i; an entity observed only up to some time is *censored* there: in the risk sets before it, in none after | the product of each step's share kept, censored at the cohort's age |
| Chain-ladder (actuaries' loss triangles; Mack 1993) | development factor f_t = Σ C(c, t) / Σ C(c, t−1) over the cohorts (accident years) that have both; an empty cell is the cohort's last known cell times the factors after it; on cumulative values | the same factors, volume-weighted; applied to x as given (cumulative with `running`) |
| Amplitude retention ("Return On or After", overall row) | the overall row sums the cohorts that completed the interval; incomplete cells have an asterisk; the curve may rise as young cohorts leave the denominators | the artifact KM avoids; the asterisk is `complete(x)` and `is_estimate` here |
| Mixpanel retention | the average row over the complete buckets, weighted by cohort size | `average(x, w)` stays for that; `survival` is its censoring-aware counterpart |
| ChartMogul cohorts (help.chartmogul.com, "Cohort analysis") | averages weighted by cohort size; future intervals are blank; the current interval left out unless asked | no projection in its cohort table: its forecasts are "Scenarios" (subscribers and ARR from rates the user sets), not a filled triangle |
| PostHog retention | cohorts by period, no curve across cohorts, no projection | — |

## Decisions

1. **Calculations over the answer's rows, not new keys or modifiers.** `survival(x)`, `survival(x, n)` and `projected(x)`
   are formula functions as `average` and `running`: the cells are the answer's rows (the triangle with its lived cells
   filled), the curve goes along the step of life of `by` (the first one) and pools the cohorts of its first `cohort_`
   key, each value of the other keys its own curve (`by: [acq_channel, cohort_month, life_week]`: a curve per channel).
   Both are refused without a step of life and a cohort key; in the totals row (and subtotal rows without them) survival
   is empty with a note, as `average`; projected(x) is the sum of the cells under the row (now: "Totals").
2. **What "active" is stays in the model's words.** x is any measure: buyers (a row in the step), subscribers (a state
   at the end of each customer's step, the survival curve of a state by a step of life), with modifiers. When x counts
   entities that, once gone, do not come back (a subscription that ends once), the curve is exactly Kaplan-Meier: the
   share at step t is 1 − d_t / n_t. When they come back (buyers of a week), the share may exceed 1 and the curve is the
   retention curve chained across the cohorts, still free of the young cohorts' artifact. Churn is not defined by the
   engine: a model that has a churn date has it as a fact of intervals (a state), and then the curve is Kaplan-Meier.
3. **Censoring at the grain of the cohort key.** A cohort counts in the share of a step once its whole cohort has lived
   the step (the triangle's rule), and is censored from then on. `cohort_day` (or `cohort_week`) censors each day's
   entities at their own age: the finer the cohort key, the closer to the textbook estimator, at the cost of more rows.
4. **The start.** `survival(x, n)`: n is x before the first step (the cohort size, `new_customers`); the curve at the first step
   is Σx / Σn. `survival(x)`: relative to the first step (1 there), as `x / first(x)` is for one cohort.
5. **The projection is the chain-ladder with the same shares.** `projected(x)` is x where the cohort has lived the cell;
   in a cell it has not, x of the cohort's last lived cell (with a value, complete) times the shares of the steps after
   it, up to the cell. Volume-weighted, as the actuaries' development factors: a large cohort weighs more. It projects x
   as given: `projected(buyers)` the active count (Kaplan-Meier's projection), `projected(running(revenue))` the
   cumulative revenue (the classic chain-ladder of cumulative values). The lifetime value per customer of a young cohort
   is `projected(running(revenue)) / nullif(projected(new_customers), 0)`: the cohort size repeats in every step, its
   share is 1, so its projection is the size. `projected(running(arpu))` also works but weighs every cohort the same.
6. **Estimates are rows of their own, never mixed with known cells.** With `projected` in a request, the answer has a
   row for every cell of a cohort that has lived the first step, up to the largest step found (as `fill`; beyond the oldest
   cohort only with a tail, below), and the column `is_estimate` is true in the cells not lived. There every other
   measure and calculation is empty (not 0: a count would read as everyone gone), `projected` holds the estimate, and the
   note `PROJECTED` says what it is. A known cell keeps its value: `projected(x)` equals x there.
7. **Edge rules.** A share of 0 makes the curve 0 from that step (and an estimate 0); a step with no cohort to measure it
   (nobody at risk, every cohort of the curve too young, or x empty) makes the curve empty from there, not 1; a negative
   share (net revenue) is multiplied as it is.
8. **One statement.** The answer's rows go through five CTEs: x (and n) per row; the row before along the cohort's steps;
   each step's share (sums over the cohorts' rows of the step); the products up to each step (one row per step counted,
   `__rep`); and, for a projection, the cohort's last lived cell. The product is the dialect's: DuckDB's `product`,
   PostgreSQL's, SQL Server's, Trino's and Oracle's `exp(sum(ln))` (none of them has a product aggregate), ClickHouse's
   `arrayProduct(groupArray(...))` (its `exp` and `log` are off in the ninth place).

## Bands

A report asks how sure an estimate is. Four functions, a bound each, as `forecast_low` and `forecast_high`:
`survival_low(x[, n][, level])`, `survival_high`, `projected_low(x[, level])`, `projected_high`; the level 0.95 by
default (0.8, 0.9, 0.99), the last argument when it is a number.

- **The curve: Greenwood.** Var(S_t) = S_t² Σ_(j≤t) d_j / (n_j (n_j − d_j)), n_j at risk (the sum of x the step
  before over the cohorts that lived step j), n_j − d_j kept (the sum of x at j): each step's term is 1/kept − 1/at
  risk, added up over the steps (one row of each step, `__rep`, as the product). The band goes through the log(−log)
  transform, S^exp(±z √V / −ln S): lifelines' default and one of SciPy's (`ecdf(...).sf.confidence_interval(method=
  "log-log")`), and the one that stays inside [0, 1]; R's `survival` takes log by default, Greenwood's plain band can
  leave [0, 1]. The test gives 600 customers to the engine and their weeks to SciPy: the same curve and band to 1e-9.
- **Only a share of the ones at risk has that variance.** Greenwood's is a binomial count: x kept out of x before.
  Buyers come back (a week keeps more buyers than the week before), revenue is no count of entities: a share above 1
  (or below 0) has no such variance, and the band is empty from that step on. A share of 0 makes the curve and its band
  0. The engine cannot tell a count of entities from a sum (x is any measure): the band of a sum below 1 at every step
  is Greenwood's formula over amounts, which the docs say.
- **The projection: Mack (1993).** The chain-ladder's estimate Ĉ_(i,t) has the mean squared error
  Ĉ_(i,t)² Σ_(k=a+1..t) σ_k² / f_k² (1 / Ĉ_(i,k−1) + 1 / Σ_j C_(j,k−1)), the cohort's last lived step a, f_k the share
  (the development factor), the sum over the cohorts of the pair at k. σ_k² = Σ_j C_(j,k−1) (C_(j,k) / C_(j,k−1) −
  f_k)² / (n_k − 1) over the n_k pairs, and at a step with one pair Mack's extrapolation min(σ⁴_(k−1) / σ²_(k−2),
  σ²_(k−2), σ²_(k−1)) (Mack takes it for the last step; a step of one pair is the last but where a key leaves cohorts
  out). The bounds are the estimate ∓ z times its square root: Mack gives the standard error and suggests the normal or
  the lognormal for an interval; the normal is taken (symmetric, as `forecast_low` and the intervals of `intervals`),
  which can go below 0 for a small cohort with a large error. In SQL the sum over k is two sums over the steps up to
  each, σ²/(f L) and σ²/(f² P) (L the product of the shares up to the step, P the sum before), read at the row's step
  less the same at a: the same window functions as the product, no recursion. The test types in Taylor and Ashe's
  triangle and Mack's published reserves and standard errors: they agree to the unit.
- **Where none.** The band of a projection is empty in a lived cell (its value is known) and where x at a is not above
  0, a share after a is 0, negative or empty, or a σ² is missing (one pair without two steps before it with σ²).

## Totals

`projected(x)` in a total or subtotal row was refused: what is the estimate of a row that adds up cells? The meaning
follows R's ChainLadder, whose `MackChainLadder` prints a Total row under the origins: the sum of the origins' ultimates
and of their reserves, and Mack's standard error of that sum.

- **The value: the sum of the projected cells under the row.** Lived values and estimates together, as each cell shows
  them; `is_estimate` is true in the row when one of the cells under it is. A cell whose estimate is empty (no lived
  value to grow from, an unknown factor) leaves the row empty: a sum that skipped it would be too low and look complete.
  A lived cell without a value counts as nothing, as SQL's sum skips it, and as the cell shows it. A formula over
  projected calls is computed over their sums: the lifetime value per customer of a total row is the sum of the projected
  revenue over the sum of the projected cohort sizes, a ratio of sums as every total row computes a ratio, not a sum of
  ratios. A formula that also reads a measure or another calculation outside projected(...) is refused with totals:
  that measure's total row is the request with a shorter `by`, and the two do not add up to anything.
- **`survival` stays empty there** (a curve has no total), as before; `CALC_NOT_IN_TOTALS` says so.
- **How the sum reaches a level: a step after the levels are stacked.** Each level of total rows is a statement of its
  own over its own rows (totals.py): it has no cohort and step to chain along, and the chain-ladder of a level's own
  rows (cohorts of several channels pooled) is another estimate than the sum of the channels' (each its own factors).
  The other choice, a level's statement computing the breakdown again under it, would write the whole breakdown once
  per level, and ClickHouse and Trino would plan it again at each reference. So the breakdown's statement adds, after its
  columns, each projected call's value in the row (and whether the row is an estimate's), and the levels' statements an
  empty column in their place; once the rows are stacked (`UNION ALL`, as before), one step over them reads each level's
  sums with window functions partitioned by the level's keys (NULL equal to NULL, as a group), and writes the measure's
  formula over them into the level's rows. Still one statement, the stacked rows read once (`projected_totals.py`).
- **A group the level's statement has no row for gets one.** The subtotal of a tail's step, or a level that keeps the
  cohort and the step of an estimate's cell, has cells under it but no rows of its own (no data there). The stacked rows
  are crossed with the list of levels and a group's first row of the breakdown is copied, its other keys emptied, where
  the level has no row; its other measures are empty, as where nothing is known.
- **`having` and `limit` keep the rows of the breakdown after the sums**: a total row adds up every row under it, also
  those `having` leaves out (`HAVING_NOT_IN_TOTALS`, as every total row) and those past `limit`. Refused: a rank among
  the rows of every level (`all_levels`) next to such sums, and `having` on a measure the request does not show.

### The band of a total: Mack's error of the total reserve

The bands of the cells are not added: the cohorts' estimates share the factors, so their errors are correlated. Mack
(1993) gives the error of the overall reserve: mse(Σ R̂_i) = Σ_i mse(R̂_i) + Σ_(i<j) 2 Ĉ_i Ĉ_j Σ_k σ_k² / f_k² /
Σ_n C_(n,k−1), the inner sum over the steps after the later of the two cohorts' last lived ones, up to the row's step.
Here it is read at the step of the row, not only at the ultimate: the derivation is the same for the sum of the cohorts'
values at any one step. Its term D_k = σ_k² / (f_k² Σ_n C_(n,k−1)) is the one the cell's own error sums already (`cb`),
so with w_i = Σ_(k=a_i+1..t) D_k, the cohorts of a step ordered by their last lived step a (largest first),
Σ_(i<j) 2 Ĉ_i Ĉ_j Σ_k D_k = Σ_i 2 Ĉ_i w_i (Σ of Ĉ_j over the cohorts after i): one more window function, no self-join.
The breakdown's statement adds, for each bound, the cell's estimate, its squared error (0 where lived), w and a; the
step after the stacking sums Σ (e + 2 v w R) over the cells under the row. Cohorts of different curves (another
channel) share no factor: their covariance is 0, and the window of R is partitioned by the curve's keys too. The test
types in Taylor and Ashe's triangle: Mack's published total reserve 18,680,856 and its error 2,447,095, to the unit, and
the same formula written in Python at every step. An empty band of a cell under the row leaves the total's empty.

### The band of a row that adds up steps

The totals row of a triangle and a subtotal per cohort add up steps (the buyers of a cohort over its whole life, x not
cumulative). Before, their band was empty: Mack's paper has the error of cells at one step only, and no tool
sums errors across development periods (ChainLadder's Total row adds the ultimates). It follows from his model, though,
with the same first-order step he takes, so it is derived here and built.

Under Mack's model an estimate past the last lived step a_i is Ĉ_(i,k) = f_k Ĉ_(i,k−1), and two kinds of error enter at
the step k: the cohort's own (process) with variance σ_k² Ĉ_(i,k−1), independent between cohorts and steps, and the
factor's with variance σ_k² / P_k (P_k = Σ_n C_(n,k−1)), one for every cohort, independent between steps. An error that
enters at k is multiplied by the factors after it, as the estimate is. So a relative error ε at k moves every later cell
of the cohort by ε times that cell, and the row's sum by ε X_(i,k), X_(i,k) the sum of the cohort's estimates under the
row from step k on; a relative error of the factor moves it by ε Σ_i X_(i,k). The errors being independent, their squares add up:

    mse = Σ_k [ σ_k² / (f_k² P_k) (Σ_i X_(i,k))² + Σ_i σ_k² / (f_k² Ĉ_(i,k−1)) X_(i,k)² ]

over the steps k past a_i. With the cells of one step t under the row X_(i,k) = Ĉ_(i,t) for every k ≤ t, and the formula is
Mack's error of a total above: the same numbers (the rows that keep the step keep their SQL). Between the two wrong
short cuts: the cells' errors added up (as if they moved together) are too wide, the root of the sum of their squares (as
if apart) too narrow.

In SQL the breakdown's statement adds two more hidden columns of each bound, only when a level adds up steps: the two
relative variances of the row's own step. Over the stacked rows, X is a window sum along the steps of the cohort from the
row on, Σ_i X_(i,k) a window sum over the cohorts of the step, and mse one more sum over the rows of the level.

Checked in the tests: a triangle of ten points by hand; Taylor and Ashe's triangle against each error propagated on its own
(the slope of the sum in every factor and every cohort's step taken numerically, no formula of a total in it); and Mack's
model drawn 200,000 times past the diagonal (the youngest origin's sum and the total within 2 %: the products of two
errors are left out, as Mack leaves them out).

## The tail factor

The answer's steps ended at the largest one found: a cohort's value past the oldest cohort's age was not estimated. The
actuaries' tail factor is that estimate: Mack (1993) and ChainLadder's `MackChainLadder(..., tail = TRUE)` fit a straight
line of log(f − 1) over the development period through the factors above 1 (`tailfactor`) and multiply the factors of
the line at the next 100 periods into one tail factor, a column "Inf" after the triangle.

- **Rows, not a column**: `projected(x, tail, n)` adds n steps past the largest one
  found as rows `is_estimate`, as the cells a projection fills, each with its own factor of the line; the step 100 past
  the last factor is ChainLadder's ultimate with its tail factor (the test types in Taylor and Ashe's triangle: 1.02950).
  n is the request's (1 to 100, ChainLadder's horizon): a statement's rows must be known before the factors are, so
  "until f − 1 is negligible" would need a second statement; and a report asks for so many periods ahead, as
  `forecast(x, n, ...)` does. One n per request (the rows are the request's); `projected(x)` without a tail is empty
  in those rows, `survival` too.
- **Where the tail starts.** The tail's factors stand where a step has no factor of its own after the last one that has
  (the largest step a cohort has lived: a step found but lived by no whole cohort has none either). The line is read as
  ChainLadder reads it: at the step after the last factor above 1, and on (so where the last factors are 1 or below,
  ChainLadder's positions are kept).
- **ChainLadder's rules.** When the last two factors multiply to at most 1.0001 the tail is 1: the rows past it hold the
  last estimate (development has ended). The line needs two factors above 1: with fewer the tail rows are empty, as when
  the 100 factors after the last one above 1 multiply to more than 2, where ChainLadder resets the tail to 1 and prints a
  message; an empty cell says it here (a flat tail would read as a known end of growth), and the note says why. A step of
  life of brackets of days has no steps past its last bracket: a tail is refused there.
- **SQL.** Four CTEs over the chain's: the curve's sums of t, t², ln(f − 1) and t ln(f − 1) over the steps whose factor,
  rounded to 12 places, is above 1 (windows partitioned by the curve's keys), the slope and intercept of least squares,
  ChainLadder's product of 100 factors as the sum of their logarithms (written out, 100 terms: no numbers relation needed,
  and only where every exponent is at most 0, so no exp overflows; an exponent below −700 is taken as a term of 0, since PostgreSQL raises an underflow where exp is
  below the smallest double), and the factor each step past the last uses in the
  product the projection already takes. `round` before every comparison of a float with a bound.
- **The band of the tail rows** (empty before). Mack's 1999 paper and ChainLadder give the tail factor an error
  as they give it a value: σ and the factor's standard error (σ / √P) at the steps found are log-linear in the step, so a
  straight line of ln σ and one of ln se are fitted by least squares over the steps where they are above 0, and read where
  the tail's factor is. `projected_low(x, tail, n)` and `projected_high` read both lines at each step of the tail, at the
  position the factor's own line is read at (the step after the last factor above 1, and on), and the cell's error goes on by Mack's
  recursion: σ² / (f² Ĉ) + se² / f² a step. With one step of tail these are the numbers of ChainLadder: its port to Python
  (chainladder 0.10.1) gives Taylor and Ashe's origins the errors 33,257 ... 1,379,990 and the total 2,490,253, and the
  test types them in. With more steps ChainLadder still has one tail column (the product of the factors), and places its
  error on the line where ln(f − 1) would equal the whole tail; here every step is a row with an error of its own, so the
  hundredth is not ChainLadder's "Inf" column: 2,546,906 for the total. Where development has ended (the tail's factors
  are 1) the tail adds no error; with fewer than two steps to fit a line through, the band is empty.

## Along a second time axis

`survival` and `projected` go along a key of `entity.axes` as along a step of life: hours since the sign-up, which no step of
life has (its unit is a day). Lifelines and R take any duration; the triangle needs to know which cells a cohort has
lived, and that was missing for an axis.

- **The axis counts from the anchor in use**, else the request is refused with the anchor to ask for. A cohort key groups the
  entities by their anchor, so its last day says when its youngest entity started; with another `since` (weeks since an
  upgrade, by month of the sign-up) nothing in the row does. Reading the cohort's latest `since` from the entity table was
  weighed and left out: one late upgrade would keep the whole cohort's cells from being lived, and the curve of the
  cohorts by their upgrade is the question such a chart asks: `"anchor": "upgraded"`.
- **A lived cell.** Step k holds the days n k .. n k + n − 1 after the anchor day (n 1 or 7): lived when the cohort's last day
  + n k + n − 1 is not after as_of. An hour k ends k + 1 hours after a moment that lies before the midnight after the
  cohort's last day, and as_of is known up to its own midnight: lived when k + 1 ≤ 24 · (as_of − the last day). In a model
  with `zoned` columns an hour less: a change of the clocks between the two may take one. A cell a part of the cohort has
  lived is a row (its events are there), but on no share of the curve; with a projection it is an estimate.
- **The rows.** The steps from the smallest found in a cohort (0; by hours down to −23: the hours of the anchor's day before its
  moment) to the largest, for every cohort that has lived them: a lived step without rows is a 0. An axis's own `fill` stops at the
  largest step each cohort has rows in, and a cohort that all left would have been read as censored, not as lost.
- **Refused**: `period` (on an axis it cuts the days read, not the cohorts: the cells before and after it would look
  empty; `cohort` chooses the cohorts), a shift, `@before` and `@after`, a window over dates and a measure counted by an
  inner statement (each reads other days than the step's), two keys of axes, and `"fill": false` or a merge of small groups
  (a lived step without rows would be missing, not 0).
- By days and weeks the numbers are those of `life_day` and `life_week` with the same anchor, step k that of k of life: the
  test compares every cell of the shop, bands, a tail and a state among them; by hours, with a triangle written in Python.

## Not done

- `"fill": false` and a merge of small groups with a projection (refused: the lived cells without rows are needed, and
  the merged row has no cohort to chain).
- A curve along an axis that counts from another date than the anchor, or under a shift, a cut or a window (above).
