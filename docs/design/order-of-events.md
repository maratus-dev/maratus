# Design: the order of events

The rules are in SEMANTICS.md, section 1 (the previous row, `ties`) and section 10 (a fact of changes); the
keys in docs/reference.md (`facts`).

## The gap

A public log of support tickets orders its events by a version counter, then the time to the minute, then the state: 17 of its
20 questions read the event before or after another. `previous`, `next` and `change_by` had the date and ONE column `time`;
rows of one moment were in no order, and a fact of changes chose among them by the value (`max`), which for a text is the
alphabet. A first or last value had a list of columns (`ties`) already.

Two more from the same fields: "the third time this user saw the campaign" had no words (a view with `row_number` stood under the
model of ads), and the previous value could be read by a measure only, so tickets by from group and to group needed a view too.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| DAX, `OFFSET`, `ROWNUMBER`, `ORDERBY` | a list of columns, each ASC or DESC, within `PARTITIONBY`; when they do not tell rows apart, the function adds columns of the table until they do, or fails | the list; rows it leaves equal are counted by `check`, not ordered silently |
| Malloy, `calculate` with `order_by`; Snowflake, SQL's `ORDER BY a, b DESC` | a list per query | the list once, on the fact |
| MetricFlow, Cube | nothing built in: `LAG` in a table written by hand | - |
| Amplitude, "historical count" | the n-th time a user did the event; applied after the other filters or before them, two settings | before them, one meaning |
| DAX, a calculated column with `OFFSET` or `ROWNUMBER`; Snowflake, a window in a view | the value is a column of the row, usable as an axis and a filter | the same: a value of the row, whoever reads it |

## Decisions

1. **One place, one spelling.** `ties` on the fact, written as `ties` of a first or last value is: SQL or a list, each maybe
   `desc`. It is a property of the log, not of one reader, so every order of the fact's rows reads it after `date` and `time`:
   previous, next, `until_next`, first and last values, a fact of changes over it, a table of groups without an `order`.
2. **It is an order in time.** The rows of the moment happened in this order; so `take: last` and a fact of changes take the LAST
   of them. `ties` of a dimension keeps its older meaning, "the first of which is taken", for `last` too: it is written for one
   value. When a dimension has its own, the fact's are not read.
3. **A fact of changes keeps one row per moment.** A ticket that goes to a group and back within a minute shows no change there: the
   derived table is a state, and a state between two rows of one moment holds for no time. The steps themselves are the rows of the
   log, with their previous values.
4. **An empty value comes last**, as in `ties` of a value, written as a key of its own (a CASE), so that no database's place for
   NULLs decides.

5. **`row_number` names a key of its own**, a column or several, as DAX's `PARTITIONBY`: exposures are counted per user and campaign
   on a fact whose previous rows go along the user. The n-th row of one kind is a key with the kind in it (`[user_id, event_type]`).
6. **Undated rows have no number and shift none**: where NULL dates sort differs by database, so whether a row is dated is the first key.
7. **A dimension that reads such a value is a dimension of the fact**, not of the table: another fact on the table, or one that joins
   it, has no neighbours of its rows, so it has no link to the dimension and says so. The model writes `table: log` as for a column;
   it is loaded as `facts: {log: ...}`, the construct that was there, with `bins` too.
8. **The number and the previous value are read before the request's filters** (SEMANTICS says why for the previous row): a filter
   that moved them would make the third exposure the first.
9. **The last known value is a word on the value** (`skip_empty: true`), as SQL's IGNORE NULLS is, not another construct: one fact may
   read the group of the row before, empty or not, and the last known weight. Never the default: "no group" before a group is a step of a ticket.
   It is written as two windows (count the values so far, then the one value of each run) and the row beside: IGNORE NULLS has a different
   place in the text on each database, and PostgreSQL before 19 has none.

10. **The nearest row that fits a condition**, and the number of a row among those that fit: nearest-row.md.

## Not built

- A default order for rows nothing tells apart (DAX's added columns): `check` counts them.
- `ties` on a fact of changes: it has one row per key and moment.
