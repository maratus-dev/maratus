# Modifiers

`MEASURE@modifier`, every built-in one. [Back to the README](../README.md).

`MEASURE@modifier` is the same measure in an added context. The formula is not copied: a modifier on a derived
measure goes down to its base measures (`arpu@D7` = `revenue@D7 / new_customers@D7`), and modifiers chain
(`revenue@D7@paid`). The ordinary modifiers make the same measure in any order; a comparison of two contexts names its
other side (`revenue@D7@share(paid)`, `revenue@relative_change(-1, month)`) and can stand anywhere among the others, one per
reference, always with its brackets.

- **filter (declared in the model)**: adds a condition on dimensions
- **`@D<n>`**: life window: the first n days of life, a length: `@D7` is days 0 to 6, the anchor day among them; only cohorts that have lived n days by `as_of`
- **`@DAY<n>`**: exactly day n of life, n days after the anchor day, which is day 0: `retention@DAY7` is Amplitude's Day 7, a day `@D7` ends before
- **`@DAY<n>+`**: day n or any later day up to `as_of`, only cohorts that have reached day n: "unbounded" retention, Mixpanel's "on or after"
  (`retention@DAY30+`); each cohort is seen for as long as it has lived, so older cohorts have more days to come back
- **`@life(a, b)`**: days a..b of life (`@life(7, 13)`: the second week; `@life(1, 7)`: back within 7 days), only cohorts that have reached day b; below 0, the
  days before the anchor (`@anchor(cancelled)@life(-28, -1)`: the four weeks before a cancellation, Mixpanel's and Amplitude's lookback window); in hours from
  the anchor's moment, `@life(-24, -1, hour)`: the 24 hours before it
- **`@each(measure)`**: the life window around each event, the rows a count measure counts: `songs@each(downgrades)@life(-7, -1)` are the songs of the seven
  days before every downgrade, a song before two of them counted with both (DAX's `SUMX` over the events)
- **trim (declared in the model)**: in every row of the breakdown, leaves out outlier entities: above / below a quantile of a ranking measure, or the n largest;
  a fact without an entity (ad spend) is taken whole, with a note. `per: order` ranks the values of a dimension instead of the entities (the largest 1 % of
  orders: `{trim: {measure: revenue, per: order, drop_above: 0.99}}`; the top 10 % of sellers), in each row of the breakdown, `period` kept; a fact without a
  link to that dimension is taken whole, with a note. Rows without an entity (a guest's order) or without a value of `per` are ranked by no trim: they are kept
  whole, as a filter's `not` keeps rows without a value, or left out with `unranked: drop` (`top_decile: {trim: {measure: revenue, drop_below: 0.9, unranked:
  drop}}`: the top 10 % of customers, not their guests); a note (`NOT_RANKED`) says which
- **cap (declared in the model)**: winsorizing: `capped: {cap: {measure: revenue, quantile: 0.99}}` (`per` as a trim's) keeps every entity and counts one above
  the quantile of each row of the breakdown as that quantile, as Eppo and Statsig cap a metric; only `measure` changes (`arpu@capped` keeps every customer in
  the denominator), other measures are unchanged, with a note. How many a trim leaves out needs no cap: `new_customers@share(no_whales)` is the share kept
- **`@shift(n, unit)`**: time shift: the measure n units earlier (n < 0) or later, shown in the row of the current period; units are `day`, `week`, `month`,
  `quarter`, `year` (`revenue@shift(-1, month)` by `month`: last month's revenue in this month's row). By day, shifted by months: 28 February shows 28–31
  January, 30 March is empty (no 30 February), and the days add up to the month. As every measure, it counts no day after `as_of`: as of 20 March, the March row
  holds 1–20 February, the same days as its own (DAX's `DATEADD` over the days with data, Rill's comparison, Looker's `value_to_date`). Shifted forward (n > 0)
  it shows what is known of the later period, and is empty, not 0, where that period starts after `as_of` (note `AFTER_AS_OF`); a state shifted forward is read
  on `as_of` at the latest and an end counted up to it (as of 20 March, February's row a month ahead holds the subscribers of 20 March, not of 31 March); over a
  life window or a rolling one it shows the later row as it stands (`arpu@D7@shift(1, month)`: March's cohorts that have lived 7 days by 20 March)
- **`@shift(n, period)`**: the previous period of the same length (Rill's "previous period", MAQL's `PreviousPeriod`): `@shift` by n lengths of the request's
  `period`. Whole calendar months move by months (the first quarter against the last quarter of the year before), any other period by days (1–20 March against
  9–28 February)
- **`@parallel(n, unit)`**: the whole period n units away, as DAX's `PARALLELPERIOD` (`PREVIOUSMONTH` is `@parallel(-1, month)`): the row's days moved by n
  units, then filled out to whole units. By month as of 3 December, `subscribers@parallel(-1, month)` is the close of November in December's row (114),
  where `@shift(-1, month)` reads 3 November (111); `orders@parallel(-1, month)` all of February in a March cut on the 10th. Units `week`, `month`, `quarter`,
  `year` and the model's calendar periods but retail months and quarters (a day is whole already: `@shift`). Its rows are whole units already: broken down by a
  shorter period (`day` for `@parallel(-1, month)`) it is refused, as are a life window, a window, a funnel's step and `@delta` / `@relative_change` after it
- **`@before(date)`, `@after(date)`**: only the days before the date (not the date itself), or the date and later, as Looker's `before` and `after`: two halves
  of one `period` in one request (`revenue@before(2026-02-15)` next to `revenue@after(2026-02-15)`). In place of a date, the words of `period` stand
  for that period's first day, counted back from `as_of` (`revenue@before(this month)`, `revenue@after(last 7 days)`), in a request or a model's measure; with a
  life window they cut cohort days, with a shift the moved dates, with a trim the ranking too
- **`@last(n, unit)`**: rolling window: the n days, weeks, months, quarters or years up to the last day of each row (`buyers@last(7, day)` by `day`: buyers of
  the 7 days up to that day). The window reaches back before `period`; it never ends after the end of `period` or `as_of`. A key the window holds rows for is a
  row of the answer, also when it has none in the period: `spend, spend@last(7, day)` by `channel` for one day lists a channel that spent only earlier in the
  week, with 0 beside its week ([why](design/window-rows.md)). With a life window it is a window of cohort days: `retention@D30@last(7, day)` by `day` is the
  30-day retention of the cohorts of the 7 days up to that day, empty (with a note) on the days whose cohorts have not lived 30 days yet. With a trim, outliers
  are ranked in each row's window (`revenue@no_whales@last(3, month)`). Both may be shifted (`buyers@D30@last(7, day)@shift(-1, month)`: the window of the
  cohorts a month back)
- **`@to_date(unit)`, `@to_date`**: period to date: from the start of the row's week, month, quarter or year (from the start of the data with `@to_date`) up to
  its last day, with the same end as `@last` (`revenue@to_date(month)` by `day`: month to date); like `@last` it makes rows of its own, so without `period` a
  breakdown by month runs to `as_of`
- **`@total(d, …)`, `@total`**: the measure not broken down by these dimensions (by none with `@total`): its value repeats in their rows. The share of a
  category is `revenue / nullif(revenue@total(category), 0)`, as Malloy's `exclude`. It is the total of this answer: under a filter on category it adds up the
  categories the filter keeps, and the note `SHARE_OF_FILTERED` says so; for the share of all categories lift the filter too,
  `revenue@total(category)@ignore(category)` (DAX's `ALL` does both at once)
- **`@by(d, …)`**: the measure broken down only by these dimensions of the breakdown, as Malloy's `all(x, d)` and Cube's `keep_only`: `revenue@by(country)` by
  country and channel is the country's revenue in each of its channels' rows. The breakdown of a report need not be known in advance (`revenue /
  nullif(revenue@by(country), 0)` in the model), and a dimension the request does not break down by changes nothing
- **`@ignore(d, …)`**: the request's filters on these dimensions do not cut the measure: with `country` filtered to DE, `revenue@ignore(country)` is the revenue
  of every country; the parts of `or` and `and` on them hold for every row
- **`@ignore(period)`**: the request's `period` does not cut the measure: the whole history next to the period (`revenue@ignore(period)` by country); with
  `@total(month)` too, DAX's `ALL('Date')`. When every measure of a request lifts it and `by` holds dimensions alone, the rows are those of the request without
  `period`. A state reads the whole period of each calendar key, a funnel's step every start up to `as_of`
- **`@share(X)`**: the share of the measure with X (one modifier: a filter, life window, shift, window, trim, ...) in the measure without it, in any order among
  the other modifiers: `revenue@D7@share(paid)` is `revenue@D7@paid / revenue@D7`, the share of paid in the first 7 days' revenue; when X is already in the
  context, one occurrence is the named one (`revenue@paid@D7@share(paid)` is `revenue@paid@D7 / revenue@D7`).
- **`@share(d, …)`**: d a dimension or several: the part of each row in the total over them, `revenue@share(country)` is `revenue / revenue@total(country)`, in
  a report by country or by month and country alike; 1 in the total row. As in Looker's `percent_of_total`, but the total is the measure's own, so the shares of
  an average or of distinct buyers need not add up to 1. Under a filter on country it is the share of the countries kept (note `SHARE_OF_FILTERED`)
- **`@same_entities`, `@same_entities(n, unit)`, `@same_entities(all)`**: like-for-like: only the entities that have rows of the measure's fact both in the
  row's period and in the period n units away (a month of `by: [month]`, the whole `period` without a date key). Bare, in a reference with `delta` or
  `relative_change`: `revenue@same_entities@relative_change(-1, month)` is the change over the customers with orders in both months, so that new customers do
  not hide a fall of the old ones (retail's same-store sales, DAX Patterns' like-for-like); written out, `revenue@same_entities(-1, month)` and
  `revenue@same_entities(-1, month)@shift(-1, month)` are its two sides. `@same_entities(all)`: one set of entities present in every period (cell of the date
  key, or the whole `period`) of the answer, for every row, so the levels make one comparable series and their changes chain (`revenue@same_entities(all)`,
  `revenue@same_entities(all)@relative_change(-1, month)`); `present: <state fact>` on the entity reads presence from that state fact (a row in force on a day
  of the period) instead of the measure's fact. Present is a row of the fact on a date in the period, whatever the filters; a measure of another fact beside it
  that is not like-for-like counts all its entities (`SAME_ENTITIES_PARTLY`); the entities left out are counted in the notes `SAME_ENTITIES` and
  `SAME_ENTITIES_LEFT_OUT` (the second when the answer is run; with `all`, how many are in every period and how many in some periods only). Not on a fact of
  intervals, a state, a life window, a window over dates, a funnel's step, a nested measure or `parallel(n, unit)` (the pair form)
- **`@delta(n, unit)`, `@relative_change(n, unit)`**: the measure minus the measure shifted n units, and that difference over the shifted measure, a fraction
  empty where it divides by 0 (Looker's `difference` and `relative_change`, Rill's Δ and Δ%), in any order among the other modifiers:
  `revenue@relative_change(-1, month)` is month over month of revenue, `revenue@paid@relative_change(-1, month)` of paid revenue; `unit` is a unit of `@shift`,
  or `period` for n lengths of the request's `period` (`revenue@relative_change(-1, period)` is the change from the period before). On a derived measure each
  side is resolved as the measure is; both sides count the days up to `as_of`, as every measure does, so the column is the formula written out in every row.
  Give the days to compare: `period`, or the calendar key (`month`) in `by`. Without either, both sides are every row up to `as_of`, and the difference is 0 when the data ended
  more than a month before it; by a month column of your own table of dates each month is beside itself. The note `COMPARE_SAME` says both

A life window counts only the cohorts old enough for it, so a row whose cohorts are all younger (by cohort month, or
by month, which over a life window is the month of the cohort) has no value yet: `buyers@D90` next to `new_customers`
by `cohort_month` is empty in the months whose customers are all younger than 90 days, with a note (`AFTER_AS_OF`) that names the last cohort day old
enough, not a 0 that reads as a drop; a month partly old enough counts its old enough days. Amplitude and Mixpanel
leave such cohorts out of a retention chart the same way.
