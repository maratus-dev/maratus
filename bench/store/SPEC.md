# The questions of a store's analytics team, as fixed requests

The weekly questions of the analysts of a multi-category online store (electronics, appliances, computers, furniture,
...), written from the store's side, on the public REES46 events (October 2019 to April 2020). Each question is a fixed
request: the measures, the breakdown, the filters and the dates. Every number is defined here in plain words, precisely
enough to be computed from the events alone, by any tool. Where a rule is not obvious (what "the first 30 days" means
for a cohort that has not lived them yet, an empty value against a 0), this file states it and names the section of
`SEMANTICS.md` that holds the same rule; the definitions here are complete without reading it.

The file has five parts: the data (1), the words (2), the rules every request follows (3), the format of an answer
(4), and the 36 requests (5).

## 1. The data

The data is the seven monthly files of events, `events/2019-10.parquet` ... `events/2020-04.parquet` (REES46,
"eCommerce behavior data from multi category store", typed by `bench/rees46/prepare.py`). Nothing else is read: no
other table, no earlier history. A row is one event, with these columns:

| column | meaning |
|---|---|
| `event_time` | when it happened, to the second (UTC, as published; no time zone is applied anywhere) |
| `event_type` | `view`, `cart` (put into the cart) or `purchase` |
| `product_id` | the product (never empty) |
| `category_code` | the product's category path as the event carries it (`electronics.smartphone`), often empty |
| `brand` | the product's brand as the event carries it, often empty |
| `price` | the product's price on that event (never empty; 0 on some views and carts) |
| `user_id` | the user (never empty) |
| `user_session` | the session id, empty on a few events |

- **Every row counts**, duplicates included: two identical rows are two events (two views, two purchases).
- The **day** of an event is the date part of `event_time` as written. Every period in this file is a set of days,
  both ends included.
- **as_of is 2020-04-30** in every request: the last complete day of the data. It decides which cohorts are old enough
  for a life window and which cells of a triangle are shown (rules 3.4 and 3.5). No event is later than it.
- A **week** starts on Monday and is named by its Monday; a **month** is named by its first day (`2019-11-01`).

## 2. Words

**User.** A value of `user_id`.

**A user's first day** (their cohort day). The day of the user's earliest event of any type in the data. The users
already active before October 2019 are first seen in October 2019: the data has no earlier history. A user's
**cohort week** (month) is the week (month) of the first day.

**A user's first purchase day.** The day of the user's earliest purchase event; none for a user who never bought.

**Day of life.** For an event of a user: the event's day − the user's first day. The first day is day 0. Counted
from the first purchase day instead (requests q21, q27 say so), an event before the first purchase day has no day of
life: it belongs to no cohort of buyers.

**Session.** A value of `user_session`. An event with an empty `user_session` belongs to no session. A session value
used by two users is still one session.

**Order.** All purchase events with the same session are one order. A purchase event without a session counts in
revenue and items, but in no order. In a row of an answer the orders are the distinct sessions among the row's purchase
events (rule 3.3): a session that bought in two categories, on two weekdays or in two stages is an order in each row
(q14, q19, q20). An order's **value** is the sum of the prices of its purchase events (within the
period of the row, where a request says so).

**Revenue** is the sum of `price` over purchase events. **Items** is the number of purchase events. **Buyers** is the
number of distinct users with at least one purchase event. **Visitors** is the number of distinct users with at least
one event of any type. **Sessions** is the number of distinct non-empty session values among the events counted.

**A product's attributes.** The event's own `category_code` and `brand` columns are not used directly: an event takes
the attributes of its product, one value per product over the whole data.

- A product's `category_code` is the value of its latest event (by `event_time`, over the seven months) whose
  `category_code` is not empty; of several such events at that same latest moment, the greatest text. None when every
  event of the product has it empty.
- A product's **category** is the text of its `category_code` before the first `.` (`electronics` for
  `electronics.smartphone`); none when the product has no `category_code`.
- A product's **brand** is found the same way as its `category_code`, from the `brand` column.

So "the category of an event" is the category of the event's product, the same for all its events, whatever the event
row itself carries.

**A user's first product.** The product of the user's earliest event; of several events at that moment, the smallest
`product_id`. The user's **first category** is that product's category (none when it has none).

**A product's price over time.** The price of a product at a moment is the highest `price` above 0 among the product's
events at that exact moment (any event type). A **price change** is a moment at which the product has a price that
differs from its price at its previous moment with a price; the product's first moment with a price sets its first
price, which is not a change. The product's **price in force** at a time t is its price at its latest moment with a
price that is not after t; a product with no such moment has no price in force. "At the end of a day d" means just
before midnight after d: an event at 00:00:00 of the next day is not in force at the end of d.

## 3. Rules every request follows

**3.1 The rows of an answer** (SEMANTICS section 5, "Filling").

- A breakdown by a calendar key (`day`, `week`, `month`) has one row for every period of that unit that a day of the
  request's period falls in, also a period without any event: there a count or a sum is 0 and every other value is
  empty (rule 3.2).
- A breakdown by a cohort key (`cohort_week`, `cohort_month`) has a row for every period of that unit that a day of
  the request's `cohort` falls in; with no `cohort`, of its `period`; with neither, one row for each period in which
  some counted row has its cohort day.
- A breakdown by another key (a category, a brand, an hour, ...) has a row for each value that some counted row of one
  of the request's measures has. **Rows without a value form their own row** (an empty category is a row, its key
  empty), like any other value. With two such keys, the combinations that some counted row has, not every combination.
- A key made of a calendar key and another key has, for each period, every value of the other key found anywhere in
  the answer (a value missing in one week is a row of that week with 0 or empty).
- A breakdown by a step of life is rule 3.5.
- The order of the rows does not matter: answers are compared by their keys.

**3.2 Empty and 0** (SEMANTICS section 5, the table of aggregates; section 3, formulas).

- A count, a distinct count or a sum over no rows is 0.
- An average, a median, a minimum or a maximum over no values is empty.
- A ratio whose denominator is 0 or empty is empty; any arithmetic with an empty operand is empty.
- "Empty" is no value at all, not 0 and not NaN.

**3.3 Distinct counts are counted in each row.** The buyers of a month are the distinct users with a purchase in that
month; a user who buys in two months is a buyer in both. A totals row counts them again over its whole period (a user
once), never as a sum of the rows above.

**3.4 Life windows: "the first N days"** (SEMANTICS section 4, the life window rows; "complete").

A measure "in the first N days" of a user counts the user's events on days of life 0 to N − 1. Only users whose first day
is old enough count, in the numerator and in the denominator alike: first day ≤ as_of − (N − 1), so that every user
counted has lived all N days by as_of. For N = 7 the last first day counted is 2020-04-24; for N = 30, 2020-04-01.

- A cohort period partly old enough counts only its users of the old enough days (the April 2020 cohort, in the first 30
  days, is the users first seen on 2020-04-01, and only they are its users there).
- A cohort period with no old enough day has an **empty** value for such a measure, not 0 (nothing is known yet).
- The same measure without a life window counts every user of the cohort (the cohort size `new_users` of April counts
  the whole month).

**3.5 Steps of life: the cohort triangle** (SEMANTICS section 4, "lived through"; section 5, filling).

A step of life k of size s days holds the days of life s·k to s·k + s − 1, k from 0: `life_week` (s = 7) and `life_month`
(s = 30; not a calendar month). In a breakdown by a cohort period C and a step k:

- The cell (C, k) is shown only when the whole cohort has lived the step by as_of: (the last day of C, or the last day
  of the request's `cohort` when that is earlier) + s·k + s − 1 ≤ as_of. The cohort week of 2019-11-04 (last day
  2019-11-10) has lived its week 23 (2019-11-10 + 167 days = 2020-04-25) but not its week 24 (+ 174 days =
  2020-05-02, after as_of).
- Every cohort has a row for every step from 0 up to its last lived step, also a step in which nothing happened (a count
  or sum 0, a ratio over the cohort size).
- A cohort with no lived step has no row.
- The cohort size (`new_users`: the users of C) is the same in every step of C.
- The events counted in cell (C, k) are the events of the users of C on days of life in step k.

**3.6 Windows over dates** (SEMANTICS section 4, "With a window").

- "The last n days" of a row's day d are the days d − (n − 1) to d. A window reads days before the request's period when
  it needs them (the 7 days up to 2020-03-01 start on 2020-02-24).
- "Month to date" of a day d is the days from the first day of d's month to d.

**3.7 The previous period** (SEMANTICS section 4, the time shift).

- "The previous month" of a month row is the whole month before it.
- "The previous period" of a period of n days is the n days just before it.
- "The same days of the previous month" for a day d (month to date a month back) are the days from the first day of the
  month before to the day with d's day number in that month; when that month has no such day (30 March, a month back),
  to the last day of that month (29 February 2020). So 30 and 31 March 2020 both read 1–29 February.
- A change is (this − previous) / previous: empty when previous is 0 or empty.

**3.8 Without the top 1 %: trimming whales** (SEMANTICS section 6).

In each row of the breakdown separately:

1. Every user with at least one purchase counted in the row gets a score: the sum of the prices of their purchases
   counted in the row, rounded to 6 decimal places.
2. The threshold is the 0.99 quantile of those scores, interpolated: with the n scores sorted ascending, at position
   0.99·(n − 1) counted from 0, linear between the two neighbours.
3. A **whale** is a user whose score is above the threshold (strictly). Every row of a whale is left out of a trimmed
   measure, its numerator and its denominator alike: a trimmed revenue leaves out the whales' purchases, a trimmed
   count of buyers or of cohort users leaves out the whales themselves.
4. A user without a score in the row (no purchase counted there) is never a whale.

**3.9 Shares.** A share of a total is the row's value over the value of the same measure in the same row with the
named key added up (every value of that key, the other keys and the filters of the request kept).

**3.10 A session's or an order's own totals** (SEMANTICS section 1, "a dimension from a measure ... per").
Where a request classifies a session (a bounce, an abandoned cart) or an order (its number of items) by what it holds,
it counts **all the events of that session (order) in the whole data**, whatever the request's period: a session
that starts on 31 December and ends with a purchase on 1 January is a session with a purchase in a request about
December. The events or purchases then counted in the row are still only those of the row's period.

**3.11 A funnel** (SEMANTICS section 4, "A funnel's step").

A funnel has the steps view, then cart, then purchase, within 1 day, per a key (a user, or a session). For one key:

1. A **start** is a view event of the key whose day is in the request's period (and whose time + 24 hours is not
   after the end of as_of, which removes no start of these requests).
2. From a start at time t1, the cart step is the key's **earliest** cart event at a time ≥ t1 (t2); the purchase step is
   the key's earliest purchase event at a time ≥ t2 (t3). Events of the key are read over the whole data, not only the
   period. The start reaches the cart step when t2 exists and t2 ≤ t1 + 24 hours, and the purchase step when t2 and
   t3 exist and t3 ≤ t1 + 24 hours. Other events between the steps do not matter; an event at the same second as the
   step before it counts (≥).
3. The key is counted **once**, in the row of its best start: the start that reaches the furthest step; of several,
   the earliest (smallest t1); then (for a breakdown by category) the smallest category, a start without a category
   after any category.
4. `viewed` is the number of keys whose best start is in the row (a key with starts in two weeks is counted only in the
   week of its best start); `carted`, of those whose best start reached the cart step; `bought`, of those whose best
   start reached the purchase step.
5. A time to buy is t3 − t1 of the key's best start, in hours (a fraction: 90 minutes is 1.5), over the keys whose best
   start reached the purchase step.

With "the same product" (q11), only the start's product counts: t2 is the earliest cart of the key **of the start's
product** at a time ≥ t1, and t3 the earliest purchase of that product at a time ≥ t2.

## 4. The answer of a request

One CSV file per request, named `<id>.csv` (`q01_daily_traffic.csv`), UTF-8, comma separated, with a header line:

- the columns of the breakdown, in the order the request lists them, then the measures in the order listed;
- a date as `YYYY-MM-DD`; a step of life, an hour or a weekday as a whole number; a text as it is;
- an empty value as an empty field (nothing between the commas), whatever its type;
- a count as a whole number, any other number with at least 10 significant digits (no rounding to cents);
- a request with totals has one more column, `is_total`: `false` on every row of the breakdown and `true` on one more row,
  whose keys are empty and whose values are the request's measures over the whole request without the breakdown.

## 5. The requests

Every request reads the whole data with as_of 2020-04-30. "Period" names the days whose events are counted (rule 3.1
makes the rows of a calendar key from it); "cohort" names the first days of the users counted. The keys `day`, `week`,
`month` are the period of the event's day. Each measure is defined where it is first used; a later request that uses
the same name means the same thing.

### Traffic and sessions

**q01_daily_traffic.** How many people and sessions did the store have each day of November?
- by: `day`; period: 2019-11-01 .. 2019-11-30.
- `visitors`: distinct users with an event that day. `sessions`: distinct sessions among the day's events (a session
  spanning midnight counts on both days). `events`: all events of the day. `views`: view events of the day.

**q02_monthly_engagement.** How engaged are visitors month by month?
- by: `month`; period: 2019-10-01 .. 2020-04-30.
- `visitors`, `sessions` (of the month).
- `sessions_per_visitor` = sessions / visitors.
- `events_per_session` = the month's events that belong to a session / sessions.

**q03_active_users.** Daily, weekly and monthly active users through January, and their stickiness.
- by: `day`; period: 2020-01-01 .. 2020-01-31.
- `dau`: visitors of the day. `wau`: distinct users with an event in the last 7 days up to the day (rule 3.6).
  `mau`: the same over the last 30 days. `stickiness` = dau / mau.

**q04_session_quality.** How long are sessions, and how many leave after one event, week by week in December?
- by: `week`; period: 2019-12-02 .. 2019-12-29 (four weeks).
- `sessions`: distinct sessions with an event in the week.
- `bounce_rate`: of those sessions, the share whose whole session has exactly one event (rule 3.10: every event of
  the session in the data, also outside the week) = such sessions / `sessions`.
- `median_session_minutes`: for each session with an event in the week, the minutes from its earliest to its latest
  event **in that week** (seconds / 60; a session with one event in the week has 0); the median over those sessions,
  interpolated (with an even count, the mean of the two middle values).
- `avg_session_minutes`: the average of the same values.

**q05_traffic_by_hour.** When in the day do people browse and buy?
- by: `hour` (the hour of `event_time`, 0 to 23, UTC); period: 2020-02-01 .. 2020-02-29.
- `views`, `visitors` (distinct users with an event in that hour on any day of the period), `purchase_events`
  (purchase events), `view_to_purchase` = purchase_events / views.

### Conversion and funnels

**q06_category_conversion.** Which categories convert views into carts and purchases?
- by: `category` (of the event's product); period: 2020-02-01 .. 2020-02-29.
- `views`, `carts` (cart events), `purchase_events`; `cart_rate` = carts / views; `cart_to_purchase` =
  purchase_events / carts; `view_to_purchase` = purchase_events / views.

**q07_visitor_conversion.** What share of each week's visitors buys?
- by: `week`; period: 2019-12-30 .. 2020-03-29 (13 weeks).
- `visitors`, `buyers` (distinct users with a purchase in the week), `visitor_conversion` = buyers / visitors.

**q08_session_conversion.** What share of sessions ends in an order, month by month?
- by: `month`; period: 2019-10-01 .. 2020-04-30.
- `sessions`; `orders`: distinct sessions among the month's purchase events; `session_conversion` = orders / sessions.

**q09_user_funnel.** Of the users who viewed something, how many put a product in the cart and bought within a day?
- by: `week` (of the key's best start); period: 2020-01-06 .. 2020-02-02 (four weeks).
- The funnel of rule 3.11 per **user**: `funnel_viewed`, `funnel_carted`, `funnel_bought`, and `hours_to_buy`: the
  median (interpolated) of the times to buy of the users counted in `funnel_bought` of the row.

**q10_session_funnel.** The same funnel within a session, day by day for a week.
- by: `day` (of the session's best start); period: 2020-01-13 .. 2020-01-19.
- The funnel of rule 3.11 per **session**: the key is a session, and its events are the events with that session
  value (an event without a session is in no key): `session_viewed`, `session_carted`, `session_bought`.

**q11_product_funnel.** Which categories turn a view of a product into a purchase of that same product within a day?
- by: `category` (of the product of the user's best start); period: 2020-03-01 .. 2020-03-07.
- The funnel of rule 3.11 per user, holding the product: `product_viewed`, `product_carted`, `product_bought`.

**q12_abandoned_carts.** How many sessions put something in the cart and did not buy, and what was left in the carts?
- by: `month`; period: 2019-10-01 .. 2020-04-30.
- A session is **with a cart** when it has at least one cart event, and **abandoned** when it has at least one cart
  event and no purchase event; both judged on all the events of the session in the data (rule 3.10).
- `cart_sessions`: sessions with an event in the month that are with a cart. `abandoned_sessions`: sessions with an
  event in the month that are abandoned. `abandonment_rate` = abandoned_sessions / cart_sessions.
- `abandoned_cart_value`: the sum of the prices of the month's cart events whose session is abandoned.

### Revenue

**q13_monthly_kpis.** The monthly sales report, with the whole period in a totals row.
- by: `month`; period: 2019-10-01 .. 2020-04-30; **with totals** (section 4: the totals row is the seven months as
  one period, buyers and orders counted once over it).
- `revenue`, `orders`, `items`, `buyers`; `aov` = revenue / orders (revenue includes the purchases without a session,
  which are in no order); `items_per_order` = items / orders; `arppu` = revenue / buyers; `orders_per_buyer` = orders
  / buyers.

**q14_category_mix.** How is December's revenue split across categories?
- by: `category`; period: 2019-12-01 .. 2019-12-31.
- `revenue`, `revenue_share` = revenue / the revenue of every category together (the empty category included),
  `buyers`, `aov`.

**q15_top_brands.** The ten brands with the most revenue in the first quarter of 2020.
- by: `brand`; period: 2020-01-01 .. 2020-03-31; the 10 rows with the largest `revenue`, largest first. "No brand" is a
  brand here like the others (the empty brand is a row, rule 3.1, and may be among the ten). Two brands with the same
  revenue at the tenth place would leave the ten undefined; the data has no such tie (checked).
- `revenue`, `brand_share` = revenue / the revenue of every brand together (all of them, not only the ten), `buyers`,
  `items`.

**q16_brands_in_category.** In electronics and appliances, the five leading brands of March and their share of their
category.
- by: `category`, `brand`; period: 2020-03-01 .. 2020-03-31; only purchases of products whose category is
  `electronics` or `appliances`.
- `revenue`; `brand_share` = revenue / the revenue of every brand of the same category (in March);
  `brand_rank`: 1 + the number of brands of the same category with a larger revenue (equal revenues share a rank).
  Every (category, brand) with a purchase in March is ranked, the empty brand too.
- Only the rows with brand_rank ≤ 5 are in the answer.

**q17_order_value.** Average and median order value by month.
- by: `month`; period: 2019-10-01 .. 2020-04-30.
- `orders`; `aov`; `median_order_value`: the median (interpolated) of the orders' values, where an order's value in a
  month is the sum of the prices of its purchase events in that month (an order with purchases in two months has a
  value in each).

**q18_order_size.** How many orders have one item, two, three or four, five to nine, ten or more?
- by: `order_items`; period: 2020-01-01 .. 2020-03-31.
- An order's **number of items** is the number of purchase events of its session over the whole data (rule 3.10). Its
  `order_items` key is the lower edge of its bin: 1 (one item), 2, 3 (three or four), 5 (five to nine), 10 (ten or
  more). A purchase without a session has no order and no key (the row with an empty key; there are none in this
  period).
- `orders`: orders with a purchase in the period, by their key; `revenue`: the period's revenue of those purchases;
  `order_share` = orders / the orders of every key together.

**q19_weekday.** On which day of the week do people buy?
- by: `weekday` (1 = Monday ... 7 = Sunday, of the event's day); period: 2019-12-30 .. 2020-03-29 (13 whole weeks, so
  each weekday has 13 days).
- `revenue`, `orders` (distinct sessions among the purchases of that weekday in the period: an order with purchases on
  two weekdays counts in both), `buyers`, `visitors` (distinct users with an event of any type on that weekday).

### New and returning

**q20_new_and_returning.** How much of each month's revenue comes from new users, how much from returning ones?
- by: `month`, `stage_month`; period: 2019-10-01 .. 2020-04-30.
- A purchase is **new** when its month is the month of the user's first day, **returning** when it is a later month.
  `stage_month` holds `new` or `returning`.
- `revenue`, `buyers`, `orders`, each over the purchases of that month and stage (a user's purchases of one month all
  have the same stage).

**q21_buyer_lifecycle.** Each month's buyers: first-time, returning from the month before, or coming back after a pause.
- by: `month`, `lifecycle_month`; period: 2019-11-01 .. 2020-04-30. Counted from the **first purchase day**.
- For a user with a purchase in month M: **new** when M is the month of their first purchase day; else **returning**
  when they also have a purchase in month M − 1 (any purchase, whatever the request's period: November's returning
  buyers bought in October); else **resurrecting**.
- `buyers`: distinct users with a purchase in the month, by that label. Every combination of month and label is a row
  (rule 3.1), 0 where nobody is: each of the six months with each of the three labels, 18 rows.

**q22_new_users.** How many new users and new buyers arrive each week?
- by: `week`; period: 2019-11-04 .. 2019-12-29 (eight weeks).
- `new_users`: users whose first day is in the week. `new_buyers`: users whose first purchase day is in the week.

### Cohorts

**q23_cohort_kpis.** For each monthly cohort: its size, and how it converts and pays in its first week and month.
- by: `cohort_month`; no period, no cohort (every cohort month: October 2019 to April 2020).
- `new_users`: the users of the cohort (all of them, rule 3.4).
- `conversion_d7`: the share of the cohort's users with a purchase on days of life 0–6: such users / the cohort's
  users old enough for 7 days (rule 3.4). `conversion_d30`: the same for days 0–29.
- `arpu_d7`: the revenue of the purchases on days of life 0–6 of the cohort's users old enough / those users.
  `arpu_d30`: the same for days 0–29.
- `arppu_d30`: the revenue of days 0–29 / the users old enough with a purchase on days 0–29.

**q24_revenue_triangle.** The revenue triangle: per cohort month and month of life, revenue per cohort user, the share
who bought, and the cumulative revenue per user.
- by: `cohort_month`, `life_month` (rule 3.5, steps of 30 days); no period, no cohort.
- `new_users`: the cohort's users (the same in every step).
- `arpu`: the revenue of the cohort's purchases in the step / new_users.
- `conversion`: the cohort's distinct users with a purchase in the step / new_users.
- `cumulative_arpu`: the sum of `arpu` over the steps 0 to this one of the same cohort, which is the cohort's revenue
  in those steps / new_users (one denominator).

**q25_weekly_retention.** Of the users who arrived in each week of November, what share comes back in each later week?
- by: `cohort_week`, `life_week` (rule 3.5, steps of 7 days); cohort: 2019-11-04 .. 2019-12-01 (four weeks).
- `new_users`: the cohort's users. `active_users`: the cohort's distinct users with an event of any type in the step.
  `retention` = active_users / new_users (1 in step 0).

**q26_first_category.** Do users who arrive on a given category convert and pay differently?
- by: `first_category` (rule 2, a user's first category); cohort: 2019-11-01 .. 2019-12-31.
- `new_users`; `conversion_d30`; `arpu_d30` (as in q23; every user of these cohorts is old enough for 30 days).

**q27_repeat_after_first_purchase.** Of each month's first-time buyers, what share orders again within 30 days?
- by: `cohort_month`, where the cohort is the month of the **first purchase day**, and the days of life are counted
  from it (day 0 is the first purchase day); no period, no cohort.
- `new_buyers_d30`: the users whose first purchase day is in the month and is old enough for 30 days (rule 3.4,
  first purchase day ≤ 2020-04-01).
- `repeat_buyers_30d`: of those, the users with **two or more orders** among their purchases on days 1–30 counted from
  the first purchase day (orders: distinct sessions of those purchases).
- `repeat_rate` = repeat_buyers_30d / new_buyers_d30.

**q28_time_to_first_purchase.** How long does a new user take to buy for the first time?
- by: `cohort_month`; no period, no cohort.
- `new_users`; `eventual_buyers`: the cohort's users who have a first purchase day (at any time in the data);
  `avg_days_to_first_purchase`: the average over those users of (first purchase day − first day), in whole days (0
  when they bought on their first day); `median_days_to_first_purchase`: its median (interpolated).

### Without the whales

**q29_whales.** Revenue per buyer with and without the top 1 % of each month's buyers, and how much the top 1 % weighs.
- by: `month`; period: 2019-10-01 .. 2020-04-30.
- `arppu`; `arppu_no_whales`: the month's revenue without the whales' purchases / the month's buyers who are not whales
  (rule 3.8, scores = each buyer's revenue in the month); `whale_revenue_share` = 1 − (revenue without the whales /
  revenue).

**q30_cohort_arpu_trimmed.** The cohort's revenue per user in the first 30 days, with and without its whales.
- by: `cohort_month`; no period, no cohort.
- `arpu_d30` (as in q23); `arpu_d30_no_whales`: in each cohort month, scores = each user's revenue on days of life 0–29
  (users old enough only); the whales (rule 3.8) are left out of the revenue and of the users old enough:
  (revenue of days 0–29 without the whales) / (users old enough who are not whales).

### Time comparisons

**q31_month_over_month.** Revenue and buyers against the month before.
- by: `month`; period: 2019-11-01 .. 2020-04-30.
- `revenue`, `revenue_prev_month` (the revenue of the month before the row's: October's in the November row),
  `revenue_change` (rule 3.7), `buyers`, `buyers_prev_month` (the distinct buyers of the month before).

**q32_rolling_and_mtd.** March day by day: the day's revenue, the last 7 days, the month to date, and the month to
date of February at the same point.
- by: `day`; period: 2020-03-01 .. 2020-03-31.
- `revenue`; `revenue_7d`: the revenue of the last 7 days up to the day (rule 3.6); `buyers_7d`: distinct buyers of
  those 7 days; `revenue_mtd`: the revenue from 1 March to the day; `revenue_mtd_prev_month`: the revenue of the same
  days of February (rule 3.7: from 1 February to the same day number, 29 February for 30 and 31 March).

**q33_period_vs_previous.** The first 20 days of March against the 20 days before them.
- no breakdown (one row); period: 2020-03-01 .. 2020-03-20.
- `revenue`, `orders`; `revenue_prev_period`, `orders_prev_period`: the same over 2020-02-10 .. 2020-02-29;
  `revenue_change` (rule 3.7).

### Prices

**q34_catalog_prices.** At each month's end: how many products have a price, their average price, and how many prices
changed during the month, by category.
- by: `month`, `category` (of the product); period: 2019-11-01 .. 2020-04-30.
- `priced_products`: products with a price in force at the end of the month's last day (rule 2, "a product's price
  over time"). `avg_list_price`: the average of their prices in force then (empty with none).
- `price_changes`: price changes of the category's products at a moment in the month. `price_cuts`: those to a lower
  price than the price before.
- Rows (rule 3.1): every month of the period with every category found in any month, that is every category (the
  empty one included) with a product in force or a price change in some month of the period; where a category has no
  product in force and no change, the counts are 0 and the average is empty.

### Baskets and loyalty

**q35_cross_category_buyers.** In the first quarter, how many buyers bought both electronics and appliances?
- no breakdown; period: 2020-01-01 .. 2020-03-31.
- `buyers`: distinct users with a purchase in the period. `electronics_buyers`: of them, those with a purchase of a
  product of the category `electronics` in the period. `cross_buyers`: of them, those with purchases of both
  `electronics` and `appliances` in the period. `cross_buyer_share` = cross_buyers / buyers.

**q36_repeat_buyers.** What share of each month's buyers places two orders or more in that month?
- by: `month`; period: 2019-10-01 .. 2020-04-30.
- `buyers`; `repeat_buyers`: the month's buyers with two or more orders in the month (distinct sessions of their
  purchases in the month; a buyer whose purchases there have no session has 0 orders); `repeat_buyer_share` =
  repeat_buyers / buyers.
