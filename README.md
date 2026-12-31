<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/img/hero-dark.svg">
    <img src="docs/img/hero-light.svg" alt="maratus: the semantic layer that looks before it leaps" width="720">
  </picture>
</h1>

<p align="center"><b>Your measures. Your database. No guesswork.</b></p>

maratus is a semantic layer in Python. You describe your tables and measures once, in a YAML file. A request
names measures, a breakdown and a period, and is compiled to **one SQL statement** that your own database runs: DuckDB,
PostgreSQL, ClickHouse, Trino, SQL Server or Oracle.

It is for the numbers that go wrong without an error: revenue in a customer's first 30 days, retention by cohort, a
share of a total, sums over tables of different grain.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/img/flow-hands-dark.svg">
    <img src="docs/img/flow-hands-light.svg" alt="A request goes in, one SQL statement goes to the database, the rows come back as an answer with notes" width="760">
  </picture>
</p>

**Why not dbt or Cube?** If they answer your questions, stay with them: they run on the cloud warehouses, serve many tools
and have years of use behind them. maratus is for questions about a customer's life. In dbt and in Cube the day of life, and whether a
customer has lived those 30 days at all, is SQL you write into every measure; here it is `@D30`.
[One report written in all three](bench/compare/README.md).

Status: early. The interface will still change. One person keeps it, in their free time: an issue gets an answer, not always the same day. DuckDB is the first database and the best tested;
[the others](docs/databases.md) are compared with it row by row, on the versions named there, before a release and not at every change.

## Install

Python 3.11 or newer, in an environment of your own (venv or conda):

```bash
pip install "maratus[duckdb]"
python -m maratus demo
```

The second line is the check: it prints five questions about a small shop, each with the SQL one writes first and its
wrong number. In a conda environment it is the same `pip install`; there is no conda package. From the sources:
`git clone` this repository, then `pip install -e ".[duckdb]"` in its folder. Every step:
[docs/install.md](docs/install.md).

## A number that looks right

Three customers, five orders, one question: how much does a new customer spend in the first 30 days, by the month
they came?

```python
import duckdb

con = duckdb.connect()
con.execute("""
CREATE TABLE customers (customer_id INT, first_order DATE);
CREATE TABLE orders (customer_id INT, day DATE, amount DECIMAL(10, 2));
INSERT INTO customers VALUES (1, '2026-01-05'), (2, '2026-01-20'), (3, '2026-03-20');
INSERT INTO orders VALUES (1, '2026-01-05', 100), (1, '2026-01-25', 50), (2, '2026-01-20', 30),
                          (2, '2026-03-29', 500), (3, '2026-03-20', 40);
""")
# the query one writes first
for row in con.execute("""
    SELECT CAST(date_trunc('month', c.first_order) AS DATE) AS cohort_month,
           sum(o.amount) / count(DISTINCT c.customer_id) AS spend_per_customer
    FROM customers c JOIN orders o ON o.customer_id = c.customer_id AND o.day < c.first_order + 30
    GROUP BY 1 ORDER BY 1
""").fetchall():
    print(*row)
```

```text
2026-01-01 90.0
2026-03-01 40.0
```

January 90, March 40: new customers seem to be worth less than half of what they were. They are not. The data
ends on 29 March and the March customer came on the 20th, so those 30 days end on 18 April. There is nothing to
compare with January yet.

The same question asked of a model. The model says what the tables mean:

```python
from maratus import Engine

engine = Engine.from_text("""
entity: {table: customers, key: customer_id, anchor: first_order}   # who has a life, and the day it starts
facts:
  orders:    {date: day, entity: customer_id}
  customers: {date: first_order, entity: customer_id}
measures:
  revenue:            {fact: orders, agg: sum, expr: amount}
  new_customers:      {fact: customers, agg: count}
  spend_per_customer: {expr: revenue / new_customers}
""", con=con)

engine.show(["new_customers", "spend_per_customer@D30"], by="cohort_month", as_of="2026-03-29")
```

```text
cohort_month  new_customers  spend_per_customer@D30
------------  -------------  ----------------------
2026-01-01                2                   90.00
2026-03-01                1                       —
note: revenue@D30, new_customers@D30: empty in the rows after 2026-02-28, the last cohort day old enough for D30 by as_of (2026-03-29): a cohort too young for the window has no value yet, not 0
```

March is empty, and the note says why: a cohort too young for the window has no value yet, not 0. Nobody wrote 30 days
into the model: `@D30` is a window on the measure, and `@D7` or `@D90` need no new line of YAML.
`print(engine.sql(...))` with the same arguments shows the one statement that ran.

The demo has four more of these: a join that counts revenue four times, an average of averages, a key that stands
twice in its table, monthly buyers added up into a quarter.

A model usually lives in a file, `Engine.from_file("model.yaml", con=con)`; a dict does as well (`Engine.from_dict`).
For a program or an assistant the same request is a dict, or JSON:
`{"measures": ["new_customers", "spend_per_customer@D30"], "by": ["cohort_month"], "as_of": "2026-03-29"}`.

## What it does

A modifier after `@` puts a measure into a context. On a formula it goes down to the measures inside it.

| in a request | what is counted |
|---|---|
| `revenue@paid` | revenue under a filter that the model calls `paid` |
| `spend_per_customer@D30` | the first 30 days of each customer's life, for the cohorts that have lived them |
| `buyers@shift(-1, month)` | the buyers of the month before, in the row of this month |
| `revenue@share(country)` | each country's part of the whole |
| `average_order@D30@no_whales` | modifiers chain: here without the largest customers of each row |

- **One statement you can read.** Tables of different grain, such as orders and ad spend, are counted apart and put
  side by side, so they cannot multiply each other's rows.
- **Notes.** What could not be counted, what was left out, which rows are not complete yet.
- **A refusal with a reason.** `unknown measure 'revenu'; did you mean revenue?`
- **Checks.** The engine counts repeated keys in the tables it joins, and `controls` in a model compare a request
  with SQL of your own.

## What it does not do

- It does not understand questions. A person or an assistant still chooses the measure, and can choose the wrong one.
- It does not know what your measures should mean. A measure defined wrong is computed wrong, the same way every time.
- It does not load or transform data, and it draws no charts. The tables stay where they are;
  [Excel, BI tools and web pages](docs/outputs.md) read the answers.
- It knows no users and no rights to rows: whoever may ask is answered from every row the connection can read. Give each
  group a connection of its own rights (row security or views in the database);
  [`private`](docs/tables.md#columns-no-request-may-read) hides columns, not rows.
- Snowflake, BigQuery and Databricks are not supported.

## Databases

DuckDB, PostgreSQL (plain or with pg_duckdb), ClickHouse, Trino, SQL Server and Oracle. The statement is written for
DuckDB and translated by [sqlglot](https://github.com/tobymao/sqlglot). You bring the connection:
`Engine.from_file("model.yaml", con=psycopg.connect(...), dialect="postgres")`. What differs from one database to the
next: [docs/databases.md](docs/databases.md).

## For an AI assistant

The same model can be served over MCP. The assistant reads the catalog and sends requests; it never writes SQL, and a
refusal tells it what it can ask instead.

```bash
pip install "maratus[mcp]"
python -m maratus demo --write shop                       # a model and a DuckDB file to try it on
python -m maratus mcp shop/model.yaml shop/shop.duckdb    # the server, on stdio
```

How to add it to a client, its five tools and what they cost in context: [docs/assistants.md](docs/assistants.md).

## Read on

- [The guide](docs/guide.md): from an empty folder to a cohort report.
- [The tour](docs/tour.md): a model built step by step, and where everything else is described.
- [The reference](docs/reference.md): every key of a model and of a request.
- [SEMANTICS.md](SEMANTICS.md): what each number means.
- [How it is tested](docs/development.md): against two reference evaluators in plain Python, on random requests.
- A first model from a dbt project, or from the queries people already ran: [docs/imports.md](docs/imports.md).
- [ROADMAP.md](ROADMAP.md): what comes next.

## If a number is wrong

That is the report I want most. `engine.rows(request, cell)` gives the rows behind a number and `engine.sql(request)`
the statement ([explaining a number](docs/explain.md)). Open an issue with a small model, a few rows you made up, the
request, what came back and what you expected: [CONTRIBUTING.md](CONTRIBUTING.md). A hole that lets a request read what it
should not goes to [SECURITY.md](SECURITY.md).

## Where the ideas come from

Most of this was worked out by others. The idea that a measure depends on its filters comes from DAX, and a measure as a
part of SQL itself from the paper "Measures in SQL" by Julian Hyde and John Fremlin. LookML and Malloy showed how to add
up two tables without counting a row twice, and MetricFlow which kinds of metrics people ask for.
[What other tools do, and what they do better](bench/compare/SURVEY.md).

The people behind the papers and the tools are thanked by name in [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md).

## License

[Apache License 2.0](LICENSE). The datasets the models of `bench/` read are not in this repository; their sources and licences are in [bench/SOURCES.md](bench/SOURCES.md). The photograph below is not under the Apache licence: it is Jürgen Otto's, under CC BY-SA 2.0, and the
resized copy here stays under CC BY-SA 2.0.

<p align="center">
  <img src="docs/img/maratus-volans.jpg" alt="A male Maratus volans, a peacock spider, facing the camera with its fan up and two legs raised" width="280"><br>
  <i>Maratus</i> is the peacock spider: a few millimetres long, eight eyes.<br>
  This one has just seen an average of averages.<br>
  <sub>Photograph: <a href="https://commons.wikimedia.org/wiki/File:MalePeacockSpider.jpg"><i>Maratus volans</i></a> by Jürgen Otto,
  <a href="https://creativecommons.org/licenses/by-sa/2.0/">CC BY-SA 2.0</a>; resized, under the same licence.</sub>
</p>
