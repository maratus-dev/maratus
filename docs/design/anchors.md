# Design: several anchors per entity

The rules are in SEMANTICS.md, sections 1 and 2; the keys in docs/reference.md (`entity.anchors`, a
request's `anchor`). The design was decided.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| Amplitude, retention analysis | a "starting event" picked per chart (any event, or "New User"); the day a user triggers it is the cohort entry date, and "return on" / "return on or after" days count from it | the start of a life chosen per report, not per measure |
| Mixpanel, retention (`retention_type=birth`, `born_event`) | "first time" retention: a user is born on the first time they do the born event; "recurring" retention starts a cohort on every occurrence instead | the anchor is the first date per entity, one per entity, computed before the report (our `anchors` are columns) |
| PostHog, Heap | the same: a cohortizing (start) event per insight, first time or recurring | the same choice |
| DAX (`USERELATIONSHIP` in `CALCULATE`) | several date relationships to the calendar (order date, ship date), one active; a measure switches to another | not taken now: one anchor for the whole request; an anchor per measure is an open item for when a model needs it |
| MetricFlow, Cube, Looker, Malloy | no notion of a cohort or of a life's start: cohorts are written by hand as a derived table | — |

What the product tools do in their event stream ("the first time the user did X") a warehouse model does upstream: dbt
writes `signup_date`, `first_order_date`, `subscription_started_on` into the entity table. The engine reads columns
only, so an anchor is always one date per entity and a cohort is never ambiguous; Mixpanel's "recurring" retention (a
new cohort at every occurrence) is not an anchor and is not built.

## Decisions

1. `entity.anchors: {name: column}` lists the anchors; `entity.anchor` stays the default, written as a column (as
   before) or as a name of `anchors`. One name per column.
2. A request picks one with `"anchor": "signup"` for the whole request: every measure, the totals row, the dimensions
   from measures. The engine swaps the entity's anchor column before it compiles, so every rule that reads "the anchor"
   (cohort dates, `cohort`, life windows, steps of life, stages, the ranking of a trim, young entities of a dimension
   from a measure) reads the chosen column, and no rule needed a second version.
3. The entity table dated by the chosen anchor is the cohort size; the entity table dated by another column is an
   ordinary fact with an entity. So under `signup`, `new_customers@D7` (dated by the first order) counts the first
   orders in the first week after sign-up, a conversion, with nothing new in the model.
4. An unknown name is refused (with the closest name); a model without `anchors` refuses the key and says where other
   anchors are named. The answer's `dates` carry the anchor when the request named one.
5. The catalog lists the anchors (name, column, default), the request's JSON Schema has `anchor` as an enum, `describe`
   has a section for them, `check` reads every anchor column, controls and saved requests take `anchor` as any request
   key, and the invariants check the cohort and life sums again under every other anchor.
