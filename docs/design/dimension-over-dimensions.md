# Design: a dimension over dimensions

The rules are in SEMANTICS.md, section 1 (a dimension's value) and section 8 (what is refused); the keys in
docs/reference.md (`dimensions`, a dimension over dimensions); tests in `tests/test_over_dimensions.py` and the
differential test.

## How others do it

| Tool | What it does | What we take |
|---|---|---|
| Looker, `sql: ${view.field}` in a dimension | a dimension's SQL may reference other fields, of its view or of a joined view; Looker adds the joins the references need; the LookML validator refuses circular references | references by name, the joins they need added, circles refused when the model is read |
| Cube, `{CUBE.column}`, `{other_cube.dimension}`, `sub_query: true` | a dimension reads columns and dimensions of its cube and of joined cubes; a subquery dimension is a measure of another cube per row of this one, and other members read it | a dimension over a dimension from a measure (the customer's number of orders) |
| Tableau, calculated fields and LOD expressions | a row-level calculation over fields; `CASE WHEN { FIXED [Customer] : COUNTD([Order]) } >= 10 ...` is the RFM segment | the segment as a value of each row, read from a value per customer |
| DAX, calculated columns | a column computed over the row's columns and `RELATED` ones; a column that reads itself through others is a circular dependency, refused | circles refused |
| MetricFlow, `dimensions: expr` | the expression reads the columns of its own semantic model only | (none: the gap) |

## Decisions

1. `segment: {expr: "CASE WHEN {frequency} >= 10 THEN 'frequent' ELSE 'other' END", description: ...}`: a dimension without
   `table` whose `expr` reads `{dimensions}`. It reads nothing else: a bare column is refused (a column of a table is a
   dimension of that table first, as in Looker a field references fields, not another view's columns).
2. It may read a dimension of a table (on the fact's row through the fact's joins), a dimension from a measure (per
   entity or per a key), a first or last value, a dimension of facts, another dimension over dimensions, and `{as_of}`.
   A dimension of a state is refused: its value is read at a row's time, and at its end for `read: ended`; a dimension
   over it is not built (a modifier's `where` reads a state today).
3. Its value on a row of a fact is its expression over the values the dimensions it reads have on that row, so a fact
   labels its rows with it when it reaches each of them once. A fact that does not reach one, or reaches one through a
   bridge (several values per row), has no link to it: empty, with the note `NO_LINK`, as for any dimension it does not
   reach; nothing is guessed (Looker would fan the row out).
4. `{as_of}` is the request's as_of, the same on every fact: a customer has one segment in a request, whatever fact
   counts it. (In a condition `{as_of}` stops at a fact's last day of data when that is earlier; a dimension is a value
   of the entity, not a cut of a fact's rows.)
5. An empty value is SQL's: `CASE WHEN {frequency} >= 10` sends a customer without a frequency to `ELSE`. The model
   says what empty means (`WHEN {frequency} IS NULL THEN 'none'`), as in Looker and Tableau.
6. A dimension over dimensions reads others at any depth; one that reads itself through others is refused when the
   model is read, with the circle written out (`a -> b -> a`).
7. Where it is read: `by`, `filters`, a modifier's `filters` and `where`, a measure's `where` and `expr`. It is
   no `per` (of a dimension from a measure, a state, a trim, a cap, a funnel), no funnel's `hold` or step condition, no
   `latest_end` of a fact of intervals, no role path (`role__segment`), and not in a rollup (a rollup holds the dimensions it
   reads). `values` refuses it: its values are what its expression gives.
8. Its value changes with as_of when it reads a dimension from a measure, a first or last value or `{as_of}`: a rollup's
   measure condition may not read it, as for those.

## Not built

- A dimension over a dimension of a state (the plan in force, combined with the country): when a model asks.
- A dimension over dimensions in a rollup: a rollup would hold it as a column of its own, computed when it is built.
- `values` of a dimension over dimensions: the values its expression gives on the facts' rows.
