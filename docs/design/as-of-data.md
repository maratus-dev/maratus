# As of the end of the data

"The last 7 days" of a table loaded up to Sunday, asked on Thursday, are three days of data and four of nothing. A `watermark` makes those four empty instead of 0, but the
period still counted back from today.

What others do. Rill writes it `7D as of watermark`: the metrics view's `watermark`, by default the largest time. DAX has no word for it: the usual pattern takes the last date
with a value. Cube's alerts and Amplitude's charts leave out or mark the running period, by the calendar. MetricFlow, Snowflake and Malloy: nothing found.

Decided:

- **A value of `as_of`, not a new way to write a period.** `as_of: data` is the request with a date written in it, so every rule that reads `as_of` holds as it is: periods, cohorts old
  enough, triangles, forecasts, comparisons.
- **Read first, by one small statement.** The dates of a period, the rows `fill` adds, the rollup that may be read are chosen before there is SQL, so the day cannot be a subquery of the
  one statement without writing each of those rules twice. The statement is one aggregate per fact; the answer names the day, and the same request with that date gives the
  same rows.
- **The earliest of several facts.** Revenue to the 9th beside costs to the 8th, as of the 9th, would compare a week with six days of costs. Rill has one watermark per view and no such question.
- **Only facts with a watermark decide, when there are any.** Refunds come once a week: their last row says when somebody last sent something back, not when the table was loaded. If
  it decided, every answer with refunds would end days too early. Such a fact is named in the note.
- **Without any watermark, the latest rows** (Rill's default), said in the note: the day may be loaded in part, and only the author of the model can say so.
- **Not after today less the lag.** One row dated 2099 would otherwise move every period to 2099.
- **Refused without a connection** rather than read as today. A saved request with `as_of: data` is checked at load without it, and read as of the data at each `materialize`.
- **`model_diff` reads the day on each model**, those in between too: a watermark that moves the day is a difference of the models and has its
  part in the difference. The day is that of the whole request, also in the difference of one of its measures.
