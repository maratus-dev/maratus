# Staff: twenty questions about the US federal civilian workforce

Data: OPM Federal Workforce Data, quarter-end employment 2023-12 to 2026-09, accession and separation actions of 2024-2026.
Answers: `hand/qNN.sql`, run by `python hand.py DATA_DIR`. Second ways of counting (`hand/qNN_b.py`, plain Python loops): q06, q08, q09, q16, q17, q18,
q19, q20. Each takes the data directory as its argument; all agree with the SQL on every compared number (to 0.1; names and the q09 median are not compared).

## Conventions used everywhere

- One row of employment is one person at one quarter end. Headcount is `count(*)` of one snapshot; it is never summed over snapshots.
- Fiscal year (FY) is October to September, the federal year. Only FY2025 and FY2026 have complete flows: the action files start at January 2024
  (2022 and 2023 rows are late actions only). FY2026 ends at 2026-09; October 2026 actions exist and are left out.
- Flows are placed by the month of the effective date. The latest months are still revised by the publisher, so recent flows may be low.
- Average headcount of a year is the mean of five quarter ends (previous September, December, March, June, September). Turnover guides commonly take
  "separations / average number of employees" (SHRM, https://www.shrm.org/topics-tools/tools/how-to-guides/how-to-determine-turnover-rate ; seen in a
  web search summary, the page itself not read). Five points rather than two is our choice: the fall was uneven within the year.
- New hire: accession codes AC, AD, AE. Transfer in AA, AB; transfer out SA, SB. A transfer is not a hire or a departure for the government as a whole,
  but it is a departure for a department. (Categories as published in the data.)
- Departments are grouped by `department_code` (one code has two names; the later in alphabetical order is shown). Totals include every department,
  also the small ones a list does not show.
- Empty, `REDACTED` and `INVALID` values are never zero: they are left out of averages and shares, and the coverage is reported where it matters.
- No time zones: the data hold months and dates only.

## Two faults of the data that change answers

1. `length_of_service_years` in employment files up to 2025-12 is lower than the time since `service_computation_date_leave` for a large part of staff
   (about 35% of Defense rows, by 2 years on average in that department); from 2026-03 the two agree. Probably military service was left out before
   (our guess). OPM counts length of service as civilian plus creditable military service (FedScope data definitions, fedscope.opm.gov/datadefn; seen in
   a web search summary), so q09 and q19 count it from the service computation date.
2. Quarter-end headcount does not equal the previous one plus accessions minus separations (q08). The largest gap follows September 2025:
   +95,080 in that quarter and -65,618 in the next, which fits people with a 30 September effective date still counted on that day (our reading; the data
   hold no day of month and no person id to prove it).

## The questions

### Every day

**q01. How many people do we have now, by department?** Budget and workforce planners; the base of every other figure.
Definition: on-board employment at the last day of the quarter (OPM employment status data). All work schedules and appointment types.
Wrong: counting rows without picking a snapshot gives 26,337,929 instead of 2,017,021 (13 times).

**q02. How does that compare with the same date last year?** Leadership; where to look first.
Definition: 2026-09 against 2025-09, absolute and percent of the earlier value.
Wrong: against the previous quarter the government lost 18,512; against a year ago 173,198 (9 times more).

**q03. How many came in and went out, month by month?** HR operations; hiring capacity and backfill.
Definition: new hires and separations from government, transfers shown apart; the 12 months to 2026-09.
Wrong: counting transfers as hires and leavers gives FY2026 accessions 174,453 instead of 170,975 new hires and 215,467 separations instead of 204,156.

**q04. Why did people leave this fiscal year?** HR policy; retention or retirement planning.
Definition: separations by published category, share of all separations (transfers included, shown as their own categories); DRP = deferred
resignation programme flag.
Wrong: calendar 2025 instead of a fiscal year: 389,505 separations with quits 41.9%, instead of FY2026's 215,467 with quits 37.7%.

**q05. Where do our people work?** Facilities, locality pay, congressional inquiries.
Definition: headcount by duty-station state; withheld locations are their own line (47% of staff), shares given of all and of located staff. First 15 lines.
Wrong: "Virginia has 2.18% of the workforce" (share of all) against 4.15% of those with a published state; neither is Virginia's true share,
because the withheld rows (mostly Defense) are not spread like the rest.

### An ordinary week

**q06. What was each department's attrition rate in FY2025?** Department heads; ranking retention problems.
Definition: separations over average headcount; with and without transfers out; departments with 1,000 or more on average.
Wrong: dividing by the headcount at year end: USAID 437% instead of 119%, Education 76% instead of 54.5%, Treasury 32.4% instead of 31.1%.

**q07. Are people quitting more?** Leadership and unions.
Definition: quit rate = separations of category QUIT over average headcount (compare the quits rate of BLS JOLTS,
https://www.bls.gov/news.release/jolts.tn.htm , which is monthly over employment; search summary only). With and without the DRP.
Wrong: headline 7.02% to 3.92% reads as quitting fell by 44%; without the deferred resignations it is 4.19% to 3.73%.

**q08. Do hires and leavers explain the headcount change?** Finance, before trusting a forecast built on flows.
Definition: end minus start against accessions minus separations per quarter; all categories (transfers net out inside government, up to coding).
Wrong: rolling headcount forward by flows from 2025-06 gives a change of -146,641 for one quarter; the real one is -51,561 (off by 95,080).

**q09. Is the workforce getting more or less experienced?** Succession planning.
Definition: mean and median years since the service computation date at the snapshot's month end (days / 365.25); departments with 5,000 or more.
Wrong: averaging the published `length_of_service_years` says 12.15 to 13.38, "up 1.23 years"; in fact 13.49 to 13.42, unchanged.

**q10. What share of us is in STEM and in health jobs, and is it moving?** Workforce strategy.
Definition: published `stem_occupation`; denominator all staff (unspecified included, about 0.06%).
Wrong: the unweighted mean of department shares gives STEM 14.5% instead of 15.95% (2026-09).

**q11. Is there grade creep in the General Schedule?** Classification and budget offices.
Definition: pay plan GS only; mean and median grade, share in grades 13-15, over rows with a numeric grade; each September of 2024-2026.
GS grades are not comparable with wage-system or agency-own grades.
Wrong: grades "13"-"15" over all employees of any pay plan give 22.9% instead of 32.8%.

**q12. What is the average salary by department?** Budget estimates.
Definition: annualized adjusted basic pay, full-time (schedule F) only; redacted, empty and zero pay left out; no figure where under half of the
department's full-time staff have pay (Defense: none; Justice and Homeland Security: under half). The half is our rule. One record above 500,000 and
very low values are kept. The government-wide figure covers only the 52% with pay and is not a government average.
Wrong: withheld pay read as zero: 62,308 instead of 118,355 (all schedules give 62,308 against 117,796).

**q13. How many employees per supervisor?** Organisation design, delayering targets.
Definition: (all with a valid status that is not 2 or 4) / (status 2 supervisor or manager + status 4 supervisor CSRA). Leaders, team leaders and
management officials are not supervisors (our reading of OPM's supervisory status codes; not looked up). Veterans Affairs doubled its coded
supervisors (12,619 to 23,345) with no like change in headcount, so its ratio halves: a coding break to report, not a reorganisation to praise.
Wrong: counting codes 5, 6 and 7 as supervisors gives 4.84 instead of 6.16.

**q14. How exposed are we to retirement, and are we hiring young?** Workforce planners.
Definition: published age brackets; 55 and over, 65 and over, under 30, over rows with a bracket. No exact ages, so no eligibility rule is applied.
Wrong: the unweighted mean of department 55+ shares is 33.4% instead of 27.3%.

**q15. Did we hire more than last year?** Talent acquisition.
Definition: new hires (no transfers), FY2026 against FY2025; departments with 1,000 or more over the two years.
Wrong: calendar 2025 against 2024 gives 122,339 against 260,913, "down 53%"; the fiscal answer is +16.5%.

### Hard, and asked

**q16. What happened to the organisation chart?** Analysts who must rebuild time series after reorganisations.
Definition: sub-element codes at 2024-09 against 2026-09: gone, new, or the same code under another name. A gone code is not a lost job: people moved
to other codes. `HU**` is an invalid placeholder code; two codes (IN26, IN27) now carry one name, so names do not identify units.
Wrong: matching by name gives 52 units gone and 22 new; by code 40 and 9.

**q17. Bridge last fiscal year's headcount change for each department.** Finance and budget examiners.
Definition: start 2024-09 + new hires + transfers in - quits - retirements (voluntary, early, other) - other separations - transfers out = end 2025-09 +
unexplained; departments that started with 5,000 or more; the total includes all, also departments absent at both ends that still had actions.
Wrong: presenting the bridge as closing: 93,226 people government-wide are not explained by the actions of the year.

**q18. What is our twelve-month turnover at each quarter end?** Dashboards for leadership.
Definition: separations from government (no transfers) of four quarters over the mean of five quarter ends.
Wrong: one quarter times four says 31.4% at 2025-09; the twelve-month rate is 15.6% (and 8.35% against 16.87% at 2026-03, the other way round).

**q19. Do new people stay?** Recruiters and supervisors of probationers.
Definition: leavers from government with under one year since the service computation date (at the month of leaving) over the average number on board
with under one year (at the quarter ends). Service is all creditable federal service, not time in this agency; the two sides are measured at month ends,
so the rate is an indicator, not a cohort follow-up (no person id).
Wrong: dividing new-staff leavers by all staff gives 1.9% instead of 35.6% (FY2025). Using the published service column gives 34.3% and 33.8%,
hiding part of the difference between the years (35.6% and 33.3%).

**q20. Did General Schedule pay go up, or did the grade mix change?** Compensation analysts and budget.
Definition: full-time GS with numeric grade and published pay above zero, 2025-09 and 2026-09. Change of the average = rate effect (change of pay
within grade at the mean of the grade's two shares) + mix effect (change of its share at the mean of its two pays, less the mean of the two averages of
all), Kitagawa's decomposition of a difference of two rates (1955). Defense pay is
withheld, so this is GS outside the withheld agencies. The same per department (`q20_dept`): each department's own change in the two parts, and its part of
the change of all of them, which adds up over the departments.
Wrong: the average of all published pay rose 2,354 (115,442 to 117,796), across changing pay plans and schedules; GS full-time rose 1,677, of which
within-grade 1,843 and mix -166. The effect formulas read at the level of the total say 1,677 and 0.
Changed on 23 Dec 2026, with the hand SQL: until then rate was at the new shares and mix at the old pay (1,838 and -161), weights chosen without a source,
and a grade below the average that gained people had a positive mix (grade 03: +21, now -34). The old numbers are the last two columns of `hand/q20.sql`.

## First rows of each answer

q01 (124 rows)

```
department_code | department | headcount
TOTAL | ALL DEPARTMENTS | 2017021
DOD | DEPARTMENT OF DEFENSE | 668724
VA | DEPARTMENT OF VETERANS AFFAIRS | 448850
HS | DEPARTMENT OF HOMELAND SECURITY | 225910
DJ | DEPARTMENT OF JUSTICE | 107944
```

q02 (128 rows)

```
department_code | department | headcount_2025_09 | headcount_2026_09 | change | change_pct
TOTAL | ALL DEPARTMENTS | 2190219 | 2017021 | -173198 | -7.9
DOD | DEPARTMENT OF DEFENSE | 732350 | 668724 | -63626 | -8.7
TR | DEPARTMENT OF THE TREASURY | 108799 | 83063 | -25736 | -23.7
AG | DEPARTMENT OF AGRICULTURE | 91341 | 76909 | -14432 | -15.8
VA | DEPARTMENT OF VETERANS AFFAIRS | 461971 | 448850 | -13121 | -2.8
```

q03 (12 rows)

```
month | new_hires | left_government | net_from_outside | transfers_in | transfers_out
202510 | 7838 | 19090 | -11252 | 148 | 619
202511 | 11542 | 14184 | -2642 | 329 | 1120
202512 | 10677 | 44825 | -34148 | 201 | 849
202601 | 10091 | 18425 | -8334 | 249 | 918
202602 | 8038 | 11156 | -3118 | 208 | 704
```

q04 (9 rows)

```
code | category | fy2025 | fy2025_pct | fy2026 | fy2026_pct | fy2026_drp
SA | TRANSFER OUT - INDIVIDUAL TRANSFER | 16297 | 4.4 | 11188 | 5.2 | 10
SB | TRANSFER OUT - MASS TRANSFER | 84 | 0.0 | 123 | 0.1 | 0
SC | QUIT | 159373 | 43.1 | 81126 | 37.7 | 3966
SD | RETIREMENT - VOLUNTARY | 102505 | 27.7 | 70948 | 32.9 | 21094
SE | RETIREMENT - EARLY OUT | 20924 | 5.7 | 8226 | 3.8 | 6028
```

q05 (15 rows)

```
state | headcount | pct_of_all | pct_of_located
REDACTED | 943611 | 46.78 | 
DISTRICT OF COLUMBIA | 95736 | 4.75 | 9.04
CALIFORNIA | 78903 | 3.91 | 7.45
MARYLAND | 75657 | 3.75 | 7.15
TEXAS | 74456 | 3.69 | 7.03
```

q06 (37 rows)

```
department_code | department | avg_headcount | separations | of_which_transfers_out | attrition_pct | attrition_without_transfers_pct
AM | U.S. AGENCY FOR INTERNATIONAL DEVELOPMENT | 4036.2 | 4809 | 109 | 119.1 | 116.4
ED | DEPARTMENT OF EDUCATION | 3776.4 | 2060 | 98 | 54.5 | 52.0
NF | NATIONAL SCIENCE FOUNDATION | 1619.0 | 597 | 28 | 36.9 | 35.1
SB | SMALL BUSINESS ADMINISTRATION | 7975.8 | 2908 | 96 | 36.5 | 35.3
IB | U.S. AGENCY FOR GLOBAL MEDIA | 1155.2 | 420 | 22 | 36.4 | 34.5
```

q07 (2 rows)

```
fy | avg_headcount | quits | drp_quits | quit_rate_pct | quit_rate_without_drp_pct
2025 | 2269341.6 | 159373 | 64379 | 7.02 | 4.19
2026 | 2068148.0 | 81126 | 3966 | 3.92 | 3.73
```

q08 (11 rows)

```
quarter_end | headcount_start | accessions | separations | headcount_end | actual_change | change_from_flows | unexplained
202403 | 2261282 | 67742 | 46870 | 2278730 | 17448 | 20872 | -3424
202406 | 2278730 | 82079 | 54693 | 2300688 | 21958 | 27386 | -5428
202409 | 2300688 | 68246 | 58894 | 2313216 | 12528 | 9352 | 3176
202412 | 2313216 | 57850 | 60578 | 2312301 | -915 | -2728 | 1813
202503 | 2312301 | 37644 | 60296 | 2289192 | -23109 | -22652 | -457
```

q09 (19 rows)

```
department_code | department | headcount_2026_09 | avg_los_2025_09 | avg_los_2026_09 | median_los_2026_09
TOTAL | ALL DEPARTMENTS | 2017021 | 13.49 | 13.42 | 11.8
DOD | DEPARTMENT OF DEFENSE | 668724 | 14.03 | 14.01 | 12.5
VA | DEPARTMENT OF VETERANS AFFAIRS | 448850 | 11.09 | 11.13 | 9.1
HS | DEPARTMENT OF HOMELAND SECURITY | 225910 | 12.97 | 12.99 | 11.3
DJ | DEPARTMENT OF JUSTICE | 107944 | 13.87 | 13.49 | 12.1
```

q10 (2 rows)

```
quarter_end | headcount | stem | health | unspecified | stem_pct | health_pct
202509 | 2190219 | 359901 | 219781 | 1341 | 16.43 | 10.03
202609 | 2017021 | 321662 | 216021 | 1271 | 15.95 | 10.71
```

q11 (3 rows)

```
quarter_end | gs_headcount | with_grade | avg_grade | median_grade | grades_13_15_pct
202409 | 1539237 | 1539116 | 10.666 | 12.0 | 32.07
202509 | 1410226 | 1410109 | 10.821 | 12.0 | 32.89
202609 | 1270220 | 1270132 | 10.839 | 12.0 | 32.76
```

q12 (19 rows)

```
department_code | department | full_time | with_pay | pay_published_pct | average_pay | median_pay
TOTAL | ALL DEPARTMENTS | 1923938 | 1000239 | 52.0 | 118355.0 | 109641.0
DOD | DEPARTMENT OF DEFENSE | 650770 | 0 | 0.0 |  | 
VA | DEPARTMENT OF VETERANS AFFAIRS | 427318 | 420710 | 98.5 | 111182.0 | 97403.0
HS | DEPARTMENT OF HOMELAND SECURITY | 213134 | 47132 | 22.1 |  | 
DJ | DEPARTMENT OF JUSTICE | 107298 | 36172 | 33.7 |  | 
```

q13 (19 rows)

```
department_code | department | sup_2025 | per_supervisor_2025 | sup_2026 | per_supervisor_2026
TOTAL | ALL DEPARTMENTS | 296253 | 6.39 | 281544 | 6.16
DOD | DEPARTMENT OF DEFENSE | 119272 | 5.14 | 109663 | 5.1
VA | DEPARTMENT OF VETERANS AFFAIRS | 12634 | 35.57 | 23345 | 18.23
HS | DEPARTMENT OF HOMELAND SECURITY | 38816 | 4.94 | 37131 | 5.08
DJ | DEPARTMENT OF JUSTICE | 22460 | 4.01 | 21660 | 3.98
```

q14 (19 rows)

```
department_code | department | headcount | with_age | under_30_pct | age_55_plus_pct | age_65_plus_pct
TOTAL | ALL DEPARTMENTS | 2017021 | 2017021 | 8.2 | 27.3 | 5.4
HU | DEPARTMENT OF HOUSING AND URBAN DEVELOPMENT | 5845 | 5845 | 2.5 | 35.0 | 6.9
CM | DEPARTMENT OF COMMERCE | 41300 | 41300 | 7.0 | 33.4 | 10.7
HE | DEPARTMENT OF HEALTH AND HUMAN SERVICES | 72959 | 72959 | 3.2 | 33.3 | 8.9
VA | DEPARTMENT OF VETERANS AFFAIRS | 448850 | 448850 | 4.7 | 30.8 | 6.1
```

q15 (16 rows)

```
department_code | department | fy2025 | fy2026 | change | change_pct
TOTAL | ALL DEPARTMENTS | 146803 | 170975 | 24172 | 16.5
DOD | DEPARTMENT OF DEFENSE | 46375 | 46966 | 591 | 1.3
VA | DEPARTMENT OF VETERANS AFFAIRS | 25636 | 40612 | 14976 | 58.4
HS | DEPARTMENT OF HOMELAND SECURITY | 22360 | 23869 | 1509 | 6.7
IN | DEPARTMENT OF THE INTERIOR | 10030 | 10672 | 642 | 6.4
```

q16 (62 rows)

```
status | code | department_code | name_2024_09 | name_2026_09 | headcount_2024_09 | headcount_2026_09
gone | HUPP | HU | ASSISTANT SECRETARY FOR PUBLIC AND INDIAN HOUSING |  | 856 | 0
gone | HU04 | HU | OFFICE OF THE SENIOR COORDINATOR FOR SOUTHEAST/CARIBBEAN |  | 712 | 0
gone | HU05 | HU | OFFICE OF THE SENIOR COORDINATOR FOR MIDWEST |  | 522 | 0
gone | HU09 | HU | OFFICE OF THE SENIOR COORDINATOR FOR PACIFIC/HAWAII |  | 459 | 0
gone | HU06 | HU | OFFICE OF THE SENIOR COORDINATOR FOR SOUTHWEST |  | 421 | 0
```

q17 (21 rows)

```
department_code | department | start_hc | new_hires | transfers_in | quits | retirements | other_separations | transfers_out | end_hc | unexplained
TOTAL | ALL DEPARTMENTS | 2313216 | 146803 | 6370 | 159373 | 128682 | 64960 | 16381 | 2190219 | 93226
DOD | DEPARTMENT OF DEFENSE | 772549 | 46375 | 3034 | 49393 | 39015 | 14008 | 7962 | 732350 | 20770
VA | DEPARTMENT OF VETERANS AFFAIRS | 482831 | 25636 | 269 | 26427 | 17259 | 8266 | 1236 | 461971 | 6423
HS | DEPARTMENT OF HOMELAND SECURITY | 227566 | 22360 | 538 | 8579 | 9429 | 4446 | 1127 | 230497 | 3614
DJ | DEPARTMENT OF JUSTICE | 117129 | 6042 | 207 | 5573 | 7225 | 1102 | 911 | 112540 | 3973
```

q18 (8 rows)

```
quarter_end | leavers | leavers_12m | avg_headcount | rate_12m_pct | quarter_annualised_pct
202412 | 53190 | 189603 | 2293243.4 | 8.27 | 9.2
202503 | 55583 | 206128 | 2298825.4 | 8.97 | 9.66
202506 | 70199 | 230359 | 2291435.4 | 10.05 | 12.39
202509 | 174043 | 353015 | 2269341.6 | 15.56 | 31.42
202512 | 78099 | 377924 | 2221628.2 | 17.01 | 14.65
```

q19 (4 rows)

```
fy | service | avg_headcount | leavers | leaving_rate_pct
2025 | under 1 year | 118133.6 | 42038 | 35.6
2025 | 1 year or more | 2151052.2 | 310962 | 14.5
2026 | under 1 year | 72351.6 | 24073 | 33.3
2026 | 1 year or more | 1995597.2 | 179983 | 9.0
```

q20 (16 rows)

```
grade | n_2025_09 | n_2026_09 | avg_pay_2025_09 | avg_pay_2026_09 | change | rate_effect | mix_effect
ALL | 784195 | 699289 | 106894.4 | 108571.7 | 1677.3 | 1843.38 | -166.08
01 | 37 | 51 | 35020.78 | 35006.75 | -14.04 | -0.0 | -1.87
02 | 100 | 71 | 37533.18 | 38416.96 | 883.78 | 0.1 | 1.81
03 | 949 | 1200 | 41063.11 | 40727.26 | -335.86 | -0.49 | -33.81
04 | 5038 | 4702 | 44175.37 | 44884.02 | 708.65 | 4.66 | -18.93
```
