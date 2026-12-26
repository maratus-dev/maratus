# Design: the cohort triangle without holes, incomplete cells, the average over cohorts, the lifecycle

From the survey of other tools and three analyst
models: a music service (weeks 27-28 of the March cohort missing between others), a marketplace (June 2018's `arpu@D90` as of
31 August on 495 of 5,940 customers: 172 against 141-148 around it) and Online Retail (`ltv@D365` of December 2010 on
48 of 76). The rules are in SEMANTICS.md, sections 4 (complete rows), 5 (filling, the lifecycle, the calculations) and
8 (refused); the note `PARTLY_LIVED` in docs/reference.md.

## How others do it

| tool | what it does | what we took |
|---|---|---|
| Amplitude retention ("Why are the recent periods asterisked?") | every interval of the chart is a column; a cell whose interval is not over for every user of the cohort has an asterisk and keeps its value; the overall row is the sum of the cohort rows below it without the asterisked cells | the value stays, marked; the average leaves incomplete rows out |
| Mixpanel retention ("How is the Average row calculated?") | incomplete buckets are marked; the Average row averages the completed buckets, weighted by the number of users who entered | `average(x, w)` over the complete rows, weighted by w |
| Tableau (table calculations, `TOTAL()`) | a calculation over the rows of the view, along an axis, per partition | `average` is a calculation over the answer's rows, as `running` and `previous` |
| DAX visual calculations (`PREVIOUS`, `COLLAPSE`) | the value of the row before along an axis; a value of a coarser level | `previous(x)` along the step of life is retention relative to the step before |
| PostHog lifecycle (posthog.com/docs/product-analytics/lifecycle) | each period, active users are new (created in it), returning (active in the period before too) or resurrecting (not active in the period before); dormant users (active in the period before, not now) are shown as a negative bar | `lifecycle_<grain>`: new, returning, resurrecting; dormant as a formula |

Mixpanel's worked example divides the weighted average of retained users by the weighted average of users, with the
weights proportional to the cohort size: that is a rate weighted by the square of the size (0.566 in its example), not
the pooled rate (900 / 1500 = 0.6) Amplitude's overall row gives. We took the pooled rate, the plain meaning of "weighted
by cohort size": `average(retention, new_customers)` is the sum of the complete cohorts' buyers over the sum of their
customers.

## Decisions

1. **No holes.** `fill` gives a step of life every value from 1 to the largest found in the answer (a sequence through
   `dialect.sequence`: DuckDB `range`, PostgreSQL `generate_series`, ClickHouse `numbers`; up to MAX_SPINE, steps found
   beyond it kept), brackets every bracket up to the last one found; each cohort keeps only the cells it has lived, as
   before. Steps after the largest found are not added: nothing says how long the triangle should be, and the found
   steps already bound it. `previous(x)` along a step of life then goes to the step before, so retention relative to
   the previous step is `buyers / nullif(previous(buyers), 0)` and needs no function of its own.
2. **An incomplete row keeps its value, marked.** A life window by `cohort_month` counts, in the month `as_of` cuts
   through, the customers who have lived the window: a value of a part of the cohort. Emptying it would lose a number
   Amplitude and Mixpanel show; keeping it silently was the bug. So the value stays, the note `PARTLY_LIVED` names the
   life windows, the row and the last cohort day counted ("D90 in the row 2018-06-01 of cohort_month counts the cohort
   days up to 2018-06-03"), and `complete(x)`, a flag of each row (true, false; empty in a row without a cohort key's
   value), marks such rows for a formula, `having` or a chart. One note per answer, not per row: notes are about the
   answer, `complete` is about the row.
3. **The share of the cohort behind a value is a formula**, `new_customers@D90 / nullif(new_customers, 0)`: no new
   column or key. (Amplitude shows "n of N users" on hover.) 22 Dec 2026: the word `lived(x, w)` writes that formula
   out — `lived(arpu@D90, new_customers)` is `new_customers@D90 / nullif(new_customers, 0)` — see "The share word"
   below.
4. **`average(x)` and `average(x, w)`** go over the cohorts: every `cohort_` key of `by`, else every calendar key
   (before, the first one only, so by `cohort_month` and `cohort_week` at once each week averaged
   only the cells of that week), separately for each value of the other keys (by `cohort_month, life_month`: each
   month of life over the cohorts). Only rows where x (and w) have values and `complete(x)` is true count. The value
   is put in every cohort's row of that step (a window function, one statement); the bottom row of the triangle is
   any of them. Without a cohort or calendar key it is refused; in the totals row it is empty with a note, as the
   other calculations.
5. **Lifecycle.** `lifecycle_day` … `lifecycle_year` refine `stage_<grain>`: `new` as before, `returning` split into
   `returning` (the entity has a row of the same fact in the period before) and `resurrecting` (it has none). Who was
   active is read from the fact's table up to `as_of`, not from the rows the request's filters keep: a refund of a
   customer who bought last month is a returning customer's refund (PostHog's activity is any event of the user; a
   filter on the series narrows what is counted, not the user's history). A fact of intervals is refused (activity in a
   period is a row on a date in it; what an open subscription means there is a question for a real model).
6. **Dormant is a value of the key, asked by a filter on it** (22 Dec 2026). Before, it was a formula in the
   `returning` row, `buyers@shift(-1, month)@total(lifecycle_month) - buyers`: a dormant entity has no row in the period,
   so no fact row could carry the label. Now a filter on the lifecycle key that lets `dormant` through makes the rows
   of the dormant entities — see "Dormant rows" below.

## Dormant rows

The item "Lifecycle, next" asked for `dormant` as a value of the key, which needs rows for entities with no
row in the period ("a spine of entities by period").

| tool | what it does | what we took |
|---|---|---|
| PostHog lifecycle | each period, users active in the period before and not in this one are dormant (drawn negative, below the axis); active = has the event in the period | `dormant` as a value of `lifecycle_<grain>`: the entities active in t − 1 (a row of the fact's table up to as_of) and not in t; not negative: a number is a number |
| Mixpanel, Amplitude | no dormant value in the retention chart | — |
| DAX | no lifecycle; a measure of `EXCEPT(VALUES(user), VALUES(active))` in a virtual table per period | the spine of (entity, period) as rows of the fact's CTE |

Decisions:

1. **When it appears: when asked, by a filter on the lifecycle key** (`{"lifecycle_week": {"in": ["returning",
   "dormant"]}}`, `{"not": ["new"]}`). Not always: the rows of `by` would change for every request broken down by a
   lifecycle key today (a new `dormant` row per period, with 0 or empty in every answer that never asked), and
   `by: [week, lifecycle_week]` today answers new + returning + resurrecting = active. Filters on a lifecycle key did
   not exist before (`filters: unknown dimension`), so a request that does not write one has the same columns, rows
   and SQL as before. The filter is the natural ask: a value of the key is a thing one keeps rows of. A filter that
   does not let `dormant` through (`["new", "returning"]`, `not: ["dormant"]`) forms no dormant row and needs no
   period key. Why not a word of the formula language (`dormant(x)`): a formula reads the rows of the answer; the
   dormant rows are rows, not a value of a row, and every measure in the row (counts, sums) must agree on them.
2. **The spine of entities.** `dorm_<fact>_<grain>`: each (entity, first day of period t) where the entity has a row
   of the fact's table dated in t − 1 (up to as_of, whatever the filters: as `returning` reads activity), no row dated
   in t (up to as_of), an anchor known and before t, and t started by as_of (`first day <= as_of`). The activity rows
   `lc_seen_<fact>_<grain>` (entity, period) are shared by the spine and the lifecycle column. PostHog reads activity
   from the events of the series; here it is the fact's whole table, as `returning` already was ("filters do not
   change who was active").
3. **A dormant row is a row of the fact with the entity in its columns and every other column empty**, UNION ALL'd to
   the fact's rows (the fact's CTE), marked `__dm_<grain>` = 1: dated on the first day of t, its entity, its anchor,
   its dimensions through the entity's row (the entity's country, a dimension of a state in force at the first day
   of t, a dimension from a measure per the entity, a bridge of the entity's row: segments), NULL in the fact's own
   columns. So everything that reads the fact's rows keeps working (dimensions, filters on the entity's dimensions,
   `where`, trims, nested measures, bridges): a count (`orders`, `count(*)`) and a count of the entity (`buyers`)
   count the dormant entities; a sum of a column is empty (its rows' values are all empty, not 0); a count or distinct
   count of another column is 0; a filter on the fact's own dimension (status, channel of the order) finds no value
   on a dormant row and leaves it out. Who counts as active is the whole table: the filter narrows what the rows
   carry, not the activity.
4. **Keys.** Dormant needs the period key of its grain (`week`) and the lifecycle key in `by`, and no other period or
   lifecycle key (another date key, a `cohort_` key), no step of life, axis key or part of a date: a dormant row says
   the period of its date, and a dormant entity has no day of activity in the period. Refused with the keys to add
   otherwise (section 8). A `period` cut inside the period (`["2026-03-05", "2026-03-25"]` by month) keeps the month's
   dormant row: the spine's date is the first day of the month, and the period condition is `month` of `period`'s days.
   An instance that does not keep the lifecycle key (`@total(lifecycle_month)`), or has a life window, a step of life,
   a state or a funnel's step, forms no dormant row of its own (a condition `__dm IS NULL OR __dm = 0` on the part):
   its value in a dormant row is the value of its keys without the lifecycle key.
5. **What holds.** With whole periods: new + returning + resurrecting in t = active in t (a count of entities) and
   dormant(t) = active(t − 1) − returning(t). The first period of the data has no dormant entity: with `fill`, its
   row is 0 (counts) or empty (sums); without, no row. A period after as_of is empty (`AFTER_AS_OF`, a row `fill`
   adds); a period with no dormant entity has no row without `fill`. A total row is the request without `by`: no
   period, no dormant row (the request without `by` with the filter cuts the fact's rows to the values the filter
   names, so `{"in": ["returning", "dormant"]}` counts the returning rows there). A subtotal row (or a cube level)
   that adds up the lifecycle key is the request without it: the same, returning rows only; a cube level that keeps
   the period key and the lifecycle key has its dormant rows like the rows of the breakdown.
6. **Other facts, shifts, reference.** Facts without an entity (spend) have no lifecycle: the filter leaves them
   empty (their lifecycle column is NULL). A shift moves the dormant rows with their dates (`buyers@shift(-1, month)`
   of April reads March's dormant entities). The reference evaluator (`tests/reference/`) makes the same rows:
   `virtual_rows` for an instance, the entity's dimensions, the values of the expressions over empty columns. Checked
   against plain Python over the raw shop rows: 108 combinations of
   week, month and quarter, whole and cut periods, two as_of, three filters, fill and no fill: all equal; and the
   identities above by hand.

## Lifecycle of a fact of intervals: design only

Not built. The engine refuses a lifecycle key on a fact of intervals (`lifecycle_refused`), and a filter on the lifecycle
key on a state instance is not refused but reads the lifecycle of the row's first day (a gap found while writing this).

- **Meaning asked**: an entity is active in a period t when an interval of its touches a day
  of t (section 10: F < d + 1 day and T is none or (T > d and T > F), up to as_of: a day after as_of is not known).
  Then new (anchor in t), returning (active in t − 1 and t), resurrecting (active in t, not in t − 1), dormant (active
  in t − 1, not in t), with the same equations as for rows on dates. A state read at the end of a month (`closing`) is not
  activity: an entity may touch 3 March, end its subscription on 4 March and be active in March (so not dormant) while
  it is no subscriber at the end of March.
- **Prior art.** None of DAX, MetricFlow, Cube or PostHog has a lifecycle of a state: PostHog's activity is events.
  DAX's closest is a measure over `VALUES(user)` minus the active users in a period, built per period by hand.
- **Design.** For a fact of intervals the fact's rows on a date (`started`, `ended`) keep a lifecycle of the row's date;
  a state (`closing`, `opening`, `touching`, `each_day`, `average`) must read the lifecycle of the entity in the period of the *day
  read*: a table `lc_<fact>_<grain>` of (entity, period of activity) built from the intervals, joined to the state's
  rows on the entity and the period of `__date` (the day read); the dormant spine for an interval fact reads the same
  table: active(t − 1) and not active(t). A row touches some day d of period t up to as_of (p0 = first day of t, p1 =
  the earlier of the last day of t and as_of) when `max(p0, day(F)) <= p1` and (T is none or (T > F and T >
  max(p0, day(F)))): the first day of the span it covers being the earliest the row can touch. A dormant row of an
  interval fact holds on no day (its from and to are both the first day of t, so T is not after F): `subscribers` is 0
  there (it is not a count of dormant entities; counting the dormant entities of a fact of intervals would need the
  spine's rows to count where the fact's own rows do not, a kind of measure of its own), and a sum is 0 or empty. The
  reference evaluator's `active(fact, grain)` would compute the same set from `spans(fact)`.
- **Why it is left.** It changes the state CTE (`state_rows.py` / `states.py`: one join and one column per grain, and
  `lifecycle_t` for interval facts), the dormant spine, the reference evaluator's `active` and `lifecycle_of`, and the
  meaning of a measure in a dormant row for states (a state measure there is 0, not the count of dormant entities).
  It needs a real model with a state lifecycle question before the choice (0 vs a count of dormant entities) is made.

## Whose activity counts: design only

Not built. There are two forms: the activity follows the request's filters, or another fact names who is
active ("active" = sessions while the measure counts orders).

- **Today.** Activity is the fact's whole table up to as_of, whatever the filters ("filters do not change who was
  active"; PostHog, whose series' filter is part of what a user did). DAX's `CALCULATE` keeps every filter that is not
  lifted: a lifecycle measure sliced by channel would read activity in that channel.
- **Form 1, the filters.** A modifier or a request flag (`activity: filters` on the lifecycle key? a request key
  `"lifecycle": {"activity": "filters"}`) that makes `returning` and the dormant spine read the rows that pass the
  request's filters. Cheap in the engine (`seen`/`lc_seen` subquery gets the applied conditions on the same CTE) and in
  the reference (`active` reads `self._rows` of the ranking instance); but it changes today's answers for every
  filtered lifecycle request if made the default, so it is a choice, not a fix.
- **Form 2, another fact declares who is active.** On the lifecycle key? A model declaration
  `activity: {lifecycle_month: {fact: sessions, entity: customer_id, date: session_date}}` (PostHog's "active = has the
  event", Mixpanel's "active event"): the engine would build `lc_seen_<fact>_<grain>` from that fact's table (or, for a
  fact of intervals, from the touch table above) and `returning`/`dormant` would read it instead of the measure's
  fact. It fits the present code in one place (`lifecycle_t` and `dormant_spine_t` take the activity fact), the
  declaration is checked at load (a fact with the entity and a date), and it changes no answer of a model that does
  not declare it. A request-level choice (`"activity": "orders"`?) would be the same with a fact name validated
  against the model.
- **Recommendation.** Build form 2 first (a declaration in the model, where "whose activity" is a property of the
  series, as Cube's `dimensions` or PostHog's series are), then option 1 as a request switch (`activity: filters`)
  for the analyst who wants DAX's slice semantics. Left for the next session: both need the state/interval activity
  table to be finished first if the activity fact is of intervals.

## The share word `lived(x, w)`

The item "Cohort cells, next" asked for "the share of a row's cohort that lived the window as a value the answer
carries by itself (Amplitude shows 'n of N users' on hover), without writing the formula". It is a word of the formula
language beside `complete(x)`: `lived(x, w)`.

| tool | what it shows for a cell the cohort has not all lived yet | what we took |
|---|---|---|
| Amplitude retention | "n of N users" on hover; an incomplete cell has an asterisk and is left out of the overall row | `lived(x, w)`: n = the cohort counted by w that lived the window (`new_customers@D30`), N = the row's cohort (`new_customers`) |
| Mixpanel retention | incomplete buckets are dashed, left out of the weighted average | the same share, next to `complete(x)` and `average(x, w)` |
| DAX | no direct word; `DIVIDE` of two measures | empty where the denominator is 0 or empty, as `/` in a formula |

- **Meaning.** `lived(x, w)` = x's life window applied to w, over w without life windows: `lived(arpu@D30,
  new_customers)` is `new_customers@D30 / nullif(new_customers, 0)`. x names the window as `complete(x)` does: the
  longest of the life windows x's references carry (the one `complete(x)` waits for last; a cohort day old enough for
  it is old enough for all). Only the life windows of x are read. w counts the cohort and carries its context (filters,
  trims, shift); its own life windows are replaced by x's, so `lived(arpu@D30, new_customers@D30)` gives the same share
  as `lived(arpu@D30, new_customers)` and `average`'s weight can be written the same way.
- **A word, not a column of every answer.** The share is asked for by writing `lived(...)` in the formula of a measure
  or of a request. A column added to every answer next to each measure with a life window would change the columns of
  answers that never asked for it (every query's shape, every saved table, every chart), and it would read 1 or empty
  in nearly every row: it is 1 for every cohort that has lived the window, which is nearly all of them. A thing that
  is only sometimes a question is a word beside `complete(x)`, as `elapsed` is beside a calendar key. A request that
  does not write `lived` has the same columns and the same SQL as before.
- **How it is built.** `formula.py` writes the word out when a formula is read: the references of w become new
  references of the same measures, with the window of x put in (after the other modifiers), and with the life windows taken out for the denominator; the word becomes a division, which `safe()`
  turns into `nullif(..., 0)` on every database. Nothing of it reaches the builder: a modifier on the measure that has
  the formula goes down to its base measures, any word may hold the share, and `having` sees a number. The other
  built-in modifiers of x (a shift, a window over dates, an anchor, a comparison) are refused with the reason, since
  they are not about the window; a filter modifier of x is not w's (w names the cohort).
- **What it does not do.** It does not change `average`: the weights of the average are still written as a measure
  (`average(arpu@D30, new_customers@D30)`), and `average` itself now goes over every cohort key of `by` (decision 4).

## Not done

- The lifecycle of a fact of intervals; a lifecycle whose activity follows the request's filters or another fact:
  designs above, not built.
- `dormant` drawn negative (PostHog's bar below the axis): a value of the answer is a number; the chart negates it.
- An instance that does not keep the lifecycle key (`@total(lifecycle_month)`) has no dormant row of its own in a
  dormant row; the filter cuts its rows (a cube level `[country]` with the filter counts returning rows only).
- `drill` behind a dormant cell lists the dormant rows as fact rows: the entity, no measures.

*Where this page names a marketplace and a music service without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*
