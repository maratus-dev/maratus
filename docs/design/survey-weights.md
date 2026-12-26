# Design: survey weights and the sample design

SEMANTICS section 12 ("A sample design"); keys in docs/reference.md ("fact survey").

A survey's row stands for many people: its weight. Every published number is a sum of weights or a ratio of two, and its margin of error comes from
the sample design (strata, clusters, weights set to known totals), which the publisher gives as replicate weights: 80 more columns in the Household
Pulse Survey. `intervals` took each respondent as one independent draw. On that survey (week 63, 90 %): 367 million USD for 271 on the grocery
spend by the replicates, 0.47 points for 0.35 on food insufficiency, and 3.6 million adults either way on a total that is a census figure and has no error at all.

## How others do it

DAX, MetricFlow, Cube, LookML, Malloy and Snowflake's semantic views have weighted averages as formulas and no survey variance. Statistical packages do:
R's `survey` (`svrepdesign(weights, repweights, type, rho)`), Stata's `svyset [pw=w], brrweight(...) fay(0.5)`, SAS's `VARMETHOD=BRR(FAY=0.5)`.
The estimator is theirs: V = c Σ_r (θ_r − θ)², θ_r the statistic computed again with the replicate weight r.

| `method` | c, for R replicates | who publishes it |
|---|---|---|
| `brr` | 1 / R | half samples; also bootstrap weights (Statistics Canada) |
| `fay` | 1 / (R (1 − factor)²) | Census: the Pulse, the CPS and the ACS (4 / 80 is `factor: 0.5` with 80) |
| `jk1` | (R − 1) / R | one group left out at a time |
| `jk2` | 1 | pairs, one of each left out (TIMSS and PIRLS) |

## Decisions

1. **On the fact, by the column.** The design names the weight; a measure is weighted when its `expr` reads that column, so `sum(w)`, `sum(w * x)`, their
   ratios and definitions made from them get the right interval without a key of their own. Several designs on a fact: a person's weight and a household's.
2. **The measure is computed again whole**, its formula over the sums by the replicate weight, not linearised: what the packages do, and what makes a total
   that every replicate reproduces exact. Conditions (a guard's) read the answer's value.
3. **Around the value, not around the replicates' mean** (R's `mse = TRUE`, the Census's formula).
4. **`samples`: waves are drawn apart.** Replicate r of one wave has nothing to do with replicate r of the next. With the column that tells samples apart, only one
   sample's weights are replaced at a time and the variances add up, so the change of a share from week 52 to 63 has sqrt(se1² + se2²), the formula for independent samples. Without
   it all rows are one sample and a replicate goes through all of them (a panel, one file).
5. **No interval rather than the respondents'.** A trim, a window, a nested measure, another anchor, a calculation over the rows, a sum beside an unweighted
   count, two weights in one formula: both ends empty, the reason in `NOISE`. So have a difference's and `drivers`' parts. An average of `w * x` is
   no weighted average, and says so.
6. **A replicate without a value empties the interval** (a row without a replicate weight, a share whose base a replicate leaves empty): leaving it out would
   make the interval narrower for being less known.
7. **A weight without replicates** (`survey: {weight: w}`) keeps the interval of independent rows, with the note `SURVEY_NO_REPLICATES`. A weight the model does not
   declare cannot be told from a price: `sum(quantity * price)` looks the same.
8. **The normal quantile**, as the Census's 1.645, not Student's t with the design's degrees of freedom, which the replicates alone do not tell.

Checked against what the Census Bureau publishes: the 15 standard errors of the first row of Food Table 1, week 63 (`food1_se_week63.xlsx`: the adults by food
sufficiency in the US, Georgia and Wyoming) come out to all three decimals, and the total, for which the table prints a dash, with none. The margins of a
share, a mean and a change of waves, which that table does not print, agree with SQL written by hand over the published weights.

## The statement

One more scan of the part's rows sums them by each weight, a column a replicate (at most 500: Oracle holds 1000 columns), per keys and sample. The totals are then
turned into rows, a replicate each, so 826,941 respondents never become 66 million rows.
