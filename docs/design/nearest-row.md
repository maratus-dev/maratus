# Design: the nearest row that fits

The rules are in SEMANTICS.md, section 1 (the previous row, the number of a row), the keys in docs/reference.md
(`fact neighbour`, `fact row number`); the order of the rows in order-of-events.md.

## The gap

Three fields nobody had seen before (a clinic, an airline, a help desk) asked for the row before or after WITH A CONDITION: the next emergency visit, the
leg an aircraft flew before this one (not the one that was cancelled), an agent's last reply before a customer's message; and the number of a leg
among those flown from 04:00. The model could say it in two crooked ways:

- a second table with the rows that fit only: it has no row for those that do not, and every dimension is written twice;
- a CASE in `expr` with `skip_empty` (`{expr: "CASE WHEN class = 'emergency' THEN payer END", skip_empty: true}`). It reads the wrong row without a word when
  the value itself is empty on the nearest row that fits, and two values of one row may then come from two rows.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| SQL | `LAG(CASE WHEN c THEN x END IGNORE NULLS)`, or `LAG` in a query with `WHERE c`; no `FILTER` on `LAG` | a condition of its own, so that an empty value is not a row that does not fit |
| DAX `OFFSET`, `INDEX`, `ROWNUMBER` | a `<relation>` argument: the rows moved along may be a filtered table | the condition stands with the value, not on the fact |
| Malloy | `lag(x)` in `calculate`, over the rows a stage's `where` left; a second stage for all the rows | - |
| LookML, dbt, Cube | nothing built in: a derived table or a model with `LAG` | - |
| MetricFlow, conversion metrics | a base event and a converting event within a window, counted | the window is a condition of the measure over two columns |

## Decisions

1. **One word, `where`**, on a value of `previous` and `next` and on a `row_number` (`{per, where}`: the columns and the condition). SQL and not `filters`, as `where` of a
   measure, of a column of groups and of a first value is.
2. **The condition is about the other row alone.** It is computed once for each row, before any window. A condition that compares two rows (72 hours from
   leaving to the next arrival) reads the value found, in a measure's `where`: `next_emergency < left_at + INTERVAL 72 HOUR`. What this cannot say is
   "the nearest row that starts after this one ends" where rows of one key overlap: that is a pair of rows.
3. **A row that does not fit has a nearest row that fits.** A message of a customer reads the agent's reply before it. Only a number is of the rows that fit
   alone: "the second flown leg" is said of a flown leg.
4. **The value is not skipped when it is empty**, as SEMANTICS says of the row beside; `skip_empty` adds to the condition.
5. **A `{dimension}` is one of a table** (the fact's own or one it joins, not through a bridge), the same way whatever relationship a measure reads that table by (`via`):
   the nearest row is a property of the rows. Dimensions over dimensions, first and last values, states and values counted by a measure are refused.
6. **Written without `IGNORE NULLS`**: the rows are marked 0 or 1, the marked ones counted along the key, and a run of one count holds one marked row (order-of-events.md, decision 9).
   Values with one `where` share the count. A number is `ROW_NUMBER` with the mark in its `PARTITION BY`.
7. **One order for all the windows.** The rows of a key are numbered once and every window follows that number. Where nothing orders the rows of a moment (no `ties`), each window
   had chosen its own order, and a row could be its own row before: `skip_empty` had this since its first day (82 or 83 admissions followed by another, run to run; 82 is right). Which of the tied rows is the nearest stays undefined, and `check` counts them.

## Reading fewer rows

The values were computed over the whole table before `period` cut it: 90 % of the time of three questions of the airline (two years, 14 million rows, for a day, a
month and a quarter). Now, with the same answers:

- only the values the request reads are computed (a request that reads none has no window);
- where every one of them goes along the date (`previous_per` and `row_number` with the fact's `date` in them: the leg before on the same day), the rows of the request's days are read alone;
- else, without a `next`, the rows after the last day are left out: nothing before them depends on them. Not for a date that holds instants, whose
  order and local days may disagree in the hour the clocks go back.

The rows before the period stay: how far back the nearest row that fits lies is not known. A model that means "of the same day" says so in `previous_per`.

bench/logistics on DuckDB, 2 threads, the engine made anew each time (23 Dec 2026, other work on the machine; the faster of two runs), before on a filtered copy of
the table with one key, after with `where` and the day in the key; the answers equal the hand SQL in both:

| question | rows asked for | before, s | after, s | by hand, s |
|---|---|---|---|---|
| q05, the first leg of a day | a day | 8.5 | 1.2 | 0.0 |
| q15, turnarounds | a month | 12.1 | 2.9 | 0.3 |
| q16, delay along the day | a quarter | 20.2 | 5.0 | 0.8 |

## Not built

- `where` with `{as_of}` or a parameter: the nearest row does not depend on a request.
- A condition on the values made here (`where: "nth = 1"`).
- A condition that compares the two rows, and the nearest row counted from another moment than this row's own (the next visit after this one ends): pairs-of-rows.md.
