# Design: sessions by a pause

The rules are in SEMANTICS.md, section 1; the keys in docs/reference.md (`fact sessions`). From the fields: a model of a
game's events could not make play sessions of them, and every web log without a session id is in that place.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| Mixpanel | sessions computed when a report is run: a timeout (30 minutes unless changed), or a start and an end event, or a property; every session also ends at midnight | computed in the statement, from the rows; the midnight only when asked |
| Amplitude | session ids of its SDKs (30 minutes on the web, 5 on a phone); a definition of one's own per project | a definition in the model, one place for every request |
| Cube | a recipe: a cube with its own SQL, `LAG` and a pause of more than 30 minutes | exactly the pause stays one session |
| LookML, MetricFlow, DAX, Malloy | nothing of their own: SQL upstream | - |

## Decisions

1. **A column of the fact's table, not another fact.** The key of the session stands beside the row's own columns, so every reader of a column takes it:
   a distinct count, a dimension, a join, a funnel `per` it. What a session has (its start, its landing page, its length) is a table of groups by it
   (docs/design/tables-of-groups.md); no second language for that.
2. **Made of all the rows of the fact**, before the request's period and filters: a period that starts within a session does not start another, and the
   landing page of a filtered request is the page the session began with. Mixpanel makes them of the events it holds in the same way.
3. **`as_of` needs no rule.** Whether a row starts a session is told by the rows before it, so a later row changes no key already given.
4. **Exactly the pause is one session**: "after 30 minutes of inactivity" is more than 30. The difference is of the times themselves, not of whole
   minutes: `date_diff('minute')` counts the minutes crossed, and calls 10:00:59 and 10:31:01 31 minutes apart.
5. **No cut at midnight** unless `cut: day`. Mixpanel's cut serves its daily reports; here a visit over midnight counts on both days by its rows and
   once by its start, and both numbers can be asked for.
6. **No default pause.** The tools differ (30, 5), and the number is a decision about the product: the model says it.
7. **The key is the user's value, `#`, and the number of the session** (`a#3`): one column, as a join and a distinct count need, that tells the
   sessions of two users apart; the user's third session is read in it. Rows loaded late may number the later ones anew, as they would join two in one.
8. **Rows of one moment** are in one session whatever their order: the running count is over the frame RANGE. By ROWS two windows may order them
   differently, and one of them would land in the session before.
9. **A row without its `time`** is at the midnight of its day, the rule of every window that counts hours (SEMANTICS 4 and 5).
10. **A day without a time makes a session a day**. Over a DATE column every row of a day is at one moment, so a pause of 30 minutes parts no two of
   them. It is not refused when the model is loaded, which does not know the types; the answer that reads the sessions says so (`COLUMN_TYPE`, by the data profile). Of a union each part has a type of its own: the rows
   of a part of days stand at midnight among the times of the others, in sessions of their own, and the note names the part.

## Episodes: sessions of intervals

A stay with a transfer, a subscription renewed within 30 days, outages a minute apart: the clinic's readmissions needed the merged stays as rows, and
`merge_overlaps` gives only their time.

| who | what it has | what we took |
|---|---|---|
| SQL, "packing intervals" (Itzik Ben-Gan), gaps and islands | a running maximum of the ends, a flag where a row starts after it, a running sum of the flags | the same three windows |
| BigQuery `RANGE_SESSIONIZE(table, range column, partition, MEETS or OVERLAPS)` | a column of the session's range beside the rows; ranges that meet are one unless told otherwise | a column beside the rows; touching is one |
| PostgreSQL `range_agg`, ClickHouse `intervalLengthSum` | the union of ranges, or its length, without the rows | `merge_overlaps` has that |
| CMS and HEDIS readmission rules | a stay that ends and another that starts the same or the next day are one | `pause: 1 day` over days |
| DAX, MetricFlow, Cube, LookML, Malloy | nothing of their own: a calculated column or SQL upstream | - |

11. **The pause is from the latest end so far**, not from the end of the row before: an examination of two days inside a stay of ten would end the stay for the row after it.
12. **The word is `sessions` still**: what differs is where a row ends. A second word would have the same keys (`pause`, `per`, `where`) and the same table of groups.
13. **`pause: 0 days` is written, not assumed**: the reader of a model sees that touching rows are one. A `last_day` touches the day after it, a `to` its own day; the calendar's reading of
    "the next day" with a `to` is `1 day`.
14. **Whole seconds**, as a duration, on one clock for a `from` of days and a `to` of moments. An open row reaches farther than any date: one window instead of two, whose rows of one start a database might order each its own way.
15. **`as_of` still needs no rule** for the key: a row known starts by `as_of`, and an end after it is after that start. It needs one for the end: `{agg: end}` of a group is empty while a row of it holds on the request's day,
    whatever end the table has by now. `max(ended)` is the wrong answer everybody writes: it skips the empty end of the row still open. So it is refused, and so is `last`, wrong when one row lies inside another.
16. **`where`** (also for sessions of moments): a visit to the doctor between two stays joins or parts nothing. The groups' own `where` cannot say it: the sessions are made by then.
17. **Refused**: `latest_end` (it may read other tables, which a table's own columns cannot; the model writes the earlier of the two into `to`), `until_next` and `changes` (a row holds until the next: nothing parts them), `cut`.

## Not built

- A session that starts or ends with a named event (Mixpanel).
- An episode of several facts (a stay and the rehabilitation after it): a union first.
- Stored samples of a fact with sessions; sessions on a table of groups or on the entity's table (a row per key).
- Speed: DuckDB leaves the windows out of a statement that reads no session, and otherwise orders all the rows of the fact (10 million rows: 1.8 s; 3 million intervals of 50 thousand
  keys: 1.7 s for the episodes by month, 0.2 s for the rows held, beside other work). The other databases were not measured.
