# What an assistant reads, and the tools it has

The guide is [docs/assistants.md](../assistants.md); code: `topics.py`, `catalog_steps.py`, `why.py`, `mcp_server.py`, `skills/measures/SKILL.md`.

## What was wrong

Before its first question an assistant read the whole catalog and the whole JSON Schema of a request. Of the shop (72 measures, 26 dimensions), in the
compact JSON the server sends:

| | before | after |
|---|---|---|
| the schema of a request | 72,927 (127,634 printed with indents) | 5,900 in the overview, 41,700 whole, for programs |
| the catalog | 36,300 | 5,800 of names with a line each |
| the list of the tools and the server's instructions | 15,100 (16 tools) | 8,700 (5 tools) |
| all of it | 124,400 characters, some 35,000 tokens | 23,500, some 6,700 |
| an answer of a search of drivers | 204,000, of them 186,000 of SQL | 5,800 |

These sizes are before the changes a real model led to (below). Today the overview, where how a request is written comes in words, is 11,800
characters for the shop and 10,500 for a model of 130 measures and 154 dimensions.

Half of the schema was the names of the dimensions, written out in the pattern of every modifier that takes them. Seven tools explained a change, told apart by
the engine's words (`mix_rate`, `drivers`, `revision`).

## Decisions

1. **Names first, the rest when asked for.** The dbt MCP server lists the metrics, then gives the dimensions of those named, then queries; Rill's lists its views,
   then gives one view's specification. Here the first step also holds how a request is written, as it is the same for every model and saves a turn.
2. **The short schema names nothing.** A name an assistant makes up is refused by the engine with the one meant, so the schema need not list them; that keeps
   it one size for a model of ten measures and of a thousand.
3. **A key is in the short schema or in one topic, never in both**, and a test holds the table of topics to the engine's list of keys, the functions of a formula to
   the parser's, and the parts of the catalog to the catalog's: what is added to the engine and told nowhere fails.
4. **What is left out is said.** A large model's overview says that it holds names only, or how many of them.
5. **One `why`, split by what differs in the question, not by the method.** Which two numbers: the period before, the number as sent, another request. What is
   asked: `groups`, `dimensions`, `mix`, `tree`, `definitions`. A parameter the question does not read is refused: passed over in silence, `volume` would be taken for used.
   The texts of notes and refusals that name an engine's method name the tool there; their codes are the engine's.
6. **The rows only one of two requests counts are `rows`**, not `why`: they are rows of the data, as those behind a cell.
7. **`compile` is `query` with `run: false`**, `explain` is `catalog` with a reference in `names`, the worked examples are a topic: each gave a part of what another tool gives.
8. **No SQL in an answer unless asked for** (`sql: true`). It told an assistant nothing it needs for the next step, and was the largest part of most answers.
9. **`difference_sql` stays a tool of its own**, because it is there only under `--allow-sql` (docs/design/difference.md, the risk).

## Counted without a model

Of the 241 requests that answer the questions of twelve fields, 197 are written from the short keys, 43 with one topic, one with
two; each fits the schema it was written from, and each of its names stands in the overview. This says that nothing is missing, not that a model will find it.

## What a real model did with it

A small model (claude-haiku-5.5) was asked 57 questions five times each. Its transcripts, 285 through the server, changed this:

1. **A refusal says what to write, not only what is wrong** (`misread.py`). 204 calls were refused; 43 of them chose a cohort by `filters: {cohort_month: ...}` and were told that the
   dimension is unknown, though it stands in the catalog's own list of keys. 30 wrote the word `formulas` among the measures, 11 a period as `{from, to}`, which the refusal
   itself seemed to ask for ("two dates, from and to").
2. **`cohort` is among the keys everybody reads**: it was the most missed key.
3. **How a request is written comes in words, not as a JSON Schema**: the overview was read again at every turn and made up half of all that was read. The patterns and the shapes of
   values are for programs (`engine.short_schema()`). `calendar` has each period once and the prefixes that go before it. The list of the tools goes without the titles the
   package adds.
4. **A count says its condition**: `late_orders`, `delivered_orders` and `orders` had one line, "count of rows in orders".
5. **A value per entity names the entity**: `delivery_days per customer_unique_id of persons`. "Per entity" was read as "per order".
6. **`examples` is offered only by a model that has some.** Four runs in ten asked for them in vain.
7. **The way of thinking is said**: a ready measure whose words differ from the question does not answer it, and a doubt that a request can settle is a request to send. All
   five runs of one question handed in a ready measure (two orders within 90 days, of one day too) for "ordered again on a later day": two wrote the doubt beside it, two said that the day was another.

8. **The server says when a month is not over** (`so_far.py`). In a second asking the model set 14 days of April against the whole of March in seven runs of ten, the like-for-like
   number written beside it. The answer had no word on it: the days were right. The note is the server's alone, beside an answer whose last row, or whose `period`, as_of
   cuts; whether the engine's own answers should have it is open.

**A value that counts a part of a cohort stays in the answer** (`PARTLY_LIVED`). The question was put again: should an assistant see it unasked? In the 24 runs that had
the note the model passed it on in 23, with the last day counted, and in the 24th the number was not from that measure. The value is right for those it counts, as an analyst
gives it; Amplitude and Mixpanel show such a cell with a mark. An empty cell would hide a number that is known, and a request that asks for the finished rows alone has
`complete(x)`. The note now begins with "not finished" and says what to do with the number.
