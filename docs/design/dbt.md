# A draft from a dbt project (`dbt import`)

`target/manifest.json` (dbt 1.12, schema v12) is the one file that holds the models, the tests with their arguments, the constraints and
the semantic models. `semantic_manifest.json` and `osi_document.json` beside it have no tests; the project's YAML would need Jinja run.

## Decisions

1. **Proof, not names.** A key is what the project says is one: a constraint, a primary entity, a `unique` test over every row (one with `where` proves nothing of the rest). A column called `id` proves
   nothing. A `relationships` test proves that each value is found, not that it is found once: a join by it is read when the other column is that table's key, and is a note when it is not. That is the
   trap of a repeated key (KEY_REPEATED), made by hand.
2. **The loader decides.** A draft that does not load helps nobody. Joins are added one at a time where all together are refused (a second way to a table, a circle), and an entry the loader refuses is
   left out with the loader's own words, as an Ossie document's is.
3. **Two joins to one table are two roles**, neither of them the plain one: `buyer` and `seller` of an order, not a customer who happens to be the buyer.
4. **A metric is taken whole or not at all.** A filter that is read in part gives another number under the metric's name. What a filter on a date or on another metric means here is said in the note.
5. **MetricFlow's filter on an input is a modifier**, since both go down to the measures of a formula. Its `where` names dimensions only, as MetricFlow's templates do.
6. **No `entity`.** Which table is whose lives are counted, and where a life starts, dbt has no word for; every draft says so in a note.

Prior art: ostrict's `scaffold --from-dbt` (keys from `unique`, joins from `relationships`, the rest a list to decide); dbt itself infers a `primary_key` from tests and constraints. Not taken: sources (the
project's own models are what people ask), exposures, saved queries, versions of a model but the latest.

Tried on a project outside this repository (dbt 1.12.8, three semantic models, thirteen metrics, cohorts written as filters): two metrics and the measures behind the others are read and give the
tables' numbers; the other eleven, cohorts written as filters and their ratios, are notes: life windows and a trim say them here.
