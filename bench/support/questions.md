# Support / IT service management field: 20 questions and hand answers

All answers are in `hand/q01.sql` ... `hand/q20.sql`, run by `hand.py DATA_DIR`.
The dataset is the UCI Machine Learning Repository dataset 498, "Incident management
process enriched event log", DOI 10.24432/C57S4H, CC BY 4.0:
<https://archive.ics.uci.edu/dataset/498/incident+management+process+enriched+event+log>
(looked up; field definitions below are quoted or paraphrased from its Variable
Information where marked UCI). The process and indicator vocabulary is ITIL 4 incident
management and ServiceNow Incident Management documentation; those pages were not
looked up and are named from memory, except the Atlassian incident-management KPI
page which was fetched: <https://www.atlassian.com/incident-management/kpis>.

## Data audit and conventions used everywhere

- Grain: 141,712 rows, one logged update per row, 24,918 incidents (`number`).
  The unique row key is `(number, sys_mod_count, sys_updated_at, incident_state)`.
  There are 5 duplicated `(number, sys_mod_count)` pairs, separated by timestamp/state
  (e.g. one is `New` then `Active`); no fully duplicated rows.
- Event order used throughout: `(sys_mod_count, sys_updated_at, incident_state)`
  ascending. 14,118 consecutive pairs share the same timestamp, so ordering by
  timestamp alone is ambiguous; `sys_mod_count` resolves it.
- States: `New`, `Active`, `Awaiting User Info`, `Awaiting Vendor`, `Awaiting Problem`,
  `Awaiting Evidence`, `Resolved`, `Closed`, and 5 rows of `-100` in 2 incidents
  (June 2016; outside the analysis windows, treated as a non-standard state). Every
  incident's last state is `Closed`. `active` is essentially `state <> 'Closed'` (one
  `Resolved` row has `active = false`); it is not used instead of the state.
- `opened_at` is incident-constant, range 2016-02-29 01:16 to 2017-02-16 14:17.
  `closed_at` is incident-constant and equals the timestamp of the final `Closed`
  event in every incident. `resolved_at` is incident-constant; for all 23,362 non-null
  incidents it equals the timestamp of the latest row whose state is `Resolved`.
  It is NULL in 1,556 incidents (3,141 rows), of which 1,543 do have `Resolved` rows
  (many were created directly in `Resolved`) and 13 have none. When a resolution
  timestamp is needed, `resolution_ts = coalesce(resolved_at, max(sys_updated_at)
  filter (where incident_state = 'Resolved'))`; this uses the same rule as the
  non-null field and recovers 1,543 of the 1,556 missing timestamps.
- `made_sla` changes within an incident in 9,114 cases, always `true -> false`
  (one incident is `false` throughout); 16 incidents have a tied `sys_updated_at`
  across the change, so timestamp-only `arg_max` is unsafe. Incident-level
  `made_sla = bool_and(made_sla) = last row by event order`; false means SLA missed.
  UCI describes `made_sla` as "whether the incident exceeded the target SLA"; the
  ServiceNow field name "Made SLA" means true = target met. We treat false = missed.
  There are no SLA target durations in the data.
- `priority`: 4 values, UCI says calculated by the system from impact and urgency.
  383 incidents change priority globally; 93 of the 7,934 incidents opened in April
  2016 change between their first and last row. "Priority at opening" means the
  priority on the first event row; "final priority" is the last row. Questions 3, 7,
  17, 18 and 20 use priority at opening unless stated.
- `assignment_group`: 79 values including `?` (14,213 rows, 3,855 incidents). UCI
  says missing values mean unknown information, so `?` is excluded from group
  rankings and hand-overs, not treated as a group. In April-opened incidents, 764
  have final group `?` and 238 have `?` on the first row. `assigned_to` has 27,496
  `?` rows and is not used.
- `reassignment_count` (UCI: number of times the group or support analyst changed)
  is cumulative; final max ranges 0..27. It increases 23,414 times while the group
  string changes 23,322 times; 94 increments occur without a group change and 2 group
  changes without an increment. Question 9 uses the official field; Question 6 uses
  named group-to-group changes.
- `reopen_count` (UCI: number of times the resolution was rejected by the caller):
  positive in 275 of 24,918 incidents globally (max 8), 85 of the April-resolved
  cohort. Event transitions also find 85 reopened incidents in that cohort.
- `sys_created_at` is NULL in 53,076 rows and, when present, equals the first row
  timestamp rather than `opened_at`; it is not used. `opened_at` is the start time.
- Other dirt left out of these questions: 5 rows have `sys_updated_at < opened_at`
  (all on 29 Feb 2016, outside April); `closed_code` is `?` in 107 incidents;
  `category` is `?` in 78 rows; `cmdb_ci`/`vendor`/`problem_id` are nearly all `?`.
- Time zone: timestamps are stored as wall-clock values with no stated time zone
  (published as dd/mm/yyyy HH:MM). No time-zone or DST conversion is applied;
  "day" means the stored calendar date, and business hours use the stored clock.
- Incomplete periods: opened volume is 8,995 in March, 7,934 in April, 7,508 in May
  2016 (24,437 of 24,918 incidents, 98.1%), then only 274 incidents from June 2016
  to February 2017. Resolution and closure events for March-May incidents continue
  into later months, so later months are not comparable opened-volume periods and
  are not annualised. Most questions use April 2016 (a full stable month) or the
  week 11-17 April 2016; Question 13 shows March-May side by side.
- First rows of answers are shown below; the SQL files return the complete result.
  Percentages in SQL are shares rounded to 4 decimals.

## Questions

### Q1. How many incidents were opened on each day of 11-17 April 2016?

- **Who asks / why:** service-desk manager, for daily staffing, queue capacity and
  weekend cover. Also the first line of a daily operations report.
- **Definition and source:** incident volume = count of distinct `number` whose
  `opened_at` falls on the calendar day. UCI event log grain (one incident, many
  update rows), looked up; ITIL 4 incident record is created at logging.
- **Choices and dirt:** count distinct incidents, not rows; use `opened_at`, not
  `sys_created_at`; all timestamps treated as one unshifted clock; week is
  Monday-Sunday 11-17 April 2016. No incomplete-period issue inside the week.
- **Plausible wrong answer:** count event rows instead of incidents. For the week
  that gives 10,555 rows instead of 1,995 incidents (5.29 times too high); on
  11 April 2,052 rows vs 383 incidents, on 15 April 2,007 vs 396.
- **Answer (first rows):**

| day | incidents_opened |
|---|---:|
| 2016-04-11 | 383 |
| 2016-04-12 | 397 |
| 2016-04-13 | 377 |
| 2016-04-14 | 371 |
| 2016-04-15 | 396 |

  (rest: 2016-04-16 = 42, 2016-04-17 = 29)
- **Second way:** `hand/q01_b.py` loops over raw `(number, opened_at)` rows and
  uses Python sets per day; it returns the same 7 numbers.

### Q2. How many resolutions (entries into `Resolved`) happened on each day of 11-17 April 2016?

- **Who asks / why:** service-desk manager / incident manager, for daily solved
  output and backlog movement; contrasts with daily opened count.
- **Definition and source:** a resolution is a state change into `Resolved` (first
  row of a `Resolved` spell). ServiceNow Incident Management state model and ITIL 4
  incident resolution; ServiceNow docs not looked up. An incident reopened and
  resolved again counts again, hence the extra `incidents_resolved` column.
- **Choices and dirt:** consecutive `Resolved` rows (edits while resolved) are not
  new resolutions; ordering uses `(sys_mod_count, sys_updated_at, incident_state)`;
  `resolved_at` is NULL for 1,556 incidents and for repeated rows it is the last
  `Resolved` row, not the first entry into the state; timestamps unshifted. Week
  11-17 April 2016.
- **Plausible wrong answer:** count distinct incidents whose `resolved_at` date is
  in the week: 1,970 instead of 2,121 resolution events (-151, -7.1%; e.g. 15 April
  407 vs 437), because missing `resolved_at` and updates while resolved are ignored.
  Counting rows whose state is `Resolved` gives 2,159 (+38, +1.8%).
- **Answer (first rows):**

| day | resolutions | incidents_resolved |
|---|---:|---:|
| 2016-04-11 | 405 | 404 |
| 2016-04-12 | 411 | 411 |
| 2016-04-13 | 409 | 407 |
| 2016-04-14 | 418 | 418 |
| 2016-04-15 | 437 | 437 |

  (rest: 2016-04-16 = 25/25, 2016-04-17 = 16/16)
- **Second way:** `hand/q02_b.py` replays each incident's states in Python and
  counts transitions into `Resolved`; identical to the last digit.

### Q3. On 15 April 2016, how many incidents were opened at each priority?

- **Who asks / why:** duty manager, to see the day's priority mix and whether
  critical/high cover is needed; also a daily input to SLA exposure.
- **Definition and source:** priority is the ServiceNow priority calculated from
  impact and urgency (UCI Variable Information, looked up); "at opening" is the
  priority on the first event row. All four priority labels are kept, including
  zero rows.
- **Choices and dirt:** use first row, because 93 April incidents change priority;
  use `opened_at` date, unshifted clock; include zero counts for missing labels.
  Ties in `sys_updated_at` resolved by event order.
- **Plausible wrong answer:** use final (last) priority instead of opening priority:
  you get 3 Critical instead of 0, High 3 instead of 2, Moderate 385 instead of 389
  (4 of 396 incidents changed priority, so one wrong label appears where there were
  no critical incidents).
- **Answer (all rows):**

| priority | incidents |
|---|---:|
| 1 - Critical | 0 |
| 2 - High | 2 |
| 3 - Moderate | 389 |
| 4 - Low | 5 |

### Q4. Which named assignment groups received the most new incidents on 15 April 2016?

- **Who asks / why:** queue manager / team leads, for daily dispatch and workload
  balance; finance sees cost capacity per group.
- **Definition and source:** assignment group in charge of the incident (UCI
  `assignment_group`, looked up); the first row is the group at opening. Group `?`
  is unknown (UCI: missing = unknown) and is excluded; 12 incidents on 15 April have
  no known first group.
- **Choices and dirt:** first row group, not current/final group; exclude `?`;
  unshifted calendar day; rank top 10 named groups, ties broken alphabetically by
  group label.
- **Plausible wrong answer:** use the final assignment group: Group 70 gets 197
  instead of 244 (-47, -19.3%), Group 20 falls from 20 to 6 (-70%), and Group 39
  appears second with 25 although it received almost none at opening.
- **Answer (top 10):**

| assignment_group | incidents |
|---|---:|
| Group 70 | 244 |
| Group 20 | 20 |
| Group 24 | 14 |
| Group 65 | 8 |
| Group 22 | 7 |

  (rest: five groups with 6 each: Group 12, Group 25, Group 5, Group 66, Group 73)

### Q5. Of the incidents opened on 15 April 2016, how many and what share missed SLA?

- **Who asks / why:** service-desk manager and finance/contract owner, to monitor
  the day's breach exposure; the cohort is finished later, so this is a retrospective
  daily scorecard.
- **Definition and source:** SLA miss = incident-level `made_sla = false`, where
  incident-level is `bool_and(made_sla)` (UCI `made_sla`, and ServiceNow "Made SLA";
  UCI page looked up, ServiceNow docs not looked up). No target times exist in the
  data, so the vendor's own flag is the only target measure.
- **Choices and dirt:** count incidents, not rows: 9,114 incidents have mixed
  `made_sla` rows; one incident is false from the start. Timestamps unshifted;
  cohort by `opened_at` date 15 April 2016. No future-censoring adjustment because
  all incidents are eventually Closed.
- **Plausible wrong answer:** count rows where `made_sla = false`: 3.64% instead of
  18.43% (understated by 14.79 percentage points, 5.1 times lower), because rows
  with true outnumber the false rows within each missed incident.
- **Answer (all rows):**

| incidents_opened | missed_sla | miss_share |
|---:|---:|---:|
| 396 | 73 | 0.1843 |

### Q6. Which group-to-group hand-overs were most frequent in April 2016?

- **Who asks / why:** incident manager / process owner, to find costly ping-pong
  between support groups and redesign routing; groups also use it to see who hands
  work to whom.
- **Definition and source:** UCI defines `reassignment_count` as "number of times
  the incident has the group or the support analysts changed" (looked up). Here a
  hand-over is a consecutive event-row change of `assignment_group` from one named
  group to another named group. ITIL 4 hand-off between support groups.
- **Choices and dirt:** require both sides named (not `?`); consecutive same-group
  rows are not hand-overs; ties in timestamp ordered by `sys_mod_count`; event time
  in April 2016 (not incident opened date). `reassignment_count` also counts
  analyst-only changes (94 increments without group change) and `?` transitions.
- **Plausible wrong answer:** include transitions involving `?`: Group 70 -> `?`
  with 865 events becomes the top "hand-over" instead of the true top
  Group 20 -> Group 70 with 345 (+520, 2.5 times); `?` -> Group 70 (109) also
  enters the top.
- **Answer (top 10):**

| from_group | to_group | handovers |
|---|---|---:|
| Group 20 | Group 70 | 345 |
| Group 70 | Group 39 | 342 |
| Group 70 | Group 20 | 178 |
| Group 39 | Group 70 | 175 |
| Group 70 | Group 25 | 101 |

  (rest: Group 66->70 94, Group 54->70 83, Group 56->70 77, Group 69->70 75,
  Group 70->55 72)

### Q7. For incidents opened in April 2016, what share missed SLA overall and by priority at opening?

- **Who asks / why:** service-desk head / finance, monthly SLA performance review
  and penalty exposure; priority breakdown shows whether high priorities are really
  protected.
- **Definition and source:** same incident-level `made_sla = false` flag as Q5; UCI
  defines priority as system-calculated from impact and urgency (looked up);
  priority at opening = first event row. ITIL 4 service level management.
- **Choices and dirt:** `bool_and(made_sla)` per incident avoids 16 tied-timestamp
  traps; all 7,934 incidents opened 1-30 April 2016 included, even those resolved
  later (all are eventually Closed). `?` does not occur in priority. Timestamps
  unshifted.
- **Plausible wrong answer:** row-level share `false` = 4.48% instead of 23.30%
  (understated by 18.82 percentage points, 5.2 times lower). Using final priority
  instead of priority at opening gives Critical 83/84 = 98.81% (vs 42/49 = 85.71%)
  and High 144/144 = 100% (vs 114/117 = 97.44%).
- **Answer (all rows):**

| priority | incidents | missed_sla | miss_share |
|---|---:|---:|---:|
| 1 - Critical | 49 | 42 | 0.8571 |
| 2 - High | 117 | 114 | 0.9744 |
| 3 - Moderate | 7626 | 1686 | 0.2211 |
| 4 - Low | 142 | 7 | 0.0493 |
| All | 7934 | 1849 | 0.2330 |

- **Second way:** `hand/q07_b.sql` uses window row numbering to pick first-row
  priority and last-row `made_sla` instead of `arg_min`/`bool_and`; identical.

### Q8. How long after resolution are incidents closed? (incidents resolved in April 2016)

- **Who asks / why:** operations manager / auditor, to check closure discipline and
  whether resolution timestamps are stale or an automatic batch closes tickets;
  finance cares about unbilled/unclosed work.
- **Definition and source:** closure lag = `closed_at - resolution_ts`; resolution_ts
  is the same as resolved_at with fallback to the latest `Resolved` event timestamp
  (see conventions); UCI defines `closed_at` as incident user close date/time and
  `resolved_at` as resolution date/time (looked up). ServiceNow closure process
  (not looked up from memory).
- **Choices and dirt:** include the 446 April-resolved incidents with NULL
  `resolved_at` via the event-log fallback; `closed_at` is always the final `Closed`
  event; timestamps unshifted, durations in elapsed 24-hour days across nights and
  weekends (no working-hour calendar exists). Cohort = resolution_ts in April 2016
  (8,240 incidents), not opened date.
- **Plausible wrong answer:** drop NULL `resolved_at`: 7,794 incidents instead of
  8,240 (-446, -5.4%), share closed later than 6 days falls from 0.78% to 0.38%
  (about half), mean drops from 5.22 to 5.12; reporting the mean as 5.22 days
  instead of median 5.02 overstates the typical lag by 4.0%. The real pattern is an
  almost fixed ~5-day auto-close: 97.54% close between 5 and 6 days.
- **Answer (all rows):**

| resolved_incidents | median_days | mean_days | share_lt_5d | share_5_to_6d | share_gt_6d |
|---:|---:|---:|---:|---:|---:|
| 8240 | 5.02 | 5.22 | 0.0169 | 0.9754 | 0.0078 |

### Q9. Among incidents opened in April 2016, how does SLA miss rate vary with reassignment count?

- **Who asks / why:** process owner / team leads, to argue for fewer hand-overs
  and better first-line routing; finance sees rework cost.
- **Definition and source:** reassignments = incident max `reassignment_count`
  (UCI: "number of times the incident has the group or the support analysts
  changed", looked up); SLA miss = incident `made_sla = false`; ITIL 4 problem of
  repeated transfers.
- **Choices and dirt:** use the official cumulative field's maximum, not row-level
  values (rows repeat the snapshot); buckets 0, 1, 2-3, 4+ chosen by us; April
  opened cohort; timestamps unshifted. Using actual named group changes instead
  shifts bucket sizes by 5/2/6/1 incidents and changes no conclusion.
- **Plausible wrong answer:** row-level weighting of `made_sla`: gives 2.65%,
  5.19%, 7.56%, 9.73% for buckets 0, 1, 2-3, 4+ instead of 12.64%, 28.56%, 47.91%,
  63.81% (understated 4.8-6.6 times).
- **Answer (all rows):**

| reassignments | incidents | missed_sla | miss_share |
|---|---:|---:|---:|
| 0 | 4690 | 593 | 0.1264 |
| 1 | 1877 | 536 | 0.2856 |
| 2-3 | 958 | 459 | 0.4791 |
| 4+ | 409 | 261 | 0.6381 |

### Q10. Of incidents resolved in April 2016, how many were later reopened and what share?

- **Who asks / why:** quality manager / service-desk head, to measure resolution
  quality and caller rejection; finance relates it to repeat work.
- **Definition and source:** UCI `reopen_count`: "number of times the incident
  resolution was rejected by the caller" (looked up); ServiceNow reopen process
  (not looked up). Cohort = incidents with resolution_ts in April 2016 (8,240).
- **Choices and dirt:** use incident max `reopen_count` (official flag) rather than
  event rows; count incidents, not reopen events; include missing `resolved_at`
  via fallback (446 incidents); reopened later than April still counted because
  `reopen_count` is final; timestamps unshifted. One global incident has
  `reopen_count = 0` despite a `Resolved -> Active` transition, and 11 move
  `Closed -> Active`; in the April-resolved cohort both definitions agree at 85.
- **Plausible wrong answer:** use incidents opened in April with reopen_count > 0:
  69/7,934 = 0.87% instead of 85/8,240 = 1.03% (16% low, because reopen belongs to
  resolution date, not opening date). Counting reopen events in April gives 95
  events instead of 85 incidents (+11.8%).
- **Answer (all rows):**

| resolved_incidents | reopened | reopen_share | max_reopens |
|---:|---:|---:|---:|
| 8240 | 85 | 0.0103 | 4 |

### Q11. What share of incidents opened in April 2016 ever entered an Awaiting state, and which?

- **Who asks / why:** team lead / incident manager, to see how much work is parked
  on user, vendor or problem teams and which waiting type dominates; daily/weekly
  queue review.
- **Definition and source:** ServiceNow states beginning with `Awaiting`
  (Alert/User Info/Vendor/Problem/Evidence; ServiceNow Incident Management state
  model, not looked up from memory); ITIL 4 pending/waiting time. Entry = a state
  change from a different state into an `Awaiting *` state.
- **Choices and dirt:** distinct incidents, not entries and not rows; an incident
  can enter several awaiting types (41 incidents did, one entered three), so the
  "Any awaiting state" row is distinct incidents (1,529), not the sum of type rows
  (1,571); state changes ordered by event key; April opened cohort; `?` not used.
- **Plausible wrong answer:** sum the per-type distinct counts: 1,571 instead of
  1,529 (+42, +2.7%) and 19.80% instead of 19.27%; or count update rows in
  Awaiting states: 3,957 rows vs 1,529 incidents (2.6 times).
- **Answer (all rows):**

| state | incidents | share_of_opened |
|---|---:|---:|
| Any awaiting state | 1529 | 0.1927 |
| Awaiting Evidence | 2 | 0.0003 |
| Awaiting Problem | 63 | 0.0079 |
| Awaiting User Info | 1419 | 0.1789 |
| Awaiting Vendor | 87 | 0.0110 |

- **Second way:** `hand/q11_b.py` replays state changes in Python and takes Python
  set unions; identical.

### Q12. Which categories had the most incidents opened in April 2016, and their SLA miss rates?

- **Who asks / why:** problem manager / service owners, to target recurring
  affected services; finance/management sees where breach cost concentrates.
- **Definition and source:** UCI `category`: "first-level description of the
  affected service" (looked up); incident-level category from first row; SLA flag
  same as Q5/Q7. ITIL 4 problem management input.
- **Choices and dirt:** category is snapshotted per row; first-row category is used
  (category is almost constant per incident; `?` is 78 rows and does not enter the
  top 10); count incidents not rows; top 10 by incident count, ties by label;
  April opened cohort; timestamps unshifted.
- **Plausible wrong answer:** count rows per category: Category 26 leads with 5,441
  rows vs Category 42 5,242, while at incident level Category 42 leads 1,242 vs
  1,105; row-level SLA miss would also report ~4.5% instead of 13.69% for
  Category 42 and 45.54% for Category 46.
- **Answer (top 10):**

| category | incidents | missed_sla | miss_share |
|---|---:|---:|---:|
| Category 42 | 1242 | 170 | 0.1369 |
| Category 26 | 1105 | 138 | 0.1249 |
| Category 53 | 1001 | 235 | 0.2348 |
| Category 46 | 762 | 347 | 0.4554 |
| Category 32 | 430 | 34 | 0.0791 |

  (rest: Category 23 359/0.3565, Category 9 348/0.2960, Category 20 342/0.1111,
  Category 35 335/0.0418, Category 37 328/0.1982)

### Q13. How many incidents were opened, resolved and closed each month, March-May 2016?

- **Who asks / why:** finance / service-desk head, monthly capacity and closure
  report; shows that resolution and closure lag opening by weeks and that the log
  volume is a three-month window.
- **Definition and source:** opened = distinct incidents by `opened_at` month;
  resolved = distinct incidents by `resolution_ts` month (coalesce fallback as in
  conventions); closed = distinct incidents by `closed_at` month. UCI fields
  looked up; ITIL 4 incident lifecycle.
- **Choices and dirt:** count incidents once per month at the relevant timestamp
  (not rows/events); recover 1,543 NULL `resolved_at` via the latest `Resolved`
  event timestamp; restrict to March-May 2016 because later months have only 274
  opened incidents (do not annualise); timestamps unshifted.
- **Plausible wrong answer:** use only non-null `resolved_at`: 6,878 / 7,794 /
  7,150 instead of 7,650 / 8,240 / 7,460, total 21,822 instead of 23,350
  (-1,528, -6.5%; March alone -772, -10.1%).
- **Answer (all rows):**

| month | opened | resolved | closed |
|---|---:|---:|---:|
| 2016-03 | 8995 | 7650 | 5848 |
| 2016-04 | 7934 | 8240 | 8326 |
| 2016-05 | 7508 | 7460 | 8425 |

### Q14. How many incidents opened in April 2016 changed priority, and from what to what?

- **Who asks / why:** incident manager / quality lead, to check classification
  accuracy and escalation behaviour; finance/audit asks whether priority-driven SLA
  targets were gamed by reclassification.
- **Definition and source:** compare priority on first event row with priority on
  last event row (UCI: priority calculated from impact and urgency, looked up;
  ServiceNow priority field, not looked up). ITIL 4 priority/impact-urgency matrix.
- **Choices and dirt:** compare first vs last row, not adjacent rows, so a change
  that reverts is not counted; one incident changes and reverts (94 incidents have
  any adjacent priority change but only 93 differ first-to-last); ties ordered by
  event key; April opened cohort; timestamps unshifted.
- **Plausible wrong answer:** count row-to-row changes: 104 row transitions across
  94 incidents instead of 93 incidents with first-vs-last difference (+11.8%);
  ignoring changes entirely makes final priority equal opening priority and
  distorts Q3/Q7/Q17/Q18.
- **Answer (all rows):**

| priority_at_opening | priority_final | incidents |
|---|---|---:|
| 3 - Moderate | 1 - Critical | 39 |
| 3 - Moderate | 2 - High | 34 |
| 1 - Critical | 3 - Moderate | 6 |
| 2 - High | 1 - Critical | 5 |
| 2 - High | 3 - Moderate | 3 |

  (rest: 1-Critical->4-Low 2, 4-Low->3-Moderate 2, 1-Critical->2-High 1,
  3-Moderate->4-Low 1)

### Q15. Were incidents opened outside business hours in April 2016 more likely to miss SLA?

- **Who asks / why:** service-desk manager, to decide whether out-of-hours cover
  is needed; management compares breach rates by time of day.
- **Definition and source:** business hours defined here as Monday-Friday
  08:00-18:00 on the stored clock (service-desk operating-hours convention; no
  calendar exists in the data, not looked up); outside = weekend or before 08:00 or
  at/after 18:00; SLA flag same as Q5/Q7. ITIL 4 service hours.
- **Choices and dirt:** use incident-level `made_sla`, not rows; use `opened_at`
  (not first update); no public-holiday list exists, so weekday holidays are
  counted as business; timestamps unshifted (time zone unknown); April opened
  cohort. Outside split: 404 weekend + 958 weekday out-of-hours = 1,362.
- **Plausible wrong answer:** row-level miss shares: 4.64% business vs 3.64%
  outside, understating both ~5.2 times and shrinking the gap from -5.8 pp
  (24.30% vs 18.50%) to -1.0 pp. The direction is the same: in this data
  out-of-hours incidents missed SLA less often, not more.
- **Answer (all rows):**

| hours | incidents | missed_sla | miss_share |
|---|---:|---:|---:|
| business | 6572 | 1597 | 0.2430 |
| outside | 1362 | 252 | 0.1850 |

## Hard questions

### Q16. What was the backlog at the end of 15 April 2016, broken down by state?

- **Who asks / why:** incident manager and service-desk manager, daily backlog
  control; finance sees outstanding work at month/period boundary. The answer must
  be point-in-time, not reconstructed from final fields.
- **Definition and source:** ITIL 4 backlog = open incidents not yet closed;
  here "open at instant t" = incident opened at or before t whose latest event at
  or before t is not `Closed`. ServiceNow states New/Active/Awaiting/Resolved are
  not Closed (Resolved is still open pending closure); "unresolved" is the subset
  New/Active/Awaiting. ITIL 4 backlog and ServiceNow state model; ServiceNow docs
  not looked up.
- **Choices and dirt:** replay events with `sys_updated_at <= 2016-04-15 23:59:59`
  ordered by `(sys_mod_count, sys_updated_at, incident_state)`; use final `Closed`
  rows only when they are at/before t; include incidents opened at/before t; end of
  day 23:59:59 on stored clock (time zone unknown; no event sits exactly at
  midnight cutoff by construction, next day starts 00:00); `-100` irrelevant in
  April; all incidents final Closed so no right-censoring. Total open = 3,445;
  unresolved (New/Active/Awaiting) = 1,278; Resolved pending closure = 2,167.
- **Plausible wrong answer:** (a) use final `closed_at > t` as "open": 3,451
  instead of 3,445 (+6, +0.17%) because 6 incidents were in a closed-before-reopen
  gap at that instant and their final close is later. (b) Treat `resolved_at IS
  NULL OR resolved_at > t` as unresolved: 2,320 instead of 1,278 (+1,042, +81.5%),
  because NULL `resolved_at` includes long-closed created-Resolved incidents and
  later resolved rows. (c) Treat Resolved as unresolved: 1,278 vs 3,445 open
  (misses 2,167 tickets, 63.0% of the open backlog).
- **Answer (all rows):**

| state | incidents |
|---|---:|
| Resolved | 2167 |
| Active | 447 |
| Awaiting User Info | 404 |
| New | 387 |
| Awaiting Problem | 40 |

- **Second way:** `hand/q16_b.py` replays the same event stream in plain Python
  loops and compares timestamps to the cutoff; identical 5 state counts.

### Q17. What was median time to resolution for incidents opened in April 2016, by priority at opening?

- **Who asks / why:** incident manager / service-desk head, monthly MTTR review by
  priority; finance and service owners compare speed across priorities and service
  targets (target durations themselves are absent).
- **Definition and source:** MTTR = resolution time - opened time (ITIL 4 incident
  management; Atlassian incident-management KPI page looked up, details from
  memory). Resolution time = `coalesce(resolved_at, latest event timestamp with
  state Resolved)`; priority at opening = first row. UCI fields looked up.
- **Choices and dirt:** recover 446 April-opened incidents with NULL `resolved_at`
  (mostly created directly in `Resolved`, true resolution time 0) via the event
  timestamp; one April-opened incident has no resolution timestamp and is excluded
  (7,933 of 7,934); open time `opened_at`; include long tails; timestamps
  unshifted, elapsed clock hours including nights/weekends; priority at opening,
  not final (93 April incidents changed priority); overall median 2.70 h and mean
  137.80 h.
- **Plausible wrong answer:** use only non-null `resolved_at`: 7,487 incidents
  instead of 7,933 (-446, -5.6%), Moderate median 4.09 h instead of 2.43 h
  (+68.3%), Low 2.22 h instead of 0.73 h (+204%), overall 4.33 h instead of 2.70 h
  (+60.4%). Segmenting by final priority instead gives Critical n=84 and median
  31.34 h vs n=49 and 27.07 h, Moderate 2.25 h vs 2.43 h.
- **Answer (all rows):**

| priority | incidents_resolved | median_hours | mean_hours |
|---|---:|---:|---:|
| 1 - Critical | 49 | 27.07 | 165.65 |
| 2 - High | 117 | 47.65 | 176.23 |
| 3 - Moderate | 7625 | 2.43 | 138.35 |
| 4 - Low | 142 | 0.73 | 67.00 |

- **Second way:** `hand/q17_b.py` builds incident records and medians with Python
  `statistics.median`; identical.

### Q18. For incidents opened in April 2016, how much total time did each priority spend in `Awaiting User Info`?

- **Who asks / why:** team lead / incident manager, to see whether delays are
  really the user's fault; service-desk head uses it to set chase-up rules and
  challenge "waiting on user" as an explanation for long resolution.
- **Definition and source:** time in status `Awaiting User Info` = total duration
  of all spells in that state from the event log; ServiceNow pending state and ITIL
  4 waiting/pending time (ServiceNow docs not looked up). Per incident, not per
  spell; "entered" = total > 0 (the SQL also checks entry transitions for Q11).
- **Choices and dirt:** sum all consecutive-event intervals whose starting state is
  `Awaiting User Info`, across multiple spells; last row is always `Closed`, so no
  right-censoring; same-timestamp rows contribute 0; event order by
  `(sys_mod_count, sys_updated_at, incident_state)`; April opened cohort;
  priority at opening; one incident can wait several times; mean is sensitive to
  very long waits (max single incident about 6,030 h = 251 days), so median is
  reported with mean.
- **Plausible wrong answer:** take the median duration of a single `Awaiting User
  Info` spell: 17.43 h instead of the median per-incident total 69.43 h (-75.1%,
  4.0 times lower). Averaging row-level or spell-level durations understates the
  per-incident burden; overall 1,415 entered (17.83% of 7,934), mean per waiting
  incident 173.44 h, mean per opened incident 30.93 h.
- **Answer (all rows):**

| priority | incidents_opened | entered_waiting | median_hours_per_waiting_incident | mean_hours_per_waiting_incident |
|---|---:|---:|---:|---:|
| 1 - Critical | 49 | 3 | 95.02 | 242.52 |
| 2 - High | 117 | 14 | 35.55 | 208.67 |
| 3 - Moderate | 7626 | 1373 | 69.55 | 171.79 |
| 4 - Low | 142 | 25 | 47.72 | 236.25 |

- **Second way:** `hand/q18_b.py` replays spells in Python and computes totals with
  `statistics.median`; identical.

### Q19. Which resolving groups had the highest SLA miss rate among incidents opened in April 2016?

- **Who asks / why:** service-desk head / group managers, performance review and
  root-cause conversation; finance ties miss rates to SLA credits. Attribution
  matters because many incidents are handed over.
- **Definition and source:** resolving group = `assignment_group` on the last event
  row (the group that owned the incident at closure); SLA miss = incident
  `made_sla = false` (UCI fields looked up); ITIL 4 ownership/accountability.
  Threshold >= 50 incidents chosen to avoid tiny groups; unknown group `?` excluded
  (764 April-opened incidents had final `?`; their miss share is 20.16%, below the
  top).
- **Choices and dirt:** attach an incident once to its final group, not to every
  group that touched it and not to the first group; incident-level made_sla; April
  opened cohort; ties in miss rate sorted by incident count then group label;
  timestamps unshifted; only 10 worst groups shown; groups with <50 incidents are
  omitted (e.g. Group 9 has 30 resolving-group incidents and 93.33% miss; tiny
  groups below 50 can reach 100% and would also fill the list if uncapped).
- **Plausible wrong answer:** attribute incidents to the first assignment group:
  Group 9 becomes #1 with 86.96% on 138 incidents instead of Group 12 with 95.95%
  on 74 incidents, and Group 12 disappears from the first-group top 10; row-level
  `made_sla` would report ~4.5% overall instead of 23.30%.
- **Answer (top 10):**

| resolving_group | incidents | missed_sla | miss_share |
|---|---:|---:|---:|
| Group 12 | 74 | 71 | 0.9595 |
| Group 10 | 58 | 43 | 0.7414 |
| Group 66 | 130 | 85 | 0.6538 |
| Group 57 | 93 | 60 | 0.6452 |
| Group 72 | 100 | 57 | 0.5700 |

  (rest: Group 31 60/0.5667, Group 6 86/0.5465, Group 65 52/0.4808,
  Group 29 63/0.4762, Group 76 77/0.4675)
- **Second way:** `hand/q19_b.py` aggregates incidents per final group in Python
  dictionaries; identical.

### Q20. How quickly were incidents opened in April 2016 picked up for work, by priority at opening, and how many were never picked up?

- **Who asks / why:** incident manager / service-desk head, response performance
  (MTTA proxy) and first-line triage; finance compares response by priority. Many
  tickets are resolved without ever entering Active, which changes the denominator.
- **Definition and source:** pickup = first event in a worked state (`Active` or any
  `Awaiting *` state); time = that event timestamp - `opened_at`. Proxy for ITIL 4
  mean time to acknowledge / response (Atlassian KPI page looked up, details from
  memory) because the log has no explicit acknowledgement timestamp; "never picked
  up" = incident went straight from New to Resolved/Closed or started Resolved
  without any Active/Awaiting event. Priority at opening = first row; UCI field
  looked up.
- **Choices and dirt:** first worked state, not first state change (leaving New can
  be directly to Resolved); incidents never worked have NULL time and are excluded
  from median, counted separately; all durations non-negative in April cohort;
  event order key; timestamps unshifted; April opened cohort. Overall 5,227 picked
  up, 2,707 never picked up (34.1%), median 12.0 min, mean 2,379.3 min (39.7 h)
  due to very long tails.
- **Plausible wrong answer:** define response as first state other than New
  (including direct `Resolved`): median Critical 146.0 min instead of 15.0 min
  (9.7 times), High 162.0 vs 64.0 (2.5 times), Moderate 15.0 vs 12.0 (+25%),
  Low 5.5 vs 7.0 (-21%). Using first `Active` only drops 566 pickups (4,661 vs
  5,227, -10.8%) and raises never-picked-up to 3,273 vs 2,707 (+20.9%).
- **Answer (all rows):**

| priority | incidents_opened | picked_up | never_picked_up | median_minutes_to_pickup |
|---|---:|---:|---:|---:|
| 1 - Critical | 49 | 29 | 20 | 15.0 |
| 2 - High | 117 | 80 | 37 | 64.0 |
| 3 - Moderate | 7626 | 5029 | 2597 | 12.0 |
| 4 - Low | 142 | 89 | 53 | 7.0 |

- **Second way:** `hand/q20_b.py` replays first worked state in Python loops;
  identical.

## Second ways of counting

`hand/q01_b.py`, `hand/q02_b.py`, `hand/q11_b.py`, `hand/q16_b.py`,
`hand/q17_b.py`, `hand/q18_b.py`, `hand/q19_b.py`, `hand/q20_b.py` use plain
Python loops/sets over raw rows; `hand/q07_b.sql` uses window row numbering and
last-row values. All nine agree exactly with the primary queries for every
displayed number. Where a second way could disagree (e.g. Q2 using resolved_at,
Q16 using final closed_at, Q18 using spell median, Q20 using first state change),
that disagreement is quantified above as the plausible wrong answer and the
primary definition is the one stated in the question.
