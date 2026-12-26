# No data is not zero

A sum over no rows is 0 (SEMANTICS section 5). In a period in which a fact has no row for anybody, that 0 says that nothing happened when, as often, nothing was
loaded: four taxi services were compared by month, one had not reported November, and its share was 0 %, silently (23 Dec 2026).

What others do. DAX gives BLANK for a sum over no rows, in a gap and in a quiet group alike; PostgreSQL a NULL sum and a count of 0; MetricFlow no value unless
`fill_nulls_with: 0`; Cube fills missing dates with 0. No tool found (DAX, MetricFlow, Cube, LookML, Tableau, Rill, Malloy, Snowflake) tells a period that was not loaded from a
0 inside the data; Rill's `watermark` and dbt's `freshness` tell it at the end of the data only, as the engine's `watermark` and `DATA_ENDS` do.

Decided:

- **Said always, changed only where the model says so.** The answer names the periods without a row (`DATA_GAP`); the numbers change only for a fact with `gaps: empty`. The
  data cannot tell a closed shop from a lost file; the author of the model can.
- **The fact's gap, not a group's.** A country without orders in a month of other countries' orders has a true 0. So the periods are looked for in the whole table, before any
  filter: one more read of the fact's date, in the same statement, and only for a fact with `gaps: empty`.
- **The note costs an answer nothing.** The days a fact has rows on are read once into the data profile (one GROUP BY of its date), and the note is made from them: an answer
  over 411 million rows is not to scan them again for a note. No profile, no note.
- **A whole period.** A quarter without its February has the sum of two months: a value, and a note. Emptying it would hide two months of data.
- **Not a window's, nor a life's.** A window over dates and a life window count other days than their row's; they stay as they are, with the note.
- **By day a small gap is no news.** A shop closed on Sundays has 52 days without orders. By day or week a gap shorter than a week is said only of a fact with rows on nine
  days of ten; the value of a fact with `gaps: empty` is empty on every day without a row, since the model says so.

# A row that stands for a month

A monthly statement is dated on the 1st. Read as a row of that day it gave a 0 on the other days, a balance refused by month ("break it down by day"), and "the data ends on
1 August" for a full August (the finance model). `grain: month` on the fact says what its row is.

What others do. MetricFlow declares the time granularity of a time dimension and refuses a finer one in a query; Rill's `smallest_time_grain` limits the choice on a dashboard; in DAX the
usual pattern blanks a monthly budget below the month. Decided, after them:

- **Empty with a note by a finer key, not refused.** MetricFlow refuses the query. Here one request often holds daily sales beside a monthly budget, and the sales have an answer; this is how the
  engine treats any key a fact has no link to, and the DAX pattern shows the same blank.
- **A period that cuts a month gives no number.** Counting the month whole, or leaving it out, both give a number that looks right beside the daily facts.
- **A month is known when it is over.** The same rule as the watermark's, with the end of the last whole month in place of W, so every rule that reads the last day known holds without a word more. A row of the
  running month (month to date, loaded daily) is therefore not read until the month ends: as of its 10th day it is no whole month. Such a table is one of days, or needs no `grain`.
- **The date is not moved.** A row may be dated on any day of its period: every bound the fact is read by is the edge of one, so where in it the row lies cannot matter.
- **Lives are not read.** On which day of a customer's life a month's value falls is not known, so cohorts, steps of life and life windows are not built on such a fact (role *event* reads its own date).
