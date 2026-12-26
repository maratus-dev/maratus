# Times on clocks of their own (`zone` of a table)

A flight leaves at 23:10 in Los Angeles and lands at 07:25 in New York. By the two clocks it took 8 h 15 min; it took 5 h 15 min, and 4 h 15 min in the night of 7 March 2026, when the
clocks went forward before it landed. "Zones three hours apart" is right for most of the year and an hour off in the nights the clocks change. The zone stands in the airports' table. The same: a chain's
shops ("today in each shop's own day"), a game's players, deliveries between regions.

## What others do

| Tool | A zone per row |
|---|---|
| Snowflake | `CONVERT_TIMEZONE(source_tz, target_tz, ts)`, each a string expression, so a column too |
| PostgreSQL, DuckDB | `ts AT TIME ZONE zone`, any expression; Trino `at_timezone(ts, zone)`; Oracle `FROM_TZ`, `AT TIME ZONE (expr)` |
| ClickHouse | the zone belongs to the column's type: `toString(ts, zone)` takes one per row, and its text is read back in UTC (its own knowledge base) |
| SQL Server | `AT TIME ZONE` any expression, by the names of Windows |
| LookML | one zone a query; `convert_tz: no` leaves a field alone, and the conversion is SQL in the field. Cube, Malloy: one zone a query |
| dbt, MetricFlow | `convert_timezone` upstream: the day is a column by then |

So in every layer the local day is made by hand in SQL, and the time between two local times too.

## What could be said before

`date_diff('minute', timezone({origin_zone}, dep_at), timezone({dest_zone}, arr_at))` in a measure, on DuckDB and PostgreSQL. Not: a fact dated by an instant whose zone a joined table
holds; the order of rows in different zones; any of it on the other databases; and `timezone(zone, x)` of a `zoned` column was hours off without a word (repaired with this).

## Decisions

1. **On the table's column**, as `zoned` and `missing` are, not on a fact's `date`: the clock is a property of the column. A fact read by its landing (`dates`), a dimension (`hour(arr_at)`)
   and a measure read it the same way, and a second column in another zone needs no second fact.
2. **`zoned` says what is held, `zone` whose clock it is.** In both, an instant; in `zone` alone, the wall clock of the place, as airlines publish it.
3. **The day is each row's own**, for `period`, `as_of` and every key: one rule. The other choice, cutting `as_of` at one instant for all, would count a Tokyo shop's 9 March in a report as of
   the 8th, or cut the evening of the 8th in Los Angeles. What it costs is said in a note: such a day is over everywhere only 12 hours after it is in UTC.
4. **A request's `timezone` does not move it.** It asks whose clock the instants without a place are read by.
5. **Two moments in one expression are instants**, of `zoned` alone too (for a day the latter kept the difference of the clocks). `date_diff('minute', dep_at, arr_at)` between two clocks has one sane
   meaning; by the clocks it is a number that looks right. Days are left to the clocks: "lands the next day" is asked of the two places. The author's SQL is changed only where both sides are
   moments by their form (`model/moments.py`); another form keeps the clocks and is named (`BY_CLOCKS`), as what it means cannot be told: `a - date_trunc('day', b)` may be meant as the time by the clock.
   The reference does not share this reading: it runs the model's own text in DuckDB over `timestamptz` values, in a session of the row's zone (tests/reference/instants.py).
6. **Columns the engine adds** (`row_zones_sql.py`), as it adds a session: the zone, the wall clock, the moment in UTC. The join to the zone is inside the table as every reader sees it, so the watermark,
   the profile, the contracts and `known_as_of` need no join of their own. The period is cut on the bare column of instants too, 14 hours before the first day and 12 after the last in UTC (the
   widest clocks), so an index or a zone map still serves.
7. **A repeated time is the later, a skipped one read with the offset before**, as section 15 has it for one zone. ClickHouse is written to that rule here, from conversions of instants.
8. **SQL Server** looks the Windows name up in the statement, for each row; a zone without one is left as it is, and the server refuses it by its name. No other database refuses.

9. **The row in force at a moment** (a plan, a price, a rate; 24 Dec 2026) is found between instants where the rows of the state start or end at one: their starts, their ends and the reader's time are
   compared in UTC, and the days a state is read on are still days of the clock. A state between clocks without a zone has the statement it had: 5,042 statements of 31 models of the repository did not
   change by a byte.  Between instants it is no slower: 20 million events against 2 million prices of 100 thousand products (DuckDB, 2 threads, best of four
   runs, other work beside), 35.1 s by the clocks and 31.7 s in UTC, 33.8 and 25.5 s with `before`: a time is converted once either way, and to UTC that costs less than to Berlin.

## Not built

- A life that starts in a zone of its own (`zone` on the entity's table), rows that hold from a moment of one zone to one of another (`from`, `to`), changes of a fact on such a clock.
- A `date` or `time` written as SQL over a column on a clock of its own is a clock on the wall: `BY_CLOCKS` says so.
- A column on a clock of its own through a table of groups: its instants are lost, and named (`BY_CLOCKS`).
- An experiment over a fact whose `time` is the wall clock of a place: refused, as its exposures are on another clock; a column of instants serves.
- Only DuckDB has run it; the others are compiled and read.
