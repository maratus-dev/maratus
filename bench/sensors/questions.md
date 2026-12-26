# Sensors: 20 questions and right answers for a 6-turbine wind farm

Field: wind-farm SCADA analytics (10-minute turbine data, status/event log, settlement grid meter).
Data: published open dataset of a 6 x Senvion MM92 (2050 kW) UK wind farm, 2019-2022 SCADA slice plus the
grid-meter file 2016-2022 (Zenodo record 16807551, https://zenodo.org/records/16807551).
All timestamps in the files are UTC; no conversion to local time is applied anywhere below.
Every query reads parquet files under `{data}` and is run by `hand.py DATA_DIR [qNN ...]`.
Alternative answers (`qNN_b`) exist for q01, q06, q13 and for all five hard questions q16-q20.

## What the data look like, and the dirt that matters

- `turbine_data`: 1,262,304 rows = 6 turbines x 144 ten-minute rows per day x 2019-2022 (2020 is a leap year).
  Key `(turbine, # Date and time)` is unique and the 10-minute grid is complete; missing measurements are NULL
  rows, not missing timestamps. `Power (kW)` is NULL in 8,687 rows and negative in 161,899 (min -21.17 kW).
  `Wind speed (m/s)` is NULL in 8,717 rows; `Energy Export (kWh)` is NULL in 1,203 rows. 19 rows have power,
  wind speed and energy all NULL (the 23-24 June 2021 SCADA hiccup). `Data Availability` is 0 in 8,720 rows,
  but it measures data arrival, not whether the turbine was stopped: 33 of those rows still have Power, and
  most stopped intervals have `Data Availability` = 1.
- `Energy Export (kWh)` is the interval flow and `Energy Export counter (kWh)` the cumulative counter. They are
  exactly consistent (`counter(t) - counter(t-10min) = export(t)` on rows where both exist), but the 10-minute
  export allocation is jittery: 42,079 rows exceed 342 kWh, the physical maximum for 2050 kW over 10 minutes
  (max 598 kWh), and 42,380 rows have `Capacity factor` > 1 (max 1.75). Over a day or year the jitter cancels:
  summed export agrees with integrated average power to 0.1-0.2% and with the grid meter over Jan-Sep 2019 to
  0.07%. Do not delete the "impossible" 10-minute rows; q20 quantifies the damage that would do.
- The export counter itself is NULL in chunks of many intervals (e.g. 6,721-12,446 rows per turbine-year), but
  the cumulative value resumes with the energy of the gap included. Endpoint differences are still usable; do
  not sum only adjacent non-NULL counter differences (which loses the gap energy).
- `status`: 252,019 event rows, no key. 405 rows are exact duplicates (383 Informational, 4 Stop, 18 Warning);
  33,718 rows start before the previous row's end. Informational rows usually have `Timestamp end` NULL;
  Stop/Warning/Communication/Curtailment rows always have an end. Events can start before the calendar year
  of their file and ends run to 2023-01-09, so every period calculation must intersect and clip intervals.
  Stop durations range from 4 seconds to 673 hours; some warnings stay open for months (one warning accounts
  for 22,267 turbine-hours in 2019-2022). Curtaillment exists only in 2022 (37 rows, 7 farm/single-turbine
  windows; "Curtailment" rows all have Message "Technical curtailment", code 108).
- `grid_meter`: 368,208 rows 2016-01-01..2022-12-31, but `Grid Meter Energy Export (kWh)` is non-NULL only
  2016-02-08..2019-09-30 (2016-2019 partial, 2020-2022 all NULL). `Meter Virtual Production` is zero-filled
  after 2019-09. Critically, the meter has a 30-minute reading that is repeated on all three 10-minute rows of
  the half-hour: each repeated value is one third of the 30-minute energy (a 10-minute average), so summing
  all 10-minute rows gives the true energy and "deduplicating" blocks multiplies the error by 3.
- `Energy Budget - Default (kWh)` is identical for all six turbines at each timestamp and follows a fixed
  seasonal profile (average 140 kWh/10-min in January vs 67 in June 2021), independent of actual wind. It is
  not the same thing as `Energy Theoretical (kWh)`, which is wind-based potential. `Lost Production Total =
  Lost Production to Downtime + Lost Production to Performance + Lost Production to Curtailment` (the
  performance term can be negative when a turbine beats its power curve estimate). Curtailment loss is nonzero
  only in 2022 (70,681.5 kWh).
- Other impossible sensor values exist (e.g. one ambient temperature of -113.3 C at Kelmarsh 1 on
  2022-09-08 07:40, grid frequency 0 Hz in 151 rows, grid voltage 0 V in 43 rows), but none of the questions
  below depends on those sensors; they are left untouched and not averaged into KPI answers.

## Common choices

- A row labelled 10:00 is treated as the 10-minute interval starting at 10:00. This agrees with the event log:
  summing `Lost Production to Curtailment` for rows whose timestamp falls in `[event start, event end)`
  reproduces all 70,681.5 kWh of 2022 curtailment exactly (q18_b).
- A day is a UTC calendar day `[00:00, next 00:00)`; a week is Monday 00:00 to next Monday 00:00 UTC. All
  series are complete on the 10-minute grid, so 144 rows/day and 1,008 rows/week per turbine are expected.
- Sums ignore NULL values; averages are over non-NULL valid readings unless a question explicitly shows the
  zero-filled alternative. Status duplicate rows are removed with DISTINCT before any duration count; stop
  downtime is the union of clipped intervals, not the sum of event durations; warning active time is clipped
  to the period. Intervals are never counted as hours without multiplying 10 minutes by count/60.
- Farm totals are computed from unrounded values, so a farm row can differ by 0.1-0.2 kWh from adding the
  displayed rounded turbine rows.

## Sources for the field's definitions

- Capacity factor: actual electrical energy over a period divided by rated power x period length
  (https://en.wikipedia.org/wiki/Capacity_factor, looked up; formula CF = E_t / (P_n x t)).
- IEC 61400 family, especially IEC 61400-12-1 (power performance / power curve), IEC TS 61400-26-1:2019
  (availability for wind energy generation systems), IEC 61400-26-2/-3 (production-based availability and
  lost-production categories) and IEC 61400-25 (SCADA communications); part list and titles looked up at
  https://en.wikipedia.org/wiki/IEC_61400. The exact normative text of the IEC standards was not looked up.
  In the data, `Time-based System Avail.` is the IEC-style time availability counting all stops, while
  `Time-based Contractual Avail.` excludes contract-specific stop categories (for example scheduled maintenance
  and out-of-environmental-specification stops); the exact contract rules are not documented in the slice
  (not looked up).
- Greenbyte/Perspective signal semantics (`Energy Budget - Default`, `Energy Theoretical`, `Production Factor`,
  `Performance Index`, `Lost Production ...`): names and labels come from the dataset signal mapping and
  column labels (Zenodo record above, looked up); the vendor's formula documentation was not looked up. The
  reconciliation identity was checked directly in these data.
- "10-minute average per device, flows vs counters, events with start and end" is the normal SCADA data model
  described in the dataset page (looked up); IEC 61400-25 covers SCADA information exchange (not looked up in
  detail).

---

## 1. q01 - Daily production and capacity factor by turbine

**Question asked:** "What did each turbine and the farm produce on Tuesday 15 March 2022, and what was the
capacity factor?"

**Who asks and why:** operations/asset manager in the daily production report; compares turbines and spots a
turbine that is off or under-producing relative to the rest.

**Definition and source:** capacity factor = energy produced in the period / (rated power x period hours)
(Wikipedia, capacity factor, looked up). Rated power 2050 kW comes from `turbines.parquet`.

**Choices:** UTC day 2022-03-15 00:00..2022-03-16 00:00, all 144 rows per turbine are present and non-NULL.
Farm capacity factor uses the sum of the six rated powers (12,300 kW) x 24 h = 295,200 kWh. No negative-power
correction is applied to `Energy Export` (the export column is already net metered energy; negative `Power`
is an average-power convention discussed in q14).

**Plausible wrong answer and distance:** using the day's counter span (last counter minus first counter) drops
the 00:00 interval; farm 35,187 kWh vs 35,371 kWh (-0.52%), Kelmarsh 4 6,749 vs 6,789 (-0.59%). Using average
`Power (kW)` x 1/6 instead of summing export gives 35,469.5 vs 35,371 kWh (+0.28%). The big error is forgetting
that `Capacity factor` is a fraction, not a percentage (0.1286 vs 12.86), or using rated power of one turbine
for the farm.

**First rows (q01.sql; alternative q01_b.py loops over the day's 864 rows and equals it):**

| turbine | energy_kwh | capacity_factor |
|---|---:|---:|
| Kelmarsh 1 | 6328.0 | 0.1286 |
| Kelmarsh 2 | 5977.0 | 0.1215 |
| Kelmarsh 3 | 5908.0 | 0.1201 |
| Kelmarsh 4 | 6789.0 | 0.1380 |
| Kelmarsh 5 | 5180.0 | 0.1053 |
| Kelmarsh 6 | 5189.0 | 0.1055 |
| Kelmarsh farm | 35371.0 | 0.1198 |

---

## 2. q02 - Stop time on a winter icing day

**Question asked:** "On 14 December 2022, how long was each turbine in Stop status and why?"

**Who asks and why:** shift supervisor / operations lead checking a cold-weather day; decides whether icing
losses are site-wide and whether to call the maintenance team.

**Definition and source:** downtime is time in `Status = 'Stop'` (IEC 61400-26-1 unavailability / stop state,
looked up at the IEC 61400 part list; exact standard text not looked up). Duration is the portion of each
Stop event that falls inside the UTC day.

**Choices:** status rows deduplicated with DISTINCT on (turbine, start, end, message); an event that starts
before the day and/or ends after it is clipped to the day; Informational, Warning and Communication rows are
not stop time. On this date all six turbines have one long `Icing (anemometer)` stop covering the whole day.

**Plausible wrong answer and distance:** using the full event duration without clipping gives 90.5 h
(Kelmarsh 3), 90.9 h (K6), 91.3 h (K1), 92.5 h (K2), 93.6 h (K5) and 142.8 h (K4) per turbine instead of
24.0 h each; Kelmarsh 4 is 5.95x too high. A second small trap: counting overlapping stops or duplicated
rows (not present on this date) would double-count; the general union rule is handled in q07/q19.

**First rows (q02.sql):**

| turbine | stop_events | stop_minutes | stop_hours | reason |
|---|---:|---:|---:|---|
| Kelmarsh 1 | 1 | 1440.0 | 24.0 | Icing (anemometer) |
| ... | ... | ... | ... | ... |
| Kelmarsh 6 | 1 | 1440.0 | 24.0 | Icing (anemometer) |

---

## 3. q03 - Data gap day

**Question asked:** "On 12 August 2021, how many hours of SCADA data were missing per turbine, and what share
of the day is available?"

**Who asks and why:** performance analyst/data manager during a data-quality review; decides whether the
day's KPIs are usable and whether to chase a communications outage.

**Definition and source:** data availability is the share of 10-minute intervals with valid data
(`Data Availability = 1`), an IEC 61400-25/SCADA data-availability concept (IEC 61400-25 communications;
part list looked up; exact availability standard IEC TS 61400-26-1 applies to turbine availability, not data
link availability, so the column itself is named "Data Availability").

**Choices:** 144 intervals expected per turbine; `Data Availability = 0` counts as missing; missing hours =
missing intervals x 10 / 60; NULL wind/power are not used as an additional criterion because the flag is
already provided. The outage spans 9-12 August 2021, so the daily answer is a partial-period value, not a
full-day outage.

**Plausible wrong answer and distance:** counting missing intervals as hours gives 69 h or 70 h instead of
11.50 h or 11.67 h (six times too high); a daily data-availability figure of 0.52 is also not "52% of turbines
were running" - it is the share of the day with data.

**First rows (q03.sql):**

| turbine | intervals | missing_intervals | missing_hours | data_availability |
|---|---:|---:|---:|---:|
| Kelmarsh 1 | 144 | 69 | 11.50 | 0.5208 |
| Kelmarsh 2 | 144 | 69 | 11.50 | 0.5208 |
| Kelmarsh 3 | 144 | 69 | 11.50 | 0.5208 |
| Kelmarsh 4 | 144 | 70 | 11.67 | 0.5139 |
| Kelmarsh 5 | 144 | 70 | 11.67 | 0.5139 |
| Kelmarsh 6 | 144 | 70 | 11.67 | 0.5139 |

---

## 4. q04 - Daily curtailment loss

**Question asked:** "On 30 September 2022, how much energy was lost to curtailment at each turbine, and how
long were the turbines curtailed?"

**Who asks and why:** asset manager / grid-interface analyst reviewing a constraint day; quantifies the
energy forgone and which turbines bore it, for an incident or compensation discussion.

**Definition and source:** curtailed time is time in `Status = 'Curtailment'`; curtailed energy is the
SCADA `Lost Production to Curtailment (Total) (kWh)` flow, a Greenbyte/IEC 61400-26-3 production-loss field
(vendor formula not looked up; column labels cite IEC categories). Physical expectation: potential energy
minus actual energy during curtailment.

**Choices:** UTC day 2022-09-30; status events deduplicated and clipped to the day (all six run
10:40-20:00 = 9.333 h); lost energy from all 144 rows per turbine, including rows with low wind (the lost
production column is zero when the turbine was not capable of producing). Farm `curtailed_turbine_hours` is
the sum of turbine-hours (56.0), not the 9.33 clock hours of the farm-wide event.

**Plausible wrong answer and distance:** estimating lost energy as curtailed hours x rated power:
6 x 2050 kW x 9.333 h = 114,759 kWh, eight times the actual 14,347.1 kWh (wind was only moderate, so
capacity-based loss overstates by +700%). Saying the farm was curtailed for 56 h is also wrong (that is
turbine-hours; the clock duration is 9.33 h).

**First rows (q04.sql):**

| turbine | curtailed_turbine_hours | lost_curtailment_kwh | export_kwh | theoretical_kwh |
|---|---:|---:|---:|---:|
| Kelmarsh 1 | 9.33 | 2405.2 | 19551.0 | 22075.2 |
| Kelmarsh 2 | 9.33 | 3068.2 | 20470.0 | 24011.8 |
| Kelmarsh 3 | 9.33 | 1883.6 | 16906.0 | 18151.2 |
| Kelmarsh 4 | 9.33 | 2348.7 | 20141.0 | 22720.3 |
| Kelmarsh 5 | 9.33 | 2411.2 | 18857.0 | 21240.6 |
| Kelmarsh 6 | 9.33 | 2230.1 | 17998.0 | 20387.7 |
| Kelmarsh farm | 56.00 | 14347.1 | 113923.0 | 128586.7 |

---

## 5. q05 - Wind and power on a day with a single-turbine data gap

**Question asked:** "On 8 September 2022, what was each turbine's mean wind speed and mean power over its
valid 10-minute readings, and how many readings were missing?"

**Who asks and why:** performance analyst checking a suspicious low day for one turbine; before comparing
Kelmarsh 1 with the others, must know that 95 of its 144 intervals are missing and that a mean over all
clock time would be biased.

**Definition and source:** time-weighted mean over available intervals: arithmetic mean of valid 10-minute
values because all intervals have equal length; dividing by all clock intervals is a zero-fill mean, not a
measured mean. SCADA 10-minute averaging model per dataset page (looked up).

**Choices:** UTC day 2022-09-08; NULL wind and NULL power are excluded from the mean (DuckDB `avg` ignores
NULL); the zero-fill column is shown only as the explicit alternative. Missingness is `Data Availability=0`
from 08:10 onward for Kelmarsh 1 (95 intervals); the other five turbines are complete. The impossible ambient
temperature -113.3 C at Kelmarsh 1 at 07:40 on this day is a separate sensor fault and is not used here.

**Plausible wrong answer and distance:** treating missing wind/power as zero gives Kelmarsh 1 1.23 m/s vs
3.60 m/s (-65.8%) and 22.9 kW vs 67.3 kW (-66.0%); a naive daily report would therefore wrongly rank
Kelmarsh 1 as the calmest and weakest turbine that day.

**First rows (q05.sql):**

| turbine | intervals | missing_wind | missing_power | mean_wind_valid_ms | mean_wind_zerofill_ms | mean_power_valid_kw | mean_power_zerofill_kw |
|---|---:|---:|---:|---:|---:|---:|---:|
| Kelmarsh 1 | 144 | 95 | 95 | 3.60 | 1.23 | 67.3 | 22.9 |
| Kelmarsh 2 | 144 | 0 | 0 | 4.13 | 4.13 | 160.1 | 160.1 |
| Kelmarsh 3 | 144 | 0 | 0 | 3.94 | 3.94 | 138.8 | 138.8 |
| Kelmarsh 4 | 144 | 0 | 0 | 4.27 | 4.27 | 165.3 | 165.3 |
| Kelmarsh 5 | 144 | 0 | 0 | 4.08 | 4.08 | 135.0 | 135.0 |
| Kelmarsh 6 | 144 | 0 | 0 | 3.97 | 3.97 | 124.2 | 124.2 |

---

## 6. q06 - Weekly output against budget

**Question asked:** "For the week Monday 14 to Sunday 20 March 2022, what did each turbine and the farm
produce against its energy budget, and what was the capacity factor?"

**Who asks and why:** finance/asset manager in the weekly variance report; the budget is the seasonal
production target used to explain revenue variance and to decide where to intervene.

**Definition and source:** `Energy Budget - Default (kWh)` is the configured budget (same value for all
six turbines at each timestamp, seasonal profile); variance = actual export - budget, variance % = actual /
budget - 1. Capacity factor uses the same definition as q01 over 168 hours. Greenbyte/Perspective budget
semantic (dataset column, vendor docs not looked up).

**Choices:** UTC week 2022-03-14 00:00..2022-03-21 00:00; all rows present/non-NULL; budget summed over the
same rows, not multiplied by 6 manually (the column already repeats per turbine, so summing the six turbines
gives the farm budget; this is checked in the query). Farm actual 536,625.6 kWh, farm budget 654,537.2 kWh.
Budget is not the same as wind-based `Energy Theoretical` (which sums to 565,431.0 kWh this week).

**Plausible wrong answer and distance:** comparing actual with wind-based `Energy Theoretical` instead of
the budget gives farm variance -5.09% instead of -18.01% (2.5x smaller shortfall, 12.9 percentage points
off). Using one turbine's budget (109,089.5 kWh, identical for all turbines) as the farm budget gives
+391.9% instead of -18.01%.

**First rows (q06.sql; alternative q06_b.py loops over the week's 6,048 rows):**

| turbine | actual_kwh | budget_kwh | variance_kwh | variance_pct | capacity_factor |
|---|---:|---:|---:|---:|---:|
| Kelmarsh 1 | 100949.0 | 109089.5 | -8140.5 | -7.46 | 0.2931 |
| Kelmarsh 2 | 108662.5 | 109089.5 | -427.0 | -0.39 | 0.3155 |
| Kelmarsh 3 | 94374.9 | 109089.5 | -14714.6 | -13.49 | 0.2740 |
| Kelmarsh 4 | 106107.0 | 109089.5 | -2982.5 | -2.73 | 0.3081 |
| Kelmarsh 5 | 86276.0 | 109089.5 | -22813.5 | -20.91 | 0.2505 |
| Kelmarsh 6 | 40256.2 | 109089.5 | -68833.4 | -63.10 | 0.1169 |
| Kelmarsh farm | 536625.6 | 654537.2 | -117911.6 | -18.01 | 0.2597 |

---

## 7. q07 - Weekly stop downtime and main reason by turbine

**Question asked:** "For 14-20 March 2022, how many hours was each turbine stopped, how many stop events
were there, and what was the main reason?"

**Who asks and why:** maintenance planner / operations manager in the Monday review; decides which turbine
needs attention and whether the long stop can be shortened.

**Definition and source:** stop downtime is union of `Status='Stop'` intervals clipped to the week
(IEC 61400-26-1 unavailability; part list looked up, standard text not looked up). Union removes duplicates
and overlapping stops; the longest stop is the largest clipped single event; the main reason is the message
with the largest clipped duration.

**Choices:** status duplicates removed; events clipped to `[2022-03-14, 2022-03-21)`; Informational/Warning
events excluded. Kelmarsh 6 has six stop events, dominated by `Pitch current asymmetry` on 18 March and a
second event on 19 March that would run to 28 March but contributes only 39.26 h inside this week. Its
battery test (2.3 min) overlaps the 19 March pitch event, so the union is 56.08 h vs 56.12 h summed event
hours (a 0.04 h difference).

**Plausible wrong answer and distance:** summing full unclipped event durations gives Kelmarsh 6 237.8 h
instead of 56.08 h (4.24x too high); other turbines barely change (0.04-0.53 h). Counting warnings as
downtime would add the huge long-running warning hours (see q19).

**First rows (q07.sql):**

| turbine | stop_events | downtime_hours | longest_stop_hours | main_reason |
|---|---:|---:|---:|---|
| Kelmarsh 1 | 3 | 0.53 | 0.32 | Cable autounwind |
| Kelmarsh 2 | 2 | 0.21 | 0.17 | Hydraulic oil flushing operation |
| Kelmarsh 3 | 1 | 0.04 | 0.04 | Battery test |
| Kelmarsh 4 | 2 | 0.07 | 0.04 | Battery test |
| Kelmarsh 5 | 1 | 0.04 | 0.04 | Battery test |
| Kelmarsh 6 | 6 | 56.08 | 39.26 | Pitch current asymmetry |

---

## 8. q08 - Weekly lost production by cause and reconciliation

**Question asked:** "For 14-20 March 2022, how much production did each turbine lose to downtime, to
underperformance and to curtailment, and does actual plus lost equal the wind-based theoretical potential?"

**Who asks and why:** asset manager / performance engineer explaining the week's shortfall; separates
technical availability loss (downtime) from power-curve performance loss (which can be negative when the
turbine beats its curve) and from curtailment.

**Definition and source:** Greenbyte/IEC 61400-26-2/-3 lost-production categories; `Lost Production Total =
downtime + performance + curtailment` in these data, and over a period `actual export + lost total =
Energy Theoretical` (wind-based potential, IEC 61400-12-1 power performance concept; exact vendor formula
not looked up).

**Choices:** UTC week; all rows; negative performance loss is kept with its sign (a negative loss is a gain
against the theoretical curve). Reconciliation gap is actual + lost total - theoretical; at 10-minute level
energy allocation jitter prevents an exact row-by-row identity, but weekly/daily sums agree to about 0.1% or
better. Farm gap is +146.0 kWh on 565,431.0 kWh theoretical (+0.026%).

**Plausible wrong answer and distance:** reporting only downtime loss (32,399.6 kWh) instead of total net
loss (28,951.4 kWh) overstates the week's loss by 3,448.2 kWh (+11.9%), and actual + downtime = 569,025.2 vs
565,431.0 theoretical (+3,594.2 kWh, +0.64%) instead of +146.0. Treating all negative performance terms as
positive would add 25,030.5 kWh and overstate total losses by 87%.

**First rows (q08.sql):**

| turbine | actual_kwh | theoretical_kwh | lost_downtime_kwh | lost_performance_kwh | lost_curtailment_kwh | lost_total_kwh | reconciliation_gap_kwh |
|---|---:|---:|---:|---:|---:|---:|---:|
| Kelmarsh 1 | 100949.0 | 102943.6 | 71.7 | 1920.6 | 0.0 | 1992.3 | -2.27 |
| Kelmarsh 2 | 108662.5 | 108033.8 | 53.2 | -686.6 | 0.0 | -633.3 | -4.63 |
| Kelmarsh 3 | 94374.9 | 94645.2 | 5.1 | 269.8 | 0.0 | 274.9 | 4.65 |
| Kelmarsh 4 | 106107.0 | 103119.6 | 15.7 | -2927.0 | 0.0 | -2911.2 | 76.19 |
| Kelmarsh 5 | 86276.0 | 84702.4 | 2.5 | -1573.9 | 0.0 | -1571.4 | 2.18 |
| Kelmarsh 6 | 40256.2 | 71986.4 | 32251.2 | -451.2 | 0.0 | 31800.0 | 69.88 |
| Kelmarsh farm | 536625.6 | 565431.0 | 32399.6 | -3448.2 | 0.0 | 28951.4 | 145.98 |

---

## 9. q09 - Weekly data completeness during the August 2021 outage

**Question asked:** "For 9-15 August 2021, how many 10-minute intervals are missing per turbine, how many
hours is that, and what is the data availability?"

**Who asks and why:** data manager / KPI owner deciding whether the week can be used in availability and
performance reporting or needs a data-quality flag.

**Definition and source:** same as q03: share of expected intervals with `Data Availability=1`, 10-minute
SCADA data model (dataset page looked up; IEC 61400-25 communications, part list looked up).

**Choices:** 1,008 expected intervals per turbine (7 x 144); missing intervals x 10/60 gives hours; the
outage is a parks-wide gap 9-12 August 2021 (about 75 h per turbine, 45% of the week). It coincides with
the `Park master stop` events, but data availability and stop time are different concepts; only the SCADA
flag is used here. No partial days are dropped.

**Plausible wrong answer and distance:** counting 452/453 missing intervals as hours gives 452-453 h instead
of 75.33-75.50 h (six times too high); interpreting 0.55 data availability as "the turbine was available 55%
of the week" confuses data arrival with mechanical availability (turbine availability from status is
addressed in q19).

**First rows (q09.sql):**

| turbine | intervals | missing_intervals | missing_hours | data_availability |
|---|---:|---:|---:|---:|
| Kelmarsh 1 | 1008 | 452 | 75.33 | 0.5516 |
| Kelmarsh 2 | 1008 | 452 | 75.33 | 0.5516 |
| Kelmarsh 3 | 1008 | 452 | 75.33 | 0.5516 |
| Kelmarsh 4 | 1008 | 453 | 75.50 | 0.5506 |
| Kelmarsh 5 | 1008 | 453 | 75.50 | 0.5506 |
| Kelmarsh 6 | 1008 | 453 | 75.50 | 0.5506 |

---

## 10. q10 - Weekly curtailment

**Question asked:** "For 26 September-2 October 2022, how long were the turbines curtailed, how much energy
was lost to curtailment, and what share of theoretical potential was that?"

**Who asks and why:** grid/asset manager reviewing two curtailment windows in the week (26 September and
30 September 2022); wants the lost MWh and the affected turbines for a constraint log.

**Definition and source:** same as q04 - status Curtailment intervals clipped to the week, energy from
`Lost Production to Curtailment (Total) (kWh)` (IEC 61400-26-3 / Greenbyte lost-production field; exact
vendor formula not looked up).

**Choices:** UTC week 2022-09-26..2022-10-03. One event starts Sunday 25 September 23:30, so its clipped
contribution inside the week is 4.667 h, not 5.167 h; with the 30 September 10:40-20:00 event this gives
14.00 h per turbine. All six turbines are curtailed in both windows. Farm `curtailed_turbine_hours` is 84.0
turbine-hours (14.0 clock hours). Lost share uses `Lost Production to Curtailment / Energy Theoretical`; note
that Kelmarsh 3's actual export slightly exceeds theoretical because of the wind/power-curve estimate
uncertainty, so its loss term is still positive and is taken from the SCADA loss field.

**Plausible wrong answer and distance:** capacity-based estimate 12,300 kW x 14.0 h = 172,200 kWh vs actual
17,788.1 kWh (9.68x too high); not clipping the 25 September event start to the week gives 14.5 h instead of
14.0 h (+3.6%); reporting 14 h as farm clock time and multiplying by 12.3 MW is similarly wrong.

**First rows (q10.sql):**

| turbine | curtailed_turbine_hours | lost_curtailment_kwh | export_kwh | theoretical_kwh | lost_pct_of_theoretical |
|---|---:|---:|---:|---:|---:|
| Kelmarsh 1 | 14.0 | 3136.4 | 108298.0 | 114094.2 | 2.749 |
| Kelmarsh 2 | 14.0 | 3790.4 | 122147.0 | 131246.1 | 2.888 |
| Kelmarsh 3 | 14.0 | 2293.6 | 95677.0 | 95453.2 | 2.403 |
| Kelmarsh 4 | 14.0 | 3027.8 | 96219.0 | 98719.2 | 3.067 |
| Kelmarsh 5 | 14.0 | 2940.7 | 85091.0 | 84449.3 | 3.482 |
| Kelmarsh 6 | 14.0 | 2599.1 | 78961.0 | 80522.8 | 3.228 |
| Kelmarsh farm | 84.0 | 17788.1 | 586393.0 | 604484.8 | 2.943 |

---

## 11. q11 - Icing week: downtime and output against budget

**Question asked:** "During 12-18 December 2022, which turbines were stopped for icing, for how many hours,
how far did output fall below budget, and how much production was lost to downtime?"

**Who asks and why:** operations manager / finance business partner reviewing a cold snap; measures the
weather-driven loss, checks whether icing stops are counted as availability loss under the contract, and
assesses budget shortfall.

**Definition and source:** icing stop = `Status='Stop'` event whose message contains `Icing`; hours clipped
to the week; lost production from `Lost Production to Downtime (kWh)` (Greenbyte/IEC 61400-26-3 field, exact
vendor formula not looked up); budget from `Energy Budget - Default`; same capacity/period rules as q06/q07.

**Choices:** UTC week 2022-12-12..2022-12-19; events deduplicated and clipped. The icing events began on
11 December (before the week), and Kelmarsh 4's runs to 17 December 19:16, so its in-week hours are 139.27 h
(not the 142.75 h full event). Budget is the seasonal budget (129,153.1 kWh per turbine this week, identical
across turbines). Downtime loss is the SCADA lost-production flow, not hours x rated power.

**Plausible wrong answer and distance:** estimating lost energy as icing hours x 2050 kW gives 581.0
turbine-hours x 2050 = 1,191,081 kWh vs the actual 163,775.3 kWh downtime loss (7.27x too high); the wind
during the icing week was low, so capacity-based loss is far too large. Not clipping Kelmarsh 4's event
gives 142.75 h instead of 139.27 h (+2.5%).

**First rows (q11.sql):**

| turbine | icing_events | icing_hours | export_kwh | budget_kwh | variance_pct | lost_downtime_kwh |
|---|---:|---:|---:|---:|---:|---:|
| Kelmarsh 1 | 1 | 90.49 | 65489.7 | 129153.1 | -49.29 | 27431.4 |
| Kelmarsh 2 | 1 | 87.15 | 72987.2 | 129153.1 | -43.49 | 29788.8 |
| Kelmarsh 3 | 1 | 86.13 | 63472.1 | 129153.1 | -50.86 | 26064.5 |
| Kelmarsh 4 | 1 | 139.27 | 34300.4 | 129153.1 | -73.44 | 57948.2 |
| Kelmarsh 5 | 1 | 88.82 | 63010.7 | 129153.1 | -51.21 | 26554.1 |
| Kelmarsh 6 | 1 | 89.16 | 54438.3 | 129153.1 | -57.85 | 15988.3 |

---

## 12. q12 - Warnings active during a week

**Question asked:** "For 15-21 March 2021, which warning messages were active the longest across the farm,
and on how many turbines?"

**Who asks and why:** maintenance engineer in the weekly warning review; prioritises nuisance or stuck
warnings that tie up maintenance attention.

**Definition and source:** warning active time is the overlap of `Status='Warning'` intervals with the week
(IEC 61400-26-1 state/event log; part list looked up, standard text not looked up). Turbine-hours sum the
clipped overlap over turbines; "turbines" is the count of distinct turbines touched.

**Choices:** warning rows deduplicated; intervals clipped to the UTC week; warnings touching the week for
less than 60 seconds are omitted. Long-running warnings are clipped, not counted at full duration; only
warnings, not informational or stop events. `Breakdown obstacle light` appears on two turbines; the
`Heating/fan top box faulty` event on Kelmarsh 2 started 15 March 23:14 and stays open for 176.5 days, of which
only 144.76 h fall in this week.

**Plausible wrong answer and distance:** using the full event duration without clipping gives 4,235.4
turbine-hours for `Heating/fan top box faulty` instead of 144.76 h (29.3x too high); the other two warnings
would also grow (48.61 -> 83.0 turbine-hours etc.). Counting duplicate status rows (there are 18 duplicated
Warning rows in the whole file) would inflate any affected warning by 2x.

**First rows (q12.sql):**

| Message | turbines | turbine_hours |
|---|---:|---:|
| Heating/fan top box faulty | 1 | 144.76 |
| Breakdown obstacle light | 2 | 48.61 |
| Timeout brake closed | 1 | 12.51 |

---

## 13. q13 - Weekly mean wind speed with missing data: valid-only vs zero-fill

**Question asked:** "For 9-15 August 2021, what was each turbine's mean wind speed over valid readings,
and what would it be if missing intervals were counted as zero?"

**Who asks and why:** resource/performance analyst preparing a weekly wind-resource summary; needs to know
how much the data outage distorts a simple average.

**Definition and source:** time-weighted mean wind speed over available 10-minute intervals; an average
over all clock intervals with missing = 0 is a zero-fill (lower-bound) estimate, not a measurement. 10-minute
SCADA averaging model per dataset page (looked up); IEC 61400-12-1 wind measurement concepts (part list
looked up).

**Choices:** UTC week 2021-08-09..2021-08-16; NULL wind values excluded from valid mean; zero-fill column
is shown only for comparison. There are 555-556 valid readings per turbine out of 1,008 (the outage removes
about 45% of the week). No wind-speed outlier filter is applied (max wind in whole slice 24.26 m/s, min 0,
so physically plausible).

**Plausible wrong answer and distance:** zero-filling missing wind gives Kelmarsh 1 3.65 m/s vs 6.62 m/s
(-44.9%; bias -2.97 m/s); the farm average is similarly cut roughly in half. Reporting the outage week's
zero-filled mean as "the wind this week" would wrongly say the resource collapsed when the anemometer data
was simply missing.

**First rows (q13.sql; alternative q13_b.py loops over the week's 6,048 rows):**

| turbine | intervals | valid_readings | mean_wind_valid_ms | mean_wind_zerofill_ms | zerofill_bias_ms |
|---|---:|---:|---:|---:|---:|
| Kelmarsh 1 | 1008 | 556 | 6.62 | 3.65 | 2.97 |
| Kelmarsh 2 | 1008 | 556 | 6.53 | 3.60 | 2.93 |
| Kelmarsh 3 | 1008 | 556 | 6.12 | 3.38 | 2.75 |
| Kelmarsh 4 | 1008 | 555 | 6.73 | 3.70 | 3.02 |
| Kelmarsh 5 | 1008 | 555 | 6.30 | 3.47 | 2.83 |
| Kelmarsh 6 | 1008 | 555 | 5.59 | 3.08 | 2.51 |

---

## 14. q14 - Weekly own consumption: negative net power vs metered import

**Question asked:** "For 14-20 March 2022, how many 10-minute intervals had negative net power, how much
energy was that, and what did the metered import counter say?"

**Who asks and why:** finance/operations analyst checking auxiliary consumption and standby import; wants to
quantify energy drawn from the grid while turbines idle, and sees two different columns that should be close.

**Definition and source:** negative `Power (kW)` is net average power below zero (own consumption), converted
to energy by x 10/60 h; `Energy Import (kWh)` is the metered import flow per 10-minute interval (dataset
signal semantics, looked up via signal mapping; exact vendor/meter definition not looked up). They are
different measurements and are not forced to agree.

**Choices:** UTC week; missing power (none in this week) would be ignored; negative energy is sum of
negative power x 10/60; Energy Import sum over all rows; no double counting even when a row is missing
import. The two columns differ substantially (e.g. Kelmarsh 6 -116.55 kWh from negative power vs 97.73 kWh
metered import; Kelmarsh 1 -26.26 vs 40.15 kWh), because negative average net power is not the same as
metered import energy; both are reported.

**Plausible wrong answer and distance:** treating negative `Power` values as kWh without the 10/60 factor
gives Kelmarsh 6 -699.29 vs -116.55 kWh (6.0x too high) and the farm error similarly 6x; treating metered
import as equal to negative-power energy would overstate Kelmarsh 4 (31.27 vs 15.98) and understate
Kelmarsh 6 (97.73 vs 116.55).

**First rows (q14.sql):**

| turbine | negative_power_intervals | negative_power_kwh | metered_import_kwh |
|---|---:|---:|---:|
| Kelmarsh 1 | 62 | -26.26 | 40.15 |
| Kelmarsh 2 | 76 | -28.10 | 35.13 |
| Kelmarsh 3 | 76 | -44.63 | 68.87 |
| Kelmarsh 4 | 52 | -15.98 | 31.27 |
| Kelmarsh 5 | 58 | -29.42 | 48.26 |
| Kelmarsh 6 | 375 | -116.55 | 97.73 |

---

## 15. q15 - Weekly performance ratio: energy-weighted vs simple average

**Question asked:** "For 14-20 March 2022, which turbine underperformed most against its wind-based
potential, and how different is the simple average of the 10-minute performance factors?"

**Who asks and why:** performance engineer ranking turbines; the simple mean treats a calm 10-minute interval
the same as a windy one, so the correct period ratio weights by potential energy (energy-weighted), not by
count of intervals.

**Definition and source:** production/performance ratio = actual export / wind-based theoretical energy
(`Energy Theoretical (kWh)`), a production-based performance measure related to IEC 61400-12-1 power
performance and IEC 61400-26-2 production-based availability/performance (exact vendor formula for
`Production Factor` and `Performance Index` not looked up). Period ratio = sum(actual)/sum(theoretical), i.e.
energy-weighted; simple mean = average of the 144 per-interval values.

**Choices:** UTC week; all rows; no trimming of negative/zero theoretical intervals (the engine handles them
and the weighted ratio uses sums). `Production Factor` and `Performance Index` are very close for most
turbines but differ for Kelmarsh 6 in this week, so both simple means are shown. The energy-weighted ratio is
the right answer for "how much of available potential did the turbine capture this week".

**Plausible wrong answer and distance:** simple mean `Production Factor` for Kelmarsh 6 is 0.7266 vs the
correct weighted ratio 0.5592 (+29.9% overstatement; 1.0334 for `Performance Index`, +84.8%). The erroneous
simple mean makes Kelmarsh 6 look nearly normal, while weighted it captured only 56% of its potential; the
other turbines differ by -1.0% to +2.8%.

**First rows (q15.sql):**

| turbine | weighted_ratio | simple_mean_production_factor | simple_mean_performance_index | pf_overstatement_pct |
|---|---:|---:|---:|---:|
| Kelmarsh 1 | 0.9806 | 0.9703 | 0.9706 | -1.0 |
| Kelmarsh 2 | 1.0058 | 1.0104 | 1.0111 | 0.5 |
| Kelmarsh 3 | 0.9971 | 1.0247 | 1.0249 | 2.8 |
| Kelmarsh 4 | 1.0290 | 1.0216 | 1.0223 | -0.7 |
| Kelmarsh 5 | 1.0186 | 1.0447 | 1.0449 | 2.6 |
| Kelmarsh 6 | 0.5592 | 0.7266 | 1.0334 | 29.9 |

---

## 16. q16 (hard) - Multi-year expected vs actual reconciliation

**Question asked:** "Over 2019-2022, how much energy did the turbines actually export, how much was lost to
downtime, underperformance and curtailment, and does actual plus lost reconcile with wind-based theoretical
potential?"

**Who asks and why:** asset manager / finance/technical reviewer preparing an annual performance and
lost-production report; the answer frames how much of the wind resource was captured and where the gap came
from. It is also a data-quality sceptic test: do the vendor loss fields add up?

**Definition and source:** `Energy Theoretical (kWh)` is the wind-based potential; `Lost Production Total` is
the net sum of downtime, performance and curtailment loss, with performance loss negative when actual beats
the theoretical curve (Greenbyte/IEC 61400-26-2/-3 categories, column labels cite IEC B.2.2/B.2.3/B.2.4/B.3.2;
vendor formula not looked up). Reconciliation gap = actual + lost total - theoretical; net loss % =
lost total / theoretical.

**Choices:** calendar UTC years 2019-2022; all 6 turbines and all rows, including rows with NULL power
(their energy/loss fields are present or NULL consistently and sums ignore NULL). Negative performance loss
is kept with its sign. Oversized 10-minute export readings (>342 kWh) are retained: the cumulative counter
and grid meter show they are allocation jitter, not extra energy; dropping them would change the annual
totals (see q20). At year level the identity holds within 0.1% (gap 8,578 kWh in 2019, -35,197 in 2020,
-3,108 in 2021, +2,509 in 2022; max 0.094% of theoretical) because of 10-minute timing/rounding jitter.
The alternative answer (q16_b.py) aggregates first by turbine-year and sums in Python loops; it equals q16
to the displayed units.

**Plausible wrong answer and distance:** omitting negative performance loss (taking downtime + curtailment
only) gives 2021 lost 1,611,498 kWh instead of 1,450,878 kWh (+11.1%), and in 2019 flips the sign from
-14,170 kWh (actual exceeded theoretical) to +231,408 kWh. Using the seasonal `Energy Budget - Default`
instead of `Energy Theoretical` gives a 2021 budget gap of 4,066,602 kWh vs the theoretical gap of
1,453,987 kWh (2.8x too large, because the budget is a target, not wind-based potential).

**First rows (q16.sql; alternative q16_b.py over 24 turbine-year aggregates equals it):**

| year | actual_kwh | theoretical_kwh | lost_downtime_kwh | lost_performance_kwh | lost_curtailment_kwh | lost_total_kwh | reconciliation_gap_kwh | net_loss_pct_of_theoretical |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2019 | 30896759 | 30874011 | 231408 | -245578 | 0 | -14170 | 8578 | -0.046 |
| 2020 | 36499960 | 37262510 | 848036 | -120683 | 0 | 727353 | -35197 | 1.952 |
| 2021 | 27908891 | 29362877 | 1611498 | -160620 | 0 | 1450878 | -3108 | 4.941 |
| 2022 | 29325092 | 31184606 | 1717740 | 73787 | 70681 | 1862024 | 2509 | 5.971 |

---

## 17. q17 (hard) - Grid meter against turbine export, Jan-Sep 2019

**Question asked:** "For January-September 2019, did the grid meter agree with the turbines' reported
export, month by month, and what is the total difference?"

**Who asks and why:** settlement/finance analyst and asset manager reconciling revenue-grade meter energy
with SCADA turbine energy; monthly differences of a few tenths of a percent matter for invoicing and
losses.

**Definition and source:** grid meter is the site fiscal/settlement meter (dataset page, looked up:
"Site fiscal/grid meter data where available"); turbine export is the sum of turbine `Energy Export (kWh)`.
The meter file has 30-minute readings repeated on three 10-minute rows, so the 10-minute row value is
one third of the half-hour energy; summing all rows gives the half-hour energy and the month total.

**Choices:** months 2019-01..2019-09 (the period with non-NULL `Grid Meter Energy Export`), all rows in
that range (39,312 = 13,104 half-hours x 3). The repeated values are NOT deduplicated; q17_b.sql instead
groups each 30-minute block, takes max x 3, and gets exactly the same monthly totals. `Meter Virtual
Production` is zero-filled after September 2019 and is not used. No missing blocks in this period.

**Plausible wrong answer and distance:** treating the three identical half-hour rows as duplicates and
summing each 30-minute block once gives 7,355,921 kWh instead of 22,067,764 kWh (-66.7%), reporting a
-66.7% meter-vs-turbine discrepancy instead of the true -0.067% (-14,771 kWh). The largest monthly gap is
September: -0.256% (-5,975.9 kWh); January is +0.014%.

**First rows (q17.sql; alternative q17_b.sql using 30-minute blocks x 3 equals it):**

| month | meter_kwh | turbine_kwh | meter_minus_turbine_kwh | diff_pct |
|---|---:|---:|---:|---:|
| 2019-01 | 2952670.5 | 2952261.0 | 409.5 | 0.0139 |
| 2019-02 | 3141484.8 | 3142499.0 | -1014.2 | -0.0323 |
| 2019-03 | 4045446.4 | 4051052.0 | -5605.6 | -0.1384 |
| 2019-04 | 2006628.6 | 2005207.0 | 1421.6 | 0.0709 |
| 2019-05 | 1480349.0 | 1479339.0 | 1010.0 | 0.0683 |
| ... | ... | ... | ... | ... |
| total | 22067764.0 | 22082535.0 | -14771.0 | -0.0669 |

---

## 18. q18 (hard) - Full-year 2022 curtailment by turbine

**Question asked:** "In 2022, how many hours was each turbine curtailed, how much energy did curtailment
cost, and what share of its theoretical potential was lost?"

**Who asks and why:** grid/asset manager and finance closing the 2022 curtailment claim; needs per-turbine
hours and MWh, including a single-turbine event, and the difference between farm clock hours and turbine-hours.

**Definition and source:** same as q04/q10, with status curtailed intervals unioned/clipped to the UTC year
and energy from `Lost Production to Curtailment (Total) (kWh)` (Greenbyte/IEC 61400-26-3 loss field; exact
vendor formula not looked up).

**Choices:** calendar UTC year 2022; 37 Curtailment status rows collapse to 7 distinct windows (one affects
Kelmarsh 2 alone for 5.5 h on 18 September; six are farm-wide). Kelmarsh 2 therefore has 53.67 curtailed
hours and the other five 48.17 h; farm turbine-hours 294.50, farm clock hours 53.67. Lost energy is the
sum of the SCADA loss column over 2022 rows; alternative q18_b.sql sums the loss column inside each status
event window and rolls up events, and equals q18 exactly (70,681.5 kWh farm). Lost share is loss / theoretical
for the year; note Kelmarsh 3's annual theoretical vs actual has a slight performance gain, so loss share is
still taken from the loss column.

**Plausible wrong answer and distance:** estimating loss from hours x installed capacity: 53.67 farm clock
hours x 12,300 kW = 660,141 kWh vs actual 70,681.5 kWh (9.34x too high). Using the farm-wide 48.17 h for every
turbine undercounts Kelmarsh 2's curtailed hours by 5.5 h (10.2%); reporting 53.67 h as turbine-hours would
understate the farm's 294.50 turbine-hours by 5.5x.

**First rows (q18.sql; alternative q18_b.sql equals it):**

| turbine | curtailed_turbine_hours | lost_curtailment_kwh | export_kwh | theoretical_kwh | lost_pct_of_theoretical |
|---|---:|---:|---:|---:|---:|
| Kelmarsh 1 | 48.17 | 12513.7 | 5165695.0 | 5373199.6 | 0.233 |
| Kelmarsh 2 | 53.67 | 14516.4 | 5651345.0 | 5984196.1 | 0.243 |
| Kelmarsh 3 | 48.17 | 10040.0 | 4979222.0 | 5063016.9 | 0.198 |
| Kelmarsh 4 | 48.17 | 11272.1 | 4501867.0 | 5420147.8 | 0.208 |
| Kelmarsh 5 | 48.17 | 11635.7 | 4895837.0 | 4982659.8 | 0.234 |
| Kelmarsh 6 | 48.17 | 10703.5 | 4131126.0 | 4361386.0 | 0.245 |
| Kelmarsh farm | 294.50 | 70681.5 | 29325092.0 | 31184606.3 | 0.227 |

---

## 19. q19 (hard) - 2022 downtime and availability from events vs SCADA availability

**Question asked:** "In 2022, how many hours was each turbine in Stop status (duplicates removed, overlaps
merged, clipped to the year), what time-based availability does that imply, and how does it compare with the
SCADA availability and data-availability columns?"

**Who asks and why:** asset manager / contract analyst reconciling availability KPIs; availability wording
matters for service contracts and penalties. A stop log and a fraction "availability" column must be
reconciled before reporting.

**Definition and source:** IEC TS 61400-26-1 time-based availability = available time / period time; system
availability counts all stop time, contractual availability excludes contract-specific stop categories
(IEC 61400 part list looked up; exact normative text and the contract's exclusion rules not looked up).
`Data Availability` is a data-arrival flag (IEC 61400-25 communications; not turbine availability).

**Choices:** UTC year 2022 has 8,760 h. Status Stop rows deduplicated and unioned per turbine (overlapping
stops merged; in 2022 there is one 2.3-minute overlap of a Battery test inside a pitch fault, giving 615.15 h
for Kelmarsh 6 vs 615.19 h sum of events); no 2022 stop crosses the year boundary. Derived availability
= 1 - stop union hours / 8,760. SCADA columns are time-weighted averages over the year's 52,560 ten-minute
rows. `scada_time_contractual_availability` is shown for contrast, not substituted for the system figure.
The alternative q19_b.py merges the 919 distinct 2022 stop intervals in Python and equals q19.

**Plausible wrong answer and distance:** using the mean of `Data Availability` as turbine availability gives
Kelmarsh 4 0.9956 (38.5 h unavailable) vs the derived/IEC system availability 0.8946 (923.0 h), a 24x
understatement of unavailability. Treating all warnings as downtime adds 17,479 turbine-hours in 2022 vs
2,580.9 stop turbine-hours (6.8x too high). Using contractual availability for system availability would
report Kelmarsh 4 as 0.9437 (493 h unavailable) instead of 0.8946 (923 h) because scheduled maintenance and
other contract-excluded categories are removed.

**First rows (q19.sql; alternative q19_b.py equals it):**

| turbine | stop_events | stop_hours_union | derived_time_availability | scada_time_system_availability | scada_time_contractual_availability | scada_data_availability |
|---|---:|---:|---:|---:|---:|---:|
| Kelmarsh 1 | 206 | 288.68 | 0.9670 | 0.9670 | 0.9977 | 0.9895 |
| Kelmarsh 2 | 169 | 380.39 | 0.9566 | 0.9566 | 0.9931 | 0.9986 |
| Kelmarsh 3 | 116 | 166.28 | 0.9810 | 0.9810 | 0.9996 | 0.9979 |
| Kelmarsh 4 | 110 | 923.01 | 0.8946 | 0.8946 | 0.9437 | 0.9956 |
| Kelmarsh 5 | 172 | 207.36 | 0.9763 | 0.9763 | 0.9965 | 0.9979 |
| Kelmarsh 6 | 146 | 615.15 | 0.9298 | 0.9297 | 0.9493 | 0.9951 |

---

## 20. q20 (hard) - 2022 production consistency: interval exports, counter, integrated power, and impossible readings

**Question asked:** "For 2022, is each turbine's annual production the same when counted from the 10-minute
export readings, from the cumulative export counter, and from integrating average power; how many 10-minute
readings exceed the physical maximum and how much energy do they carry?"

**Who asks and why:** finance/settlement and data-quality analyst before an annual report; checks whether
the SCADA series can be trusted for settlement and whether a "clean-out" of impossible readings is safe.
This is the field's classic levels-vs-flows-vs-counters trap.

**Definition and source:** `Energy Export (kWh)` is interval energy flow; `Energy Export counter (kWh)` is
cumulative energy (counter difference over the year is a level-based estimate of the flow total); average
power integrated as power x 10/60 h is an independent flow estimate (SCADA 10-minute average semantics,
dataset page looked up; IEC 61400-25 communications/SCADA model, part list looked up). Physical maximum
for 2050 kW over 10 minutes is 2050 x 10/60 = 341.67 kWh; readings above ~342 kWh are allocation jitter
(see data-dirt note and q16).

**Choices:** calendar UTC year 2022. Counter difference is counter at 2022-12-31 23:50 minus counter at
2021-12-31 23:50 (endpoints non-NULL for all six turbines; because `counter(t)-counter(t-10min)=export(t)`,
this spans all 2022 intervals). Power integral sums `Power` x 10/60 and ignores NULL power (it does not
zero-fill; 1,314 power-NULL rows in 2022). Export >342 rows are retained, not clipped or dropped. Small
counter-minus-export differences (9-289 kWh per turbine, +1,033 kWh farm-wide) come from intervals without
an export reading whose energy is nevertheless in the cumulative counter (20 rows in 2022 have a counter
value but no export), plus rounding. The alternative q20_b.py aggregates by turbine-day (2,190 rows) and
sums in Python; it equals q20.

**Plausible wrong answer and distance:** deleting all 8,109 rows with export >342 kWh as "impossible" removes
3,143,011 kWh, 10.72% of the 2022 export (42,269 kWh on Kelmarsh 2 alone); capping them at 342 kWh removes
369,733 kWh (1.26%). Integrating power instead of summing export differs by only -0.138% farm-wide
(-40,426 kWh; per turbine -0.10% to -0.18%), and the counter difference differs by +1,033 kWh (+0.0035%),
so the annual numbers are robust despite the noisy 10-minute readings.

**First rows (q20.sql; alternative q20_b.py equals it):**

| turbine | interval_export_kwh | counter_difference_kwh | export_minus_counter_kwh | power_integral_kwh | power_minus_export_kwh | power_diff_pct | rows_over_342 | kwh_reported_over_342 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Kelmarsh 1 | 5165695.0 | 5165948.0 | -253.0 | 5160034.0 | -5661.0 | -0.110 | 1507 | 583500.0 |
| Kelmarsh 2 | 5651345.0 | 5651634.0 | -289.0 | 5645577.2 | -5767.8 | -0.102 | 1795 | 697432.0 |
| Kelmarsh 3 | 4979222.0 | 4979376.0 | -154.0 | 4970050.8 | -9171.2 | -0.184 | 1357 | 526557.0 |
| Kelmarsh 4 | 4501867.0 | 4502127.0 | -260.0 | 4496632.0 | -5235.0 | -0.116 | 1128 | 435525.0 |
| Kelmarsh 5 | 4895837.0 | 4895905.0 | -68.0 | 4888839.8 | -6997.2 | -0.143 | 1355 | 526181.0 |
| Kelmarsh 6 | 4131126.0 | 4131135.0 | -9.0 | 4123531.8 | -7594.2 | -0.184 | 967 | 373816.0 |
