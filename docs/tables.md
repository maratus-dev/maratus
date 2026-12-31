# Tables, joins, packs

Where the tables are, names from outside, dates and entities through joins, tables the model makes, roles, bridges, hierarchies, models built on others. [Back to the README](../README.md).

## Where the tables are

`con` is a DuckDB connection or a path to a DuckDB file. Without it the engine runs every query in a fresh
in-memory DuckDB, which is enough when the tables are files:
`Engine.from_file("model.yaml", tables={"orders": "read_parquet('orders.parquet')"})`.

A model table may also name the physical table it reads when that differs from its own name, with `source:`
(`tables: {orders: {source: sales.orders, key: order_id}}`, `tables: {orders: {source: lake.sales.orders}}` for a fact `orders`).
A `source` is a table's name of one to three identifier parts (`orders`, `sales.orders`, `lake.sales.orders`), never a
query, a function or a path; each part is quoted for the database. Joins, the data profile, `check`, contracts,
rollups, invariants, reconcile, packs and imported Ossie models read it, while requests, notes and errors keep the
model's names; a role reads its table's source. For a file or a subquery in Python, `tables=` is still the override
([why](design/sources.md)).

## Names from outside, and columns of the model's own

A model writes keys, joins, dates and entities as plain names. A table out of a spreadsheet, "Sales 2024" with a
"Client ID", gets them here: `source` takes the table's name in quotes, and `columns` gives each row a column written as
SQL over that row ([why](design/names-from-outside.md)).

```yaml
tables:
  sales: {source: '"Sales 2024"', columns: {client_id: '"Client ID"', sold_on: '"Sold On"'}}
facts:
  sales: {date: sold_on}
measures:
  revenue: {fact: sales, agg: sum, expr: '"Net Amount"'}      # quotes are fine in a measure's own SQL
  clients: {fact: sales, agg: count_distinct, expr: client_id}
```

The column may also be a value made of others, such as one key out of two (`line_id: "order_id || '-' || line"`), and is
then used like any column: a key, a join, a dimension, the `row_number` or `pairs` of a fact. It reads its own row only
(another table is a join or a table of groups), and takes a name the table does not have. A column named by a word of
SQL is written in quotes (`expr: '"group"'`). A plain name is written without quotes, so PostgreSQL reads `Client_Id` as
`client_id` and Oracle as `CLIENT_ID`: give a column created with capitals a name of your own in `columns`.

A join and a key are one column. To join by two, make the one column in `columns` on both sides
([design of a key of several](design/composite-keys.md)).

## Columns no request may read

E-mails, phones, names, tokens: `private` names them once, on their table, and nothing the model or a request says can show one.

```yaml
tables:
  customers: {private: [email, phone]}
measures:
  emails:    {fact: customers, agg: count_distinct, expr: lower(email)}    # counted: fine
dimensions:
  has_phone: {table: customers, expr: phone IS NOT NULL}                   # whether there is one: fine
  mail:      {table: customers, expr: email}                               # refused when the model is loaded
```

A private column is in no answer, filter, breakdown, list of values, row behind a cell, feature table, profile or error. It may be counted, joined by, be the
key of an entity (its rows then come without it), and be asked whether it is there. What is made of it (`columns`, `groups`, `union`, `sql`) or joined to it is
private too, without being listed. The MCP server does not even name it. A model that `extends` another adds to its list, and cannot shorten it but by leaving the table out.

`engine.check()` names the columns that look private by their names (`email`, `phone`, `api_token`, `first_name`) in a table that declares no `private`, with the line to write.
It is a warning: nothing is hidden by a guess, and a table with a list is taken as thought about.

This is a guard against a leak through a request, not a replacement of the database's rights: the statement runs as the role of its connection, so what nobody may
read is taken from that role ([the rules, and what other tools do](design/private-columns.md)).

## Dates and entities through joins

In a normalised schema a line has no date and no customer: its order has. Where a fact names the date of its rows
(`date`, `dates`, `time`, `from`, `to`, `last_day`) or a key of them (`entity`, `entities`, `per`), a `{dimension}`
stands for the value on the row this row reaches through its joins ([why](design/columns-through-joins.md)):

```yaml
tables:
  customers: {key: customer_id}
  orders:  {key: order_id, joins: {customers: customer_id}}
  items:   {joins: {orders: order_id}}
  persons: {groups: {of: orders, per: "{person}", columns: {first_at: {agg: min, expr: bought_at}}}}
entity: {table: persons, key: person, anchor: first_at}
facts:
  orders: {date: bought_at, entity: "{person}"}
  items:  {date: "{order_date}", entity: "{person}"}    # the date of its order, the person of that order's customer
dimensions:
  order_date: {table: orders, expr: bought_at}
  person:     {table: customers, expr: person_id}
measures:
  revenue: {fact: items, agg: sum, expr: price}
```

It may stand inside SQL too (`coalesce({approved_at}, {order_date})`). A row that reaches no row (a line whose order is
not there) has no value: no date, or no entity. It stays in the whole, it is in no period and no cohort, and the note
`ROWS_WITHOUT_DATE` or `ROWS_WITHOUT_ENTITY` counts such rows. A period cannot cut the lines themselves, only the table
they join, so on a very large table copy the date and the key upstream. The dimension the date comes from is joined once
more when a request breaks down by it too. A value beyond the entity's table is not read when the entity itself comes
through a join, and neither is a date with its own time `zone`.

## Tables made in the model

What would take a view or a table built upstream, the model can say itself; each is a part of the one statement.

**A table made of a fact's rows** ([why](design/tables-of-groups.md)): a log of events holds what an incident, an
order or a customer is. `groups` makes it, one row per value of a key, as of the request's day; it can be the entity's
table, and a fact can be dated by its columns (LookML's native derived table).

```yaml
tables:
  incidents:
    groups:
      of: log                              # the fact whose rows are grouped
      per: number
      order: [version, changed_at]         # what first and last go by
      columns:
        opened: {agg: min, expr: changed_at}
        resolved: {agg: max, expr: changed_at, where: "state = 'Resolved'"}
        state: {agg: last}
        updates: {agg: count}
entity: {table: incidents, key: number, anchor: opened}
facts:
  log: {table: incident_log, date: changed_at, entity: number}
  incidents: {table: incidents, date: opened, dates: {done: resolved}, entity: number}
```

`first` and `last` take the first or last row that has a value; `skip_empty: false` on the column takes the row as it is.

**Sessions by a pause** ([why](design/sessions.md)): the rows of one user no more than the pause apart are one
visit. A table of groups by the session says what each was:

```yaml
tables:
  users: {key: user_id}
  visits:
    groups:
      of: hits
      per: visit
      columns:
        started: {agg: min, expr: seen_at}
        landing: {agg: first, expr: page}
entity: {table: users, key: user_id}
facts:
  hits:
    table: hits
    date: seen_at
    entity: user_id
    sessions: {visit: 30 minutes}          # or {visit: {pause: 30 minutes, per: device_id, cut: day}}
    joins: {visits: visit}
  visits: {table: visits, date: started}
measures:
  visits: {fact: visits, agg: count}                               # each on the day it started
  active_visits: {fact: hits, agg: count_distinct, expr: visit}    # by the days it has rows on
```

Sessions are made of all the rows of the log before a request's period and filters, so neither cuts one in two.

**Episodes.** `sessions` of a fact of intervals puts the rows of one entity that overlap, touch or lie closer than a pause
into one (a stay with its transfers, a subscription and its renewals); `{agg: end}` is empty while one of them still
holds on `as_of` ([why](design/sessions.md)):

```yaml
tables:
  patients: {key: patient}
  episodes: {groups: {of: stays, per: episode, columns: {patient: {agg: min}, started: {agg: min, expr: admitted}, ended: {agg: end}}}}
entity: {table: patients, key: patient}
facts:
  stays: {table: stays, from: admitted, to: discharged, entity: patient, sessions: {episode: 1 day}}
  episodes: {table: episodes, from: started, to: ended, entity: patient}
measures: {episodes: {fact: episodes, agg: count, read: started}}
```

**Several tables of events read as one** ([why](design/unions.md)): a customer of two of them is counted once, the
first row and a funnel go across them, and the column named by `column` is a dimension.

```yaml
tables:
  trips:
    union:
      column: service
      columns: [picked, fare]
      parts:
        yellow: {table: yellow_trips, columns: {picked: pickup_at}}
        green: {table: green_trips, columns: {picked: pickup_at, fare: null}}
```

**A table given by SQL** ([why](design/sql-tables.md)), for what `groups` and `union` cannot say. Its key is
declared and checked; `as_of`, `period` and filters do not reach inside the query, and the answer says so. SQL that makes a
table's rows cannot use `{as_of}` (a model that does is refused when loaded).

```yaml
tables:
  orders: {key: order_id}
  refunds: {}
  nets:
    key: order_id
    sql: "SELECT o.order_id, o.day, o.amount - coalesce(sum(r.amount), 0) AS net FROM {orders} AS o
          LEFT JOIN {refunds} AS r ON r.order_id = o.order_id GROUP BY o.order_id, o.day, o.amount"
```

## Roles, joins and bridges

One table can play several roles. A campaign is the campaign of an order, and it is also the campaign that brought the
customer; "revenue by channel" means different numbers in the two roles. A role is a name in `tables` with
`table:` pointing at the physical table, joined by its own key:

- `entity.joins` are attributes of the entity kept in other tables. Every fact with an entity reaches them through the
  entity's row, so `revenue@D7` by `acq_channel` is the revenue of the customers each channel brought.
- A fact without an entity joins a role directly (`spend` joins `acq_campaigns` by its own `campaign_id`), so
  `cac` by `acq_channel` is the cost of a channel over the customers it brought.
- A table reached from one fact in two ways (directly and through the entity) is refused when the model is loaded:
  declare a role for one of them. A dimension a fact cannot reach makes the measure empty, with a note.

A table joins others too, so a fact reaches tables several joins away (a snowflake: order -> campaign -> agency):

```yaml
tables:
  campaigns: {key: campaign_id, joins: {agencies: agency_id}}
  agencies: {key: agency_id}
  acq_campaigns: {table: campaigns, key: campaign_id, joins: {acq_agencies: agency_id}}   # a role joins only its own
  acq_agencies: {table: agencies, key: agency_id}
dimensions:
  agency: {table: agencies}                                  # order -> campaign -> agency
  acq_agency: {table: acq_agencies, expr: agency}            # order -> customer -> campaign that brought them -> agency
```

The path is never guessed: a table reached in two ways, or again on the way (a circle), is refused when the model is
loaded, with both paths in the message, as Power BI refuses an ambiguous model.

A dimension is written once, on its table; a request reads it through another role of that table as
`role__dimension` (MetricFlow's entity path, `user__country`): `acq_campaigns__channel` is the channel of the campaign
that brought the customer, `acq_agencies__agency` its agency, in `by`, `filters` and `@total(...)` alike, with no
dimension written for that role. A role is one line in `tables`; the role names the path, since a fact reaches a table
in one way only. `describe` and the request's JSON Schema list these names.

A **bridge** has several rows per key: a product in several categories, a customer in several segments.

```yaml
tables:
  products: {key: product_id, joins: {product_categories: product_id}}
  product_categories: {bridge: product_id, joins: {categories: category_id}}
dimensions:
  category: {table: categories}
```

By `category`, an event of a product in toys and gifts is counted in both rows, once each, and once in the totals row
and in `@total(category)`: the rows add up to more than the total, and a note says so (`MANY_VALUES`), as DAX's
many-to-many relationships and Looker's symmetric aggregates count. A filter keeps a row when one of its values
passes, once; a filter and a breakdown on the same bridge read the same row of it (carts filtered to gifts, by
department: the department of gifts). With `every: true` each value must pass (Mixpanel's "all in list"):
`"filters": {"segment": {"not": ["vip"], "every": true}}` keeps the customers none of whose segments is vip, while
`{"not": ["vip"]}` keeps a customer in vip and in the newsletter too. A state is read the same way (`subscribers` by
segment: a subscription held on the day in each segment of its customer, once), and so is a funnel: a customer's best
start viewed a product in toys and gifts, so the customer is in both rows, once.

A **hierarchy** is a tree of any depth kept in one table: people and their managers, a chart of accounts, categories in
categories. Give the table a second role, every node above a row's node, from the column of the parent:

```yaml
tables:
  employees: {key: employee_id}
  managers: {table: employees, key: employee_id, hierarchy: {parent: manager_id}}
facts:
  sales: {date: sold_on, joins: {employees: employee_id, managers: employee_id}}
dimensions:
  name: {table: employees}
modifiers:
  own: {filters: {managers__distance: [0]}}
```

By `name` a person has their own sales; by `managers__name` the sales of everyone under them at any depth and their own,
each sale once in the row of every person above the seller and once in the total. `revenue@own` puts the own value beside it
in the same row, which is how a budget written on a department reads beside the sales of its people: `budget@own` is the
department's own line, `budget` the line with all the departments under it. The role has three dimensions of its own:
`managers__depth` (1 at the top; `"filters": {"managers__depth": [2]}` lists the heads of the second level, each with
everyone under them), `managers__distance` (0 the person, 1 the direct reports) and `managers__is_leaf`. A closure table
made elsewhere works too: `hierarchy: {closure: org_pairs, node: person, ancestor: boss}`. The levels are walked by a
recursive query inside the one statement, at most 100 of them (`max_levels: 20` says otherwise), so a circle in the data
ends; the data profile looks for circles, for a node with two parents and for a parent that is in no row, and every
answer that reads such a tree says so (`HIERARCHY_BROKEN`). Power BI writes the same with `PATH`, `PATHITEM` per level and
`ISINSCOPE`.

A bridge may carry a **weight** instead: `bridge: {column: product_id, weight: share}`. The rows are then split among
the values of the dimension by their share (Song, Rowen, Medsker and Ewen 2001, the weighting factor): a product 70/30 in
two categories gives 70 % of an order to one and 30 % to the other, a customer in several segments gives each its share,
and the members add up to the total. Additive measures (`sum`, `count`) are multiplied by the share; a formula of them
(a ratio such as AOV) works. The total row and `@total(category)` count each row once (weight 1); a filter on
the bridged dimension counts only the share of the values it keeps, whether or not the dimension is in the breakdown; a
row whose key has no row in the bridge is in the empty group with weight 1. When the weighted dimension is only filtered
(a request's `filters`, a filter modifier or the measure's own `where`) and is not among the keys (`by`,
`per`), `count_distinct`, `median`, `quantile`, `min` and `max` count each row with at least one passing member once,
with no weight, exactly as over a bridge without weights, while `sum` and `count` stay weighted in the same answer and
inside one formula (so a sum divided by such a count is a share over whole rows); the answer says so in the note
`WHOLE_ROWS`, naming the measures, the filter and the bridge. `avg` and `stddev` stay refused there, and the reason says
to write a formula of a sum and a count, which are both weighted. With the weighted dimension among the keys (`by`,
`per`), all except `sum` and `count` are refused (a weight has no meaning for them). Every answer that used weights for
a sum or count says so with the note `ALLOCATED`; a state, a funnel, a window over dates, a trim or a cap over a
weighted measure is refused with the reason for now. The data profile and `check` hold that the weights of every key add
up to 1 (within 1e-6):

```yaml
tables:
  products: {key: product_id, joins: {product_categories: product_id}}
  product_categories: {bridge: {column: product_id, weight: share}, joins: {categories: category_id}}
  categories: {key: category_id}
```

**Sharing a cost** that has no entity (ad spend) over the customers' attributes is a formula, SQLBI's budget
allocation: `spend@total(country)@ignore(country) * new_customers / nullif(new_customers@total(country)@ignore(country), 0)`
gives each country of a row its share of the row's spend by the new customers it brought; the countries of a month
add up to the month's spend. Shared per a key the cost has and the answer does not (each campaign's spend over the
countries of the customers *that campaign* brought, then summed), it is a nested measure over that formula, per the
campaign:

```yaml
dimensions:
  acq_campaign: {table: acq_campaigns, expr: campaign_id}
measures:
  spend_by_country: {expr: "spend@total(country)@ignore(country) * new_customers / nullif(new_customers@total(country)@ignore(country), 0)"}
  campaign_spend: {agg: sum, of: spend_by_country, per: acq_campaign}     # by country: each campaign's share, summed
```

A campaign that brought nobody has its spend in no country (its share divides by none), as SQLBI's allocation leaves it.
Design notes: [docs/design/joins.md](design/joins.md).

A **dimension of facts** says which fact a row comes from: store, catalog and web sales are three facts, and their
`channel` is a column none of their tables has. It is a value per fact, SQL over that fact's own table:

```yaml
dimensions:
  line_channel: {facts: {store_lines: "'store'", catalog_lines: "'catalog'", web_lines: "'web'"}}
measures:
  quantity: {expr: store_quantity + catalog_quantity + web_quantity}
```

By `line_channel`, each fact's rows fall in its own value, so `quantity` by channel and item is one ranked list of the
three channels (`rank(-return_ratio, line_channel)`), as a column of a union of the facts would give (Tableau's
Measure Names, a conformed `channel` of a star schema). A fact it does not name has no link to it (a note).

### A measure by another relationship

`via: {zones: dropoff_zone}` on a measure reads a table of dimensions by another join of its fact (a role), as DAX's
`USERELATIONSHIP` and Snowflake's `USING` do, so arrivals and departures by zone are one request over one table of trips;
a filter on the zone follows each measure's own way ([why](design/relationships.md)).

```yaml
tables:
  zones: {key: z}
  dropoff_zone: {table: zones, key: z}
facts:
  trips: {table: trips, date: day, joins: {zones: pickup_zone, dropoff_zone: dropoff_zone}}
dimensions:
  zone: {table: zones, expr: name}
measures:
  departures: {fact: trips, agg: count}
  arrivals: {fact: trips, agg: count, via: {zones: dropoff_zone}}
```

## Packs: a model built on another

*Experimental ([what that means](reference.md#the-core-and-what-is-experimental)).*

A **pack** is a ready model of a subject, in YAML, whose tables and columns are placeholders. A model of your own
names it in `extends`, says what your tables call its tables and columns in `map`, and has the pack's measures:

```yaml
extends: shop
map:
  orders: purchases                    # the pack's table: yours
  orders.customer_id: buyer_ref
  orders.order_date: bought_on
  orders.amount: net_cents / 100.0     # a column may be SQL over your table (not a key or a date)
  customers: clients
  customers.customer_id: client_no
  customers.first_order_date: first_buy
except: {measures: [median_customer]}  # entries of the pack left out
measures:
  revenue: {description: net revenue}        # an entry written again changes only the keys given
  refunds: {fact: orders, agg: sum, expr: refund_cents / 100.0}
```

Six packs ship with the library: `shop` (orders and customers: revenue, buyers, AOV, ARPU and the 30-day LTV,
retention, the repeat rate), `subscriptions` (a fact of intervals of each customer's price: MRR and ARR, subscribers,
new, reactivation, expansion, contraction and churned MRR, churn rate, NRR and GRR, each movement read from the
customer's previous row; the MRR at the start plus the movements is the MRR at the end in every row) and `acquisition`
(built on `shop`: ad spend, CAC and ROAS by the channel that brought a customer, the measure `cac_payback_month` and the saved request `cac_payback`:
the month of life in which each cohort's revenue per customer covers its CAC). `marketplace` has GMV, marketplace
revenue, take rate, active buyers and sellers (Etsy's 10-K definitions), `mobile_app` installs, DAU, WAU, MAU,
stickiness, sessions and N-day retention (GA4, Amplitude), `store_funnels` GA4's ecommerce events as funnels with
conversion and cart abandonment; their definitions and sources are in [docs/design/packs.md](design/packs.md).
`python -m maratus pack shop` prints `extends` and a `map` of every table and column the pack
reads, to fill in.

`extends` also takes a model file of your own (`base.yaml`, relative to the file), or a list (the later wins); a base
may extend another. The merge is LookML's: an entry of the base written again is refined key by key, mappings inside
(`joins`, a modifier's `filters`) merge, lists and values are replaced; `except` leaves entries out (an entry left out
and written again is replaced whole). The result is the model you would have written by hand for your tables, checked
as one: a map key the pack does not read, an `except` of a name it does not have, or leaving out a measure another uses
is refused, and an error says the file and the line where the mistake is, the pack's or yours. The design and the prior
art (LookML, dbt packages, Cube, Malloy): [docs/design/packs.md](design/packs.md).
