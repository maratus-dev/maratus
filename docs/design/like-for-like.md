# Design: like-for-like comparisons (`@same_entities`)

The rules are in SEMANTICS.md (section 3); the modifier in docs/modifiers.md; the notes in docs/reference.md.

## The problem

Retail reports same-store sales: the growth of the stores open in both years, because opening stores grows the total
and hides a fall of the old ones. The same holds for customers (the customers active in both months), products, regions.
`revenue@relative_change(-1, month)` compares what the two months hold; on the shop, February's revenue is +263 % over
January's because most of February's buyers had no order in January, and the customers who ordered in both months spent
1.5 % less.

## How others do it

(DAX Patterns read on the web, 21 Dec 2026; Tableau and Looker as they are known, not looked up.)

- DAX Patterns, "Like-for-like comparison" (daxpatterns.com/like-for-like-comparison): the stores open in *every* period
  selected in the report (`ALLSELECTED` of the date), one set for all the columns. The way it calls the best reads a
  snapshot table of each store's status per year (open, closed); without one, a second formula takes the stores with sales in
  every selected year, which it calls much more expensive.
- Tableau: a `FIXED` level of detail expression per store that flags stores with sales in both periods, the flag as a filter.
- Looker, SQL-first tools: a derived table or a measure filtered by an entity's first-sale date. The same-store test is often
  a date of the entity (a store open for 13 months), not the presence of sales.

All write the presence by hand for each measure; none does it as a word of the measure.

**Where this differs from DAX Patterns, on purpose.** A row compares two periods, so the pair form takes the entities present
in these two, not in every period of the answer: the change of March over February does not depend on whether the answer also
shows January. The price: the levels of several rows are of different entities, so they do not make one series, and the rows'
changes do not chain. `@same_entities(all)` is DAX Patterns' one set for all rows: the entities present in every
period of the answer, so the levels make one comparable series and their changes chain. Presence from a status of the entity
(open or closed per period) is `entity.present: <state fact>` in the model (22 Dec 2026): an entity is present in a period
when a row of the state fact is in force on a day of it, instead of a row of the measure's fact (the snapshot table of each
store's status that DAX Patterns calls the best way).

## Decisions

1. `@same_entities` is a modifier of the measure, in the vocabulary of README (an entity, a period). Bare, beside
   `@delta(n, unit)` or `@relative_change(n, unit)`, it takes its other period from that shift: the other modifiers hold on both sides
   (as `@paid`). With its period written, `@same_entities(-1, month)`, it stands next to a plain `@shift` or on one side
   only.
2. Present is a row of the measure's own fact on a date in the period (the recommendation of the brief), whatever the
   request's filters and the measure's modifiers. A filter changes which rows are summed, not which entities exist; as
   the lifecycle (PostHog's lifecycle: "returning" is any row of the fact in the period before), SEMANTICS section 5. The
   other definition, an attribute of the entity (an opening date), is a filter on that attribute, which the model has.
3. A cell is the period of the answer row's date key; without one the whole `period`. An entity is counted in a row if it
   has rows in the row's period and in the period moved into it. The total row is the whole period's comparison.
4. The set is read from the fact's table by a subquery (the pairs in both periods, `INTERSECT`), a condition of the
   instance, so everything the instance does (trim, noise, totals) sees only those rows; the subquery is a lookup
   (shared in the dialects that compute a CTE once).
5. Nothing silent: a note says the rule at compile time, and the statement `run` sends counts, in one more sub-select of its
   probe row, how many entities (in a cell) are counted and how many only one side had.
6. Refused where "present in a period" is not a row on a date: a fact without entity or date, a fact of intervals, a state;
   and where the rows are not the period's own: a life window, a window over dates, `@anchor`, a funnel's step, a nested
   measure; and `parallel(n, unit)` with the pair form, whose whole periods the same-days sets would not match.
7. `@same_entities(all)` reads the periods of the answer as the cells of the date key's grain in `period` up to `as_of`
   (without `period`, the cells in which the fact has rows; without a date key, the whole period). One set, the entities
   present in every cell; the total row is the whole period over that set; the note `SAME_ENTITIES_LEFT_OUT` counts the
   entities counted and those present in some periods only, left out of every row.
8. `entity.present: <fact>` names a state fact (a fact of intervals with an entity): presence is a row of it in force on a
   day of the period, up to `as_of`; the pair form moves those days as `@shift` moves them.
