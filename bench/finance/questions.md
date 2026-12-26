# New York City budget and financial plan: 20 questions, the answers by hand

Data: eight tables of NYC Open Data (Mayor's Office of Management and Budget), described in the SOURCE.md next to the data. Answers: `hand/qNN.sql`
(second ways `hand/qNN_b.sql` / `.py`); run with `python hand.py DATA_DIR [q01 q16_b ...]`.

## Conventions used everywhere

- Fiscal year runs 1 July - 30 June and is named by the year it ends in. Month 1 = July. "Post June" is the accrual period after June.
- "Latest statement" = the largest `pub_dt`: statement month August FY2027, uploaded 2026-12-07. `pub_dt` is the upload date on the portal, not a period.
- Statement tables (`fps_*`) are in millions of dollars, budget tables (`expense_budget`, `revenue_budget`) in dollars.
- A variance is "better / (worse)" as in the city's statements: revenue actual - plan, spending plan - actual. q03 says "over plan" instead.
- **Intra-city** (one agency buying from another) is money counted twice; city totals are quoted net of it. It is carried three different ways:
  in `fps_revenue` a positive line to leave out; in `fps_obligation` and `fps_forecast` negative lines to keep in the sum; in `expense_budget`
  the rows with a non-empty `intra_city_purchase_code` (their sum equals revenue funding source "Intra-City" to the dollar in the June 2026 file).
- **The label `fiscal_year` of the budget files means different things.** In `revenue_budget` it is the year of the adopted and modified columns
  (year 1 of the plan; year 2 is the next). In `expense_budget` it is the year of the `financial_plan_amount` column, and the adopted and current
  modified columns belong to the year before. Established from the data: the June publication labelled N+1 has plan N+1 equal to the adopted column
  of the next year's files, and its adopted column equals revenue's year-N adopted to the dollar.
- A budget file is a snapshot. Adding two publications, or two statements' year-to-date rows, is always wrong.

## Sources of definitions

- [PEFA] Public Expenditure and Financial Accountability, PI-1 aggregate expenditure outturn and [PI-3 revenue outturn](https://pefa.org/node/4628):
  actual against the originally approved budget. Looked up (indicator pages found by search; the formula is from memory).
- [GASB] Budgetary comparison: original budget, final budget, actual, variances
  ([Washington State Auditor's manual](https://sao.wa.gov/bars-annual-filing/bars-gaap-manual/reporting/required-supplementary-information-rsi/budgetary-comparisons)). Looked up (summary).
- [GFOA] [Budget monitoring](https://gfoa.org/materials/budget-monitoring): regular actual-to-budget comparison, closer for large and volatile items. Looked up.
- [OMB] NYC [financial plan](https://www.nyc.gov/site/omb/publications/finplan06-25.page) (totals "without intra-city") and monthly
  [Financial Plan Statements](https://www.nyc.gov/assets/omb/downloads/pdf/fps/fy26/fps-aug-2025.pdf) (actual, plan, better/(worse)). Looked up (search summaries, PDFs not read).
- Balanced budget (NYC Charter and the state Financial Emergency Act), PEG savings, cash-flow forecasting: from memory, not looked up.

---

## Every day

### q01. Where is revenue against plan, this month and year to date?
- Who, why: budget director, each statement; decides whether spending needs to be held back.
- Definition: actual and plan of the latest statement, "Current" and "Year-to-Date" rows apart, net of intra-city [OMB, GFOA].
- Choices: `Intra-City Revenue` dropped; plan is the plan as printed in that statement.
- Plausible wrong: sum `act` of the latest statement without `curr_ytd`: 27,955 against 23,801 (+4,154). All FY2027 rows: 67,269 (2.8x).
- Second way: q01_b (forecast table, same months): equal.
- Answer: August 4,146 vs 3,333, +813 (+24.4%); YTD 23,801 vs 23,445, +356 (+1.5%).

### q02. Which revenue lines drive the variance?
- Who, why: revenue analyst; which tax or fee to explain to the director.
- Definition: line variance actual - plan, year to date [GFOA].
- Choices: ten largest by absolute value; percent empty where plan is 0.
- Plausible wrong: rank the month's "Current" rows: property tax shows +115 better, while year to date it is -581 worse.
- Answer: General Property Tax -581 (-3.4%); Unrestricted Intergovernmental Aid +490 (plan 0); Fines +183; Licenses +93.

### q03. Which agencies are over their spending plan so far this year?
- Who, why: agency budget examiners; whom to call.
- Definition: obligations actual > plan, year to date [OMB statements].
- Choices: the intra-city elimination line is not an agency; "All Other" is kept as printed.
- Plausible wrong: use the month only: City University looks 188 over (year to date it is 11 under); or the revenue sign (actual - plan as "good").
- Answer: All Other +102, Police +95 (+8.8%), Fire +67 (+16.0%), Environmental Protection +31, Social Services +28.

### q04. How much cash did the city have at the end of the month, and a year ago?
- Who, why: treasurer; short-term investment and borrowing.
- Definition: ending balance of the cash flow statement for the statement month (from memory).
- Choices: month = the latest revenue statement's month (August). The cash table has no actual/forecast flag. In past years the month after the statement
  month also never moved afterwards (q20), so September's 15,922 is probably known too; it is not used.
- Plausible wrong: the last month in the table (June, a forecast): 10,028 (-969). Sum of the balance rows over months: 123,842.
- Second way: q04_b (July opening balance plus flows): equal.
- Answer: 2027: 10,997 (opened the month with 16,406). 2026: 4,954. Up 6,043.

### q05. How much is budgeted for overtime, by agency?
- Who, why: oversight analyst; uniformed overtime runs over every year.
- Definition: object codes OVERTIME, OVERTIME UNIFORM FORCES, PY OVERTIME; adopted and modified budgets [GASB original/final].
- Choices: newest file (June 2026): adopted and modified are FY2026, the plan column is the adopted FY2027. Grouped by agency number.
- Plausible wrong: read the file labelled 2027 as giving FY2027's modified budget: Police 966 instead of 778 (+188). Or add the plan column of all three publications labelled 2027: Police 2,332 (3x).
- Answer: Police 602 adopted, 966 modified, 778 new (-188 vs modified); Fire 454 / 564 / 549; Sanitation 163 / 323 / 225; Correction 161 / 369 / 150.

## An ordinary week

### q06. How is revenue growing against last year, by source?
- Who, why: economist; feeds the next forecast.
- Definition: year-to-date actual against the same statement month of the previous fiscal year (from memory).
- Choices: lines grouped by name (the table has no tree); Utility tax and tax audits are "other taxes"; intra-city dropped.
- Plausible wrong: set two months against last year's latest year to date (May, 106,117): -78% instead of +9.0%.
- Answer: total 21,830 to 23,801, +9.0%; property +4.9%, income +6.9%, sales +12.0%; "other grants and aid" 10 to 499 (one aid payment).

### q07. How big is the new budget, and who gets it?
- Who, why: everyone, after adoption; press and council briefings.
- Definition: adopted expense budget net of intra-city [OMB].
- Choices: FY2027 = `financial_plan_amount` of the June 2026 file; agencies by number; top ten and the rest.
- Plausible wrong: gross 128.426 bn (+2.184); or the column named `adopted_budget_amount`, which is FY2026: 117.79 (-10.6 bn).
- Second way: q07_b (revenue plan, year 2): net 125.842 equal; gross is 128.026, because the revenue file is 0.400 bn short of the expense file in June 2026. Not explained; the expense file is used.
- Answer: net 126.242 bn: Education 37.6, Miscellaneous 15.3, Social Services 14.9, Pensions 8.8, Debt Service 7.4.

### q08. Month by month, how did FY2026 revenue run against plan, and were past months restated?
- Who, why: analyst building the monthly report.
- Definition: month = "Current" row of that month's statement; year to date as printed; restatement = YTD(n) - YTD(n-1) - month(n) (from memory).
- Choices: net of intra-city; June is never published; February-May come from one upload (2026-09-16).
- Plausible wrong: add up the year-to-date rows as if they were months: 654,475 against 106,117 (6.2x).
- Second way: q08_b (loops): equal. City-wide totals show no restatement in FY2026.
- Answer: July 18,327 (-523), August 3,503 (+367), ... May 7,267; YTD May 106,117 vs plan 106,314.

### q09. What does cash look like to year end, and when is the low point?
- Who, why: treasurer; whether to borrow short term.
- Definition: projected month-end balances of the latest cash flow statement (from memory).
- Choices: "Adjustments" is not a month; months marked actual / probably known / forecast.
- Plausible wrong: read the previous statement (July): low 4,605 instead of 5,488 (-883).
- Answer: low 5,488 at end of February; June 10,028.

### q10. How much of spending is payroll, agency by agency?
- Who, why: budget examiner; separates headcount problems from contract problems.
- Definition: personal service (PS) share of obligations; other than personal service (OTPS) = total - PS (from memory).
- Choices: agencies present in both tables (debt service, reserves and the like have no PS line); shares are ratios of sums.
- Plausible wrong: average of the agencies' shares 33.5%; true city-wide share 5,769 / 33,041 = 17.5% (joined agencies only: 18.4%).
- Answer: Education PS 8.7% (August, early in the school year), Police 74.1%, Fire 68.3%, Social Services 3.0%.

### q11. How much of the annual plan is already used?
- Who, why: finance commissioner; pace check.
- Definition: year-to-date obligations / full-year plan, the full year including Post June [GFOA].
- Choices: full year from the forecast table of the same statement.
- Plausible wrong: compare with 2/12 = 16.7% and call it a 9.6-point overrun; the city books large items early and last year stood at 26.9%.
- Answer: FY2027 26.26% of 125,842; FY2026 26.88% of 115,907.

### q12. How many positions are budgeted, and where did headcount move?
- Who, why: workforce planner; hiring controls.
- Definition: budgeted full-time positions in adopted, modified and plan (from memory).
- Choices: newest file only; top ten and the total.
- Plausible wrong: add the plan positions of all publications labelled 2027: 920,657 against 307,199 (3x).
- Answer: 304,752 adopted FY2026, 307,199 adopted FY2027 (+2,447); Education +1,344, Correction -584, Police -489.

### q13. How did the FY2026 budget change from first plan to final modification?
- Who, why: council finance staff; how much was added after adoption.
- Definition: versions: plan, original (adopted), modified, final [GASB].
- Choices: gross, so that it matches the files; FY2026 is in the plan column of files labelled 2026 and in the modified column of files labelled 2027.
- Plausible wrong: filter `fiscal_year = 2026` and read the modified column: 123.845 bn (that is FY2025's) instead of 129.229 (-5.4 bn).
- Answer: 116.331, 116.949, adopted 117.791, then 121.277, 126.495, 129.229 (+11.4 bn over adopted).

### q14. Who pays for the new budget: city money, state or federal?
- Who, why: council and ratings analysts; exposure to federal and state cuts.
- Definition: revenue by funding source, shares of the total net of intra-city [OMB].
- Choices: June 2026 file labelled 2026; FY2027 is year 2.
- Plausible wrong: the adopted column (FY2026): city funds 87.5 bn instead of 95.7 (-8.2); with intra-city in the base the city share is 74.7% instead of 76.05%.
- Answer: city 95.7 bn (76.05%), state 20.8 (16.5%), federal 7.4 (5.9%).

### q15. How has actual revenue grown over seven years, by category?
- Who, why: long-range forecaster.
- Definition: audited-year actuals by category; compound yearly growth (from memory).
- Choices: the rows "TOTAL CITYWIDE REVENUES" (present up to FY2021 only) are dropped; actuals carry no intra-city.
- Plausible wrong: sum every row: FY2019 184,872 instead of 92,436 (2x), and growth from FY2019 to FY2025 turns into a fall in FY2022.
- Answer: total 92,436 to 118,100 (+4.17% a year); taxes 61,494 to 80,315 (+4.55%); federal peaks at 15,201 in FY2022.

## Hard, and still asked

### q16. How good are the revenue forecasts? Actual against the originally adopted budget
- Who, why: comptroller and fiscal monitors; whether the city budgets taxes conservatively.
- Definition: revenue outturn = actual / original budget [PEFA PI-3, GASB].
- Choices: original budget = adopted column of the first publication labelled with that year; net of intra-city; 12 budget categories mapped onto the 8 of the actuals
  (charges, fines, licences, miscellaneous, interest = "Miscellaneous"; transfers = "Capital IFA"). FY2019-FY2025.
- Plausible wrong: against the final modified budget instead of the original: FY2021 96.3% instead of 113.1% (16.8 points, and the sign of the story flips).
  With intra-city left in the budget: 110.7%.
- Second way: q16_b (loops, adopted total taken from the expense file): equal for all seven years.
- Answer: total 103.7, 102.4, 113.1, 109.1, 107.3, 105.7, 105.0 %; taxes 111.8% in FY2021; federal grants 171.2% in FY2021.

### q17. Which agencies end every year above their adopted budget?
- Who, why: council oversight; where the adopted budget is not a real limit.
- Definition: final modified budget - adopted budget, same fiscal year [GASB original to final].
- Choices: FY2021-FY2025; year N from the June file labelled N+1; agencies by number (two were renamed); all five years above. Modified budget, not actual spending: actuals by agency are not in these tables for those years at this grain.
- Plausible wrong: take the label as the year: 22 agencies instead of 27, one year off throughout.
- Second way: q17_b (loops): equal.
- Answer: 27 agencies; Health and Hospitals +5,640 m (+67.7%), Health +3,455, Housing +1,454, IT +1,197, Sanitation +1,044.

### q18. How did the year-end estimate for FY2026 move, and where did it stand against adoption?
- Who, why: fiscal monitor; how early the city shows its surplus.
- Definition: year end = actual to date + forecast for the rest + Post June [OMB statements].
- Choices: statement month from the revenue table; the four-statement upload is split by the `fisc_yr` suffix; net of intra-city.
- Plausible wrong: leave out Post June: May 115,138 instead of 125,101 (-9,963), which reads as a shortfall below the adopted 115,907.
- Second way: q18_b (actual to date from the revenue statement instead of the forecast table): equal in all 11 statements.
- Answer: 115,907 (July-September, the adopted), 118,233 (October), 122,370 revenue vs 123,350 spending (December-March, gap -980), 124,394 (April), 125,101 (May, +9,194).

### q19. Walk from last year's adopted budget to this year's, budget code by budget code
- Who, why: budget director's briefing: growth of old programmes against new and ended ones.
- Definition: bridge: new, ended, increased, decreased; the parts add to the total change (from memory).
- Choices: key = agency + unit of appropriation + budget code, rows summed first; gross; both years side by side in the June 2026 file. Rows are summed, never de-duplicated.
- Plausible wrong: classify rows instead of budget codes: "new" 2,157 m instead of 1,636, "ended" 2,795 m instead of 2,234.
- Second way: q19_b (loops): equal.
- Answer: 117,791.5 to 128,425.9 (+10,634.4): new +1,635.7, ended -2,234.3, increased +15,019.8, decreased -3,786.7.

### q20. How far off is the cash forecast, by how many months ahead?
- Who, why: treasurer and auditors; how much buffer to keep.
- Definition: forecast error = forecast - actual; bias and mean absolute error by horizon (textbook forecasting, from memory).
- Choices: FY2022-FY2026; horizon counted in months after the statement month (not after the upload date); actual = the statement that first closes the month; June has no such statement; "Adjustments" excluded.
- Plausible wrong: average over every month in every statement, closed months included: one mean of 771 for FY2025 that hides 4,000 at nine months; or horizon from `pub_dt`, which is wrong wherever uploads were late.
- Second way: q20_b (loops; actual taken from the year's last statement): same counts, means within 1 (rounding).
- Answer: 1 month: 2 (that month is already known); 2: 1,099; 4: 2,042; 7: 3,341; 9: 4,250. The bias is to the low side (mean error -555 at 2, -4,250 at 9).

## Dirt met, and what was done with it

- `expense_budget`: 13,147 fully duplicate rows in older files (none in the newest; their adopted and plan amounts are zero): kept.
- `fps_revenue`, FY2021: the January statement (uploaded 2021-03-11) is labelled December; one personal-service row of 2021-05-06 is labelled February. No answer above reads FY2021 statements.
- No June statement in any year; February-May 2026 arrive in one upload.
- `revenue_budget`: two date formats; 60 rows without a fiscal year (2016-2017 only); June 2026 is 0.400 bn short of the expense file for FY2027.
- `revenue_actuals`: total rows up to FY2021 only.
