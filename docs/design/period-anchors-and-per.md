# Design: a dimension of the request's period, an anchor per measure, `per` over several keys

The rules are in
SEMANTICS.md (sections 3 to 5); the keys in docs/reference.md (a dimension's `period`, a nested measure's `per` as a
list, the modifier `@anchor(name)`).

## How others do it

| tool | what it has | what we took |
|---|---|---|
| dbt MetricFlow, metrics as dimensions | a metric grouped by an entity, joined as a dimension; computed over all time, the query's time constraint not applied to it | the default stays: a dimension from a measure counts up to `as_of` |
| Cube, subquery dimensions | a measure of a joined cube as a dimension; `propagate_filters_to_sub_query: true` passes the query's filters into the subquery | `period: request` passes the request's period, and nothing else |
| Tableau, `{FIXED}` LOD | ignores the view's filters except context filters; a date filter put in context restricts the FIXED value | the same split: a period in context (`period: request`), the other filters not |
| DAX, dynamic segmentation | a measure per customer evaluated in the filter context of the report (`CALCULATE(..., ALLEXCEPT(...))`): the selected dates hold | the request's dates, the measure's own filters and modifiers |
| DAX, `USERELATIONSHIP` | several date relationships to one calendar, one active; a measure switches to another inside `CALCULATE`, for itself only | `@anchor(name)`: a measure (and a formula, going down to its measures) counts its lives from another anchor; the request's other measures do not change |
| Amplitude, Mixpanel | one starting event per chart | the request's `anchor` stays the default of every measure |
| Tableau, `{INCLUDE a, b : ...}`; Cube `add_group_by: [a, b]`; DAX `SUMMARIZE(t, a, b)` then `AVERAGEX` | a level of detail of several dimensions at once | `per: [class, moy]`: the groups are the combinations of values with rows |
| Tableau nested LODs, Cube multi-stage over multi-stage | an LOD inside an LOD, a stage over a stage | a nested measure over another nested measure: the inner one is a row of an inner answer as any formula |

## Decisions

1. `period: request | as_of` on a dimension from a measure; `as_of` (the default) keeps the rule of 5 Dec 2026: what a
   customer did up to `as_of`, whatever the request's period. `request`: the measure's rows in the request's period
   (with a time shift, in the shifted days), still up to `as_of`; without a period in the request, up to `as_of`.
   The request's filters and `by` do not reach it: a dimension is an attribute of the entity, and filtering what it
   counts by the request's own filters is a formula of the request, not a dimension. Tableau's context filter is the
   closest standard; Cube's `propagate_filters_to_sub_query` passes every filter, which here would make the value
   depend on the breakdown it is used in.
2. A life window is refused with `period: request`: it counts days from each entity's anchor, not the days of a period.
3. `@anchor(name)` names one of `entity.anchors`. The measure (a formula: each of its measures; a nested measure: its
   inner answer) is counted as in a request with `"anchor": name`, under the request's kept keys and filters, by an
   inner statement whose rows are the part's rows: one SQL statement still. A cohort dimension in `by` (`cohort_month`)
   is that of the measure's own anchor, as a calendar filters through the relationship `USERELATIONSHIP` activates.
   The anchor in use is no change (`@anchor(first_order)` under the default compiles to the same SQL). Two anchors on
   one reference are refused, as a measure counted from two days at once.
4. A dimension from a measure takes `@anchor` too (`first_d7: {measure: orders@D7@anchor(first_order)}` in a sign-up
   report); a dimension per value of another dimension (`per: session`) has no anchor and refuses it.
5. `per: [class, moy]` groups by every combination of values with rows. A row without a value of one of the keys is in
   no group (the rule of one key, kept for several; SQL's GROUP BY would keep a NULL group, Tableau's INCLUDE too: we
   keep the rule nested measures already had). `@total(class)` on such a measure with `class` in `by`: the value does not
   change along `class`, but its groups are still broken down by `class` (a brand's month against the
   average month of its class).
6. A nested measure over another nested measure is built: the inner answer is broken down by the outer `per` and the
   request's kept keys, as for a formula. A cycle is refused with the other cycles of measures.
7. The inner answer of a nested measure over a formula is broken down by the request's keys it keeps and by every key of
   `per`; its `@total` and `@by` choose those keys and are not applied again inside. Before, they were: `median_aov@by(country)`
   in a request by step of life lost the entity inside, and the median of each customer's aov was the aov of all of them
   (found by the differential test, now one of its examples; the reference evaluator had the same mistake).

## Left refused, with reasons

- A window over dates on a nested measure over a formula, or inside its formula: the inner statement has no row of the
  answer to end the window on; one statement per window end would be needed. Built
  (`docs/design/nested-contexts.md`): the inner statement is written after the answer's rows and reads their calendar
  keys, so one statement serves every end.
- A funnel's step or a state in the formula of a nested measure: their own statements are not built for a breakdown by
  an arbitrary `per`. Built (`docs/design/nested-contexts.md`): they were, the refusal was all that stood
  in the way.
- Steps of life as `per`: a step of life is a key of the answer computed from each row's anchor; as a group of an inner
  answer it would need the lived condition per step. Built (the same note): the inner answer has that
  condition, being an answer by a step of life.
- The merged `is_other` row of `min_group`: empty there, with a note. Built
  (`docs/design/nested-contexts.md`): the inner answer merges the small groups as the answer does.
- A dimension with a period of its own (`period: [2001-01-01, 2001-03-31]`) or relative to the request ("the three years before"): written as a modifier with dates today; a key when a model needs it.
