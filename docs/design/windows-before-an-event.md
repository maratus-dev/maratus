# Design: a window before an event of the entity

The rules are in SEMANTICS.md, sections 1, 3 and 4 (the cohort date, the life window, the rows of
an instance).

## The gap

A music service asks for the songs of the four weeks before a cancellation and the help pages of the seven days before a
downgrade. The model wrote a dimension with the cancellation copied onto every event and the weeks counted back in SQL
(`weeks_before_end`, epoch arithmetic in DuckDB's dialect); the downgrade could not be said at all.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| Mixpanel and Amplitude attribution | a lookback window counted back from the conversion: the touchpoints of the 7 (30) days before it | a window of days counted back from an event of the entity |
| Amplitude retention, Mixpanel `born_event` | the days of a user's life counted from a starting event chosen per report | the anchor chosen per measure (`@anchor(name)`), from the entity's `anchors` |
| DAX `DATESINPERIOD(Date, [Cancellation] - 1, -28, DAY)` per customer (SQLBI's "events before a customer's date") | a window of dates ending at a date of the customer, evaluated per customer | the same days, per entity, in one statement |
| MetricFlow, Cube, Looker, Malloy | no per-entity window; a derived table with the days before the event written by hand | — |

## Decisions

1. **No new modifier.** A window before an event is a life window counted from another anchor with days of life below 0:
   `songs@anchor(cancelled)@life(-28, -1)` are the songs of the 28 days before the cancellation day, with
   `entity.anchors: {cancelled: cancelled_at}`. Day n of an entity is its anchor + n, so day −1 is the day
   before the anchor and day −28 is four weeks before it; `life(-6, 0)` is the seven days that end on the anchor day.
   Days go from −9999 to 9999, the first not after the last; the n of `D` and `DAY` is never negative.
2. **So it is `@anchor(event)` with a negative window, and nothing else.** Three rules had to change for it, each only
   for a life window whose first day is below 0:
   - a row dated before its entity's anchor had no cohort date (section 1); in such a window it has, when its day of
     life is not before the window's first day: the rows of the days before the cancellation belong to the cancellation's
     cohort;
   - the cohort old enough was the one with anchor ≤ `as_of` − b (b the window's last day): for b < 0 that would
     take anchors after `as_of` (a cancellation not known yet); a window that ends before its anchor has been lived once
     the anchor is known, so the anchor must be ≤ `as_of` (b counts as 0);
   - the dates pushed into the scan of the fact start −a days before the first cohort day, as they already did
     (anchor + a).
   Everything else is the life window as it was: `period` and `cohort` pick anchor days (the cancellations of the
   period), the cohort keys and `cohort` label them, a calendar key of the instance reads the anchor date, an entity
   without the anchor (a user who never cancelled) is in no cohort, the anchor fact counts the cohort's size.
3. **Days, and hours when asked** (hours: 22 Dec 2026). "The last seven days" is a window of whole days, as every life
   window; `life(-24, -1, hour)` counts from the anchor's moment, as Mixpanel's and Amplitude's lookback windows and the
   analyst's `weeks_before_end` (7 × 24 hours back) do. Hour 0 starts at the moment and hour −1 ends there, the numbering
   of days, so the event itself (the cancellation's own row) is not in a window that ends with hour −1. The cohort stays
   a day: a request's `period`, `cohort` and calendar keys pick and label anchor days, and a cohort of a day must be
   whole, so the day is old enough when the last hour has passed for an anchor at 23:59. The instance holds the days
   those hours lie on (`Life.first`, `Life.last`), which every rule of a cohort reads as before, and one condition on
   the seconds between the two moments picks the rows (`builder/hours.py`). Seconds are elapsed time where a column
   holds instants (SEMANTICS section 15), and the cohort waits an hour more where the clocks change (a day of 25 hours).
   The row is found by its `time`, whatever its `date` (docs/design/hours.md, decision 3).
4. **One anchor per entity, or each event** (`@each(measure)`, 22 Dec 2026). "The seven days before *each* downgrade"
   needs a window per event, not per entity: an anchor is one date per entity (`anchors.md`). `songs@each(downgrades)
   @life(-7, -1)` counts them, in decision 6.
5. **The words are a modifier.** The events are named by a measure, not by a fact or an entry of `entity.anchors`: a
   fact's events are often rows of one log told apart by a condition (`page = 'Submit Downgrade'`), which a count
   measure has already, and the same measure is the denominator (`songs@each(downgrades)@life(-7, -1) / downgrades`).
   A model names a much used one as a formula. An anchor of several dates in `entity.anchors` was the other choice; it
   would be offered as the request's `anchor` too, where a measure without a life window would count each row once per
   earlier event.
6. **A sum over events.** DAX writes the question as `SUMX(Downgrades, CALCULATE([Songs], DATESINPERIOD(Date[Date],
   Downgrades[Date] - 1, -7, DAY)))`: a window per event, added up. A song before two downgrades of one user is in both
   windows and counts twice, a distinct count once. The other reading, each song once if it is in any window, is
   `count_distinct` of the song. The event's day is where the anchor's day is, so `period`, calendar keys, the age of a
   cohort, a shift and a window over dates follow from the rules they have: an instance of `each` is counted as one of
   another anchor is, by an inner statement (`each.py`, `Entity.each`), whose fact rows are joined to the events of
   their entity (`builder/around.py`). The request's filters cut the counted rows only: the events are what the measure
   says they are, and a filter on the entity cuts both sides alike, since they share the entity.
   Where the event's `time` is another column than its date, `period` picks the date and the hours count from the time; the event
   is old enough by both days: by the date alone the first hours of a window were shown as the whole of it.

## Refused

A window before the anchor on a fact without an entity has no anchor to count from: such a fact's life window keeps the
days old enough (section 4) and a window with days below 0 is refused there, as a step of life is.
`@each` without a life window (each row would count once per event of the entity, whenever it was), of a state, and with
a measure whose rows are no events (a sum, a formula, a state, ends).
A state read on the days before the anchor is not built (its rows hold on days of life from 0). A window before the
anchor broken down by a step of life (`life_week`) is refused: its days before the anchor lie in no step (week 0 starts
on the anchor day), and a step −1 would be a new meaning for every request by a step; a cohort or a calendar key
breaks it down.

*Where this page names a music service without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*
