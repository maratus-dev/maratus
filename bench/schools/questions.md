# New York City public schools: 20 questions an analyst of the field asks, with answers counted by hand

Data: daily attendance, demographic snapshots and grades 3-8 state test results published on NYC Open Data (see the
data folder's SOURCE.md). Run: `python bench/schools/hand.py DATA_DIR [qNN ...]`. Each answer is `hand/qNN.sql`; a second
count in plain Python loops is `hand/qNN_b.py DATA_DIR` for q01, q09, q14 and q16-q20 (all agree with the SQL to the
printed digit; q18_b also measures the District-row difference).

Q1-Q5 are daily, Q6-Q15 weekly or ordinary reporting, Q16-Q20 hard.

## Definitions and sources

| Term | Definition used | Source |
|---|---|---|
| Attendance rate | sum of present / sum of (present + absent), over student-days | Columns: https://data.cityofnewyork.us/d/x3bb-kg5j ("released" = released from school for any reason). A City Council report file counts present days over days with reported attendance: https://catalog.data.gov/dataset/2021-city-council-october-attendance. Leaving "released" out of the denominator is my choice; no official statement on it was found |
| Register, ADM, ADA | average daily membership = membership days / days in session; ADA = days attended / days in session | NCES, Financial Accounting for Local and State School Systems (from memory, not looked up) |
| Chronic absence | attendance of 90% or less | NYSED / NYC DOE. **Cannot be computed**: these files have no pupil level |
| Proficiency | tested pupils at levels 3 and 4 / tested pupils | NYSED, e.g. https://www.nysed.gov/news/2023/state-education-department-releases-spring-2018-grades-3-8-ela-math-assessment-results (also: 2018 not comparable with earlier years) |
| Comparability | 2022 to be compared with care: https://nysed.gov/news/2022/state-education-department-releases-2021-22-final-state-assessment-results . 2023 has new learning standards and is not comparable with 2022 (from memory, a search did not confirm it). No 2020 or 2021 tests in the files | |
| Economic Need Index (ENI) | the DOE's school-level estimate of pupils in economic hardship | https://ibo.nyc.ny.us/iboreports/beyond-meal-status-a-new-measure-for-quantifying-poverty-levels-in-the-citys-schools-october-2015.html |
| Gap | difference of two groups' proficiency in percentage points | NAEP usage (from memory, not looked up) |
| Comparison group | schools of the same grade span with the most similar need | the idea of the NYC School Quality Guide's comparison group (from memory, not looked up); theirs is pupil-level, mine is not |
| "s" | the publisher's suppression of small groups (and, it seems, of some larger ones to protect the small) | the threshold was not looked up |

## Choices that hold everywhere

- Codes: `dbn` = district (2 digits), borough letter (M, X, K, Q, R), number. Districts 01-32 are community districts, 75
  special education, 79 alternative programmes, 84 charter schools.
- School year is September to June; "2018" in test files is the spring 2018 test. Dates are local calendar days.
- Rates are pooled (sum of numerators / sum of denominators), never an average of school or day rates.
- A demographic release **leaves out schools closed before it was made** (51 schools of 2013-14 are in the 2011-16
  release and not in the 2013-18 one). A year's schools are the union of the releases that have the year, one row per
  school and year, the later release winning (values never differ on shared rows). 2019-20 on has one release only, so
  schools closed between then and 2022 may be missing from those years.
- Test files hold School, District, Borough, Citywide and Charter School rows and "All Grades" / "All Students" subtotals:
  every query takes exactly one level.
- Duplicate (school, date) attendance rows exist only in 2006-09 and 2012-15, outside every attendance question here.

## Daily

### Q1. How was attendance on Thursday 31 January 2019, by borough, against the Thursday before?
- **Who and why:** the deputy chancellor's office, the morning after a day of extreme cold: is it the weather everywhere or a local problem.
- **Choices:** rate as defined above; all schools in the file; no school reported a zero denominator that day.
- **Plausible wrong:** the average of school rates gives 64.33% citywide, not 68.09% (-3.8 points). Present / enrolled gives 67.94%.
- **First rows:** K 68.57 (week before 92.90, -24.33); M 70.79 (93.10, -22.32); Q 71.70 (93.52, -21.82); ... CITY 68.09 (92.62, -24.53). The Bronx is worst, 58.40.

### Q2. Which District 9 schools were under 80% on 14 March 2019?
- **Who and why:** the district's attendance teacher coordinator, to decide whom to call.
- **Choices:** strictly below 80% before rounding; names from the 2018-19 snapshot.
- **Plausible wrong:** flagging by the year-to-date rate, the number a school report usually shows, finds 4 schools instead of 22. Present / enrolled finds the same 22 on this day (almost nobody was released).
- **First rows:** 09X126 61.7; 09X058 65.0; 09X132 65.4; 22 rows.

### Q3. Is year-to-date attendance (to 31 January) up or down against the same point last year, by district?
- **Who and why:** superintendents, for the mid-year review.
- **Choices:** 1 September to 31 January of both years; districts 01-32.
- **Plausible wrong:** comparing this year to date with last year's **full** year shows an average rise of +0.81 points where the true change is -0.17, and flips the sign in 23 of 32 districts.
- **First rows:** 01: 91.65 vs 92.31 (-0.66); 02: 92.14 vs 92.14; 03: 92.93 vs 92.99 (-0.06).

### Q4. Which schools have not sent attendance for Monday 3 June 2019?
- **Who and why:** the data office, before the day's citywide figure is released.
- **Choices:** expected = schools with a row on Friday 31 May (the data carry no calendar of who should report); the missing register is Friday's.
- **Plausible wrong:** taking the roster from the day itself finds 0 missing. Adding up the day's register as "the city's register" gives 718,173 pupils; 225,120 more sit in the 324 schools that are silent.
- **First rows:** 01: 6 of 28 (2,117 pupils); 02: 48 of 118 (25,492); 03: 10 of 44; CITY 324 of 1,579.

### Q5. How many pupils are on register now (1 March 2019) against the October count?
- **Who and why:** budget office; schools are funded per pupil and a fall in register means a mid-year adjustment.
- **Choices:** the same schools on 31 October and 1 March; register is a level, taken on a day, never summed over days. The audited snapshot (31 October) is beside it as a check.
- **Plausible wrong:** `sum(enrolled)` over the year's rows is 165 million. Using the snapshot of all schools, charters included, as the October figure gives 1,079,253 instead of 947,370.
- **First rows:** 01: 11,012 to 11,037 (+25); 02: 61,182 to 60,561 (-621); CITY 946,238 to 943,386 (-2,852), snapshot 947,370.

## Weekly and ordinary reporting

### Q6. Monthly attendance by borough, 2018-19
- **Who and why:** the monthly operations report.
- **Choices:** all days, pooled, so a day when one school is open weighs as one school.
- **Plausible wrong:** the mean of daily rates gives 85.97% for February instead of 91.65% (-5.7 points): 19-21 February have a single school each. June: 84.82 vs 86.31.
- **First rows:** 201809 city 92.83 (M 92.93, X 90.95, K 92.75, Q 93.82, R 94.42); 201810 93.54; 201811 91.88.

### Q7. Which day of the week has the worst attendance?
- **Who and why:** principals and programme staff, to decide where to put Friday incentives.
- **Choices:** only days with 1,400 or more schools reporting (full school days); extreme-weather days stay in.
- **Plausible wrong:** a mean of daily rates over all days makes **Thursday** the worst (90.17), not Friday (90.43). Pooled over the full days: Friday 90.53, Thursday 91.60.
- **First rows:** Monday 91.75 (29 days, worst 85.67); Tuesday 92.63; Wednesday 92.02; Thursday 91.60; Friday 90.53.

### Q8. The 20 schools with the lowest attendance last year
- **Who and why:** the chancellor's intervention list.
- **Choices:** 2018-19, districts 01-32, at least 150 reported days and an average register of 100, so that District 75 and 79 programmes and tiny sites are not compared with ordinary schools. The list is dominated by transfer high schools; the data do not mark them.
- **Plausible wrong:** without the district filter the two "worst schools" are District 79 programmes (31.96 and 39.57%), one with 22 pupils.
- **First rows:** 02M560 43.83; 13K616 46.44; 21K728 49.35.

### Q9. Average daily membership and attendance by district, 2018-19
- **Who and why:** finance; ADA and ADM drive aid formulas and staffing.
- **Choices:** each school's totals divided by its own reported days, then summed; schools with under 90 days left out.
- **Plausible wrong:** total days present / 185 calendar days gives a city ADA of 815,728 instead of 861,131 (-45,403, -5.3%), because schools do not report on every date.
- **First rows:** 01: ADM 11,015, ADA 9,950 (90.32%); 02: 60,738 / 55,286; CITY 944,729 / 861,131 (91.15%).

### Q10. How has enrolment changed by district from 2017-18 to 2021-22?
- **Who and why:** planning office; school closures and mergers, budgets.
- **Choices:** 2017-18 from the union of releases (see above); pre-K counted as published; 84 = charters.
- **Plausible wrong:** the newest release alone gives a city 2017-18 of 1,080,602 instead of 1,089,752, and District 12 a fall of 16.4% instead of 22.7%. Stacking the releases without removing the overlap doubles 2017-18 (2.17 million).
- **First rows:** 01: 11,249 to 9,913 (-11.9%); 02: -9.0%; CITY 1,089,752 to 1,003,629 (-7.9%); charters +23.1%.

### Q11. Share of pupils in poverty, English learners and pupils with disabilities by district, 2021-22
- **Who and why:** Title I and staffing allocation.
- **Choices:** poverty is text with "Above 95%" for 135 schools: low bound counts them as 95%, high bound as 100%.
- **Plausible wrong:** casting and summing drops those schools' poor pupils but keeps their enrolment: city 69.26% instead of 73.8-74.1%, District 9 58.56% instead of 92.3-94.0% (-34 points). The average of school percentages is 74.98%.
- **First rows:** 01: poverty 63.07-63.48, ELL 8.21, SWD 22.99; 02: 53.09-53.10; CITY 73.81-74.05, ELL 14.63, SWD 21.22.

### Q12. Math and English proficiency by district, 2023, with 2019 beside it
- **Who and why:** every superintendent, the day results come out.
- **Choices:** the District rows as published. They count more pupils than the school rows add up to (see Q18). 2019 is context only: standards changed.
- **Plausible wrong:** the average of school percentages gives 47.71% for city math 2023 instead of 49.9%.
- **First rows:** 01: math 54.7 (2019 52.5), ELA 59.6 (54.9); 02: 76.8 / 77.6; CITY math 49.9 (45.6), ELA 51.7 (47.4).

### Q13. The gap in math proficiency between White and Black / Hispanic pupils over the years
- **Who and why:** equity officers, the board, journalists.
- **Choices:** Citywide rows, grades 3-8; breaks in the series at 2018, 2022 and 2023.
- **Plausible wrong:** averaging school percentages (suppressed schools drop out) gives White 64.6 and Black 37.0 in 2023, a gap of 27.6 points instead of 35.8 (-8.2).
- **First rows:** 2013 Asian 60.9, White 50.1, Black 15.3, Hispanic 18.6, gaps 34.8 / 31.5; 2023 gaps 35.8 / 34.5.

### Q14. How has the ethnic composition of pupils changed since 2011-12?
- **Who and why:** diversity plan reporting.
- **Choices:** union of the three releases; other = multiracial, Native American and missing together, because the releases split them differently.
- **Plausible wrong:** taking 2013-14 to 2016-17 from the 2013-18 release loses up to 13,262 pupils (2013-14: 1,046,041 instead of 1,059,303, Black 28.05% instead of 28.32%).
- **First rows:** 2011-12: 1,654 schools, 1,025,221, Asian 15.41, Black 29.29, Hispanic 39.81, White 14.50; 2021-22: Black 24.61.

### Q15. Top 15 district schools in math, 2023
- **Who and why:** parents' guides, the press office.
- **Choices:** at least 30 tested; "All Grades"; district-run (School rows).
- **Plausible wrong:** the percentage column is text holding "s": sorting it as published puts suppressed schools on top and "98.8" above "100.0". (A minimum size matters less than usual here: no school above 93.3% tested under 50.)
- **First rows:** 03M859 100.0 (66 tested); 02M077 98.8; 01M539 98.7.

## Hard

### Q16. Did the same pupils do better a year later? Grade 3 in 2018 to grade 4 in 2019, by district
- **Who and why:** curriculum leads, judging grade 4 teaching.
- **Choices:** a cohort, not matched pupils (movers cannot be followed); only schools with a published figure both times; both years are after the 2018 test change. Proficiency shares, since scale scores of two grades are not on one scale.
- **Plausible wrong:** the usual "grade 4 this year against grade 4 last year" compares different children and says **+2.98** points; the cohort changed **-2.66**. The sign differs citywide; the cohort fell in 28 of 32 districts.
- **First rows:** 01: 59.52 to 55.70 (-3.82; same grade +4.07); 02: -3.02; CITY 759 schools, 53.26 to 50.61.

### Q17. Which schools beat the odds: far above schools with similar need? Math 2019
- **Who and why:** the research office, to pick schools to learn from.
- **Choices:** district schools with 50+ tested; grade type from the tested grades (elementary, middle, K-8); peers are the 40 of the same type nearest in ENI (itself excluded, every school as near as the 40th in), their results pooled; "Above 95%" ENI = 95.
- **Plausible wrong:** the raw top 15 of the same schools shares only 4 with this list.
- **First rows:** 09X294 90.1% vs peers 30.1 (+59.9), ENI 95; 21K253 91.8 vs 35.3; 20K310 87.1 vs 37.5.

### Q18. How proficient are pupils with disabilities in each district's schools, given suppression?
- **Who and why:** the special education office, to target support.
- **Choices:** math 2023; community districts 01-32; bounds: every hidden pupil not proficient / every hidden pupil proficient. The District row is shown beside, but it counts pupils no School row holds (District 01: 618 against 488; the same 130 appear for All Students), presumably District 75 programmes, so it answers another question.
- **Plausible wrong:** the published schools alone give one confident number where the data allow a wide range: District 17 shows 22.94%, the truth lies in 13.51-54.62%. Quoting the District row as "our schools" differs by up to 5.9 points from even the published schools (District 13: 22.50 vs 16.63).
- **First rows:** 01: 9 of 19 schools suppressed, published 24.93, bounds 18.24-45.08; 02: 52.16, 40.33-63.01.

### Q19. What happened to the schools of 2013-14: kept, renamed, gone; and how many are new?
- **Who and why:** planning; long series must follow a school through a new name, and closures must be counted.
- **Choices:** identity is the code, not the name; names compared without case and punctuation; "gone" = no row in 2021-22 (closed, merged or recoded: the data do not say which). Truncated old names may count a few as renamed.
- **Plausible wrong:** taking 2013-14 from the 2013-18 release alone finds 38 schools gone instead of 89 (and 12,463 pupils instead of 25,725). Matching by name finds 239 new schools instead of 189.
- **First rows:** charter: gone 12 (4,298 pupils), renamed 13, same 156, new 102; district: gone 77 (21,427), renamed 33, same 1,490, new 87.

### Q20. Did high-need schools lose more in math from 2019 to 2022?
- **Who and why:** recovery funding decisions.
- **Choices:** the same district schools with a published figure both years; quartiles of schools by 2018-19 ENI, schools of equal need in one quartile; percentage points. Participation fell (354,065 to 279,873 tested), so the two years are not the same children; NYSED asks for caution.
- **Plausible wrong:** reading the change as relative ("lost x per cent") says the neediest quartile lost three times what the least needy did (-29.0% against -9.8%); in points it is -8.36 against -6.57, and the third quartile lost most (-9.48). Citywide rows of unmatched schools give -7.62 instead of -7.88.
- **First rows:** Q1 (268 schools, ENI 6.9-61.3): 66.83 to 60.27; Q2 (268): 49.87 to 41.17; Q3 (261): 35.51 to 26.04; Q4 (264): 28.77 to 20.42; all 47.15 to 39.28.

## Asked in this field and not answerable from these data

Chronic absence, suspensions, graduation and cohort rates, pupil-level growth, mobility, spending per pupil, class size.
