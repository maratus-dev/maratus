# Design: the nearest answerable request, with a refusal

The code is in
`src/maratus/nearest.py`, `nearest_edits.py` (with `nearest_names.py`, `nearest_blocks.py`, `nearest_rewrite.py`) and `nearest_near.py` (the nearest dimensions), the tests in `tests/test_nearest.py`.

The engine already says why it cannot answer: a `QueryError` with a stable code, or a note (`NO_LINK`, `AFTER_AS_OF`)
on a measure it leaves empty. An agent that gets only the reason tends to write SQL around the layer, which is how a
wrong number gets out. A refusal now also carries the requests closest to the one asked that the engine *can* answer,
each a real request with one plain sentence of what it changes, so that the agent asks the user which one to run.

## How others do it

| tool | what a question it cannot answer gets back | what we took |
|---|---|---|
| Snowflake Cortex Analyst | a `suggestions` content instead of `sql` when the question is ambiguous or it "cannot answer the question due to missing information": a list of questions in words ("which company had the most revenue?") | a refusal carries alternatives instead of an answer; they are offered, never run |
| dbt MetricFlow | a group-by item a metric cannot reach is refused ("does not match any of the available group-by-items"), with `Suggestions:` taken from the items that metric *can* be grouped by, closest in spelling first; `mf list dimensions --metrics` lists them | a substitute is drawn only from what the measure reaches, and checked |
| Databricks, DuckDB | "Did you mean one of the following? [...]" for an unknown column, function, argument | several names, not one |
| Power BI Q&A, Tableau Ask Data (retired 2024) | a restatement of the question as understood, and suggested questions or other interpretations to pick from | each alternative is said in words, and the user picks |
| Cube | `Can't find join path to join 'a', 'b'`: the reason only | — |
| Looker, Malloy | a field the explore does not join is not offered; a name that is not defined is a compile error | — |

None of them checks an alternative by compiling it, and none offers anything but names for a dimension a measure cannot
reach or a window too long for the data. Our alternatives are whole requests, each compiled before it is offered.

## What a refusal is

1. A request refused with a `QueryError` (the codes of `QUERY_ERRORS`).
2. A request answered with a measure the engine leaves empty in every row of the breakdown: the measure's fact has no
   link to a dimension it reads (note `NO_LINK`), or every cohort the request counts is too young for its life window
   (note `AFTER_AS_OF`: `period` or `cohort` starts after the last cohort day old enough by as_of). The answer comes
   back as before, and the alternatives come with it. A measure empty only in some rows (a young cohort among older
   ones, `PARTLY_LIVED`) is an answer, not a refusal.

## Which refusals get alternatives

Every `raise` of `errors.py`, `request*.py`, `resolve*.py`, `features.py`, `statement.py`, `compiler.py` and `where.py`
falls in one of these groups.

| refusal | code | offered | why |
|---|---|---|---|
| an unknown request key (`metrics`, `group_by`, `dimensions`) | UNKNOWN_KEY | the key it probably is: spelling, and the words of MetricFlow (`metrics`, `group_by`, `order_by`, `where` is ours too) and Cube (`dimensions`, `timeDimensions`, `order`) | an agent coming from another layer writes their words |
| an unknown measure, dimension (in `by`, `filters`), modifier, anchor | UNKNOWN_MEASURE, UNKNOWN_DIMENSION, UNKNOWN_MODIFIER, BAD_VALUE (anchor) | up to three nearest names of that kind: the same word in other case, a synonym, a close spelling, a word of a `description`; the request with the word replaced | the existing `suggestion` names one; several, each compiled |
| an unknown word whose nearest name leaves the measure empty in every row (`spnd` by `country`: `spend` has no link to it) | the same | what the request of the right name is offered (the two rows below), the sentence saying the name, what is missing and the change; two of them before another name, the rest after every name | another measure, however it is spelt, is another question; the dimension is the nearer change |
| a dimension a measure cannot reach | note NO_LINK | another dimension the measure reaches, the closest first (below); the measure not broken down by it (`@total(d)`), or not cut by its filter (`@ignore(d)`); the request without that measure; without that dimension | for example `revenue@D30` by `brand` -> by `category`, which reaches the users |
| a life window no cohort of the request has lived | note AFTER_AS_OF (whole column) | the latest cohorts that have lived it (`period` or `cohort` moved back by whole months, else by its own length); the longest window every cohort of the request has lived | "the cohorts that have lived 30 days only" |
| `@share`, `@delta`, `@relative_change` without brackets, a modifier whose word was renamed | CONFLICT, UNKNOWN_MODIFIER | the request with the brackets that say what stood before the word, or with the new word | the same question, written so that it is read one way |
| modifiers or keys that do not go together | CONFLICT | the request without one of the things the error names: a key (`totals`, `subtotals`, `sort_groups`, `snapshot`, `sample`, `having`, ...; `min_group: false` for the model's), a modifier of the measure it names (a life window on a funnel's step, two windows, a trim of a state in a window) | "conflicting keys (drop one)"; the error names which, so only those are dropped |
| a value of a modifier that needs another key (`shift(1, period)` without `period`) | BAD_VALUE naming a measure | the measure without that modifier | as a conflict |
| a fact read only for a period | NEEDS_PERIOD | the request with `period`: the last `needs_period` days (30 when it has no length), or the asked period cut to that length; `@ignore(period)` dropped | the model's owner set the bound; the alternative keeps it |
| a malformed request: a wrong type, a date that is no date, `from` after `to`, a column named like a flag, `sort` on a column not asked | BAD_VALUE | nothing | the request is the agent's own mistake and the message says how to fix it; any "alternative" would guess what was meant |
| a formula of the request | BAD_FORMULA | nothing | the formula is the agent's own code |
| a limit (`MAX_MEASURES`, `MAX_VALUES`, `MAX_LIMIT`, `MAX_DATES`) | BAD_VALUE | nothing | the message says how to split; an alternative is one request, and a split is several (see "Open") |
| the arguments of `rows`, `change_by`, `difference`, `mix_rate`, `drivers`, `features`, `series`, `values` | any | nothing | they are the tool's own arguments, not the question; the request they take gets alternatives through `compile` and `query` |
| a date the engine counts outside the years 1 to 9999 | BAD_VALUE | nothing | not a question anyone asks |

## The closest dimension a measure reaches

For a dimension `d` on table `T` that a measure's fact cannot reach, the candidates are every dimension the fact
*does* reach (`Model.reachable`), and every `role__d` path of `d` (`roles()`), related to `d` by the tables:

| rank | relation | sentence |
|---|---|---|
| 1 | the same column of the same table in another role (`acq_channel` for `channel`; `first_products__brand` for `brand`) | "the same column of campaigns, read on acq_campaigns" |
| 2 | another column of the same table in another role | "another column of products, read on first_products" |
| 2 | a coarser level: `T` joins the candidate's table (`product_name` -> `category`) | "category is on categories, which products joins: a coarser level of product_name" |
| 3 | a finer level: the candidate's table joins `T` | "... a finer level" |
| 3 + n | n joins away from `T` (n at most 2), through the model's `joins` only (a path through a fact table joins unrelated things: a product and a country) | "... 2 joins away from customers" |

Within a rank, the candidate whose name is closer to `d` comes first. A dimension in none of these relations is never
offered: an unrelated breakdown answers another question.

## The ranking, and the bounds

Each candidate has a cost (1 for a name or a dropped key the error names, up to 6 for a dropped breakdown); they are
compiled cheapest first, ties in the order they were made. A candidate is offered when it compiles, no measure of it
is empty in every row (the same check as above), and it differs from the request. At most **3** are offered, at most
**24** compiled, within **2 seconds**; a shop request compiles in 1-3 ms, so the bounds hold with room. Nothing is
cached: the engine keeps no state between calls.

## The shape

```python
e.alternatives          # a QueryError's, computed when first read (a refusal costs nothing until then)
e.alternatives_to(r)    # of the request r as its caller wrote it, when compile_query got a changed copy (a server's cap on limit)
engine.nearest(request) # Nearest(refused=(Refusal(code, text), ...), alternatives=(Alternative(request, change, kind), ...), tried=n)
```

- `Alternative.request` is a request as JSON; `change` is the sentence; `kind` one of `name`, `dimension`, `whole`
  (`@total`), `unfiltered` (`@ignore`), `without_measure`, `without_dimension`, `without_filter`, `without_modifier`,
  `without_key`, `cohorts`, `window`, `period`.
- A request whose dates were counted from as_of (cohorts, a window) carries `as_of`, so that it means the same tomorrow.
- MCP: a refused `query` or `compile` ends its error text with a line `alternatives: [...]` (JSON: request and
  change); an answer with an empty measure has `alternatives` next to its notes; the `--refused` log has them per line.
  The server's instructions say: ask the user which one, never write SQL around the model.
- Command line: `python -m maratus nearest MODEL --request JSON` prints the refusal and the alternatives.
- `describe` tells an assistant without MCP the same rule.

## What is never offered

- An alternative that does not compile, or that leaves a measure empty in every row.
- A change of meaning without its sentence: every alternative says what it changes, including "without".
- An unrelated dimension (no relation of the table above), another measure for a measure that cannot be broken down
  (`carts` for `revenue` by product), or a value guessed for a filter.
- An alternative to a request that is malformed, to a formula of the request, or to a limit.
- Anything run: alternatives are compiled, never executed.

## A real case: the REES46 store model

`bench/store/model.yaml` (the 36 questions of `bench/store/SPEC.md`); questions an analyst of that store asks which the
model refuses, and what it offers (compiled only; `tests/test_nearest.py` holds them):

| asked | refused | offered, the nearest first |
|---|---|---|
| `new_users`, `conversion` by `brand` | users have no link to a product: both empty | by `first_products__brand` (the brand of the first product a user saw: the same column in its role); by `first_category`; without the breakdown |
| `new_users` by `category` | the same | by `first_category`; without the breakdown |
| `avg_list_price` by `first_category` | a price has no user | by `category` (the same column of products); by `brand`; by `product` |
| `revenue`, `price_cuts` by `hour` | a price change has no hour (`hour` is a dimension of events and purchases) | without `price_cuts`; `price_cuts@total(hour)`; without the breakdown |
| `retention@D7` by `cohort_week`, period 27-30 April, as of 30 April | no cohort is 7 days old | the period 21-24 April; `retention@D1` |
| `visitors` by `order_items` | an event is in no order | without the breakdown |
| `{"metrics": ["aov"], "group_by": ["category"]}` (MetricFlow's words) | unknown keys | `measures`, `by` |
| `sales` by `country` | neither is in the model, nor near a name | nothing: the model's owner adds a synonym or a dimension (the `--refused` log shows the question) |

## Measured

Shop and store requests: 1-14 ms for the whole search (1-7 candidates compiled), on the development machine. 300 requests
drawn by the differential test's strategy, two draws: 187 and 215 refused, 70 and 80 of them with alternatives (most of
the rest are random pile-ups of conflicts that no single edit removes), no crash, the slowest search 414 ms, and 886 ms
while a test run held the machine (3 measures with 2-3 modifiers each, a formula, subtotals, 24 candidates). The bound
of 2 seconds was never reached.

## Worked examples for an assistant

An alternative helps after a refusal; an assistant does better still when it starts from a request someone checked.

| tool | examples for its agent | checked how |
|---|---|---|
| Snowflake Cortex Analyst | verified queries: a question and its SQL, `verified_by`, `verified_at`, onboarding questions | by a person; evaluations run them as ground truth |
| Looker conversational analytics | golden queries: a question and its Explore query | by a person |
| Cube | certified queries: `user_request` and SQL, a library the agent may adapt | by a person |
| dbt / MetricFlow | saved queries: named metrics, group-by and filters, exported as tables | compiled with the project |

1. **What is an example.** A control of the model whose rows the engine gives on this database (it passed, now), and
   a saved request whose compile empties no measure (`NO_LINK`, `AFTER_AS_OF`): checked by a query written by hand or
   a number from outside, or kept to be written out. A control that differs or fails is no example; the
   draft's other readings (docs/design/drafts.md) never are.
2. **The shape.** Each: `name`, `kind` (`control`, `saved`), `question` (the control's or saved request's `description`;
   for a control without one, its name), `request` (as sent to `query`), `checked` (`its rows equal a query written by
   hand`, `its rows equal numbers from outside: <source>`, `saved in the model`). Requests, not SQL: the assistant
   writes requests (the rules of the design); a control's SQL stays in the model.
3. **Served.** The MCP tool `catalog` with `topic: examples` and `search` (the text in a name, question or measure, case aside; at most 50): the
   controls run once, on the first call, and their outcome kept for the server's life (a server reads one database;
   the engine keeps no state, the server's cache is its own); the note says how many controls are left out and why.
   `engine.examples(con, search)` gives the same list, running the controls each call.

Choices: controls run on the first call rather than at the start (built: a server starts at once;
the first `examples` waits for them) and a saved request an example when it compiles (built: it has no reference to
pass; it is the model's own request).

## Open

- A request over a limit could be offered split into several requests (the same numbers). Not built: an alternative
  is one request.
- A breakdown by a step of life with a measure counted by the date of its event could be offered the calendar key of
  the same grain (`month` for `life_month`); not offered now, as it changes what a row is.
