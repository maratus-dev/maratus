# Design: a measure defined in a request, from the model's parts only

The code is in
`src/maratus/define.py`; the loader's own code for a measure entry (`model/load_measures.py`, `_measure`) builds the
measure, so a definition passes every check a model entry passes. Tests: `tests/test_define.py` (SQL by hand),
`tests/test_define_differential.py` (the reference evaluator), `tests/define_reference.py` (how the reference reads a
definition).

A request composes the model's measures (modifiers, `formulas`, nested measures) but could not make a new base measure:
"revenue of b2b only" without such a modifier, "the brands a user bought" (`brand` is a dimension and no measure counts
it), "the largest purchase". `define` names such measures for one request, from what the model declares; it never
takes SQL, so an agent still cannot write a statement around the layer.

```json
{"define": {"brands_bought": {"agg": "count_distinct", "of": "brand", "fact": "purchases"},
            "revenue_b2b": {"of": "revenue", "filters": {"segment": ["b2b"]}},
            "largest_purchase": {"of": "revenue", "agg": "max"},
            "best_customer": {"agg": "max", "of": "revenue_b2b@D30", "per": "entity"}},
 "measures": ["brands_bought", "revenue_b2b@D7", "largest_purchase", "best_customer"], "by": ["month"]}
```

## How others do it

| tool | a measure made in a query | from what | a filter on it | an existing name |
|---|---|---|---|---|
| Looker, custom fields | a custom measure in an Explore (a field of the query, saved with it) | a dimension and a type (count distinct, sum, average, min, max, ...), or "a filtered measure from another measure": the measure copied with filters added; not from a custom measure or a `type: number` measure | filters over the Explore's fields, as the UI's filters; a custom filter expression too | a new name |
| DAX, `DEFINE MEASURE` | a measure for the query's duration | any DAX expression over the model | `CALCULATE(..., filters)` | the query's definition replaces the model's ("testing measures before updating the model") |
| Malloy | `aggregate: n is count() { where: ... }`, `extend: { measure: ... }` in a query | any aggregate expression of the source | `{ where: ... }` on any aggregate ("filtered aggregates"); `ca_count is flight_count { where: orig.state = 'CA' }` keeps the measure and adds the filter | a new name |
| Cube, MetricFlow | none: measures and metrics are defined in the model only | — | a query's filters | — |
| Snowflake semantic views | `SEMANTIC_VIEW(... METRICS ...)` names the view's metrics; an expression over them in the outer SELECT | the view's metrics | the query's WHERE | — |

## What we took

1. **Looker's two kinds of custom measure, in the model's own keys.** `of` names a dimension (a custom measure from a
   dimension: `agg` says how) or a base measure (a filtered measure: the measure copied, its `filters` added to its `where`). The keys are
   the model's (`agg`, `fact`, `description`; `filters` as a filter modifier's; `of` and `per` as a nested measure's), so a definition is written as a
   model entry by replacing `of` with what it names (below): the draft is a real entry, the same measure.
2. **Malloy's filtered aggregate: a filter adds to the measure's own.** A definition of a measure keeps that measure's
   `where` and adds its own (AND), as Malloy's `flight_count { where: ... }` and Looker's filtered measure do.
3. **The request's own condition vocabulary, `filters`** (`docs/design/filter-tree.md`): a mapping of dimension -> values as
   in `filters` (`in`, `not`, `between`, `gt`, `lt`, `starts_with`, `empty`), or `or` / `and` of such mappings. Values
   reach SQL only as escaped literals; names are checked against the model. Not Looker's custom filter expression and
   not Malloy's or DAX's expressions: they are SQL-like text, which a request never carries.
4. **No redefinition** (DAX allows it): a name of the model refused. A request that silently gives `revenue` another
   meaning is the wrong number that passes; a new name says it is new.
5. **Not in the model** (Cube, MetricFlow): the answer says so in a note, and a command writes the definitions as a
   draft for a person to add to the model, where someone owns them.

## The keys of a definition

| key | value | meaning |
|---|---|---|
| `of` | a base measure (of the model or another definition), a dimension; with `per`, a measure reference | what is aggregated: the values a measure aggregates (its expression on its fact's rows, its `where`, `date`, `read`, `window`, `guard`), or a dimension's value on each row of `fact` |
| `agg` | `count`, `count_distinct`, `sum`, `min`, `max`, `avg`, `median`, `quantile(q)`, `stddev` | how: needed with a dimension and with `per`; a measure's own when absent (another one aggregates the same values another way: `{of: revenue, agg: max}`, the largest order); `count` alone counts the rows of `fact` |
| `fact` | a fact | the rows: needed with a dimension and without `of`; with a measure, its fact (another one is refused) |
| `filters` | conditions as the request's `filters` | only the rows where it holds, with the measure's own `where`; each dimension one the fact reaches |
| `per` | as a nested measure's `per` | a nested measure: `agg` over the values of `of` per entity, dimension, calendar grain, cohort key or step of life |
| `description` | text | what it means, carried into the draft |

How a definition becomes a model entry (`define.entry`):

| definition | entry |
|---|---|
| `{of: M, filters: C, agg: A}`, M a base measure | M's own keys (`fact`, `date`, `agg`, `expr`, `where`, `window`, `read`, `at`, `guard`), `agg: A` when given, `where: (M's) AND (C)` |
| `{of: D, agg: A, fact: F, where: C}`, D a dimension | `{fact: F, agg: A, expr: "{D}", where: C}` |
| `{fact: F, where: C}` (`agg: count` or none) | `{fact: F, agg: count, where: C}` |
| `{agg: A, of: R, per: P}` | `{agg: A, of: R, per: P}`: a nested measure |

`C` is written as a model condition: `{segment} IN ('b2b')`, `{price} >= 10 AND {price} <= 50`,
`({country} IS NULL OR NOT {country} IN ('DE'))`, `starts_with({brand}, 'sam')`, nested `AND` / `OR` in parentheses.
A part with `every: true` is `every(...)` around it (SEMANTICS section 2; SQL's aggregate `EVERY`, which DAX writes as
a count of the related rows that fail being zero): `every(({segment} IS NULL OR NOT {segment} IN ('b2b')))`. Through a
bridge it is read on all the rows a row of the fact meets, as a filter's `every` is, and so composes with `or` and
`and`; on a dimension with one value per row it is the part itself. A model's own `where` (of a measure or a filter
modifier) may write it too.

## What `of` may name

- **A base measure**: its values. Also a state (a measure of a fact of intervals: its `read` kept) and a measure that
  follows another date of its fact (`date` kept), and another definition's base measure (definitions may name one
  another in any order; a circle is refused).
- **A dimension** the fact reaches with one value per row: a dimension of a table, of a state (the value in force at the
  row's time), from a measure (its value for the row's entity), as a model's `expr: "{dimension}"`. A dimension reached
  through a bridge (several values per row) takes `count_distinct` only (SEMANTICS section 1): the instance's rows are
  met through the bridge and made distinct per row and value, as for a breakdown by it, so a filter on it leaves the
  values that pass (DAX's DISTINCTCOUNT of a filtered column). A dimension whose values are dates (`type: date`) takes
  `count`, `count_distinct`, `min` and `max` only.
- **Not a column**: a column is not a part the model declares; a dimension declares it (Looker's custom measures are
  made from dimensions too). An agent that needs a column asks for a dimension in the model.
- **Not a derived measure** (without `per`): Looker refuses a filtered measure of a `type: number` measure too. Its
  ratio filtered is its base measures defined filtered and a formula over them, or the formula with a `@modifier`.
- **Not a nested measure or a funnel's step** without `per`: their values are no rows of a fact.
- With `per`, `of` is a reference as in a nested measure of the model: any measure, with modifiers, a definition too.

Derived definitions are not built: `formulas` already are the request's derived measures, over definitions too.

## Its guard

A definition of a measure keeps the measure's `guard`: the guard against small samples still holds. Where the guard
names the measure itself (`guarded_orders >= 30`), it names the definition instead: a guard reads the measure's own
value, and the definition's is the filtered one.

## Refused, each with its message

Errors are those of a request (`QUERY_ERRORS`), prefixed by `define.NAME:`.

| refusal | code | message |
|---|---|---|
| `define` not a mapping of name -> mapping | BAD_VALUE | `define: expected a mapping of name -> definition ({"brands_bought": {"agg": "count_distinct", "of": "brand", "fact": "purchases"}})` |
| a name that is no name, an SQL word, a word of the calculations | BAD_VALUE | `define: 'x y' must be a name: letters, digits and _` |
| a name of the model (measure, dimension, modifier, parameter, axis key) or a column the answer adds | BAD_VALUE | `define.revenue: revenue is already a measure of the model: give the definition a new name (a request does not redefine the model's measures)` |
| an unknown key | UNKNOWN_KEY | `define.x: unknown key 'expr': of, agg, fact, where, per, label (a definition takes no SQL)` |
| an unknown measure or dimension in `of` | UNKNOWN_MEASURE | `define.x: of: unknown measure or dimension 'revnue'; did you mean revenue?` |
| an unknown fact | BAD_VALUE | `define.x: fact: unknown fact 'purchase'; did you mean purchases?` |
| an unknown dimension in `filters` | UNKNOWN_DIMENSION | as the request's, at `define.x.filters` |
| `of` a derived, nested measure or a funnel's step, without `per` | BAD_VALUE | `define.x: of: aov is a formula over measures: define its base measures (filtered) and write the formula in formulas` |
| `fact` other than the measure's | CONFLICT | `define.x: fact: revenue counts orders, not spend` |
| `agg` missing with a dimension or `per`; another `agg` without `of`; `agg` not of the list | BAD_VALUE | `define.x: agg: how to aggregate brand: count, count_distinct, sum, ...` |
| a measure that counts rows given another `agg` | CONFLICT | `define.x: agg max: orders counts rows and has no value to aggregate; name a dimension in of` |
| a dimension the fact does not reach | CONFLICT | `define.x: purchases has no link to segment` |
| another aggregation than `count_distinct` of a dimension reached through a bridge | CONFLICT | `define.x: agg: category has several values per row of events (through a bridge): count_distinct counts them, avg is not taken; else it is a breakdown or a filter, not a value of a row` |
| `filters` or `fact` with `per` | BAD_VALUE | `define.x: a nested measure counts of per group: put the condition on the measure under it (define it filtered and name it in of)` |
| nothing new (`{of: revenue}` alone) | BAD_VALUE | `define.x: the same as revenue: name revenue itself` |
| a check of the model's own (a state read by days with `max`, a circle) | BAD_VALUE | the model's message, prefixed by `define.x:` |

## The answer

The note `DEFINED` names every definition with what it is in words, and says it is in no model: "brands_bought
(count_distinct of brand over purchases), revenue_b2b (revenue where segment in (b2b)): defined by the request, in no
model; no one owns these definitions yet (the command `define` writes them for the model)". A defined measure is then
any measure: modifiers (`@D7`, `@shift`, trims, `@total`), `by`, `formulas`, `having`, nested measures over it, totals,
rollups (none holds it: read from the rows), `sample`, `intervals`; its rows never multiply another fact's, since it
is a base measure of one fact as any other.

## Where else it shows

- **The JSON Schema of a request** (`schema`; over MCP the topic `define` of `catalog`): the key `define` (names -> the keys above, `fact`
  and `agg` as enums, `filters` the request's conditions); without `formulas` and `define`, `measures` takes only the model's
  names.
- **`docs/reference.md`**: the key in the request's table, and a section `### definition`.
- **`describe`** (the markdown for an assistant's prompt) lists the request's keys: `define` among them.
- **MCP**: the `query` tool takes any request, `define` included; nothing else changes.
- **The nearest requests** (`nearest.md`): the names a request defines are known names (never "an unknown measure" to
  replace); `define` is never dropped (the question names its measures). A refused definition gets no alternatives:
  it is the request's own definition, as a formula is (BAD_FORMULA gets none), and its message names the part refused
  and the name probably meant.
- **A difference** between two requests merges their definitions as it merges their formulas (one name with two
  definitions is refused): `revenue` -> `revenue_b2b` is a difference whose measure differs.
- **The YAML draft**: `python -m maratus define MODEL --request JSON` and `Engine.define_yaml(request)` (also
  `define.draft(model, request)`) write the definitions as entries of `measures:`, in the model's own text (its
  expressions as written, not as read in a request's time zone). Adding them to the model gives the same answers
  without `define` (a test).

## The reference evaluator

`tests/define_reference.py` reads a definition its own way, sharing no code with `define.py`: the reference's
`Measure` of a base measure copied with its condition and `agg` changed, of a dimension (`{dimension}` as the value),
of the rows; a condition written as SQL over `{dimension}` placeholders by its own small writer; nested as a nested
measure of the model. The reference then evaluates the measure as any measure of the model, row by row.

`tests/test_define_differential.py` draws requests of the differential test with one or two definitions (a filtered or
re-aggregated measure, a dimension's values, a count of rows, a nested measure, one maybe over the other) and puts them
in place of one or two of the request's measures, with their modifiers. It draws only definitions the engine must
answer (refusals have their own tests): no bridge, a text dimension counted only (its min or max is no
number for `share` and formulas), dimensions and counts of facts of events only, not `spent_bins` (its lowest bin
starts at -infinity, which the reference's SQL over rows cannot write).

## Not built

- A sum or an average of a dimension with several values per row: it would depend on how the bridge is joined.
- A comparison of two dimensions; SQL of any kind.
- A definition that redefines a model's measure (DAX's "edit a measure before updating the model"): for a person
  testing a change, the model file is the place.
