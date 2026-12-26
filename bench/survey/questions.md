# Survey analytics: twenty questions with hand answers

Field: U.S. Census Bureau Household Pulse Survey (HPS), public-use files for weeks 52–63
(December 2022 through October 2023). The data are an experimental federal statistical product;
the files are read-only and no file in this folder depends on any other part of the repository.

## Common data facts, dirt and choices

### Files, keys, grain and weights

* Two stacked tables: `pulse_puf` (826,941 rows, 326 columns, one row per respondent-wave) and
  `pulse_repwgt` (826,941 rows, 162 columns: `SCRAM`, `WEEK`, 80 `HWEIGHTn`, 80 `PWEIGHTn`).
* Checked in the data: `SCRAM` is unique across all 826,941 rows and `(SCRAM, WEEK)` is unique;
  every PUF row has exactly one replicate-weight row; no weight is NULL, zero or negative
  (`PWEIGHT` range 32.24–465,565.32; `HWEIGHT` range 34.50–157,294.22); replicate weights have
  the same ranges and the same total as their base weight in every wave.
* Grain is a person-wave, but the respondent is one adult answering for a household. `PWEIGHT` is
  the person-level weight; `HWEIGHT` is the household-level weight. Use `PWEIGHT` for adult
  shares/totals and `HWEIGHT` for household shares/totals. In week 63 the sum of `HWEIGHT` is
  127,544,000 households; the sum of `PWEIGHT` is 254,966,752 adults. Using `PWEIGHT` for a
  household total roughly doubles it because larger households carry more adult weight.
* Weight totals per wave: weeks 52–54, `sum(PWEIGHT) = 252,481,011`; weeks 55–63,
  `sum(PWEIGHT) = 254,966,752` (a break of +2,485,741 adults at week 55). `sum(HWEIGHT)` is
  127,544,000 in all twelve waves. The week-55 break is a weighting-control change, not a measured
  population jump. Summing `PWEIGHT` over all twelve waves gives 3,052,143,801 adult-waves, not
  the number of distinct adults. Each wave is a separate cross-section; `SCRAM` never repeats
  across waves in this extract.

### Time

The parquet files contain `WEEK` only, no interview date and no time zone. All twelve waves are
complete released fielding windows. The Census release pages (fetched) list the windows in order:
week 52 Dec 9–19 2022; 53 Jan 4–16 2023; 54 Feb 1–13; 55 Mar 1–13; 56 Mar 29–Apr 10;
57 Apr 26–May 8; 58 Jun 7–19; 59 Jun 28–Jul 10; 60 Jul 26–Aug 7; 61 Aug 23–Sep 4;
62 Sep 20–Oct 2; 63 Oct 18–30. Because there are no dates in the microdata, the dates are only a
reading aid for labels and are not used in any calculation. There is no partial-week edge to trim.

### Answer codes and missing data

* Single-choice and yes/no items use substantive numeric codes, plus `-88` (missing/did not
  report) and `-99` (question seen but category not selected). They are numbers, not NULL.
* “Select all that apply” items are one column per choice: `1` chosen, `-99` question seen but
  this choice not selected, `-88` missing. In a select-all denominator, keep `-99` as “not
  chosen”, exclude only `-88`. (If `-99` is dropped from a select-all denominator, every
  remaining respondent is a chooser and the percentage is nonsense.)
* For a single-choice item, the valid denominator is the substantive code range only (for
  example `1..4` or `1..2`); both `-88` and `-99` are excluded.
* For skip-pattern items (rent, mortgage, formula, long COVID, etc.), people outside the
  universe also carry `-88` or `-99`; subset to the universe first, then remove remaining
  missing values. Denominator mistakes here are much larger than sampling error.
* Official recodes may encode missing as a normal-looking category: `PRIVHLTH` and `PUBHLTH`
  use `1` yes, `2` no, `3` missing. Treat `3` as missing, not as “no”.

Item nonresponse is large and uneven:

| Item, week 63 unless noted | Weighted missing `-88` | Note |
|---|---:|---|
| `INCOME` | 23.32% (`-99` another 2.19%) | 25.51% unusable; bracket item |
| `TENURE` | 21.60% | housing tenure |
| `PRIVHLTH` recode | 23.31% | `PUBHLTH` 25.49% |
| `TSPNDFOOD` | 15.59% (`-99` 5.11%) | spending |
| `FDBENEFIT1` | 12.22% (`-99` 77.56% not selected) | select-all SNAP |
| `ANXIOUS` | 18.20% (`-99` 0.64%) | usually 16–18%, but 9.54% in week 61 |
| `RECVDVACC` | 0.60% (`-99` 1.09%) | `-88` was 0.00% in weeks 52–60, then 3.42% in week 61 |
| `CURFOODSUF` | 11.34% (`-99` 0.89%) | food sufficiency |

Wave 61 is a response-pattern anomaly: mental-health and disability missingness collapses while
other items become *more* missing (for example `EXPNS_DIF` `-88` 8.90% in week 60, 12.01% in
week 61, 9.88% in week 62; `CURFOODSUF` 10.92%, 13.76%, 11.71%; `ANYWORK` 4.38%, 7.27%, 4.61%).
This is quantified in Q14 and should be flagged in any trend using week 61.

Questionnaire changes: 155 of the 326 columns are entirely NULL in one or more waves (plus
`EST_MSA`, null for 70% of rows in every wave). At week 55 the select-all option `FDBENEFIT3`
(“none of these”) appears; at week 58 the old `WHENCOVID` is replaced by `WHENCOVIDRV1–3` and
many phase-3.6 items disappear; at week 61 several child/formula items disappear and new items
appear; `LONGCOVID`'s documented universe changes at week 61 to adults with a prior infection
more than four weeks earlier. `MEDICAID`'s wording and universe also change with the calendar
year, so we did not use it for a trend. No used variable had impossible values outside its
dictionary range (checked for vaccine, food, expenses, anxiety, income, spending, child count).

### Replicate-weight uncertainty (used in Q16–Q19)

The HPS supplies 80 replicate weights for each base weight (`PWEIGHT1..80` or `HWEIGHT1..80`).
For an estimate `θ` (a share or a total) and replicate estimates `θ_r`, this file uses Fay’s
BRR standard error with Fay factor 0.5 and 80 replicates:

`SE(θ) = sqrt( sum_r (θ_r − θ)^2 / (80 × 0.25) )`  (equivalently `1/20` times the sum),

`MOE90 = 1.6448536269514722 × SE`.

The 90% multiplier is the Census HPS presentation convention; the replicate design and the
standard Fay formula are named from the HPS source-and-accuracy documentation linked below.
The PDF link itself was not recovered from the fetched page text, so the exact Fay coefficient
is **not looked up in the PDF**; it is the standard Fay 0.5 coefficient for 80 HPS replicates.
For a difference between two independent waves, `SE(diff) = sqrt(SE1² + SE2²)` and the same
90% multiplier gives the interval. The hand SQL uses `UNPIVOT ... ON COLUMNS('^PWEIGHT[0-9]+$')`
to turn the 80 columns into rows; no query takes anywhere near the one-minute limit.

### Sources

* HPS public-use data pages (fetched): https://www.census.gov/programs-surveys/household-pulse-survey/data/datasets.2023.html
* HPS technical documentation (fetched): https://www.census.gov/programs-surveys/household-pulse-survey/technical-documentation.html
* HPS 2023 source-and-accuracy statements (fetched, PDF links stripped):
  https://www.census.gov/programs-surveys/household-pulse-survey/technical-documentation/source-accuracy.2023.html
* Variable wording, universes, value labels and weight descriptions: the HPS data dictionaries
  shipped beside the files (weeks 52 and 63 read directly).
* Food security concepts: USDA Economic Research Service, “Food Security in the U.S.”
  (fetched): https://www.ers.usda.gov/topics/food-nutrition-assistance/food-security-in-the-us
* Long COVID question wording and HPS limitations: CDC/NCHS “Long COVID – Household Pulse
  Survey” (fetched): https://www.cdc.gov/nchs/covid19/pulse/long-covid.htm
* Disability: Washington Group on Disability Statistics, WG Short Set on Functioning (WG-SS),
  “a lot of difficulty” or “cannot do at all” in any domain; the standard WG-SS threshold is
  named from memory/standard coding and **not looked up** (the old site path returned 404; the
  site menu lists the current WG-SS page).
* Anxiety/depression: PHQ-4 ultra-brief screening scales, GAD-2 and PHQ-2, each item scored
  0–3 and a score of at least 3 taken as a positive screen; standard definition named from
  memory, **not looked up** in the original scale publication.
* SNAP, WIC, school meals, Medicaid, housing and price items: HPS item wording and universes
  from the data dictionaries; programme names and administrative meanings are standard U.S.
  federal programme definitions.

### Summary of the twenty questions

| # | Level | Question in one line |
|---|---|---|
| 1 | everyday | How many adults does each wave represent, and where does the weight total break? |
| 2 | everyday | What share of adults had received a COVID-19 vaccine in week 63? |
| 3 | everyday | What share of adults lived in households with food insufficiency, weeks 52–63 pooled? |
| 4 | everyday | What share of adults had a Washington Group disability in week 63? |
| 5 | everyday | How many households received SNAP in week 63, and what share of households? |
| 6 | ordinary week | What share of renter households was not caught up on rent in week 63? |
| 7 | ordinary week | What share of adults screened positive for anxiety (GAD-2) in each wave? |
| 8 | ordinary week | What share of adults had household income below $50,000 in week 63? |
| 9 | ordinary week | Among adults seeing price increases, what share used lower-price shopping or made no changes? |
| 10 | ordinary week | What share of adults used credit/loans or savings/assets for spending needs in week 63? |
| 11 | ordinary week | How difficult was paying usual household expenses by Census region in week 63? |
| 12 | ordinary week | Among adults in SNAP households, what share used a food pantry in the last 7 days? |
| 13 | ordinary week | What share of adults had private or public health insurance in week 63? |
| 14 | hard | Why did anxiety prevalence dip in week 61, and how much of it is missingness? |
| 15 | ordinary week | Among adults with children at home, what share received free school meals in week 63? |
| 16 | hard | What is the week-63 food-insufficiency share and its 90% replicate-weight margin of error? |
| 17 | hard | Did food insufficiency change from week 52 to week 63, and is the change significant? |
| 18 | hard | What did households spend on groceries in week 63, and what is the per-household average? |
| 19 | hard | Are Georgia and Wyoming food-insufficiency rates distinguishable from the national rate? |
| 20 | ordinary week | What share of all adults had long COVID in week 63, versus among infected adults? |

## Q01 — Represented adults per wave and the week-55 weight break

**Who asks and why.** Analysts and programme finance staff need the population denominator before
turning shares into counts, and need to know whether a count change is real or a reweighting.
Managers use it to reconcile weekly totals with published population controls.

**Definition and source.** `PWEIGHT` is the person-level (adult) weight in the HPS public-use
file; the sum over respondents in a wave estimates the civilian noninstitutionalised adult
population represented by that wave. Source: HPS data dictionary weight description and the HPS
public-use data page.

**Dirt, edges, choices.** No NULL or non-positive `PWEIGHT`; all twelve waves complete. There
are no dates or time zones in the file, so wave is the only time key. We report `sum(PWEIGHT)`
rounded to an integer and unweighted respondent count separately; we do not add weights across
waves.

**Plausible wrong answer.** Summing `PWEIGHT` over the stacked twelve-wave file gives
3,052,143,801 “adults”, which is 12.0 times the weekly 252–255 million and counts adult-waves,
not persons. Conversely, the unweighted 826,941 respondents are about 330 times too small for a
population count. Treating the week-55 increase of 2,485,741 (+0.98%) as real population growth
is also wrong: `HWEIGHT` stays at 127,544,000 in every wave, so the change is in the weight
controls.

**Answer (first rows).**

```
WEEK | adults_weighted | respondents | adults_millions
52   | 252481011       | 70685       | 252.481
53   | 252481011       | 68504       | 252.481
54   | 252481011       | 75709       | 252.481
55   | 254966752       | 72738       | 254.967
...  | ...             | ...         | ...
63   | 254966752       | 79371       | 254.967
```

Second way: `q01_b.py` loops over fetched rows in Python; exact match for all twelve rows.

## Q02 — COVID-19 vaccination in week 63

**Who asks and why.** Public-health managers monitor adult vaccine coverage and decide where
outreach is still needed; finance staff compare programme reach against denominators.

**Definition and source.** HPS item VAC1 (`RECVDVACC`): “Have you received a COVID-19 vaccine?”
`1` yes, `2` no. Share = weighted yes / weighted valid yes-or-no. Source: HPS week-63 data
dictionary and CDC/NCHS HPS technical notes.

**Dirt, edges, choices.** Exclude `-88` and `-99`; in week 63 valid adults are 250.662 million
of 254.967 million. Item missing is small in week 63 (`-88` 0.60% weighted, `-99` 1.09%), but
`-88` was 3.42% in week 61 and zero in weeks 52–60, so an unqualified twelve-wave series has a
response-code break at week 61. We report week 63 only and use the person weight.

**Plausible wrong answer.** Unweighted valid respondents give 86.627% instead of 82.739%
(+3.888 pp too high) because the respondent sample is not self-weighting. Keeping `-88` and
`-99` in the denominator gives 81.342% (−1.397 pp too low); treating `-99` as yes gives 82.428%
(+0.311 pp).

**Answer.** `WEEK 63 | vaccinated_pct 82.739 | valid_adults_millions 250.662`

## Q03 — Food insufficiency, weeks 52–63 pooled

**Who asks and why.** Food-programme managers, food-bank planners and policy analysts track
whether households lack enough food and compare it with SNAP and pantry use. Finance staff use
the implied number of adult-weeks to scale programme need.

**Definition and source.** HPS item FD1 (`CURFOODSUF`): in the last 7 days, which statement
describes the food eaten in the household? Food insufficiency is the “sometimes not enough to
eat” (code 3) and “often not enough to eat” (code 4) answers. Code 2 (“enough, but not always
the kinds of food wanted”) is not insufficient quantity. Source: HPS dictionary; USDA ERS food
security concepts (fetched). The HPS item is a short food-sufficiency measure, not the full
USDA 18-item module.

**Dirt, edges, choices.** Pooled over 12 waves, each wave contributes its own `PWEIGHT`, so the
result is an average weekly adult share over the period; the weight sum 313.389 million is
adult-weeks, not persons. Exclude `-88`/`-99` from the denominator (valid weights 2,689.421
million adult-weeks). `-99` is small (0.9% weighted in week 63) but `-88` is 10–14%; including
it changes the share by more than 1 pp. We do not impute missing food answers.

**Plausible wrong answer.** Treating code 2 as food insufficiency gives 44.500% instead of
11.653% (+32.847 pp, nearly four times too high). Using all adults including missing as the
denominator gives 10.268% (−1.385 pp); using valid unweighted respondent counts gives 7.91%
(−3.74 pp).

**Answer.** `food_insufficient_pct 11.653 | insufficient_adult_weeks_millions 313.389 | valid_adult_weeks_millions 2689.421`

Second way: `q03_b.py` loops over all rows in Python; exact match.

## Q04 — Disability under the Washington Group short set, week 63

**Who asks and why.** Disability-policy and benefit managers want the adult prevalence of
functional difficulty for programme targeting and accessibility planning.

**Definition and source.** Six WG-SS domains in the HPS: `SEEING`, `HEARING`, `REMEMBERING`,
`MOBILITY`, `SELFCARE`, `UNDERSTAND`. Each is coded 1 no difficulty, 2 some, 3 a lot, 4 cannot
do at all. The standard WG-SS disability threshold is at least one domain answered 3 or 4.
Source: HPS dictionary question wording; Washington Group on Disability Statistics WG-SS standard
threshold (not looked up on the WG site; standard coding).

**Dirt, edges, choices.** Require all six domains to be in `1..4`; rows with any `-88` or `-99`
in a domain are excluded from both numerator and denominator (123,021 rows overall are partial
or missing; 113,127 have some `-88`). In week 63, valid adults are 78.899% of weighted adults;
we do not count missing as “no disability”. Person weight is used.

**Plausible wrong answer.** Counting “some difficulty” (codes 2–4) as disability gives 65.804%
instead of 16.698% (+49.106 pp): two adults in three report some difficulty in at least one
domain. Unweighted valid respondents give 14.745% (−1.953 pp); putting all adults including
missing in the denominator gives 13.174% (−3.524 pp). Asking for six answers in the denominator
only gives 16.923% (+0.225 pp): 110 people with a 3 or a 4 and an unanswered item are then
counted above the line and not below it.

**Answer.** `WEEK 63 | disability_pct 16.698`

Second way: `q04_b.py` adds the weights person by person in Python; exact match.

## Q05 — SNAP households in week 63

**Who asks and why.** SNAP programme managers and budget analysts need the number and share of
households receiving SNAP, not the number of adults in them, for caseload and cost comparisons.

**Definition and source.** HPS select-all item FD6_NEW (`FDBENEFIT1`): does anyone in the
household receive SNAP or Food Stamp benefits? `1` chosen, `-99` question seen but not selected,
`-88` missing. The question asks about the household, so use `HWEIGHT`; one adult answers per
household. Source: HPS dictionary; USDA SNAP programme definition.

**Dirt, edges, choices.** For a select-all item keep `-99` in the denominator as “not chosen”
and exclude only `-88` (12.22% of weighted adults in week 63). Denominator is valid household
weight = 112.80 million of 127.54 million. `HWEIGHT` is the household weight; `PWEIGHT` counts
adults in those households. `FDBENEFIT3` (“none of these”) is NULL in weeks 52–54 and present
later, so we use `FDBENEFIT1` only, never a sum of options.

**Plausible wrong answer.** Counting adults with `PWEIGHT` gives 26.054 million and an adult
share of 11.641%, versus 12.718 million households and 11.275% of households — the count is
2.05 times too large. Keeping `-88` households in the denominator gives 9.972% (−1.303 pp).
Unweighted valid respondents give 7.597% (−3.678 pp), a large weighting gap.

**Answer.** `WEEK 63 | snap_households_weighted 12718361 | snap_household_pct 11.275 | snap_households_millions 12.718`

## Q06 — Renter households not caught up on rent, week 63

**Who asks and why.** Housing and rental-assistance managers need the share of renters in
arrears to size eviction-prevention need; local programme staff compare it with shelter demand.

**Definition and source.** HPS item HSE3 (`RENTCUR`): “Is this household currently caught up on
rent payments?” Universe is renters (`TENURE = 3`). Not caught up = code 2. Because the unit is
the household and the item is asked only of renters, use `HWEIGHT` and subset to `TENURE=3`
first. Source: HPS dictionary; standard housing-cost-burden/rental-arrears framing.

**Dirt, edges, choices.** `TENURE` itself has 21.60% weighted `-88` in week 63 and is excluded
when selecting renters; within `TENURE=3`, `RENTCUR` is nearly complete (only `-99`/`-88` small).
We exclude `RENTCUR` not in `(1,2)`. If we used all adults as the denominator, owners and
non-renters (many coded `-88`) would distort the rate.

**Plausible wrong answer.** Using all adults as denominator gives 2.574% instead of 11.442%
(−8.868 pp); unweighted valid renters give 9.147% (−2.295 pp). Using `PWEIGHT` among renters
gives 12.158% (+0.716 pp, an adult-weighted rather than household-weighted share). Keeping
missing `RENTCUR` inside the renter denominator gives 11.383% (−0.059 pp).

**Answer.** `WEEK 63 | renters_not_caught_up_pct 11.442 | renter_households_behind_millions 3.416`

## Q07 — Anxiety symptoms (GAD-2) in each wave

**Who asks and why.** Mental-health programme managers and analysts monitor population anxiety
over the year and compare waves; a manager deciding outreach saw the apparent week-61 dip and
needs a defensible series.

**Definition and source.** HPS items HLTH1 (`ANXIOUS`, nervous/anxious/on edge) and HLTH2
(`WORRY`, not able to stop/control worrying): frequency over the last 2 weeks, 1 not at all,
2 several days, 3 more than half the days, 4 nearly every day. These are the two GAD-2 items of
the PHQ-4 screening scale; recode 1→0, 2→1, 3→2, 4→3; score ≥3 is a positive anxiety screen.
Source: HPS dictionary; PHQ-4/GAD-2 standard definition (named from memory, not looked up).

**Dirt, edges, choices.** Exclude a respondent unless both `ANXIOUS` and `WORRY` are in `1..4`.
`-88` is 16–19% weighted in most waves but 9.54% in week 61; wave 61 is therefore plotted but
flagged (Q14 explains it). Using `PWEIGHT`; pooling not done here; each row is the valid-adult
share in that wave.

**Plausible wrong answer.** Using only “nearly every day” (`ANXIOUS=4`) gives 16.127% in week 63
instead of 29.532% (−13.405 pp). Treating missing respondents as non-positive gives 23.815% in
week 63 (−5.717 pp); unweighted valid respondents give 25.851% (−3.681 pp). A wave-61 reading
of 24.23% as a real improvement is wrong for the reason shown in Q14 (neighbours 28.24% and
28.68%).

**Answer (all twelve rows).**

```
WEEK | anxiety_positive_pct
52 | 29.032
53 | 27.712
54 | 28.212
55 | 28.364
56 | 28.085
57 | 27.693
58 | 28.191
59 | 27.284
60 | 28.236
61 | 24.230
62 | 28.683
63 | 29.532
```

Second way: `q07_b.py` loops over all rows in Python; exact match to printed rounding.

## Q08 — Household income below $50,000, week 63

**Who asks and why.** Policy analysts and programme finance staff use household income bands to
size income-tested programmes and describe the low-income population; the high income missing
rate also affects whether the estimate is publishable.

**Definition and source.** HPS item INC1 (`INCOME`) asks total household income before taxes in
the prior calendar year, in eight bands; codes 1–3 are below $50,000 (less than $25,000;
$25,000–$34,999; $35,000–$49,999). Source: HPS dictionary. This is a bracketed variable, so a
median or exact dollar mean cannot be recovered without borrowing external assumptions.

**Dirt, edges, choices.** Valid denominator is `INCOME IN 1..8`; exclude `-88` and `-99`.
`-88` is 23.32% weighted plus `-99` 2.19% = 25.51% unusable in week 63. We report the missing
share alongside the estimate; no imputation. Person weight, because the share is of adults
living in these households.

**Plausible wrong answer.** Putting missing income in the denominator as if valid gives 26.229%
instead of 35.214% (−8.985 pp). Unweighted valid respondents give 28.468% (−6.746 pp). Treating
`-99` as a real low-income band would also be wrong; `-99` is “question seen but category not
selected”, not income.

**Answer.** `WEEK 63 | income_below_50k_pct 35.214 | income_missing_pct 25.515`

## Q09 — Coping with price increases, week 63

**Who asks and why.** Consumer-finance and anti-poverty analysts want to know how adults respond
to perceived inflation — bargain shopping versus making no changes — and managers use the
strategy shares to target financial-literacy or assistance messages.

**Definition and source.** HPS item INFLATE3 (`PRICECOPE1..19`): “What changes, if any, have you
made or do you plan to make to cope with the increase in prices? (Select all that apply.)”
Universe: adults who think prices have increased in the last two months (`PRICECHNG = 1`).
We report `PRICECOPE1` (shop at lower-price stores, sales, coupons) and `PRICECOPE19` (“I have
not made any changes”). Source: HPS dictionary.

**Dirt, edges, choices.** This is a select-all item: `-99` means the choice was not selected and
stays in the denominator; only `-88` is removed. The denominator must be the eligible universe
`PRICECHNG = 1` *and* the option not `-88`. In week 63, 205.46 million adults perceived price
increases; 202.966 million have a usable `PRICECOPE1` response (2.49 million item missing).
Adults outside the universe (`PRICECHNG` not 1) are coded `-88` on the coping items and must not
be counted as “no changes”.

**Plausible wrong answer.** Dividing by all adults gives 55.729% shopping lower-priced instead
of 70.007% (−14.278 pp) and 5.671% making no changes instead of 7.123% (−1.452 pp), because only
79.6% of adults are in the eligible universe. Keeping item missing `-88` in the eligible
denominator gives 69.158% and 7.037% (slightly lower). Dropping `-99` from a select-all
denominator is worse: it leaves only choosers and would report 100% for whichever option is
kept.

**Answer.** `WEEK 63 | lower_price_shop_pct 70.007 | no_changes_pct 7.123 | eligible_adults_millions 202.966`

## Q10 — Sources used to meet spending needs, week 63

**Who asks and why.** Financial-counselling and household-finance managers track reliance on
credit and on savings/assets; finance analysts use these shares as early-warning indicators of
household liquidity stress.

**Definition and source.** HPS item SPN6 (`SPND_SRCRV1..11`): in the last 7 days, which sources
did you or household members use to meet spending needs? Select all that apply. We report
`SPND_SRCRV2` (credit cards or loans) and `SPND_SRCRV3` (money from savings or selling assets
or possessions, including retirement withdrawals). Source: HPS dictionary.

**Dirt, edges, choices.** Select-all coding: `1` chosen, `-99` not chosen, `-88` missing. For
each option the denominator is `option <> -88` (which keeps `-99` as not chosen). In week 63,
89.226% of weighted adults have a usable response for the credit item; the remaining 10.77% are
`-88`. Person weight. The options are not mutually exclusive, so shares do not sum to 100%.

**Plausible wrong answer.** Using all adults (including the 10.8% missing) as denominator gives
34.746% credit/loans instead of 38.941% (−4.195 pp), and 26.096% savings/assets instead of
29.247% (−3.151 pp). Unweighted valid credit responses give 38.128% (−0.813 pp).

**Answer.** `WEEK 63 | credit_loans_pct 38.941 | savings_assets_pct 29.247`

## Q11 — Difficulty paying usual household expenses by region, week 63

**Who asks and why.** Regional programme managers allocate assistance and compare hardship
across the four Census regions; a national aggregate hides the South’s higher rate. Finance
staff use “somewhat or very difficult” to size demand for emergency aid.

**Definition and source.** HPS item SPN4 (`EXPNS_DIF`): in the last 7 days, how difficult to pay
usual household expenses (food, rent/mortgage, car, medical, student loans, etc.)? Codes 1 not
at all, 2 a little, 3 somewhat, 4 very difficult. “Difficult” is codes 3–4; we also show code 4
alone. Regions are `REGION` 1 Northeast, 2 South, 3 Midwest, 4 West (recoded from `EST_ST`).
Source: HPS dictionary.

**Dirt, edges, choices.** Exclude `-88`/`-99` from the `1..4` denominator; valid share is
89–91% across regions in week 63. Person weight. We keep code 2 (“a little difficult”) out of
the “difficult” numerator; that is a definitional choice, stated explicitly. No time-zone or
partial-period issue.

**Plausible wrong answer.** Counting only “very difficult” (code 4) understates “somewhat or
very difficult” by 22.014 pp nationally (18.794% versus 40.808%). Unweighted respondents
understate the South by 8.084 pp (35.388% vs 43.472%). Using all adults including missing `-88`
as denominator lowers the national difficult share to 36.764% (−4.044 pp).

**Answer (all four rows).**

```
REGION | region_name | expenses_difficult_pct | expenses_very_difficult_pct
1 | Northeast | 38.430 | 17.477
2 | South     | 43.472 | 20.347
3 | Midwest   | 39.019 | 16.745
4 | West      | 39.782 | 19.023
```

## Q12 — Food pantry use among adults in SNAP households, week 63

**Who asks and why.** Food-bank managers and SNAP administrators ask how many SNAP households
still rely on a food pantry in the last 7 days, to plan distribution volumes and understand
overlap between public and charitable food assistance.

**Definition and source.** `FREEFOOD` (FD4): in the last 7 days, did you or anyone in the
household get free groceries from a food pantry, food bank, church or other free-food place?
Yes=1, No=2. Household SNAP receipt is `FDBENEFIT1=1` (select-all). The question asks about the
adult respondent's household; we condition on SNAP households and use a person-weight ratio for
“adults living in SNAP households”. Source: HPS dictionary; standard pantry/SNAP overlap framing.

**Dirt, edges, choices.** `FDBENEFIT1` select-all: `-99` not selected, `-88` missing; require
`FDBENEFIT1=1`. `FREEFOOD` is a single-choice item: valid `1` or `2`, exclude `-99` and `-88`
(only 0.21 million adults in SNAP households have `-99` on `FREEFOOD`, and no `-88` there in
week 63; including `-99` would lower the share to 24.745%). Numerator 6.447 million adults in
SNAP households who got free food; denominator 25.85 million adults in SNAP households with a
valid `FREEFOOD` answer. Weighted and unweighted results happen to be close here (24.85% vs
24.94%) but both are reported.

**Plausible wrong answer.** Reporting pantry use among all adults (7.350% in week 63) instead
of among SNAP households understates it by 17.594 pp. The reverse conditioning — share of all
pantry users who are in SNAP households — is 2.901%, 22.043 pp below 24.944% and answers a
different question. Including `-99` in the SNAP denominator gives 24.745% (−0.199 pp).

**Answer.** `WEEK 63 | pantry_use_among_snap_pct 24.944 | pantry_use_among_snap_unweighted_pct 24.854 | snap_pantry_adults_millions 6.447`

## Q13 — Private and public health insurance, week 63

**Who asks and why.** Health-policy analysts and Medicaid/insurance programme staff monitor the
composition of coverage; managers deciding outreach need to know how much of the population is
privately covered and how much publicly covered. The high recode missing rate is also a data
quality decision.

**Definition and source.** The HPS asks a matrix of coverage types (HLTHINS1–8); the public-use
file supplies official recodes `PRIVHLTH` and `PUBHLTH`, each coded 1 yes, 2 no, 3 missing.
We report the weighted share coded 1 among valid recoded adults (1 or 2); categories are not
mutually exclusive (a person can have both private and public coverage). Source: HPS dictionary
recode definitions.

**Dirt, edges, choices.** Exclude code 3 (missing) from the denominator; 23.31% of weighted
adults are missing on `PRIVHLTH`, 25.49% on `PUBHLTH` in week 63. Do not turn code 3 into “no”.
Person weight. Because recodes are official, we do not rebuild them from the matrix in this
answer; that also avoids the matrix's own `-99`/`-88` choices.

**Plausible wrong answer.** Treating the missing recode code 3 as “no insurance” gives 58.124%
private instead of 75.791% (−17.667 pp) and 31.252% public instead of 41.945% (−10.693 pp).
Unweighted valid private coverage is 79.795% (+4.004 pp).

**Answer.** `WEEK 63 | private_insurance_pct 75.791 | public_insurance_pct 41.945 | private_recoded_missing_pct 23.309 | public_recoded_missing_pct 25.493`

## Q14 — The week-61 mental-health dip and missingness (hard)

**Who asks and why.** A mental-health analyst sees a 4-point one-week drop in anxiety in week 61
and asks whether it is real. Managers need to know whether to report the improvement or flag the
week; a wrong conclusion would misallocate outreach.

**Definition and source.** Same GAD-2 definition as Q07. Missing share is weighted `ANXIOUS=-88`
out of all adults. Disability missingness uses any of the six WG-SS domains equal to `-88`.
“Valid-only” anxiety uses the valid `ANXIOUS`/`WORRY` denominator; “all-adults” uses all
`PWEIGHT` as denominator (missing treated as non-cases). Source: HPS dictionary; GAD-2 standard.

**Dirt, edges, choices.** Weeks 60, 61, 62 compared to separate the anomaly from trend. The
week-61 response pattern differs in *both* directions: `-88` on `ANXIOUS` falls from 16.95% to
9.54% then rises to 18.90%; disability `-88` falls from 19.27% to 11.95% then 20.32%; meanwhile
other items' `-88` rise in week 61 (examples in the common notes). Consequently the valid-only
GAD-2 share drops 4.01 pp, but the all-adult share drops only 1.51 pp. This is a response-code
break, not a credible one-week mental-health improvement; week 61 should be flagged, and a
valid-only 24.23% should not be compared naively with surrounding waves.

**Plausible wrong answer.** Reporting “anxiety fell from 28.24% to 24.23% in week 61” (a 4.006
pp improvement) ignores that the missing share simultaneously fell by 7.413 pp and disability
missingness fell by 7.323 pp, then both rebound in week 62 (valid anxiety 28.683%, missing
18.895%). Treating all missing as non-cases instead gives 21.566% in week 61 versus 23.076% in
week 60 (only a 1.510 pp fall), showing how much of the dip is response composition. Neither
number is a clean population change; flag the week.

**Answer (all three rows).**

```
WEEK | anxious_missing_pct | disability_missing_pct | anxiety_valid_pct | anxiety_all_adults_pct
60 | 16.948 | 19.272 | 28.236 | 23.076
61 |  9.535 | 11.949 | 24.230 | 21.566
62 | 18.895 | 20.320 | 28.683 | 22.957
```

Second way: `q14_b.py` loops over the weeks 60–62 slice in Python; exact match.

## Q15 — Free school meals among adults with children at home, week 63

**Who asks and why.** School-meal and child-nutrition managers estimate how many households with
children use free meals and decide outreach/certification effort; finance staff compare
participation with school-age population.

**Definition and source.** HPS select-all item `SCHLFDHLP_RV1` (“Did the student(s) receive free
meals at school?”) with universe `THHLD_NUMKID > 0`. `1` chosen, `-99` question seen but not
selected, `-88` missing. We report the weighted share of adults living with at least one child
under 18 with a valid response who chose free school meals. Source: HPS dictionary; USDA
National School Lunch Program free-meal concept.

**Dirt, edges, choices.** Universe `THHLD_NUMKID > 0` (37.91% of weighted adults in week 63);
then exclude `-88` on `SCHLFDHLP_RV1` (16.42% of adults with children). Valid denominator
80.783 million adults with children. Person weight for adults; we do not try to count children
with `THHLD_NUMKID` because the item is about whether any student received meals. `-99` stays as
not chosen in the select-all denominator.

**Plausible wrong answer.** Dividing by all adults gives 12.198% instead of 38.501% (−26.303 pp).
Keeping the `-88` children-households in the denominator gives 32.181% (−6.320 pp). Unweighted
valid adults with children give 30.269% (−8.232 pp), a large weighting gap.

**Answer.** `WEEK 63 | free_school_meals_pct 38.501 | free_school_meals_unweighted_pct 30.269 | adults_with_children_valid_millions 80.783`

## Q16 — Food-insufficiency share and 90% replicate-weight margin, week 63 (hard)

**Who asks and why.** A programme manager about to publish a week-63 headline needs the margin
of error, not just the point estimate, to know whether a change or a state comparison is
meaningful. Finance staff also need the count uncertainty for budget sizing.

**Definition and source.** Same food-insufficiency definition as Q03 (`CURFOODSUF` 3 or 4 among
valid 1–4), person weight. Variance from the 80 `PWEIGHTn` replicate weights with Fay 0.5 as
described in the common notes. Source: HPS source-and-accuracy documentation and the standard
Fay BRR formula.

**Dirt, edges, choices.** Exclude `-88`/`-99` from the denominator; keep the point estimate and
its replicate estimates on exactly the same set of rows. Use `sqrt(sum(diff²)/(80×0.25))`; no
finite-population correction is available or appropriate. 90% multiplier 1.6448536269514722.
Round share to 3 decimals, SE/MOE to 4 decimals. The count uses the replicate numerator totals
(same denominator-free estimator) for its SE.

**Plausible wrong answer.** A simple-random-sample binomial formula on the 72,478 valid week-63
respondents gives SE 0.1229 pp and 90% MOE 0.2021 pp, versus the design-based 0.2131 pp and
0.3505 pp — the naive MOE is 0.1484 pp (42%) too narrow and understates design effects
(design effect about 3.0 in variance). Using a 95% multiplier 1.96 instead of 1.645 gives
0.4176 pp (+0.0671 pp). Including missing answers in the denominator gives 10.268% (−2.234 pp)
and the wrong count.

**Answer.** `WEEK 63 | food_insufficient_pct 12.502 | se_pct 0.2131 | moe90_pct 0.3505 | ci90_low_pct 12.152 | ci90_high_pct 12.853 | adults_millions 27.977 | se_adults_millions 0.4691 | moe90_adults_millions 0.7716`

Second way: `q16_b.py` recomputes the share, count, SEs and MOEs with plain Python loops over
the week-63 rows and 80 replicates; exact match to all printed digits.

## Q17 — Did food insufficiency change between week 52 and week 63? (hard)

**Who asks and why.** Policy analysts ask whether food hardship rose over the 12-wave period and
whether the movement is larger than sampling error; managers use the answer for year-end
briefings. A bare difference of percentages is not enough.

**Definition and source.** Same food-insufficiency measure as Q03; each wave estimated
separately with its own `PWEIGHT` and 80 replicate weights. The two waves are independent
cross-sections in this extract (no `SCRAM` repeats), so the variance of the difference is the
sum of the two wave variances. 90% interval and two-sided z statistic from the same formula.

**Dirt, edges, choices.** Use the same valid denominator rule in both waves; no pooled weighting
or imputation. The weight-total break at week 55 is already irrelevant to a share within each
wave, but it is why counts across waves are not directly additive. Week 61 is not involved.
`SE(diff) = sqrt(SE52² + SE63²)` assumes independence across waves; the file provides no
paired-link identifier to do a covariance correction, and `SCRAM` is unique across waves.

**Plausible wrong answer.** Unweighted valid shares move from 7.67% to 8.53% (a change of
+0.859 pp) instead of +1.096 pp, understating the change by 0.237 pp (21.6%). A naive
binomial SE for the difference is about 0.179 pp instead of the design-based 0.3525 pp, making
the z statistic about 6.1 instead of 3.11 (verdict unchanged here but the margin would be
wrong). The change is significant at 90% (and at 95%): 1.096 pp against a 90% MOE of 0.580 pp.

**Answer.** `from_week 52 | to_week 63 | week52_pct 11.406 | week63_pct 12.502 | change_pp 1.096 | se_change_pp 0.3525 | moe90_change_pp 0.5797 | ci90_low_pp 0.516 | ci90_high_pp 1.676 | z_stat 3.110 | verdict significant at 90%`

Second way: `q17_b.py` loops over the weeks 52 and 63 slices and 80 replicates in Python;
exact match.

## Q18 — Household grocery spending in week 63: total, average and MOE (hard)

**Who asks and why.** Finance and food-market analysts need total household spending on
groceries and the average per household to size markets and interpret price pressure. The
survey's household weight, missing responses and topcoding all change the number.

**Definition and source.** HPS item SPN1 (`TSPNDFOOD`): during the last 7 days, how much did you
and your household spend on food at supermarkets, grocery stores, online and other places to
prepare and eat at home? Include SNAP purchases. Values 0–900; `-99`/`-88` are missing codes.
The item is a household expenditure, so use `HWEIGHT` (and `HWEIGHT1..80` for variance).
Total among reporting households = `sum(HWEIGHT × amount)`; per-reporting-household mean =
`sum(HWEIGHT × amount) / sum(HWEIGHT for valid)`. Source: HPS dictionary; household-level
weight description.

**Dirt, edges, choices.** Valid amounts are `0..900`; `-88` (15.59% weighted) and `-99` (5.11%)
are excluded, not treated as $0. `TSPNDFOOD` is topcoded at 900: 1,202 week-63 rows are exactly
900 (2.02% of reporting-household weight), so both total and mean are lower bounds. The data
also heap at round values (100, 150, 200, etc.), so the mean is not a precise continuous
measure. We do not impute missing spending; the total is for reporting households only. Had we
imputed the reporting mean to all 127.54 million households, the total would be about $31.96
billion instead of $25.71 billion; we keep the observed total and say so.

**Plausible wrong answer.** Using `PWEIGHT` as the household weight doubles total spending to
$54,635.29 million (+$28,923.17 million, 2.125×) and changes the mean to $270.21 (an
adult-weighted household mean, not a per-household mean). Dividing by all households with
missing as $0 gives a mean of $201.59 instead of $250.58 (−$48.99, 19.6% low). The unweighted
mean is $244.99 (−$5.59). The total's design-based 90% MOE is ±$270.97 million, not the naive
binomial margin.

**Answer.** `WEEK 63 | total_weekly_spend_millions_usd 25712.12 | se_total_millions_usd 164.74 | moe90_total_millions_usd 270.97 | mean_weekly_spend_per_reporting_household_usd 250.58 | se_mean_usd 1.29 | moe90_mean_usd 2.12 | reporting_households_millions 102.61`

Second way: `q18_b.py` loops over the week-63 rows and 80 HWEIGHT replicates in Python;
exact match. (The two ways also agree that this is a $25.71 billion reported-spending total,
not a population total with missing imputed.)

## Q19 — State rates and 90% MOEs: Georgia, Wyoming and the United States (hard)

**Who asks and why.** Regional and state programme managers ask whether a state's higher rate
is real or sampling noise before targeting resources. A point-estimate ranking alone can
mislead; small states have wide replicate-weight intervals.

**Definition and source.** Same food-insufficiency measure as Q03, week 63, person weight,
80 replicate weights. Georgia (`EST_ST='13'`) had the highest weighted week-63 state rate in
exploratory profiling; Wyoming (`'56'`) is a small-sample comparison. “United States” is all
51 jurisdictions in the file including the District of Columbia; no territories are present.
Source: HPS dictionary `EST_ST` labels; replicate design from HPS source-and-accuracy statement.

**Dirt, edges, choices.** State is text `'01'..'56'` with 51 values; use text comparison. Exclude
invalid `CURFOODSUF` from numerator/denominator; no state-specific missing imputation. 90%
replicate intervals; the national interval and state intervals are compared as if independent;
for Georgia versus US we can also compute a conservative difference interval. No time-zone or
partial-period adjustment.

**Plausible wrong answer.** Applying the national 90% MOE of ±0.3505 pp to states understates
the state MOEs of ±2.9589 pp (Georgia) and ±2.8484 pp (Wyoming) by about 8 times. Unweighted
state shares are far off: Georgia 10.93% versus weighted 16.93% (−6.00 pp) and Wyoming 9.25%
versus 12.67% (−3.43 pp). Georgia's interval (13.97–19.89%) lies entirely above the national
interval (12.15–12.85%), so Georgia is significantly above the national rate at 90%; Wyoming's
interval (9.83–15.52%) contains the national interval, so the 0.172 pp Wyoming–national
difference is not distinguishable.

**Answer (all three rows).**

```
area          | food_insufficient_pct | se_pct | moe90_pct | ci90_low_pct | ci90_high_pct
United States | 12.502                | 0.2131 | 0.3505    | 12.15        | 12.85
Georgia       | 16.931                | 1.7989 | 2.9589    | 13.97        | 19.89
Wyoming       | 12.674                | 1.7317 | 2.8484    |  9.83        | 15.52
```

Second way: `q19_b.py` loops over the week-63 slice and 80 replicates in Python; exact match.

## Q20 — Long COVID in week 63: all adults versus infected adults

**Who asks and why.** Public-health analysts and programme managers need both the population
burden of long COVID among all adults and the conditional share among people who had COVID,
because the two answer different budget and service questions.

**Definition and source.** HPS items `HADCOVIDRV` (ever tested positive or told by a provider)
and `LONGCOVID` (symptoms lasting 3 months or longer that were not present before COVID).
`1` yes, `2` no; `-88` missing/not asked. In week 63 the documented `LONGCOVID` universe is
adults with a prior infection more than four weeks earlier (old `WHENCOVID`/new `WHENCOVIDRV`
items are used to define this universe; see common notes). Source: HPS dictionary; CDC/NCHS
long-COVID HPS technical notes (fetched).

**Dirt, edges, choices.** All adults who never had COVID are not asked `LONGCOVID` and carry
`-88`; for population prevalence they are correctly in the denominator as non-cases, while for
the conditional share they are excluded. For the conditional denominator use
`HADCOVIDRV=1 AND LONGCOVID IN (1,2)` (134.42 million adults in week 63); for the all-adult
denominator use all `PWEIGHT` (254.97 million). The `LONGCOVID` question's universe changed at
week 61, so this answer is week 63 only and is not a twelve-wave trend. Person weight.

**Plausible wrong answer.** Presenting the conditional 25.649% as the share of all adults
overstates population long-COVID prevalence by 12.126 pp (it is 1.90× the correct 13.523%).
Presenting the all-adult 13.523% as the share among infected adults understates the conditional
share by 12.126 pp. Dividing by valid `LONGCOVID` answers only (25.65%) is the conditional
answer, not the population answer; the choice of denominator, not the arithmetic, is the issue.

**Answer.** `WEEK 63 | long_covid_all_adults_pct 13.523 | long_covid_among_infected_valid_pct 25.649 | long_covid_adults_millions 34.48 | infected_valid_adults_millions 134.42`

Second way: `q20_b.py` loops over the week-63 slice in Python; exact match.

## Second ways of counting — verification summary

The five hard questions and four other questions have an independently written second
implementation of another shape (plain Python loops over fetched rows instead of SQL
aggregation):

| Question | Second way | Agreement |
|---|---|---|
| Q01 | `q01_b.py` | exact, all 12 waves |
| Q03 | `q03_b.py` | exact |
| Q04 | `q04_b.py` | exact |
| Q07 | `q07_b.py` | exact, all 12 waves |
| Q14 (hard) | `q14_b.py` | exact, all 3 waves and all 4 columns |
| Q16 (hard) | `q16_b.py` | exact, share/count/SE/MOE/CI |
| Q17 (hard) | `q17_b.py` | exact, difference/SE/MOE/CI/z/verdict |
| Q18 (hard) | `q18_b.py` | exact, total/mean/SE/MOE |
| Q19 (hard) | `q19_b.py` | exact, 3 areas and all columns |
| Q20 | `q20_b.py` | exact |

The alternate scripts use the same Fay 0.5 variance formula but compute replicates in Python
loops. All printed values agree to the rounding shown in the hand answers.

## Final sceptic pass

Re-read all twenty answers against what is possible in this field:

* All shares lie within 0 and 1; all counts and dollar totals are positive and smaller than the
  represented population times plausible per-unit amounts.
* Q01 sums equal the wave-specific weight totals reported in the source note
  (252,481,011 and 254,966,752); the unweighted respondent counts equal the actual row counts
  by wave.
* Q05 household count (12.718 million) is below the adult count (26.054 million) because
  `HWEIGHT` and `PWEIGHT` measure different units; the ratio is plausible for poor households.
* Q16 and Q17 replicate SEs and 90% MOEs are plausible in size (food-insufficiency share about
  12.5% with a 0.35 pp 90% MOE; a 1.10 pp change is 3.1 standard errors); Q18's reporting-
  household total ($25.71 billion/week) implies about $250/week per reporting household times
  about 102.6 million reporting households, consistent with its mean and denominator; its 90%
  total MOE is 1.05%, not absurdly small.
* Q19 state intervals are much wider than the national interval (about 8× the MOE), as they
  should be for 1,989 Georgia and 772 Wyoming respondents; Georgia's lower bound exceeds the
  national upper bound.
* Q14's week-61 anomaly is visible as a simultaneous collapse of mental-health/disability
  missingness and a rise in other items' missingness; the valid-only and all-adult anxiety
  estimates bracket how much of the dip is composition.
* Nothing in the answers required a variable that is entirely NULL in the wave used; every used
  item is checked against the dictionary ranges and code conventions.
