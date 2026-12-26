# Taxi field: 20 questions asked by the trade, with hand answers

This is part A for the field **taxi** (New York City taxi and for-hire trip records). The
questions below are written from the point of view of the taxi trade: operations analysts,
fleet/dispatch managers and finance people. They are answered by the one-statement DuckDB
queries in `hand/q01.sql` ... `hand/q20.sql`, run by `hand.py DATA_DIR [qNN ...]`. Ten answers
have a second, independently shaped computation in `hand/qNN_b.sql` or `hand/qNN_b.py`; the
five hard questions (q16-q20) all have one and five of the other questions (q01, q04, q07,
q08, q14) also have one. `hand.py DATA_DIR --check` prints both results and reports `EQUAL`
for all ten.

## Data, sources and working definitions

### Slice and tables

- `yellow_trips`: 19,563,656 rows in the parquet file. Slice: pickups 2025-11-01 through
  2026-03-31 (19,563,628 rows after removing 2 pickups from 2008-12-31, 3 from 2009-01, 21
  from 2025-10 and 2 from 2026-04).
- `green_trips`: 217,001 rows. Same five-month slice (216,991 rows after removing 1 from
  2008-12-31, 1 from 2009-01 and 8 from 2025-10).
- `fhvhv_trips`: 65,107,169 rows. Pickups span 2025-12-01 through 2026-03-31, but the parquet
  file contains only December 2025 (22,108,438 rows), January 2026 (20,940,373) and March
  2026 (22,058,358). **November 2025 and February 2026 are absent.** There are no rows outside
  this slice.
- `taxi_zone`: 265 rows, key `LocationID` (unique). Zone names are not unique: 56 and 57 are
  both Corona; 103, 104 and 105 share Governor's Island/Ellis Island/Liberty Island. Joins
  are always on `LocationID`, never on `Zone`. `PULocationID` and `DOLocationID` are two roles
  of this one place table. Zone 264 is Unknown, zone 265 is Outside of NYC, zone 1 is EWR
  (Newark Airport, Borough `EWR`, not one of the five New York City boroughs). No null or
  orphan location ids.
- Grain: one row per published trip record. There is no published trip id and no rider,
  driver or vehicle id; no coordinates, weather or calendar table.

### Sources and definitions (what was looked up and what was not)

The publisher is the NYC Taxi and Limousine Commission (TLC). The TLC trip-record page and
the two data-dictionary PDF links returned HTTP 403 when fetched during this work, so the
field definitions below are given from memory of the TLC Yellow Taxi and HVFHV data
dictionaries and are marked **not looked up**:

- TLC Trip Record Data page: https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page
- Yellow Taxi Data Dictionary (memory, not looked up):
  https://www.nyc.gov/assets/tlc/downloads/pdf/data_dictionary_trip_records_yellow.pdf
- HVFHV Data Dictionary (memory, not looked up):
  https://www.nyc.gov/assets/tlc/downloads/pdf/data_dictionary_trip_records_hvfhs.pdf

From the TLC dictionaries (not looked up): `total_amount` is the total amount charged to
passengers and does not include cash tips; `fare_amount` is the metered fare; `tip_amount` is
the tip amount, automatically populated for credit-card tips and not including cash;
`trip_distance` is in miles; `passenger_count` is the number of passengers; `payment_type`
codes are 1 = credit card, 2 = cash, 3 = no charge, 4 = dispute, 5 = unknown, 6 = voided trip;
`RatecodeID` codes are 1 = standard, 2 = JFK, 3 = Newark, 4 = Nassau or Westchester,
5 = negotiated, 6 = group ride, 99 = null/unknown; `trip_time` is driver time on trip in
seconds; `trip_miles` is trip distance in miles; `base_passenger_fare` is the base passenger
fare; `tips` is the tip amount; `driver_pay` is driver pay; `bcf` is the Black Car Fund
surcharge; `sales_tax` is sales tax; `shared_request_flag` / `shared_match_flag` mark shared
ride requests / matches; `wav_request_flag` / `wav_match_flag` mark wheelchair-accessible
vehicle requests / matches; `access_a_ride_flag` marks Access-A-Ride; `hvfhs_license_num`
HV0003 is Uber and HV0005 is Lyft.

The congestion fee definitions were looked up: Wikipedia, *Congestion pricing in New York
City* (fetched at
https://en.wikipedia.org/wiki/Congestion_pricing_in_New_York_City): the Central Business
District Tolling Program began 2025-01-05 in Manhattan south of 61st Street; yellow taxis,
boro taxis and for-hire black cars pay **$0.75 per trip** and high-volume for-hire vehicles
pay **$1.50 per trip**. The data's `cbd_congestion_fee` values are exactly 0.75 for yellow
and green and 1.50 for FHVHV (plus a few 3.00/4.50/5.50 multiples and reversal negatives),
which confirms that `cbd_congestion_fee` is the CBDT per-trip fee. This is a different charge
from `congestion_surcharge` ($2.50 yellow/green, $2.75 FHVHV in these data), the older
Manhattan congestion surcharge. Mixing the two is the main finance trap in this slice.

Wikipedia, *Taxis of New York City* (fetched at
https://en.wikipedia.org/wiki/Taxis_of_New_York_City) confirms the two street-hail classes:
yellow medallion taxis may pick up anywhere in the five boroughs; green street-hail livery
(boro) taxis are outer-borough vehicles. TLC licenses both.

Indicator definitions used here:

- **Trip**: one published row whose pickup timestamp lies in the table's slice. Dates and
  times are local New York wall-clock values with no offset.
- **Net rider charges (yellow/green)**: `sum(total_amount)` over slice rows, retaining
  negative rows (reversals/voids) so the sum is net. Average charge per trip is
  `sum(total_amount) / count(*)`.
- **Gross rider charges (FHVHV)**: `sum(base_passenger_fare + tolls + bcf + sales_tax +
  congestion_surcharge + airport_fee + tips + cbd_congestion_fee)`. There is no
  `total_amount` in the FHVHV file; this sum is the analyst's reconstruction of what the
  rider is charged and is stated explicitly rather than assumed to be present.
- **Tip rate (yellow)**: for credit-card rows (`payment_type = 1`), `sum(tip_amount) /
  sum(fare_amount)`. `fare_amount` is the metered fare, the conventional base against which
  taxi tipping is quoted; the denominator excludes extra, tolls, taxes and fees. The ratio of
  sums is the aggregate tip rate; the mean of trip-level ratios is reported separately where
  it differs.
- **Average speed**: aggregate travel speed, `sum(distance) / sum(time)` (total miles divided
  by total hours), a standard traffic-engineering average-travel-speed definition
  (Transportation Research Board *Highway Capacity Manual*, from memory, **not looked up**).
  The mean of trip-level speeds is also shown for comparison.
- **Net inflow of a zone**: drop-offs minus pick-ups for that zone. This is an analyst's
  origin-destination balance, not a TLC-published indicator.

### Choices shared by the questions

- **Time filter**: unless the question is about a particular date, pickups are filtered to
  the slice. Out-of-slice rows are 28 yellow and 10 green; leaving them in changes yellow
  totals by only 0.00014%, but they destroy date-range sanity checks and are never kept.
- **Time zone and DST**: timestamps are local wall clock. On 2025-11-02 the 01:00-01:59 hour
  occurs twice (11,687 yellow pickups and 55 green pickups carry a 01:xx timestamp that day);
  on 2026-03-08 clocks jump from 02:00 to 03:00. FHVHV has `trip_time` in seconds as elapsed
  time, while `dropoff_datetime - pickup_datetime` is wall-clock time; 9,205 FHVHV trips on
  2026-03-08 began before 02:00 and ended at or after 03:00, so wall-clock timing overstates
  their duration by about one hour each. There are also 85 FHVHV pickups stamped between
  02:00 and 02:59 that day, an impossible local time; they are counted as dirt in q18. A
  small number of FHVHV rows elsewhere have a 3,599-3,601 s gap between timestamp difference
  and `trip_time` (4 rows outside 8 March); they are not DST and are noted in q18.
- **Missing FHVHV months**: November 2025 and February 2026 have no FHVHV rows. Any
  five-month comparison that treats those months as zero FHVHV trips, or pools the raw rows,
  is biased; q20 handles this explicitly. Monthly comparisons across all three services are
  only made for December 2025, January 2026 and March 2026.
- **Negative amounts**: negative `total_amount` rows in yellow (264,368 rows, total
  -$5,933,524.16) and negative `base_passenger_fare` in FHVHV (38,654 rows) are reversals or
  adjustments. They are kept in net revenue sums and in averages, because dropping them
  inflates revenue. Negative fee rows (`cbd_congestion_fee < 0`) are netted in revenue and
  not counted as trips paying a positive fee.
- **Nulls and code 0**: in yellow every one of the 5,267,345 rows with `payment_type = 0`
  has null passenger_count, RatecodeID, store_and_fwd_flag, congestion_surcharge and
  Airport_fee; `total_amount`, `fare_amount` and `tip_amount` are populated. Code 0 is kept
  as its own payment category and never folded into cash. In green, 28,905 rows have null
  passenger_count, RatecodeID, store_and_fwd_flag and congestion_surcharge, all exactly the
  rows with null `payment_type`. FHVHV fields used here have no nulls (except
  `originating_base_num`, which no question uses).
- **Distance, duration and speed dirt**: yellow has 632,274 zero-distance rows, 253,500
  zero-duration rows, 1,442 dropoff-before-pickup rows (down to -42,439 s), 6,155 rows over
  6 hours (up to several days) and a maximum trip_distance of 328,522.2 miles. 915 yellow
  rows have trip_distance > 100 miles and contribute 59.8 million of the 126.1 million raw
  yellow miles; a trip above 100 miles is physically impossible in this setting and is
  treated as a bad distance (trip kept for counts and money, excluded from distance/speed
  averages). Green has max distance 262,315.94 miles and FHVHV max 1,644.54 miles (5,164
  rows > 100 miles). Valid-trip rule for distance/duration/speed: `0 < distance <= 100`,
  `0 < duration <= 21,600 s`; `trip_time` is used as elapsed duration for FHVHV.
- **Zone names**: because Corona and Governor's Island have duplicate names, any grouping by
  zone uses `LocationID` and attaches `Borough` and `Zone` by key. `Borough IN ('Manhattan',
  'Bronx', 'Brooklyn', 'Queens', 'Staten Island')` is the working definition of a New York
  City zone; EWR, Unknown and Outside of NYC are not NYC zones.

---

## The 20 questions

### Daily questions (q01-q05)

#### q01. How many yellow taxi trips and net rider charges did we record each month from November 2025 to March 2026?

**Who asks / why.** Finance lead and operations manager at the monthly close and every daily
flash: trips, gross rider charges and average charge per trip by month, to compare months and
check that revenue did not collapse after a bad-weather day (for example 2026-02-23 had only
26,039 yellow trips, far below normal).

**Definition and source.** A trip is one yellow row with pickup in the slice. Net rider
charges = `sum(total_amount)`; average = `sum(total_amount)/count(*)`. TLC Yellow Taxi Data
Dictionary: `total_amount` is the total amount charged to passengers excluding cash tips
(memory, not looked up; the pdf returned HTTP 403).

**Choices.** Pickup filter `[2025-11-01, 2026-04-01)`, excluding 28 out-of-slice rows.
Negative `total_amount` reversals are kept for a net figure. Code 0 rows have null surcharges
but populated `total_amount`, so they stay in. The February snow/slow day is real in the
data and is not removed. Values are rounded to cents for printing.

**Plausible wrong answer.** Dropping negative `total_amount` rows as "errors" gives
$575,990,640.95 and an average of $29.85: **+$5,933,524.16 (+1.04%)** on the five-month
total and **+$0.71 (+2.4%)** on the average charge, versus the net $570,057,116.79 and $29.14.
Using all parquet rows instead of the slice adds only 28 trips; the change is negligible.

**First rows.**

| month | trips | net_rider_charges | avg_charge_per_trip |
|---|---:|---:|---:|
| 2025-11 | 4181429 | 107107064.7 | 25.61 |
| 2025-12 | 4305003 | 132924243.9 | 30.88 |
| 2026-01 | 3724894 | 108686740.2 | 29.18 |
| 2026-02 | 3399866 | 102381112 | 30.11 |
| 2026-03 | 3952436 | 118957956 | 30.1 |

**Second way.** `hand/q01_b.sql` computes monthly `date_trunc` totals first and divides
total by count; result EQUAL.

#### q02. What was the average yellow taxi trip distance and duration?

**Who asks / why.** Dispatch/ops manager setting shift plans and comparing against fare
cards: how far and how long does a typical yellow trip run? A wrong average distance here is
almost twice the right number because of corrupted odometer fields.

**Definition and source.** Average `trip_distance` in miles and average
`dropoff - pickup` duration in minutes over valid trips. TLC dictionary fields (`trip_distance`
in miles; pickup/dropoff datetimes; memory, not looked up).

**Choices.** Valid trip: `0 < trip_distance <= 100` miles and `0 < duration <= 21,600` s.
This drops 632,274 zero-distance rows, 253,500 zero-duration rows, 1,442 negative durations,
6,155 trips over six hours and 915 yellow trips with distance > 100 miles (including values
of 328,522.2 miles). 18,676,948 of 19,563,628 yellow trips remain. The cap protects the mean
from bad odometer readings; the median yellow distance is only 1.82 miles while the raw mean
is 6.45 miles.

**Plausible wrong answer.** Averaging `trip_distance` over every yellow row gives **6.446
miles, 83.3% above** the valid 3.516 miles (and 6.715 miles if only zero/negative distances
are dropped but the >100-mile rows remain, 91.0% above). Duration is robust: raw 17.96 min
and valid 17.96 min because short/negative and multi-day errors roughly cancel.

**First rows.**

| valid_trips | avg_distance_mi | avg_duration_min |
|---:|---:|---:|
| 18676948 | 3.516 | 17.96 |

#### q03. Which hour of the day has the most yellow taxi pickups, and what share of trips starts in the evening peak?

**Who asks / why.** Dispatcher scheduling drivers and planners thinking about curb and
driver supply: the evening peak drives the day, not the morning office commute.

**Definition and source.** Pickup hour = `extract(hour FROM tpep_pickup_datetime)` in local
New York time. Peak hour is the mode of that distribution; evening peak is 17:00-19:59 local.
No external definition is needed beyond the TLC pickup timestamp (data dictionary, not looked
up).

**Choices.** Slice pickups only. The DST fall-back hour on 2025-11-02 is included as ordinary
pickups (it affects the 01:00-01:59 hour, not the peak); the 2026-03-08 skipped hour has no
yellow pickups (2 dropoffs only, outside the pickup count). Shares are of 19,563,628 yellow
trips.

**Plausible wrong answer.** Assuming the morning commute peaks demand: 08:00 has 769,097
pickups (3.93%), **44.5% below** the true 18:00 peak of 1,386,649 (7.09%); the 07:00-09:59
window has 2,167,890 trips (11.08%) versus 3,939,674 (20.14%) in 17:00-19:59, 45.0% lower.
Counting by dropoff hour gives 18:00 with 1,426,400, 2.9% above the pickup peak but the same
peak hour.

**First rows.**

| peak_hour | peak_trips | peak_share_pct | evening_17_19_trips | evening_share_pct |
|---:|---:|---:|---:|---:|
| 18 | 1386649 | 7.09 | 3939674 | 20.14 |

#### q04. What was the tip rate on yellow taxi credit-card trips?

**Who asks / why.** Finance manager and driver-relations manager track driver tip income and
compare tipping across payment channels. Cash tips are not recorded, so an "all trips" tip
rate understates real tipping.

**Definition and source.** `sum(tip_amount) / sum(fare_amount)` for `payment_type = 1`
(credit card). TLC dictionary: `tip_amount` is automatically populated for credit-card tips
and cash tips are not included; `payment_type = 1` is credit card; `fare_amount` is the
metered fare (memory, not looked up).

**Choices.** Slice pickups only. Code 0 rows (5,267,345) are excluded from the card
denominator; cash rows (1,716,145) have essentially zero recorded tips (sum $489 on 94
rows), which is a recording artefact, not zero tipping. The aggregate ratio of sums is used
as the tip rate; the mean of trip-level ratios is a different statistic.

**Plausible wrong answer.** Taking all payment types gives **13.44%** (tip $54.1M / fare
$402.6M), **7.72 points lower** than the card rate of 21.16% (-36.5% relatively). Dividing
card tips by `total_amount` instead of metered fare gives 14.04% (-33.6% relatively). The
mean of per-trip card tip rates is 25.44%, 4.28 points higher than the aggregate ratio;
that is another defensible definition, not the one asked for here.

**First rows.**

| payment_type | trips | total_tips | total_metered_fares | tip_rate_pct | avg_tip_per_trip |
|---:|---:|---:|---:|---:|---:|
| 1 | 12233683 | 52000475.66 | 245740591.5 | 21.16 | 4.25 |

**Second way.** `hand/q04_b.sql` uses conditional aggregates over the whole slice instead of
a `WHERE payment_type = 1` group; result EQUAL.

#### q05. How are yellow taxi trips paid for, and what share is each payment type?

**Who asks / why.** Finance and product managers reconcile cash, card and account channels
and watch the odd code 0 row group; assuming code 0 is cash would triple the apparent cash
share.

**Definition and source.** `payment_type` shares from the TLC Yellow Taxi dictionary
(memory, not looked up): 1 credit card, 2 cash, 3 no charge, 4 dispute, 5 unknown, 6 voided
trip. The slice also has code 0 (5,267,345 rows), which older dictionary wording does not
explain; in these data every code 0 row has null passenger_count, RatecodeID,
store_and_fwd_flag, congestion_surcharge and Airport_fee.

**Choices.** All slice rows are kept; code 0 is reported as its own category. No null
`payment_type` exists in yellow. Shares use the full 19,563,628-trip denominator (window
function, rounded to 0.01). Average total and tip per payment type are shown to make clear
that code 0 has substantial fares and tips ($29.86 average total, $0.40 average tip).

**Plausible wrong answer.** Treating code 0 as cash gives **35.69% cash** (26.92% + 8.77%),
4.07 times the true cash share of 8.77%. Dropping code 0 and re-basing shares on the
remaining rows makes card payments look like **85.57%** of trips instead of 62.53%.

**First rows.**

| payment_type | trips | share_pct | avg_total_amount | avg_tip |
|---:|---:|---:|---:|---:|
| 0 | 5267345 | 26.92 | 29.86 | 0.4 |
| 1 | 12233683 | 62.53 | 30.27 | 4.25 |
| 2 | 1716145 | 8.77 | 23.98 | 0 |
| 3 | 82806 | 0.42 | 9.75 | 0 |
| 4 | 263649 | 1.35 | 1.97 | 0 |

---

### Ordinary-week questions (q06-q15)

#### q06. Which New York City destination zones get the most Uber/Lyft drop-offs?

**Who asks / why.** Network planner or fleet manager picking staging locations and watching
demand by neighbourhood. The answer must exclude the non-NYC catch-all zone 265; including it
puts "Outside of NYC" at the top and hides the real city top five.

**Definition and source.** Count of FHVHV rows by `DOLocationID`; join `taxi_zone` by
`LocationID` and restrict to the five boroughs. FHVHV = high-volume for-hire (Uber/Lyft),
HV0003/HV0005 (TLC HVFHV data dictionary and the benchmark data description; not looked up
online).

**Choices.** All FHVHV rows are in the available months December 2025, January 2026 and
March 2026. Zones 264
(Unknown) and 265 (Outside of NYC) are excluded explicitly; zone 1 EWR is also excluded by
the five-borough restriction (it ranks below the top five anyway with 497,142 drop-offs).
Duplicate zone names (Corona 56/57) are irrelevant at the top but the join is still by
`LocationID`. Ties are broken by location id; rounded counts are exact counts here.

**Plausible wrong answer.** Not excluding zone 265 gives **2,804,484 drop-offs for Outside
of NYC**, **122.1% more** than the true top NYC zone LaGuardia Airport at 1,262,898. Ranking
by pickups instead of drop-offs would put LaGuardia first too (1,186,269), but the question
is destination.

**First rows.**

| location_id | borough | zone | dropoffs |
|---:|---|---|---:|
| 138 | Queens | LaGuardia Airport | 1262898 |
| 132 | Queens | JFK Airport | 1203779 |
| 61 | Brooklyn | Crown Heights North | 902461 |
| 76 | Brooklyn | East New York | 784374 |
| 37 | Brooklyn | Bushwick South | 730591 |

#### q07. How many green taxi trips started at a New York City airport compared with how many ended at one?

**Who asks / why.** Boro-taxi operations manager and airport ground-transport planner: green
taxis are the outer-borough street-hail fleet, and their airport role is overwhelmingly
drop-off, not pick-up. Reporting one direction as "airport trips" distorts the picture.

**Definition and source.** `PULocationID` in (1, 132, 138) counts airport pickups; `DOLocationID`
in the same set counts airport drop-offs. Zone numbers come from `taxi_zone`
(1 = Newark EWR, 132 = JFK, 138 = LaGuardia). TLC green trips and the zone lookup; dictionary
definitions not looked up (see above).

**Choices.** Slice pickups only (216,991 green rows). A trip touching an airport at both ends
is counted in both role columns; `airport_touching_trips` is the union, deduplicating 98
trips that both start and end in airport zones (53 JFK-JFK, 41 LGA-LGA, 2 EWR-EWR and 2
JFK-LGA transfers). Out-of-slice 10 rows removed.

**Plausible wrong answer.** Counting only airport pickups as "airport trips" gives **158**
versus **7,088** trips touching an airport, **97.8% understated**; drop-offs are **44.5
times** pickups (7,028 vs 158). Adding pickups and drop-offs naively gives 7,186, double
counting the 98 both-ends-at-airport rows; the correct union is 7,088.

**First rows.**

| airport_pickups | airport_dropoffs | airport_touching_trips | both_ends_at_airport |
|---:|---:|---:|---:|
| 158 | 7028 | 7088 | 98 |

**Second way.** `hand/q07_b.sql` uses four scalar subqueries over the same CTE instead of
conditional aggregates; result EQUAL.

#### q08. How many Uber and Lyft trips were requested as shared rides, how many were matched, and what was the match rate?

**Who asks / why.** Marketplace/product manager judging the shared-ride product and
comparing platforms. Uber and Lyft report shared flags very differently in this slice; a
naive "share of all trips that were shared" is 1% and hides the request-based match rate.

**Definition and source.** `shared_request_flag = 'Y'` marks a shared-ride request;
`shared_match_flag = 'Y'` marks a match. Match rate = matched requests / requests. TLC
HVFHV data dictionary (memory, not looked up). HV0003 = Uber, HV0005 = Lyft.

**Choices.** All FHVHV rows (Dec, Jan, Mar only). A match without a request flag (4,828 rows
overall) is not counted as a matched request; both flags are required. Rates are rounded to
0.01%. Lyft's 5,105 requests and 3.98% rate look like a reporting difference rather than a
real product difference, and that caveat is part of the answer.

**Plausible wrong answer.** Using `shared_match_flag = 'Y'` as a share of all trips gives
655,767 / 65,107,169 = **1.01%**, **55.3 points below** the overall request match rate of
650,939 / 1,156,019 = 56.31% (Uber 56.54%, Lyft 3.98%). For Uber alone the all-trips share
is 1.38%, 97.6% below its 56.54% match rate.

**First rows.**

| license | platform | shared_requests | shared_matched | match_rate_pct |
|---|---|---|---:|---:|
| HV0003 | Uber | 1150914 | 650736 | 56.54 |
| HV0005 | Lyft | 5105 | 203 | 3.98 |

**Second way.** `hand/q08_b.sql` pre-aggregates with `SUM(CASE WHEN ...)` in a CTE and
divides after grouping; result EQUAL.

#### q09. How many Uber/Lyft trips requested a wheelchair-accessible vehicle, and what share of those were matched?

**Who asks / why.** Accessibility compliance manager and TLC reporting analyst. The
`wav_match_flag` marks trips in wheelchair-accessible vehicles whether or not one was
requested; using it as "WAV demand" overstates requests by a factor of 35.

**Definition and source.** `wav_request_flag = 'Y'` is a WAV request;
`wav_request_flag = 'Y' AND wav_match_flag = 'Y'` is a matched WAV request. TLC HVFHV data
dictionary (memory, not looked up).

**Choices.** All FHVHV rows. Request share uses all 65,107,169 rows. No nulls in either
flag. The 100.00% match rate is what the data says; it means every flagged request has a
matching flag, not that every trip needed an accessible vehicle. The extra columns show
`wav_match_flag = 'Y'` on 6,058,184 trips, of which 5,886,120 had no WAV request.

**Plausible wrong answer.** Reporting `wav_match_flag = 'Y'` trips as the WAV request share
gives **9.30%** (6,058,184) rather than **0.264%** (172,064), **35.2 times higher**
(+3,423%). Reporting "unmet WAV demand" from the 5.9M unmatched-request trips would be
equally wrong: all 172,064 requests were matched.

**First rows.**

| all_trips | wav_requests | wav_requests_matched | request_match_rate_pct | wav_match_flag_y_trips | request_share_pct |
|---:|---:|---:|---:|---:|---:|
| 65107169 | 172064 | 172064 | 100 | 6058184 | 0.264 |

#### q10. What share of what riders paid went to drivers on Uber and Lyft?

**Who asks / why.** Finance manager for a for-hire fleet and drivers' association: platform
take-rate questions are asked constantly. Dividing driver pay by base fare alone makes the
driver share look 15 points higher than dividing it by all rider charges.

**Definition and source.** Gross rider charges are reconstructed as
`base_passenger_fare + tolls + bcf + sales_tax + congestion_surcharge + airport_fee + tips +
cbd_congestion_fee`. Driver share = `sum(driver_pay) / sum(gross rider charges)`. TLC HVFHV
dictionary fields (memory, not looked up); the reconstruction is an analyst definition and
is stated explicitly because the file has no total amount.

**Choices.** All FHVHV rows (Dec, Jan, Mar). Nulls: none in these fields. Tips, tolls, sales
tax, Black Car Fund surcharge, congestion surcharge, airport fee and CBD fee are all part of
what the rider pays; bcf and sales tax are not driver pay. Values rounded to cents and
0.01%.

**Plausible wrong answer.** `driver_pay / base_passenger_fare` gives **76.56%** for Uber and
**76.98%** for Lyft, **+15.32** and **+15.69** percentage points above the gross-charge
shares of 61.24% and 61.29% (about 25% relative overstatement). The mistake is omitting
taxes, fees, tolls and tips from the denominator.

**First rows.**

| license | platform | driver_pay | gross_rider_charges | driver_share_of_gross_pct | driver_share_of_base_fare_pct |
|---|---|---:|---:|---:|---:|
| HV0003 | Uber | 997998022.9 | 1629743192 | 61.24 | 76.56 |
| HV0005 | Lyft | 350902052.3 | 572570645.3 | 61.29 | 76.98 |

#### q11. What share of yellow taxi pickups at JFK used the JFK flat rate?

**Who asks / why.** Pricing/fare-compliance analyst. The JFK flat rate (RatecodeID 2) is a
regulated rate for trips picked up at JFK, but the flag is also attached to trips that did
not pick up at JFK; the denominator must be JFK pickups, not all flat-rate rows.

**Definition and source.** `PULocationID = 132` (JFK Airport in `taxi_zone`),
`RatecodeID = 2` (JFK flat rate in the TLC Yellow Taxi dictionary, memory, not looked up).
Share = trips with both / trips with JFK pickup.

**Choices.** Slice yellow pickups (761,513 at JFK). Code 0 rows have null RatecodeID and are
not flat-rate; they remain in the JFK pickup denominator (1,604 of them at JFK). `RatecodeID
= 2` appears on 450,230 trips: 340,282 with pickup at JFK, 82,255 with drop-off at JFK and
31,395 neither. Rounding to 0.01.

**Plausible wrong answer.** Dividing all 450,230 flat-rate trips by the 761,513 JFK pickups
gives **59.12%**, **+14.44 points** (32.3% relative) above the correct 44.68%, because it
includes 109,948 flat-rate-flagged trips that did not pick up at JFK.

**First rows.**

| jfk_pickups | jfk_pickups_flat_rate | flat_rate_share_pct | all_flat_rate_trips | all_flat_over_jfk_pickups_pct |
|---:|---:|---:|---:|---:|
| 761513 | 340282 | 44.68 | 450230 | 59.12 |

#### q12. How many trips crossed midnight from 31 December 2025 into 1 January 2026, by service type?

**Who asks / why.** New Year's Eve operations and revenue planning. A trip that crosses
midnight is not the same as a trip picked up in the 23:00 hour; the former must have pickup
on 31 December and drop-off on 1 January.

**Definition and source.** For each service, count rows with `CAST(pickup AS DATE) =
2025-12-31` and `CAST(dropoff AS DATE) = 2026-01-01`, local New York time. The pickup and
drop-off timestamps and service tables are from the TLC files (dictionary not looked up).

**Choices.** Union of the three trip tables with their service label; pickups filtered to
the slice (all three services cover 31 December and 1 January in this slice: FHVHV has both
December and January). Local wall-clock dates are used; no DST change occurs on these dates.
Out-of-slice yellow/green rows excluded. Also shown are pickups during 23:00 on 31 December
and all pickups on 1 January, to expose the common substitute counts.

**Plausible wrong answer.** Counting pickups during the 23:00 hour on 31 December gives
**5,486 yellow** trips instead of 775 crossing (**7.1 times** higher), **46,379 FHVHV**
instead of 6,796 (**6.8 times**), and **51 green** instead of 6 (**8.5 times**). Counting
all 1 January pickups gives 114,466 yellow trips, **147.7 times** the true crossing count.
Some 23:00 pickups end before midnight and are not crossing trips.

**First rows.**

| service | crossing_midnight_nye | pickups_23h_dec31 | pickups_jan1 |
|---|---|---:|---:|
| yellow | 775 | 5486 | 114466 |
| green | 6 | 51 | 918 |
| fhvhv | 6796 | 46379 | 730355 |

#### q13. Which Uber/Lyft platform had faster trips, and what was its average speed?

**Who asks / why.** Operations manager comparing platform trip speeds and driver
utilisation. An unweighted average of trip-level speeds weights short slow trips the same as
longer faster trips; aggregate miles/hours is the travel-speed indicator.

**Definition and source.** Aggregate travel speed = `sum(trip_miles) / (sum(trip_time) /
3600)`; per-trip comparison uses mean of `trip_miles / (trip_time / 3600)`. Valid trips:
`0 < trip_miles <= 100` and `0 < trip_time <= 21,600` s. `trip_time` is driver time on trip
in seconds (TLC HVFHV dictionary, memory, not looked up); using it also avoids the 8 March
DST wall-clock error in q18.

**Choices.** All FHVHV rows; 47,164,621 Uber and 17,929,615 Lyft valid trips. Zero-mile and
zero-time trips, trips over 6 h and the 5,164 trips with `trip_miles > 100` (max 1,644.54
miles) are excluded from speed. `trip_time` rather than `dropoff - pickup`; the two differ by
about 1 hour for 9,205 DST-crossing trips and by ±1 second for 11.9 million rounding rows.
Rounded to 0.01 mph.

**Plausible wrong answer.** Averaging per-trip speeds gives **13.27 mph for Uber and 12.72
for Lyft**, **11.1% and 11.3% below** the aggregate 14.92 and 14.34 mph. Including extreme
distances without the 100-mile cap barely moves the aggregate because FHVHV's worst values
are thousands, not hundreds of thousands, of miles; per-trip mean would also be lower.

**First rows.**

| license | platform | valid_trips | total_miles | total_hours | avg_speed_mph |
|---|---|---|---:|---:|---:|
| HV0003 | Uber | 47164621 | 228376188 | 15307443.9 | 14.92 |
| HV0005 | Lyft | 17929615 | 81162067.5 | 5660505.4 | 14.34 |

#### q14. What is the average number of passengers on a yellow taxi trip?

**Who asks / why.** Operations/planning analyst and vehicle-size planner. A quarter of
yellow rows have missing (5,267,345, all payment code 0) or zero (79,407) passenger counts;
treating those as zero passengers understates the occupancy average by more than a quarter.

**Definition and source.** Mean of `passenger_count` over trips with a positive recorded
count (`passenger_count > 0`), TLC Yellow Taxi dictionary (memory, not looked up). The
missing/zero share is reported alongside so the reader sees how much of the table is
excluded.

**Choices.** Slice pickups only. Nulls (5,267,345) and zeros (79,407) are excluded from the
positive-count mean; 14,216,876 trips remain. Zeros are not assumed to mean "no passengers"
(a trip with zero distance and zero passengers is often an adjustment or test row). The
last column shows the mean obtained by treating both null and zero as 0 passengers.

**Plausible wrong answer.** Treating missing and zero counts as 0 passengers gives **0.925
passengers**, **27.3% below** the positive-count average of 1.273. Dropping only nulls but
keeping zeros gives 1.266, only 0.55% below; the large gap comes from nulls being 26.9% of
all rows.

**First rows.**

| trips | trips_with_positive_count | avg_passengers_positive | missing_or_zero_count | missing_or_zero_share_pct | avg_if_missing_treated_as_zero |
|---:|---:|---:|---:|---:|---:|
| 19563628 | 14216876 | 1.273 | 5346752 | 27.33 | 0.925 |

**Second way.** `hand/q14_b.sql` pre-aggregates counts by `passenger_count` and computes
weighted sums; result EQUAL.

#### q15. For March 2026, what were the average base passenger fare, tip and driver pay per trip on Uber and on Lyft?

**Who asks / why.** Finance and platform-management team's monthly scorecard: fare level,
tips and driver pay per trip by platform. Confusing `driver_pay` with "fare", or quoting
average tip among tipped trips only, gives badly wrong headline numbers.

**Definition and source.** Average `base_passenger_fare`, `tips`, `driver_pay`, and average
`tips` restricted to trips with `tips > 0`, by `hvfhs_license_num`. TLC HVFHV dictionary
(memory, not looked up); HV0003 = Uber, HV0005 = Lyft.

**Choices.** `pickup_datetime` in March 2026 only (March has both platforms; November and
February are absent). All rows have non-null money fields. Negative `base_passenger_fare`
rows (38,654 across the three months, 102 for Lyft, 38,552 for Uber) remain in the averages
because they are recorded fares/reversals; February absence is irrelevant to a March-only
question. Rounding to cents.

**Plausible wrong answer.** Using `driver_pay` as the fare gives **$21.38 for Uber versus
$28.08 (-23.9%)** and **$19.58 for Lyft versus $26.36 (-25.7%)**. Quoting average tip among
tipped trips only as the average tip gives **$6.55 versus $1.19 for Uber (5.5 times)** and
**$6.43 versus $1.32 for Lyft (4.9 times)**; only 18.2% of Uber and 20.5% of Lyft trips in
March left a recorded tip.

**First rows.**

| license | platform | trips | avg_base_passenger_fare | avg_tip | avg_driver_pay | avg_tip_when_tipped |
|---|---|---:|---:|---:|---:|---:|
| HV0003 | Uber | 15956175 | 28.08 | 1.19 | 21.38 | 6.55 |
| HV0005 | Lyft | 6102183 | 26.36 | 1.32 | 19.58 | 6.43 |

---

### Hard questions (q16-q20)

#### q16. For December 2025, how much net CBD congestion fee revenue was recorded across yellow, green and for-hire trips, and how many trips paid a positive fee?

**Who asks / why.** Finance controller reconciling a remittance to the congestion programme
and the CFO asking what the new CBDT per-trip fee yields by service. December 2025, January
2026 and March 2026 are the months in the slice where all three services exist; December
is shown here as one such month for a three-service total. The trap is
`congestion_surcharge` (the older Manhattan surcharge), which is 2.1 times larger here.

**Definition and source.** Fee field `cbd_congestion_fee` in all three tables. Wikipedia,
*Congestion pricing in New York City* (fetched): CBDTP started 2025-01-05; yellow/boro/for-hire
black cars pay $0.75 per trip, high-volume for-hire vehicles $1.50 per trip. The observed
fee values match exactly (0.75 for yellow/green, 1.50 for FHVHV; a few multiple-fee values
such as 3.00/4.50 and negative reversals). `congestion_surcharge` is a separate older charge
(TLC dictionaries, memory, not looked up).

**Choices.** Calendar month December 2025 by pickup time for each service. `net_fee_revenue`
= `sum(fee)`, including 33,052 negative fee rows (33,050 yellow, 2 green) so reversals are
netted; `trips_paying_fee` counts only `fee > 0`; fee per paying trip is averaged over
positive rows only. FHVHV has no negative fee rows. Rounding to cents. If someone instead
sums all five months, the yellow/green November and February fees are real while FHVHV
November and February fees do not exist, so the total is not comparable.

**Plausible wrong answer.** Using `congestion_surcharge` instead of `cbd_congestion_fee` for
December gives **$27,215,841.50**, **+$14,280,536.00 (+110.4%, 2.10 times)** above the right
$12,935,305.50. Another wrong shortcut is applying $0.75 to all 10,171,632 paying trips,
which ignores the $1.50 FHVHV rate and gives $7.63M, 41% too low.

**First rows.**

| service | trips_paying_fee | negative_fee_rows | net_fee_revenue | fee_per_paying_trip |
|---|---:|---:|---:|---:|
| yellow | 3059210 | 33050 | 2269620 | 0.75 |
| green | 3932 | 2 | 2947.5 | 0.75 |
| fhvhv | 7108490 | 0 | 10662738 | 1.5 |
| all | 10171632 | 33052 | 12935305.5 | 1.27 |

**Second way.** `hand/q16_b.sql` uses `GROUP BY ROLLUP(service)` over the union instead of
a separate total CTE; result EQUAL.

#### q17. Which New York City zone has the largest net inflow of Uber/Lyft trips (drop-offs minus pick-ups), and which has the largest net outflow?

**Who asks / why.** Fleet planner deciding where to reposition vehicles and where empty
return legs begin. The answer needs both roles of the place table and must exclude the
catch-all zones and the New Jersey airport; ranking by gross drop-offs instead of net flow
names the wrong kind of answer.

**Definition and source.** For each `LocationID` in the five New York City boroughs,
`net_trips = count(DOLocationID) - count(PULocationID)`. The zone table's `Borough` column
defines the five boroughs; zone 1 is EWR (Borough `EWR`), 264 Unknown, 265 Outside of NYC.
PULocationID and DOLocationID both join to `taxi_zone.LocationID`; zone names are not used
as a join key. No formal TLC indicator exists for this; it is stated as the analyst's net
origin-destination balance.

**Choices.** All FHVHV rows (Dec, Jan, Mar). Zones 264 and 265 are outside the five-borough
filter; zone 1 EWR is also filtered out by `Borough`. Empty zones (not present in either
role) have net 0. Ties broken by location id; result is the top inflow and top outflow.
Rounded counts exact. If EWR or Outside of NYC were treated as NYC, they would top the inflow
table (see wrong answer).

**Plausible wrong answer.** Including EWR (zone 1, not a five-borough NYC zone) gives
**Newark Airport +497,137**, **98.7% above** the correct JFK Airport +250,181. Including
Outside of NYC (zone 265) gives **+2,801,300**, **11.2 times** JFK (+1,019.7%). Counting
gross drop-offs rather than net flow gives LaGuardia 1,262,898, which is not a net-flow
answer at all. On the outflow side the largest is Lower East Side, -142,689.

**First rows.**

| finding | location_id | zone | net_trips |
|---|---|---:|---:|
| largest net inflow | 132 | JFK Airport | 250181 |
| largest net outflow | 148 | Lower East Side | -142689 |

**Second way.** `hand/q17_b.sql` aggregates pickups and drop-offs separately, left-joins
both to the NYC zone list and subtracts; result EQUAL.

#### q18. On 8 March 2026, how many Uber/Lyft trips crossed the skipped daylight-saving hour, and by how much did dropoff-minus-pickup overstate their duration?

**Who asks / why.** Operations analyst and anyone computing trip hours or speeds from the
FHVHV timestamps. On 8 March 2026 New York clocks jump from 02:00 to 03:00; a trip from
01:50 to 03:10 looks 80 minutes long on the wall clock but took 20 minutes. The FHVHV
`trip_time` (elapsed seconds) exposes the error.

**Definition and source.** Pickup and dropoff timestamps are local New York wall-clock time
without zone (data description); `trip_time` is driver time on trip in seconds (TLC HVFHV
dictionary, memory, not looked up). A crossing trip starts before 02:00 on 2026-03-08 and
ends at or after 03:00 on 2026-03-08. Overstatement = `sum((dropoff - pickup) - trip_time)`.

**Choices.** Only the 8 March local day (676,680 FHVHV rows, pickups 00:00-23:59). Trips
picked up in the window are checked by wall-clock crossing, not by `trip_time`; 9,205 trips
qualify. There are 85 pickups stamped 02:00-02:59, local times that do not exist that day
(dirt); they are not crossings and are reported separately. Across the whole FHVHV table,
`wall - trip_time` for the crossing trips is about +3,600 s each; 9,204 rows on 8 March
plus 4 isolated glitches elsewhere have that gap, but the crossing definition is the
question. Rounding to 0.1 hour.

**Plausible wrong answer.** Looking for drop-offs timestamped inside 02:00-02:59 finds **0
trips**; counting pickups inside the skipped hour finds **85** instead of 9,205 (99.1%
low). Using wall-clock timestamps for all FHVHV trips overstates total time on trip by
9,617.9 hours (20,992,766.2 vs 20,983,148.3 h, +0.046%), which is 4.5% more than the
9,205.0 DST-overstatement hours, the excess being ±1-second rounding differences. For the
9,205 crossing trips the wall-clock total is 12,866.9 h versus 3,661.9 h of `trip_time`.

**First rows.**

| crossing_trips | wall_clock_hours | trip_time_hours | overstated_hours | pickups_in_skipped_hour |
|---:|---:|---:|---:|---:|
| 9205 | 12866.9 | 3661.9 | 9205 | 85 |

**Second way.** `hand/q18_b.py` reads the 8 March slice and loops over all 676,680 rows in
plain Python with the same crossing rule; result EQUAL.

#### q19. What was the average speed of yellow taxi trips in November 2025-March 2026?

**Who asks / why.** Operations manager and city planner comparing congestion over time.
Yellow `trip_distance` has 915 rows above 100 miles (up to 328,522.2 miles), and those rows
add 59.8 million of the raw 126.1 million miles. Without removing them, speed more than
doubles.

**Definition and source.** Aggregate travel speed = `sum(trip_distance) / (sum(duration
seconds) / 3600)` over valid trips, in miles per hour; mean of trip-level speeds is shown
alongside. Duration is `dropoff - pickup` (yellow has no `trip_time` column). Standard
average-travel-speed definition (Highway Capacity Manual, from memory, **not looked up**).
TLC dictionary: `trip_distance` in miles; pickup/dropoff local timestamps (memory, not
looked up).

**Choices.** Slice pickups. Valid trip: `0 < trip_distance <= 100` miles and `0 < duration
<= 21,600` s (18,676,948 rows). Excluded: zero-distance 632,274, zero-duration 253,500,
negative-duration 1,442, over-six-hour 6,155 and >100-mile 915 rows. Upper cap of 100 miles
is a domain judgment justified by the corruption: 563 rows exceed 10,000 miles and 299
exceed 100,000 miles. Rounding to 0.01 mph. There is no `trip_time` column for yellow, so
the duration is always the wall-clock difference; two yellow dropoffs fall in the skipped
02:00-02:59 hour on 2026-03-08 while no yellow pickups do, and no special treatment is
applied beyond the valid-trip filter (their effect is negligible).

**Plausible wrong answer.** Including every positive-duration trip (no 100-mile cap) gives
a weighted **21.42 mph, 82.5% above** the valid 11.74 mph, or an unweighted mean of
**24.19 mph, 106% above**. Keeping the 6-hour cap but not the distance cap gives 22.43 mph
(91.1% above). Even on valid trips, the unweighted per-trip mean is 11.02 mph, 6.1% below
the aggregate travel speed; the question asks for the aggregate.

**First rows.**

| valid_trips | total_miles | total_hours | weighted_speed_mph | mean_trip_speed_mph |
|---:|---:|---:|---:|---:|
| 18676948 | 65661868 | 5591817.7 | 11.74 | 11.02 |

**Second way.** `hand/q19_b.sql` computes sums and mean in a CTE and divides in the outer
select; result EQUAL.

#### q20. In the months where all three services are present, what was Uber/Lyft's share of all TLC trips, by month and combined?

**Who asks / why.** Executive/strategy analyst tracking the taxi-versus-for-hire mix. The
FHVHV file lacks November 2025 and February 2026. Pooling all rows over five months answers
a different, biased question; the comparable view is the three complete months.

**Definition and source.** Monthly trip counts from yellow/green/FHVHV pickups in the slice;
a month is complete when all three services have at least one row. Share = FHVHV trips /
total trips. Source: the TLC trip tables and the slice description (FHVHV only Dec, Jan,
Mar; dictionary not looked up).

**Choices.** Pickups filtered to the respective slices. Yellow/green have five months
(Nov, Dec, Jan, Feb, Mar); FHVHV has three (Dec, Jan, Mar). Only months with all three
services are reported (Dec 2025, Jan 2026, Mar 2026), plus a combined row over those three
months (77,222,203 total trips, 65,107,169 FHVHV). November and February are not shown as
0% or 100% yellow; that would be wrong. Rounding to 0.01%.

**Plausible wrong answer.** Pooling all rows across the five-month yellow/green slice and
the three-month FHVHV slice gives 65,107,169 / 84,887,788 = **76.70% FHVHV**, **7.61 points
below** the complete-month combined share of 84.31% (9.0% relative low), because the
two missing FHVHV months add 7.6 million yellow/green trips to the denominator with zero
FHVHV trips. Dividing FHVHV's 65.1M trips by five months instead of three gives 13.02M per
month versus 21.70M (-40.0%). Monthly shares: Dec 83.55%, Jan 84.76%, Mar 84.66%.

**First rows.**

| month | total_trips | fhvhv_trips | fhvhv_share_pct |
|---|---:|---:|---:|
| 2025-12 | 26461668 | 22108438 | 83.55 |
| 2026-01 | 24705539 | 20940373 | 84.76 |
| 2026-03 | 26054996 | 22058358 | 84.66 |
| three complete months | 77222203 | 65107169 | 84.31 |

**Second way.** `hand/q20_b.sql` builds monthly counts per table and `FULL OUTER JOIN`s
them on month before filtering complete months; result EQUAL.

---

## Sceptic's read of the answers

- Shares are all in [0, 100]% and sum to 100% where a distribution is reported (payment
  types sum to 99.99/100.00 due to rounding; shares in q05 are 26.92 + 62.53 + 8.77 + 0.42
  + 1.35 = 99.99 from rounding).
- Combined rows equal or reconcile with separately counted totals: q16 all-row net fee
  $12,935,305.50 = $2,269,620 + $2,947.50 + $10,662,738; paying trips 10,171,632 =
  3,059,210 + 3,932 + 7,108,490. q20 combined 77,222,203 = 26,461,668 + 24,705,539 +
  26,054,996; FHVHV 65,107,169 = 22,108,438 + 20,940,373 + 22,058,358.
- q02 valid-trip count 18,676,948 is less than the 19,563,628 slice rows because of the
  zero-distance, zero/negative/over-six-hour and >100-mile exclusions (with overlap);
  q19 uses the identical valid set and reconciles total miles 65,661,868 (= 3.516 x
  18,676,948 to rounding).
- q10 gross rider charges exceed driver pay by a plausible margin (61% driver share); the
  reconstructed gross is the sum of its itemised components by definition, and the separate
  totals match to cents.
- q18 crossing trips 9,205, 3,661.9 h actual vs 12,866.9 h wall clock, difference 9,205.0 h,
  exactly one hour per trip to rounding; the 85 skipped-hour pickups are plausible dirt
  only.
- q16 Dec yellow net CBD fee = 0.75 x (3,059,210 - 33,050) = 2,269,620 exactly; green
  0.75 x (3,932 - 2) = 2,947.50; FHVHV has 7,108,490 positive-fee trips with mostly 1.50
  values and a few 3.00/4.50 multiples, totalling 10,662,738.00, so the per-trip average
  rounds to 1.50.
- q20 monthly FHVHV shares 83.55-84.76% are stable, which is plausible for New York City
  in Dec/Jan/Mar.

## What is not covered

No question uses weather, calendar holidays, rider/driver identifiers, coordinates or
vehicle attributes because those fields are not in the data. There is no attempt to
estimate cash tips, split trip fares between drivers and owners for yellow/green taxis,
or measure deadhead/repositioning time: none of those can be identified from these records.
