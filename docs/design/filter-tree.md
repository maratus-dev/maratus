# Design: `or` and `and` in a request's `filters`, conditions over several dimensions

Built as a key of its own, `where`; part of `filters` now (below). The rules are in SEMANTICS.md (section 2, `or` and `and` in `filters`; section 4, the rows of an instance); the key in
docs/reference.md (request). The evidence: reports of a store with an OR across dimensions. A request's `filters` are one dimension each, joined by AND,
so each OR became a named modifier of the model: fine for known reports, heavy for an assistant asking a new question.

## What others do

| tool | how a query says "A or B" over two fields | values | an "ignore" of one field |
|---|---|---|---|
| Cube | `filters: [{"or": [{member, operator, values}, {"and": [...]}]}]`, nested; dimension and measure filters may not share one operator | structured, escaped by Cube | none per measure (a measure's own `filters`) |
| MetricFlow | `where: "{{ Dimension('a') }} = 'x' or {{ Dimension('b') }} > 5"`, several `where` joined by AND | SQL text written by the caller | none |
| Looker | `filters` are AND of one field each; OR across fields only in a custom filter, a Looker expression (`${a} = "x" OR ${b} > 5`) | an expression the user writes | none per measure |
| DAX | a filter on a table of tuples (`FILTER(CROSSJOIN(...), a = "x" \|\| b > 5)`, `TREATAS`): an arbitrarily shaped filter | the language's own literals | `REMOVEFILTERS(T[a])` takes column `a` out of the filter: the filter on the other columns stays, its shape lost |
| Malloy | `where: a = 'x' or b > 5` in the query language | the language's own literals | `all(...)`, `exclude(...)` on a measure |
| Snowflake semantic views | SQL `WHERE` over the view's dimensions | SQL text | none |

## What we took

1. **Cube's structure, our filter vocabulary in the leaves.** A condition is a mapping, all of whose entries must hold: a
   dimension -> a filter (values, `in`, `not`, `between`, `empty`), `or: [...]` or `and: [...]` of
   conditions, nested. No SQL text comes from a request (the design rule: values reach SQL only as escaped literals,
   names are checked against the model), as with Cube, unlike MetricFlow and Snowflake. An assistant writes it from the
   JSON Schema; a condition reads as in SQL (`and` of two `or`s of three mappings).
2. **One key, `filters`, as Cube has one.** Before, `where` stood beside it, and one word meant SQL in a model and a list of values in a
   request: an analyst wrote each in the other's place. Now `where` is always SQL and `filters` always dimensions and their values; `or` and `and` stand
   beside the dimensions, and every entry holds. A top `and` is split into its parts, each applied on its own, as a filter is.
3. **`@ignore(d)` takes the parts on `d` out, the rest holds** (DAX's REMOVEFILTERS on one column of a filter over
   several columns). A part on an ignored dimension is true for every row: `(DE and refunded) or (FR and paid)` reads
   as `refunded or paid` for `@ignore(country)`; an `or` with such a part cuts nothing. The alternatives were to refuse
   (no tool does) or to drop the whole condition (it would lift the other dimensions too, which `@ignore` does not name).
4. **Through a bridge, the condition is read on one row met through it**, as a filter is: an event of a product in
   two categories passes `category = toys or country = DE` once if one of its categories is toys; by category, it is
   counted under toys only (unless the country is DE).
5. **Where it is applied.** In the fact's CTE when every instance of the fact applies it whole (none ignores a part,
   it reads no dimension through a bridge, no dimension of a state for a state), so an index or a row group outside
   it is skipped; otherwise on the instances' rows, as a filter left to the instances.

## Not taken

- Comparisons other than `between` (strict `>`, `<`, `LIKE`) keep a modifier of the model. Strict bounds would go into the filter vocabulary for
  `filters` and `having` at once, when a model needs them.
- Conditions over two dimensions (`{current_city} <> {sale_city}`, `dep_count / vehicle_count > 1.2`) stay modifiers: SQL over dimensions is trusted text of the model, not of a request.
- A condition of one measure only (buckets of a price, a promotional share): that is a filter modifier.
- A condition inside a dimension from a measure (manufacturers with items of given attributes): its measure
  is counted in its own context, never the request's; the condition is a modifier of that measure.

