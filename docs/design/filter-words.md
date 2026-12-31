# Design: strict comparisons and a prefix in the filter vocabulary

The rules are in SEMANTICS.md (section 2, the table of a filter's parts; section 8, refused); the keys
in docs/reference.md (`filters`, `having`, filter modifier). The need: a report keeps the sales with a price above 500 (strict) in an OR with a zip and a state, another the customers whose buying potential starts with `Unknown`. Both were modifiers of the model with SQL in `where`, which a
request (an assistant's) cannot write. `between` is closed on both ends, so `> 500` on a price was `between: [500.01,
null]`, wrong for a value with more decimals.

## What others do

| tool | greater / less | a prefix | case |
|---|---|---|---|
| Cube | `gt`, `gte`, `lt`, `lte` (`values: ["500"]`) | `startsWith`, `notStartsWith`, `endsWith`, `contains` | `startsWith` and `contains` are case-insensitive LIKE |
| PostHog | `gt`, `gte`, `lt`, `lte` on a property filter | `icontains`, `regex` | `icontains` ignores case |
| Looker | filter expressions `>500`, `[10, 20)` (open and closed ends) | `FOO%` | case-insensitive on most databases |
| Tableau | range filters with open ends | `STARTSWITH(string, substring)` in a calculation | as the database compares |
| MetricFlow, Snowflake semantic views | SQL in `where` | `LIKE 'x%'` | as SQL: case-sensitive |
| Mixpanel, Amplitude | "is greater than", "is less than" | "contains", "starts with" | ignore case |

Every tool with a structured filter has words for the strict comparisons; most have a prefix. The word names differ;
Cube's are the shortest (`gt`, `lt`), PostHog's are the same.

## What we took

1. `gt` and `lt`, Cube's and PostHog's words, a value each: `{"price": {"gt": 500}}`. They sit next to the other
   parts of a mapping (`{"gt": 0, "lt": 10, "not": [5]}`), all of which must hold, as `between` does. `gte` and `lte`
   (added: people and assistants who know `gt` write them, and were refused) are read as `between` with an
   open end, so everything that reads a filter knows one form of them; beside a `between` they are refused.
2. `starts_with`, a text or a list of texts (one of them must begin the value): Cube's `startsWith` in our snake case,
   SQL's `LIKE 'Unknown%'`. It is written `starts_with(x, 'Unknown')` (DuckDB, PostgreSQL's `starts_with`, ClickHouse's
   `startsWith` through sqlglot), so a `%` or `_` in the value is a character, not a wildcard: the value reaches SQL as
   an escaped literal and means what it says.
3. **Case as written**, as SQL's LIKE and as `in` compares (`DE` is not `de`), not as Cube's case-insensitive
   `startsWith`: a filter of this engine compares values as they are, and the dimension's `examples` show how they are
   written. Whatever the case: `case_sensitive: false` beside the texts, Looker's parameter and Cube's
   `caseSensitive`, for `in` and `not` too; both sides in small letters, the request's in Python letter by letter (its
   whole-text `lower()` has a last sigma of its own), the column's by the database's `lower()`.
4. Everywhere `filters` reach: a request's `filters`, under `or` and `and` too, a filter modifier of the model, and `having`
   (`gt`, `lt` on a measure's number). `starts_with` is refused in `having` (a measure is a number) and `gt`, `lt` on a
   flag (true or false). `empty: true` next to any of them is refused, as next to `in` and `between`: it would keep
   nothing.
5. `ends_with` and `contains`, Cube's and Snowflake's words, as `starts_with`: a text or a list of them, `%` and `_` letters.
6. A row without a value fails `gt`, `lt` and `starts_with`, as it fails `in` and `between` (SQL's NULL comparison).

