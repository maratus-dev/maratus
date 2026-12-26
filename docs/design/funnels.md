# Design: exclusions, strict and any order, time to convert, windowFunnel

On top of the funnels (SEMANTICS.md, section 4; keys in docs/reference.md: `order`,
`exclude`, `times`). What others do was read in their documentation (Mixpanel, Amplitude, ClickHouse,
dbt; PostHog's copy has no funnel pages).

## How others do it

| tool | what it has | what we took |
|---|---|---|
| Mixpanel, "exclusion steps" | an event excluded between two steps or between all of them; "a user will qualify for each step until they track the exclusion step", re-entering later with another start | an exclusion between two steps (the first and the last when not said); the key stops at the step before; its other starts may do better |
| Amplitude, "exclude users who did" | between all steps or two specific ones; "as long as at least one of their conversions satisfies the exclusion constraint, they count as converted"; an excluded event in the same second as a step does not exclude | the same; a row at the same time as either step is not between them |
| Amplitude, "this order / exact order / any order" | exact: no other event between the steps; any: all steps, the first event in the date range to enter | `order: ordered` (the default), `strict`, `any` |
| Mixpanel, "specific order / any order", anchors | any order, with steps that can be anchored to a position | any order with the first step anchored: the start is still a row of the first step |
| ClickHouse `windowFunnel(window, 'strict_order')` | another event between the steps stops the search; also `strict_deduplication`, `strict_increase`, `allow_reentry` | the meaning of strict order (no other row between); not its modes (they act on the whole key, not per start) |
| Mixpanel and Amplitude, "time to convert" | the median, the average, percentiles, min, max of the time from a step to a later one, one conversion per user | `times`: name → `{agg, from, to, unit}`, each a measure; the key's best start, as for the counts |
| MetricFlow conversion metrics | a base and a conversion event within a window, `constant_properties` | (taken before: `hold`) |

## Decisions

1. The path stays the greedy one of the ordered funnel (Mixpanel: "for every subsequent step, we pick the first
   instance"); an exclusion or a strict order only cuts how far it goes. A non-greedy path could avoid an excluded row
   in a few cases (a second cart after the excluded view); Mixpanel counts the first instance too, and the greedy path
   keeps one pass of window functions.
2. An exclusion's row is strictly between the two steps' times; at the same time as either it is not (Amplitude).
3. With `hold`, excluded rows (and in a strict order, every row) are those with the start's value, as the steps.
4. Any order anchors the first step: the start, its date and its window are those of the ordered funnel, so `period`
   and `as_of` mean the same in every order. A step's row is the earliest at or after the start. An exclusion stands
   between the start and each step; `between` is refused there.
5. A time to convert is a measure of the funnel, not a request option: the aggregate and the unit are written in the
   model, as every other measure's. The median is the default (Amplitude's). The key's time is on the path of its best
   start (the one that went furthest, the earliest); when starts tie as the best (the same second, other held values),
   the shortest. In any order the time to step b is to the latest of the steps up to b.

## The SQL

The portable SQL keeps its shape: the rows of the steps with, for each row, the time of the next row of each step at
or after it (a window function), then lookups by time from a start to the steps after it. An exclusion adds counts
in the same pass: per row, the excluded rows up to its time and before it (two window counts, the second minus the
rows at the same time); per next step, the count before that step's row (the least over the step's rows at or after,
as the count only grows). A gap between steps a and b is clear when the count before b's row is no more than the count
up to a's. These ride along the existing lookups: no new join. A strict order is an exclusion of every row between
each step and the next, so its rows are all the key's rows, not only the steps'. Any order reads each step's time
straight from the start's row (no lookups). A funnel without these keeps its SQL to the character.

## windowFunnel on ClickHouse

Measured before building: `bench/rees46/funnel_window.py` answers three funnels of January
(REES46, as of 30 April 2020, no breakdown) three ways: the portable SQL (window functions and lookups by time), the
engine's SQL with this change, and `windowFunnel` written by hand; five runs each in turns, other tests and
queries running on the same machine (times are noisy, rows read and peak memory are not):

| funnel | portable SQL | engine with `windowFunnel` | `windowFunnel` by hand |
|---|---|---|---|
| users | best 18.7 s (median 21.6), 246.7M rows, 7.1 GiB | best 2.6 s (3.6), 101.9M rows, 1.6 GiB | best 1.4 s (1.7), 101.9M rows, 1.0 GiB |
| sessions (`per: visit`, 2 hours) | best 104.8 s (141.5), 213.1M rows, 6.5 GiB | best 5.8 s (6.8), 111.3M rows, 3.8 GiB | best 2.4 s (2.8), 87.9M rows, 2.8 GiB |
| the same product (`hold`) | best 38.3 s (41.7), 213.1M rows, 7.2 GiB | best 2.7 s (2.9), 101.8M rows, 1.8 GiB | best 1.8 s (1.8), 101.9M rows, 1.5 GiB |

The answers were equal in all three ways (users: 4 383 932 started, 732 874 carted, 355 895 bought). A first run,
before building, gave the portable SQL best 9.7 s and `windowFunnel` 1.0 s for the users. ClickHouse plans a CTE again
for each reference, so the window functions' CTE was read twice; `windowFunnel` reads the rows once and keeps a small
state per key. The engine's statement is slower than the hand-written one by the conversion of each time to
microseconds and the CTE of the fact's rows around it.

So ClickHouse's dialect has `window_funnel` and `funnel_level`, and a funnel uses them when no key of the answer comes
from the start row: no breakdown, or dimensions of the entity it is counted per (its country), which are the same on
all its rows. Not for a strict or any order, exclusions or times (they need the start's path), nor for a key from the
start row (the month of the start, the channel of its event). With `hold`, `windowFunnel` per key and held value, then
the best per key. Times are passed in microseconds (`toUnixTimestamp64Micro`), so a step a fraction of a second after
another is still after it.

Left: the portable SQL on ClickHouse needs a lot of memory on REES46 (the lookups join every row's time); the control
`funnel_straight_january` (an exclusion and times) ran out of the server's memory there while another large query ran
(alone it answered in 68 s, equal to the query by hand).
The lookup of step k could read only the rows of step k - 1 (the time it looks up is always one of theirs): an open item.
