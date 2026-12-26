# Logistics (US airlines, on-time performance 2023-2024): twenty questions and their right answers

Data: BTS "Marketing Carrier On-Time Performance", one row per scheduled flight segment, 14,825,707 rows.
Answers: `hand/qNN.sql`, run with `hand.py DATA_DIR [qNN ...]`. Second ways of counting: `hand/qNN_b.py DATA_DIR` (q05, q11, q15-q20; all
equal the SQL). The wrong answers quoted below: `wrong.py DATA_DIR`.

## Definitions used

| term | definition | source |
|---|---|---|
| on time | arrives (departs) less than 15 minutes after the CRS schedule; cancelled and diverted flights count as not on time | BTS table notes, https://www.bts.gov/content/flight-operations-arriving-time-largest-us-air-carriersa ; DOT Air Travel Consumer Report, https://www.transportation.gov/sites/dot.gov/files/2025-02/January%202025%20ATCR.pdf |
| completion factor | share of scheduled flights not cancelled | Cirium's usage, https://airlinegeeks.com/?p=68116 (secondary) |
| D0 | share of departed flights leaving at or before schedule | same (secondary) |
| cancellation causes, delay causes | A carrier, B (extreme) weather, C National Air System, D security; delay minutes split over five causes, the fifth late-arriving aircraft, only for arrivals 15+ late | BTS, https://www.bts.gov/topics/airlines-and-airports/understanding-reporting-causes-flight-delays-and-cancellations |
| chronically delayed flight | domestic flight operated 10+ times in a month, more than 30 minutes late (cancellations included) more than 50% of the time; over 4 months running is an unfair practice | 14 CFR 399.81(c), https://www.customsmobile.com/regulations/title14_chapterII_part399_subpartG_section399.81 |
| significant delay for a refund (domestic) | 3 hours or more at arrival | DOT final rule on refunds, 2024, https://www.transportation.gov/sites/dot.gov/files/2024-04/Final%20Rule%20Refunds%20and%20Other%20Consumer%20Protections%20%282105-AF04%29.pdf (not read beyond the search) |
| block time, taxi-out, turnaround, utilisation | gate to gate; gate to wheels-off; ground time between two legs of one aircraft; block hours per aircraft per day | general airline operations usage, from memory, not looked up |
| unimpeded taxi time | FAA estimates taxi time without queues; here simplified to the airport's 10th percentile | from memory, not looked up |

## Choices that apply everywhere

- `FlightDate` is the scheduled local departure date. Times are local "hhmm" text of two different airports; durations come from `ActualElapsedTime`,
  `CRSElapsedTime`, `DepDelay`, `ArrDelay`, never from subtracting the two clocks. Where an arrival instant is needed it is scheduled departure +
  scheduled elapsed + the zone difference implied by the schedule, then + `ArrDelay`. "2400" is the end of the day.
- Carrier: "network" is `Marketing_Airline_Network` (who sold it), "operating carrier" is `Operating_Airline` (who flew it).
- A diverted flight has no `ArrDelay`; it is never "on time". `ArrDelay` is signed, `ArrDelayMinutes` floors early arrivals at 0.
- Flights without a tail number (44,169) are left out of aircraft-chain questions. The data cover scheduled operations only (no ferry flights), no passengers.
- Legs of one tail on one date are ordered by scheduled local departure, then origin, destination, flight number (about 1,500 rows share tail, date and
  time; without the last keys two ways of counting differed by a few rows).

## Every day

### q01. How did each network do yesterday: scheduled, cancelled, diverted, completion factor, on-time, D0?

- Asks: Operations control duty manager, morning call: where to put the day's attention.
- Definition: Completion factor, on-time, D0 as above.
- Choices: "Yesterday" is 2024-07-16. On-time over all scheduled; D0 over departed flights with a departure delay.
- Plausible wrong answer: On-time averaged over flights that have an arrival (`avg(1-ArrDel15)`) drops cancellations: AA 63.3% instead of 60.7% (+2.6 points), F9 61.9% instead of 59.9%.
- First rows:

```
network | scheduled | cancelled | diverted | completion_factor | ontime_arrival_rate | d0_rate
AA | 5532 | 203 | 28 | 0.9633 | 0.6067 | 0.5237
AS | 1245 | 10 | 1 | 0.992 | 0.7719 | 0.6032
B6 | 641 | 9 | 4 | 0.986 | 0.6287 | 0.5411
```

### q02. Which airports hurt yesterday: departures cancelled or 15+ late?

- Asks: Network operations and station managers: where to send staff and spare crews.
- Definition: Departure side of the flight: group by origin; DepDel15.
- Choices: Airports with 100+ scheduled departures, so small ones do not top the list.
- Plausible wrong answer: Grouping by destination (and arrival delay) puts SAT first at 63%; the right first is STL, 76% disrupted (by destination STL shows 49%).
- First rows:

```
origin | scheduled_departures | cancelled | departed_late15 | disrupted_rate
STL | 205 | 5 | 151 | 0.761
CLT | 721 | 63 | 314 | 0.5229
BWI | 295 | 5 | 147 | 0.5153
```

### q03. This week's cancellations by operating carrier and cause.

- Asks: Operations and customer-care leads; finance: carrier-caused cancellations carry hotel and meal costs, weather ones do not.
- Definition: BTS cancellation codes.
- Choices: Week 2024-07-15..21 (Mon-Sun). Operating carrier: whoever cancelled it flew the schedule.
- Plausible wrong answer: By network instead: DL 5,268 cancellations (4,840 carrier cause) instead of DL's own 4,193 (4,167), AA 1,754 instead of 1,181, and 9E's 905 (23% of its flights) disappear.
- First rows:

```
operating_carrier | scheduled | cancelled | carrier_cause | weather | national_air_system | security | cancel_rate
DL | 21358 | 4193 | 4167 | 26 | 0 | 0 | 0.1963
UA | 14905 | 1485 | 1361 | 105 | 19 | 0 | 0.0996
AA | 20217 | 1181 | 594 | 587 | 0 | 0 | 0.0584
```

### q04. Who are we on the hook for after yesterday: cancelled, diverted, arrived 3+ hours late, or landed after midnight?

- Asks: Customer relations and finance: refunds, hotel and meal vouchers.
- Definition: 3-hour significant delay (refund rule). After midnight: scheduled before local midnight of the flight date, actually at or after it, destination clock.
- Choices: Day 2024-07-16. Arrival delay, not departure delay. Red-eyes scheduled to land next day are not "after midnight".
- Plausible wrong answer: "Arrival clock earlier than departure clock" as the midnight test counts 1,349 flights instead of 822 (+64%). Departure delay 3h+ gives 562 instead of 572.
- First rows:

```
network | cancelled | diverted | arrived_3h_late | arrived_after_midnight
AA | 203 | 28 | 249 | 299
AS | 10 | 1 | 4 | 47
B6 | 9 | 4 | 20 | 38
```

### q05. Did the first departures of the day leave on time at ATL, CLT, DEN, DFW, ORD?

- Asks: Station and maintenance control: a late first wave propagates all day.
- Definition: First departure of each aircraft (tail) from 04:00 local; D0.
- Choices: Day 2024-07-16; first over the whole network, then filtered to the hub; flown flights only. The 00:00-03:59 departures are ends of the previous night.
- Plausible wrong answer: First departure of each tail *at that airport* (partition by tail and origin) counts 558 "first flights" at ATL instead of 140 and D0 52.7% instead of 64.3%.
- First rows:

```
origin | first_departures | on_schedule | d0_rate | avg_delay_min
ATL | 144 | 91 | 0.6319 | 22.6
CLT | 72 | 30 | 0.4167 | 21.1
DEN | 123 | 83 | 0.6748 | 16.4
```

## Ordinary week

### q06. Rank the networks for 2024: on-time, late, cancelled, diverted.

- Asks: Executives, commercial, journalists: the public league table.
- Definition: DOT convention: cancelled and diverted are not on time.
- Choices: Full year 2024, by marketing network (regional partners included).
- Plausible wrong answer: `avg(1-ArrDel15)` gives HA 84.6% instead of 83.6%, DL 83.1% instead of 82.0%; every carrier is flattered by 0.8-1.8 points, most where it cancels most (F9 71.3% vs 69.5%).
- First rows:

```
network | scheduled | ontime_rate | late_rate | cancel_rate | divert_rate
HA | 78530 | 0.8358 | 0.1528 | 0.0105 | 0.001
DL | 1541687 | 0.8202 | 0.1667 | 0.0109 | 0.0021
UA | 1364270 | 0.7914 | 0.1882 | 0.0174 | 0.003
```

### q07. Who flies for us, and how well: each operating carrier inside each network, 2024.

- Asks: Partner (capacity purchase agreement) managers: bonus/penalty and contract renewal.
- Definition: Marketing against operating carrier.
- Choices: Share of network by scheduled flights.
- Plausible wrong answer: Grouping by operating carrier alone pools SkyWest (OO) over four networks: 744,637 flights at 79.8%, while its Delta flying is 82.2% on time and its Alaska flying 75.4%.
- First rows:

```
network | operating_carrier | scheduled | share_of_network | ontime_rate | cancel_rate
AA | AA | 984306 | 0.5151 | 0.725 | 0.0155
AA | MQ | 279830 | 0.1465 | 0.7786 | 0.0138
AA | OH | 227986 | 0.1193 | 0.7675 | 0.0164
```

### q08. Summer 2024: what causes the arrival delay minutes at the ten busiest destinations?

- Asks: Network planning and airport affairs: what is ours to fix (carrier, late aircraft) and what is the airspace's.
- Definition: Shares of reported delay *minutes* by BTS cause.
- Choices: June-August, flights 15+ late (the only ones with causes). Ten destinations by scheduled arrivals, listed by delay minutes.
- Plausible wrong answer: Counting flights that have any minutes of a cause gives NAS 45% at DFW instead of 10.8% of minutes (ORD 57% vs 21.7%), and weather 9.7% vs 5.7% (the shares of flights also add to over 100%).
- First rows:

```
dest | delay_minutes | carrier_share | extreme_weather_share | nas_share | security_share | late_aircraft_share
DFW | 2049314 | 0.3342 | 0.0568 | 0.108 | 0.0014 | 0.4995
ORD | 1910699 | 0.3158 | 0.0661 | 0.2173 | 0.0008 | 0.4001
ATL | 1686972 | 0.4286 | 0.044 | 0.1639 | 0.0011 | 0.3624
```

### q09. Month by month: completion factor and on-time, 2024 against 2023.

- Asks: Executives and finance, monthly review.
- Definition: As above.
- Choices: Both years complete, same month against same month; the change is in percentage points.
- Plausible wrong answer: Leaving cancellations out of the denominator: January 2024 75.9% instead of 72.8% (+3.1 points; the mid-January storms vanish).
- First rows:

```
month | scheduled_2023 | scheduled_2024 | completion_2023 | completion_2024 | ontime_2023 | ontime_2024 | ontime_change_points
1 | 573877 | 582425 | 0.9808 | 0.9621 | 0.7616 | 0.7282 | -3.34
2 | 536229 | 552691 | 0.9819 | 0.9941 | 0.7945 | 0.8365 | 4.2
3 | 616234 | 628786 | 0.9873 | 0.9914 | 0.7535 | 0.787 | 3.34
```

### q10. Our ten busiest routes: punctuality, average delay, cancellations.

- Asks: Network and schedule planners.
- Definition: A route is directional (origin to destination). Average late minutes floors early arrivals at 0; the signed average is shown beside it.
- Choices: 2024, all carriers together.
- Plausible wrong answer: Merging the two directions gives 23,276 flights for HNL-OGG and hides that LAX to SFO is 66.4% on time and SFO to LAX 75.3%. Signed average for JFK-LAX is -3 min, late-minutes average 13 min.
- First rows:

```
origin | dest | scheduled | ontime_rate | avg_late_minutes | avg_signed_delay | cancel_rate
OGG | HNL | 11642 | 0.8746 | 5.86 | 0.37 | 0.011
HNL | OGG | 11634 | 0.8844 | 5.22 | 0.91 | 0.0095
LAX | SFO | 11551 | 0.6638 | 20.79 | 14.91 | 0.009
```

### q11. Which flights are chronically delayed, per network, and did any stay so for more than four months?

- Asks: Schedule planning and legal: retime or drop them before it becomes a DOT violation.
- Definition: 14 CFR 399.81.
- Choices: A "flight" is network + flight number + origin + destination, month by month. A diverted flight counts as an operation but not as late (the rule names lateness and cancellations). `runs_over_4_months` counts streaks of 5+ consecutive months.
- Plausible wrong answer: Leaving cancellations out: 2,905 chronic flight-months instead of 4,707 (-38%). Testing the whole year as one period finds 6.
- First rows:

```
network | chronic_flight_months | chronic_flights | runs_over_4_months
AA | 1550 | 1238 | 1
WN | 848 | 801 | 0
UA | 642 | 538 | 0
```

### q12. Block hours flown in 2024 by operating carrier, against scheduled.

- Asks: Finance and crew planning: block hours drive crew pay, fuel and maintenance; padding costs money.
- Definition: Block time is gate to gate (elapsed time).
- Choices: Only flown, not diverted flights with both times, for both sums.
- Plausible wrong answer: `AirTime` gives 13.84 million hours instead of 17.11 million (-19%); scheduled hours including cancelled flights 18.08 million instead of 17.78 million on the flown set.
- First rows:

```
operating_carrier | flown | scheduled_block_hours | actual_block_hours | actual_minus_scheduled_min_per_flight | over_schedule_rate
WN | 1404597 | 3059538.0 | 2905334.0 | -6.59 | 0.1826
AA | 966116 | 2648452.0 | 2563546.0 | -5.27 | 0.2652
DL | 997826 | 2666114.0 | 2558746.0 | -6.46 | 0.222
```

### q13. June taxi-out at the ten busiest origins: average, 90th percentile, excess over unimpeded.

- Asks: Airport operations and fuel managers: single-engine taxi, gate holds.
- Definition: Excess = taxi-out above the airport's 10th percentile (simplified unimpeded time).
- Choices: June 2024, departed flights. Listed by average.
- Plausible wrong answer: Grouping by destination (the same column read for the wrong airport role): ORD 17.6 min instead of 24.5, ATL 16.4 vs 16.3, PHX 16.5 vs 15.7 - ORD's ground problem disappears.
- First rows:

```
origin | departures | avg_taxi_out_min | p90_taxi_out_min | unimpeded_min | excess_hours
ORD | 27215 | 24.51 | 38.0 | 14.0 | 4847.0
CLT | 21303 | 22.38 | 34.0 | 13.0 | 3394.0
SEA | 17170 | 21.34 | 31.0 | 13.0 | 2425.0
```

### q14. How does departure delay build through the day?

- Asks: Operations planning: where to put buffers and spares.
- Definition: 15+ minute departure delay by the *scheduled* local departure hour.
- Choices: 2024, departed flights; each airport's own clock.
- Plausible wrong answer: By the actual departure hour (`DepTime`): 06h 4.9% instead of 7.7%, 23h 55% instead of 24%, midnight 65% instead of 25% - late flights move into later hours.
- First rows:

```
scheduled_hour | flown | late15_departure_rate | avg_late_minutes
0 | 12147 | 0.2477 | 18.86
1 | 4007 | 0.2206 | 18.57
2 | 1514 | 0.251 | 16.61
```

### q15. Are our turnarounds long enough: scheduled and actual ground time, and how often the turn adds delay.

- Asks: Station operations and schedulers: minimum ground time by carrier.
- Definition: Turn = consecutive flown legs of a tail on one date, second departs where the first arrived, scheduled ground 0-360 min.
- Choices: July 2024. Delay added = the departure is late and later (in minutes of delay) than the inbound arrival. Overnight and diverted inbound excluded.
- Plausible wrong answer: Chaining across dates counts the overnight stop: DL's mean ground time becomes 215 min and UA's 264 min (medians 71 and 83 instead of 66 and 69).
- First rows:

```
operating_carrier | turns | median_scheduled_ground_min | median_actual_ground_min | delay_added_rate
WN | 99325 | 45.0 | 53.0 | 0.5171
DL | 60348 | 66.0 | 74.0 | 0.3245
AA | 54735 | 60.0 | 65.0 | 0.3661
```

## Hard

### q16. How much does lateness propagate along the aircraft's day?

- Asks: Integrated operations and schedule planners: which rotations need a firebreak.
- Definition: Leg of day = order of a tail's flown legs on the date; inbound late = previous leg ArrDel15.
- Choices: Q3 2024. Inbound counted only when the previous leg ended at this origin. Legs 7 and later pooled.
- Plausible wrong answer: Numbering by flight number instead of tail gives 21.7% late on "leg 1" instead of 12.9%, and 60% at leg 7 instead of 34%.
- First rows:

```
leg_of_day | departures | late15_rate | late_with_known_inbound | share_inbound_also_late
1 | 460677 | 0.129 | 0 | None
2 | 430041 | 0.1901 | 78365 | 0.4536
3 | 372866 | 0.233 | 83886 | 0.5822
```

### q17. What share of scheduled connections through Atlanta on Delta broke in July, during the July 19 outage and otherwise?

- Asks: Hub and revenue managers: minimum connect time, rebooking cost.
- Definition: Scheduled connection 40-180 min between inbound scheduled arrival and outbound scheduled departure, same day, not back to the origin; broken if either leg is cancelled or diverted, or under 30 actual minutes remain. (Thresholds are assumptions; the airline's minimum connect times are not in the data.)
- Choices: Flight pairs, not passengers. Network DL, so regional partners count. Both legs on the same flight date.
- Plausible wrong answer: "Inbound arrived 15+ late" as the miss rate says 21.5% in normal days and 45.3% in the outage; broken connections are 7.5% and 63.4%.
- First rows:

```
period | scheduled_connections | lost_leg | too_tight | broken_rate
outage 19-24 Jul | 471970 | 248531 | 50673 | 0.6339
rest of July | 1879178 | 23937 | 116558 | 0.0748
```

### q18. How much of the year's cancellations and delay sits in disruption days?

- Asks: Executives and operations: invest in recovery or in everyday punctuality.
- Definition: Disruption day = system cancel rate above 3 times the median day's rate (median 0.45%). An own convention, no standard.
- Choices: 2024, delay = sum of late arrival minutes.
- Plausible wrong answer: Reading "storm days" as days with any weather-coded cancellation takes 358 of 366 days; the weather share of all cancellations (56.8%) is not the share that happens on storm days. Right: 97 days hold 79.1% of cancellations and 40.6% of late minutes.
- First rows:

```
day_type | days | scheduled | cancelled | share_of_cancellations | weather_coded_share | share_of_late_minutes
disruption | 97 | 2016927 | 81430 | 0.7913 | 0.5827 | 0.4058
normal | 269 | 5530041 | 21478 | 0.2087 | 0.5108 | 0.5942
```

### q19. How hard do we work our aircraft: block hours per aircraft per day flown, July.

- Asks: Fleet planning and finance: utilisation is the lever on ownership cost.
- Definition: Block hours / aircraft-days with at least one flown leg.
- Choices: July 2024, flown not diverted; a flight belongs to its departure date. Aircraft days without flying are not counted (the data do not show availability).
- Plausible wrong answer: Subtracting local clocks: DL 10.38 h instead of 9.69. Per calendar day: UA 7.00 instead of 9.28 (-25%). Air time only: DL 7.97.
- First rows:

```
operating_carrier | aircraft | aircraft_days | block_hours_per_aircraft_day | legs_per_aircraft_day
AS | 235 | 6678 | 12.51 | 3.54
WN | 809 | 23857 | 11.12 | 5.29
NK | 191 | 5536 | 11.11 | 4.23
```

### q20. After the July 19 outage, how long did each network take to get back to normal, and what did it cancel meanwhile?

- Asks: Executives, regulators, insurers.
- Definition: Normal = daily cancel rate not above twice the network's median of July 1-18, floor 2%. Own convention.
- Choices: By network (what the customer bought). Count is from the 19th up to the day before the first normal day; later relapses are not counted. Networks already normal on the 19th show none.
- Plausible wrong answer: Counting Delta's own flying (operating carrier DL) on a fixed 19-24 window gives 5,782 cancellations; the network's until normal is 6,719 (+16%), partners such as 9E otherwise counted apart.
- First rows:

```
network | cancelled_until_normal | worst_day_rate | threshold | first_normal_day | days_to_normal
DL | 6719 | 0.3629 | 0.02 | 2024-07-25 | 6
UA | 1546 | 0.1891 | 0.0435 | 2024-07-23 | 4
AA | 529 | 0.0937 | 0.0325 | 2024-07-20 | 1
```
