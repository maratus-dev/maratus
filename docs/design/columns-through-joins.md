# Design: a fact's date and entity through its joins

The rules are in SEMANTICS.md, section 1 (columns through joins); the keys in docs/reference.md (`date`, `entity`). An ordinary normalised shop keeps the date of a line in its order, and
the person in the customers' table. A first-time user had to write four facts and the entity of the raw tables of a marketplace as tables given by SQL, five joins by hand, before the first measure.

## How others do it

| tool | a date or a key of another table |
|---|---|
| Cube | a proxy dimension: a cube's `time_dimension` whose `sql` is `{orders.created_at}`, the member of a joined cube; the join is added to the query |
| LookML | a dimension's `sql` may name a field of another joined view, `${orders.created_raw}`; the explore has the join |
| DAX, Power BI | `RELATED('Orders'[Date])`, a column computed on the many side; or the filter of the date table goes through the orders to the lines by the relationships |
| Snowflake semantic view | a dimension or a fact of a logical table may read a related table's; the relationship is declared |
| MetricFlow | a measure's time dimension and the entities are of its own semantic model: the column is copied upstream, in dbt |

## Decisions

1. **`{dimension}`, not `orders.bought_at`.** Every other place that reads a joined table already says so (a measure's `where`, `latest_end`, a column's `zone`), and a dimension has a name, a description and one way
   to be reached. A second way to write the same thing would need rules of its own.
2. **A column the engine adds to the table** (`model/joined.py`, `joined_sql.py`), `joined__order_date`, as it adds a session: the join is inside the table as every reader sees it, so `as_of`, the watermark, the data
   profile, contracts, rollups, features and the rows behind a cell have no word of joins. The prefix keeps it apart from a column of the table's own of the same name (`created_at` is in every
   table). In notes, in `check` and in listed rows it is the dimension's name again.
3. **A LEFT JOIN**: a line without its order keeps its price and has no date. An inner join, which every hand-written table of the first-time user had, loses it from every total without a word.
4. **One row per key** (safe-join.md) inside it too: an order written twice does not double its lines.
5. **Only what is read is joined.** A statement that needs the date and not the person joins the orders and not the customers (`groups_read.py` takes the unread columns out when the statement is there). Every CTE of a
   fact's rows carries its entity, asked for or not; one read through a join is empty where nothing but the carrying is found (`unread_entity.py`).
6. **The key of a table of groups may be such a value** (`per: "{person}"`), and its column is named as the dimension: in the raw tables of a marketplace no table has a row per person, only the orders, whose
   customers' rows name them.
7. **A distinct count of `{person}`** where the fact's entity is `{person}` reads the entity's own column, so an interval and a sample know it for one of the entities.
8. **Names ClickHouse reads apart from SQL**. The table's own rows have an alias of their own inside (`__of_items`): beside a measure named `items`, ClickHouse reads `items.*` as the parts of that column of the
   answer. And one SELECT makes one join: beside two, a column of the row that a joined table has too is named `items.order_id`, and nothing around finds it. So a value two tables away is read from the
   joined table with the values beyond it (`__to_orders`: its key and they), and a second way is joined around the first. DuckDB takes as long for either shape.
9. **Features, samples, experiments** (by hand in tests/test_joined_databases.py). Features without `by` go by the entity's key although a dimension has its name: the key of groups by
   `{person}` is that dimension's value. A date through a table of groups is another one as of each date, so such features are answered date by date, not in one scan (before, the earlier dates lost their rows). A
   stored sample keeps the values the joins gave. What an experiment cuts of the orders does not take the date from their lines.

## What a period costs

A period cannot cut the files or partitions of the lines: nothing in them says their date. It cuts the joined table, and the lines are read whole and matched with the orders left. DuckDB turns the LEFT JOIN
into an inner one under a period and pushes the days into the scan of the orders.

24 Dec 2026, DuckDB, 2 threads, best of three, seconds: 20 million lines of 6 million orders of 2 million customers' rows, two years, stored in the order of time.

| question | date and person copied on the line | through the joins | a table given by SQL | by hand |
|---|---|---|---|---|
| all by month | 0.53 | 1.08 | 1.77 | |
| one month by day | 0.04 | 0.13 | 0.10 | 0.11 |
| one month by the order's status | 0.09 | 0.19 | 0.16 | 0.12 |
| one month by the customer's city | 0.14 | 0.26 | 0.19 | |
| 30 days of life by cohort month | 2.27 | 3.09 | 3.38 | |

So a period of one month of twenty-four costs an eighth of the whole through the join and a thirteenth where the line has the date: on a huge table copy the two columns upstream.

A marketplace's raw tables (112,650 lines): 7 to 206 ms a question against 2 to 115 ms over the tables `prepare.py` shapes. The first-time user's 24 everyday questions: 1.59 s in all, 1.97 s over the
five tables of SQL he wrote, whose every reading joins the customers too.

## Not built

- A value beyond the entity when the entity itself is reached through a join; two dimensions in one key.
- A dimension of the joined table in `by` is joined once more beside the date's own join: 2.07 s for 0.98 by hand over the 20 million lines, 0.12 for 0.07 in one month. The SELECT of the fact's rows could
  read the date from the join it makes for the dimension; only where it makes every join of the columns it reads, before any join that names one of them.

*Where this page names a marketplace without a source, it is a dataset that is not published here: its numbers cannot be counted again from this repository.*
