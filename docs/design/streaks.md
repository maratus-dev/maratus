# Design: for how many periods in a row

The rule is in SEMANTICS.md, section 5 (`streak`); the words in docs/reference.md
(`formulas`); the code in `calcs_streak.py`; the tests in `tests/test_streak.py`.

## The question

"Which flights were late five months running, how long was the longest outage, how many weeks in a row does this customer buy, how many such runs
were there?" Two needs: a number along the rows of an answer, and a value per entity or group to filter, group and count by. Until now the second was
written as five of the last five months and not six of the last six (`bench/logistics` q11): two windows per month and per length asked, 10.9 s.

## How others do it

| tool | what it does | what we take |
|---|---|---|
| SQL, "gaps and islands" | the date minus a row number is constant along a run; then one more GROUP BY | the calendar decides what is next, not the row |
| `MATCH_RECOGNIZE` (Snowflake, Trino, Oracle) | a pattern over ordered rows (`UP+ DOWN+`), rows by default next to each other whatever their dates | nothing: four of the seven databases have none, and a missing month is not seen |
| ClickHouse's guide (git commits, "most consecutive days") | `arraySplit` over the sorted days of an author where the difference is not 1 | an absent day ends the run |
| Mixpanel, retention in "streak mode" | users who did the action in every interval since the first | the run in intervals of the calendar; one more use of it is a nested measure |
| DAX | no function: the last date on which the condition failed, found by an iterator, and the distance to it | the same definition: the distance to the last period that ended the run |

## Decisions

1. One calculation, `streak(c)`: the periods in a row up to this one in which c holds. Everything per entity or group is a nested measure over it, which
   the engine had: the longest `{agg: max, of: run, per: month}`, the number of runs of five and more `{agg: sum, of: "run = 5" as 1 or 0, per: [flight, month]}`
   (each run passes 5 once), and a dimension from such a measure filters and groups. No `longest` word, no new key of a measure.
2. `current_streak(c)`: the run the last whole period ends, in every row of the series, as `first(x)` is. It cannot be said by `max` over `streak`: a customer
   who stopped in March has a longest run and no current one, and no row in the last period to read that from. Empty, not 0, where the condition is unknown in every
   whole period of the series (a measure without a link to the breakdown), and the last whole period is that of every measure it reads, one nothing is known of yet too.
3. **A period without a row ends the run.** An absent month is not a late month, nor one on time: the condition does not hold there, and the run is of
   consecutive periods. In an answer `fill` adds the row, and then the condition is computed over no rows as any formula is (`late / flights` empty,
   `orders = 0` true). The groups of a nested measure are not filled: a condition that is true without rows gets the note `NO_ROWS_NO_GROUP` there.
4. **An empty condition ends the run too**, and the row is empty, not 0: unknown is not false. `coalesce(...)` in the condition says otherwise.
5. **The unfinished period is empty**, as a score's is (`zscore`): on 10 August nobody knows whether August is late. So the current run ends in July and
   is neither broken nor lengthened by ten days. The first month of a `period` that starts inside it is a part as well.
6. **Runs are counted inside the answer's rows**, so a run that began before `period` is counted from its start; the note `STREAK_FROM_PERIOD` says so. Reading
   back past `period` would be another reading than `running`'s, and has no natural end.
7. **A run goes over the borders of longer periods**: by year and month it goes along the months, and December and January are in a row; so a nested
   measure per month by quarter shows the length reached in the quarter, months before it included. It restarts on every other key.
8. Refused: a condition that is no comparison; week and month at once; a step of life in `by` beside a nested measure per month; hours; under a window
   over dates written on the nested measure; `current_streak` along anything but a date.

## Not built

- Days that do not count (a shop closed on Sundays): a run of working days needs a calendar of working days, which the model has no key for.
- The first day and the last day of a run as columns (`first day of the longest run`): the day a run began is `streak = 1`.
- "The first run after an event" needs no word: `running(1 - bad) = 0` holds up to the first good day (`bench/logistics` q20).
- A nested measure over a formula of the request: `define` takes measures of the model only, so the longest run needs a line in the model.
