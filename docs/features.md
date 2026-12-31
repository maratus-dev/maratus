# Features for machine learning

Point-in-time features and series. [Back to the README](../README.md).

*Experimental ([what that means](reference.md#the-core-and-what-is-experimental)).*

A model trained on what was known on a day must not see what came after it. A request as of a day reads no row dated
after it (`as_of`, [requests](requests.md)), and a feature table is that request answered as of each date of a list, in one statement:
every fact read up to that date, by the date each measure follows (a refund on the day of the refund):

```python
result = engine.features({"measures": ["revenue", "orders", "aov", "revenue@D30", "revenue@no_whales", "mrr"]},
                         dates=["2026-01-31", "2026-02-28", "2026-03-31"])
result.to_parquet("features.parquet")       # one row per customer and date, the notes in the file's metadata
```

The columns are `as_of`, the customer's key (the request's `by` when it gives one: per product, per country, none) and
the measures. Trims rank, shares divide and dimensions from measures count on the rows known on the date; a trim
ranks every customer of the date, as in the answer without the customer's key (`revenue@no_whales` is empty for that
date's whales only). A customer's row holds the customer's own value of each measure whatever measures stand beside
it: empty before it is a customer, while it is too young for a life window, outside a filter on its own dimensions. A
relative `period` ("last 30 days") counts back from each date. A calculation over the rows (`rank`, `shrunk`) sees
the rows of its own date only: a rate of 5 March is pulled towards the rates known on 5 March. One statement: where every measure is a plain sum, count, average, minimum, maximum or
distinct count (with filters, a life window or a window over dates), one scan of each fact answers all the dates; otherwise
(and where a fact reads its date from a table of groups, such as the customer's last purchase: it is another one as of each date)
the answers of the dates are stacked, the cost linear in the dates (`bench/features.py`); the rollups built are read, each cut at the date (one coarser than a day only
for a date that ends its period). A measure shifted forward and a value of the entity's next row (`next`) read
no row after the date either (the next row is empty until it is there). What the engine cannot see: a column written after its
row's date (an order's status) and a table without dates (a customer's country) are read as they are now. With DuckLake,
`snapshots={date: id}` reads every table as it was on each date, and `engine.lake_snapshots("lake", dates)` finds them.

A training set has a label per customer on a day of its own (the day it churned, the day it bought): give a spine of
(customer, date) pairs instead of `dates` (Feast's entity dataframe), and each customer is read as of the day before
its date, nothing of the label's day; keys the customer table does not hold are counted in a note. A customer without
rows up to its day has 0 orders and 0 revenue (`fill`, as MetricFlow's `fill_nulls_with: 0`), an empty average order
(a ratio of two zeros), and nothing at all before it is a customer (its anchor) or while it is too young for a life
window; a measure that reads other rows for it (a window over dates, a filter ignored) has what it reads, since the
spine's keys are rows of the answer; `"fill": false` leaves every such value empty. A spine of another key (products) names it in `by`. A large
spine stays in the database as a table:

```python
from maratus import SpineTable

train = engine.features({"measures": ["revenue", "orders", "revenue@D30"]}, spine=[[42, "2026-03-05"], [57, "2026-04-11"]])
train = engine.features({"measures": ["revenue", "orders"]}, spine=SpineTable("churn_labels", "customer_id", "observed_at"))
train = engine.features({"measures": ["carts", "carts@last(7, day)"], "by": ["product"]}, spine=[[3, "2026-03-05"]])
```

The columns are `spine_date`, `as_of` (the day before it), the key and the measures; `--spine TABLE,KEY,DATE` on the
command line. With DuckLake, `lake="lake"` (`--lake lake`) reads each day before a date of the spine in its own snapshot,
the spine's dates read from the table first.

For a forecasting model, `engine.series(request)` gives each series' history in the long format Chronos 2 and
AutoGluon read: `item_id` (the keys of `by` other than the calendar one), `timestamp`, the measures; up to the last
complete period on or before `as_of` (the week `as_of` cuts through would read as a drop: left out, with a note), each
item from its first period with a value:

```python
history = engine.series({"measures": ["revenue", "orders"], "by": ["country", "week"], "period": "last 104 weeks"}).df()
forecast = pipeline.predict_df(history, id_column="item_id", timestamp_column="timestamp", target="revenue", prediction_length=8)
```

```bash
python -m maratus features model.yaml shop.duckdb --request '{"measures": ["revenue", "aov"]}' --dates 2026-01-31,2026-02-28 --out features.parquet
python -m maratus series model.yaml shop.duckdb --request '{"measures": ["revenue"], "by": ["week"]}' --out history.parquet
```

Why so, and how Feast and the Databricks feature store do it: [docs/design/features.md](design/features.md).
