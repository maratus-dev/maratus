# Design: a model built on another, and packs

The keys are in docs/reference.md (`extends`, `map`, `except`); the code in
`src/maratus/extend.py`; the packs in `src/maratus/packs/`; the tests in `tests/test_packs.py` and `tests/test_packs_products.py`.

## How others do it

| tool | what it has | what we took |
|---|---|---|
| LookML `extends` | a new object copies the base's written parameters; a parameter of the extending object replaces the base's, except a few additive ones (`filters`, `link`, `action` of a field; `join` of an Explore); `extends: [a, b]`, the last listed wins; chains; `extension: required` for a base that is never used alone | the merge, the list and its order, chains |
| LookML refinements (`view: +orders`) | the same object changed in place from another file, parameter by parameter (a `description` added without repeating `sql`); applied in the order of includes; `final: yes` | an entry of the base written again is refined key by key, not replaced |
| dbt packages, `var()` | a package is a project installed by name; it reads `var('stripe_schema', 'stripe')`, a default the user's `dbt_project.yml` overrides; source `overrides:` rename a package's tables; `+enabled: false` turns a package's model off | the packs install with the library and are named; every table and column of a pack is a placeholder whose default is its own name |
| Cube `extends` | a child cube inherits the parent's measures, dimensions, segments and joins, lists of members are merged, `sql_table` overridden; a child view cannot remove an inherited member | merge by name |
| Malloy `extend` | `source: b is a extend { except: f1, f2 }` (or `accept:`, an allow list; not both), `rename:` | `except:` to leave entries out |
| JSON Merge Patch (RFC 7396), Helm values | mappings merged recursively, anything else replaced; `null` deletes | mappings merge, lists and plain values are replaced; `null` is not taken (below) |

## Decisions

1. **One key for both**: `extends` names a pack (`shop`) or a model file (`base.yaml`, relative to the extending file),
   or a list of them. Bases are merged in order, a later one wins (LookML); a base may itself extend another (the
   acquisition pack extends the shop pack).
2. **Merge**: a section's entries by name; a new name adds an entry; a name the base has refines it key by key (LookML
   refinements). Mappings inside merge the same way (`joins`, `steps`, a modifier's `filters`: additive, as LookML's
   `filters`); lists (`synonyms`, `examples`, a request's `measures`) and plain values are replaced, as in JSON Merge
   Patch. Top-level values (`name`, `as_of_lag`, `min_group`) are replaced.
3. **Removal is said in `except`**, by section (`except: {measures: [aov], dimensions: [country]}`), as Malloy's
   `except:`; the sections have their own names (a fact and a measure may both be `orders`), so the section is named.
   Every name must be in the base. An entry left out and written again is replaced whole, which is how a key of an entry
   is dropped (a `where` the user does not want). An empty entry (`aov:` with nothing) is refused with the `except`
   to write: in YAML it is a likely slip, and silently deleting a measure changes answers. Leaving out what another
   entry uses fails at load, the message naming the `except`.
4. **`map`**: `table: your_table` and `table.column: your column or SQL`, as the user's names for the base's
   (dbt's variables with the base's name as the default). A column the base reads as a name (a key, a date, an entity
   column, a join) maps to a column; an expression column may map to SQL (`orders.amount: total_cents / 100.0`), put in
   parentheses. The map is applied to the merged bases, after `except` and before the file's own entries, which are
   written in the user's names. A key of the map the base does not read is refused with what it reads (a typo would
   otherwise map nothing). A role is not mapped (its table is), and two tables of the base may not become one. A control's
   `{table}` follows the map, but SQL written by hand is not rewritten: a control reading a table whose column the map
   renames is refused, to be left out and written again.
5. **The result is the model one would write by hand** for those tables, checked as any model. An error says the file
   and the line: the file that writes the deepest part of what the error names (the key, not only its entry), the
   extending one when both do; an error in `extends`, `map` or `except` is in the file that has it.
6. **Packs ship with the library** (`src/maratus/packs/`, in the wheel), so `extends: shop` works after
   `pip install`, as a dbt package is named, not copied. A pack is YAML only. `python -m maratus pack shop`
   prints `extends` and a `map` of every table and column the pack reads, to fill in.

Not taken: `accept:` (an allow list: the packs are small), `rename:` of measures (a pack's names are its vocabulary;
`synonyms` add words), `final: yes` and `extension: required` (no model of ours is incomplete on its own; a pack loads
and runs on tables of its own names), templating of SQL (dbt's Jinja): a column mapped to an expression covers what the
packs need.

## The packs

- `shop`: orders and customers; revenue, orders, buyers, new customers, AOV, ARPPU, orders per buyer, ARPU (`@D30`:
  the 30-day LTV), retention (`@DAY30+`), the repeat rate (a dimension from a measure), the median customer, a trim.
- `subscriptions`: a fact of intervals of a customer's price (SEMANTICS section 10). MRR and subscribers at the end and
  at the start (`read: opening`), ARR, ARPA; the MRR movements of ChartMogul and of dbt's mrr-playbook: new (with
  returning customers), expansion and contraction from `previous_mrr`, churned = the MRR of rows that end minus those a
  change of price replaced; churn rate, MRR churn, NRR, GRR. Start + new + expansion − contraction − churned = end in
  every row, because `opening` + `started` − `ended` = `closing`. `previous_mrr` is a column computed upstream until the engine
  reads the previous row of an entity.
- `acquisition` (extends `shop`): campaigns and ad spend; spend, CAC, ROAS by the channel that brought a customer.
  Payback waits for its kind of measure.
- `marketplace`: orders of buyers from sellers. GMV, marketplace revenue (fees), take rate, items sold,
  buyers, sellers, active buyers and sellers of the last 12 months, GMV per buyer, new buyers. Definitions of Etsy's
  annual report (Form 10-K, FY2025, sec.gov): GMS is the sales between buyers and sellers, net of refunds and without
  fees; an active buyer or seller has bought or sold in the last 12 months; take rate is revenue over GMS. Here a
  seller is active with a sale (Etsy also counts a fee charged, which the pack has no table for).
- `mobile_app`: installs, users and sessions. DAU, WAU, MAU and stickiness (DAU / MAU) as in GA4
  (support.google.com/analytics/answer/12993725) and Amplitude's stickiness; installs as GA4's `first_open`; sessions
  and N-day retention as Amplitude's retention analysis. An active user here is a user with a session that day.
- `store_funnels`: GA4's recommended ecommerce events (`view_item`, `add_to_cart`, `begin_checkout`,
  `purchase`; developers.google.com GA4 events reference) as two funnels, each step within a day of the first; and cart
  abandonment as Amplitude's docs word it (`cart_add` without `checkout_completed` within 24 hours; a completed
  checkout is a purchase here).
