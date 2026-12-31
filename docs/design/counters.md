# Counters

A counter holds a running total (an energy meter, an odometer, bytes sent) and is read now and then. The question is never its sum but how much it grew, and the
readings have gaps and falls. In the wind farm's data the export counter is empty in 6,721 to 12,446 rows a turbine and year; the difference with the row
just before lost 71,821 kWh of 29.3 million there, without a word, and last minus first loses what grew between the last reading of one period and the first of the next.

## Prior art

| Tool | A reading that is missing | A reading below the one before |
|---|---|---|
| Prometheus `increase`; ClickHouse `timeSeriesIncreaseToGrid` | not a sample; the growth is extrapolated to the ends of the range | a restart from 0: the new value is added |
| ClickHouse `deltaSum` | left out | the fall is dropped; what grew from 0 to the new reading is lost |
| ClickHouse `nonNegativeDerivative` | - | 0 |
| DAX | `LASTNONBLANKVALUE` for a level; the growth is a formula of two levels | nothing: a negative growth |
| MetricFlow (`non_additive_dimension`), Snowflake (`NON ADDITIVE BY`), Cube, LookML, Malloy | not said | not said |

## Decisions

1. **A value of the row, not an aggregate.** `counters` stands beside `previous` on the fact and gives each row its growth, which measures add up with `agg: sum`.
   So trims, windows, shifts, cohorts, totals and nested measures need no rule of their own, and the sum over days, keys and periods agrees with itself.
2. **The last reading known, whenever it was** (DAX's nonblank), not the row before. Growth over a gap goes to the row where the counter is seen again: nothing says how
   it lies within the gap, and an even spread would be an invention.
3. **`reset` has no default.** The systems disagree, each silently: the same fall adds the new reading in Prometheus and nothing in `deltaSum`. Only the owner of the
   meters knows.
4. **`refuse` empties, it does not raise.** A statement cannot raise alike on seven databases, and a plan may read rows the answer does not count. It is a guard over a count
   of falls, so it holds in the SQL itself, in a compiled statement too, and per value: the other meters keep their numbers. A nested measure, a trim, a cap
   and a dimension from a measure ask the guard in each group (since 23 Dec 2026; before, they were refused): a meter with a wrong reading has no value to rank.
5. **The count of falls is a measure** (`energy_falls`), so that the note can say how many and a request can show where.
6. **No extrapolation** (Prometheus's): the growth is between readings that exist.
7. **SQL**: `max(x) OVER (... ROWS BETWEEN 1 PRECEDING AND 1 PRECEDING)` with "has a reading" in the partition, so a row without one stands among its like. `IGNORE NULLS` is written in four
   ways or not at all on the seven databases. A counter only grows, so two readings of one moment stand by their value. (`skip_empty` of `previous`,
   order-of-events.md, answers a wider question, the last known value on a row that has none itself, and needs two windows more.)

## A level: the last value known

`read: closing` and `opening` on a fact with rows on a date. The words are those of a fact of intervals, since the question is the same ("what holds at the end of the month"), and the measure
is loaded as one of a fact of `changes` over the readings that have a value (model/levels.py), which a model had to write by hand. No second path in the
builder: windows, cohorts, dimensions of the entity, `at`, totals follow from the rules of states.

- **A level is carried into a month without a reading.** DAX's `LASTNONBLANKVALUE` over the days of the month is empty there; its patterns for stock and balances carry the last value by taking every day
  up to the last. Carried, the closing of one month is the opening of the next, and closing − opening is the growth. A `watermark` says from when on nothing is known.
- **`where` picks readings**, before the last is taken: the last reading of site b, not "the last reading, if it was of site b".
- **`average` and `each_day` are not taken.** They count a row on every day it touches, so on the day of a reading the old level and the new one are both added: 152.7 for a mean of the
  daily closings of 111.8 in the hand example. The mean level is a nested measure, `{agg: avg, of: closing, per: day}`. `touching`, `started` and `ended` are not either: a reading neither
  starts nor ends anything. A fact of `changes` written out has them all.

## Not built

- A spread of a gap's growth over its days. The answer says instead (`COUNTER_GAP`) how much of it grew over a gap that began before the period, and how many counters were last read before
  its last day: two windows more in the sort the growth takes already, read by the statement's count of falls.
- A counter that wraps at a maximum (99999 to 0): `restart` loses what was left up to it.
- A tolerance for noise in a floating reading: round it in `of`.
