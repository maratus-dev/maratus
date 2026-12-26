# Design: a measure by another relationship

The rule is in SEMANTICS.md, section 1 ("Another relationship"); the key in docs/reference.md (`via`).

A trip reaches the table of zones twice, by where it starts and by where it ends; the balance of arrivals against departures
by zone needs both in one key. Roles give two keys (`pickup_zone__zone`, `dropoff_zone__zone`), which no formula brings
together, so the model held the same table twice as two facts (NYC taxi, q17). The same shape: payer and payee, home and
away team, sender and receiver, billing and shipping address, the warehouse goods leave and the one they enter.

## How others do it

| system | the choice is made | without a choice |
|---|---|---|
| Snowflake semantic views | on the metric: `departures USING (flight_departure_airport) AS ...`; not on a derived metric, which is built of such metrics | two paths: an error |
| DAX | in the measure: `CALCULATE([x], USERELATIONSHIP(...))` turns an inactive relationship on, for the filters on that table too | the one active relationship |
| Cube, LookML, Malloy, MetricFlow | a join under another name (`alias`, `from`, `is`, an entity path): two different keys | the first path, or an error |

## Decisions

1. **On the base measure**, `via: {zones: dropoff_zone}`, beside `date`, which is the same choice for dates. A formula takes no
   `via`: it is made of measures that chose (Snowflake).
2. **The key names a table, the value a role of it** the fact joins. A role is this model's name of a relationship already, and
   the pair says which dimensions move: those of `zones` and of the tables behind it. The role's own dimensions stay.
3. **Everything the measure reads through the table moves**: `by`, `filters`, `{zone}` in its condition and value,
   modifiers. A filter on a zone keeps the departures from it and the arrivals to it (DAX: the relationship holds for the
   whole CALCULATE). A filter cut by one relationship for both would lose the arrivals from elsewhere.
4. **No default is invented.** When the fact joins only roles, a measure without `via` has no link to the table, as before. When
   it joins the table itself, that join is the default (DAX's active relationship) and `via` changes it for one measure.
5. **A trim's ranking measure keeps its own way**, as it keeps its own `date`: `brought@no_whales` ranks by `revenue` as
   `revenue` reads the channel. To rank by the same relationship name a measure that has it in `trim.by` (in DAX the outer
   filter that finds the outliers is evaluated outside the measure's own CALCULATE).
6. **Orphans are the relationship's own**: a trip to a zone the table does not hold arrives in the empty group, with
   `ORPHAN_ROWS`, so the balance over all groups is 0 only with that group.
7. **Built as a fact with other routes**, as a fact read by another of its dates is: the measures of the two relationships are
   scanned apart and stacked by `UNION ALL`, and nothing that reads a fact's routes needs to know of it.

Refused: a table that is no role of the same rows, a role the fact does not reach; the fact's own table and the entity's
(the entity of a row is who its cohort, trims and intervals are about: a payee is an entity of another fact); a bridge or
another key; a role reached only through the table itself; a `latest_end` that reads the table (the day a row ends is the fact's).

Not built: one scan for both relationships (two scans of a large fact, as for `date`); a choice in the request.
