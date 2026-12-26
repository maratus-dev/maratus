-- Synthetic data of an online shop for examples/shop/model.yaml: campaigns, orders, customers, ad spend.
-- Nothing here comes from a real system. Make a DuckDB file of it:
--     python -c "import duckdb; duckdb.connect('shop.duckdb').execute(open('examples/shop/data.sql').read())"
CREATE TABLE campaigns AS
SELECT i AS campaign_id, CASE WHEN i <= 3 THEN 'paid' ELSE 'organic' END AS channel,
       CASE WHEN i < 6 THEN 1 + i % 2 END AS agency_id      -- across the channels; the last campaign has no agency
FROM range(1, 7) t(i);

-- Agencies that run the campaigns: a table two joins away from an order (order -> campaign -> agency).
CREATE TABLE agencies AS SELECT * FROM (VALUES (1, 'Northwind'), (2, 'Bluefin'), (3, 'Idle')) t(agency_id, agency);

CREATE TABLE orders AS
SELECT o AS order_id,
       c AS customer_id,
       1 + CAST(hash(o, 7) % 6 AS INTEGER) AS campaign_id,     -- per order: a customer's orders come from different campaigns
       DATE '2026-01-01' + CAST((c * 37) % 90 AS INTEGER) + CAST((o * 7919) % 40 AS INTEGER) AS order_date,
       round((5 + CAST(hash(o, 3) % 20000 AS INTEGER) / 100.0) * CASE WHEN hash(c, 4) % 53 = 0 THEN 40 ELSE 1 END, 2) AS amount,
       CASE WHEN hash(o, 5) % 10 = 0 THEN 'refunded' ELSE 'completed' END AS status,
       -- recorded from February, by one customer in four: a month, a day or a customer can have orders and no tip at all
       CASE WHEN hash(c, 11) % 4 = 0 AND (c * 37) % 90 + (o * 7919) % 40 >= 31 THEN CAST(1 + hash(o, 12) % 500 AS INTEGER) / 100.0 END AS tip
FROM (SELECT o, 1 + CAST(hash(o, 6) % 400 AS INTEGER) AS c FROM range(1, 5001) t(o));

CREATE TABLE customers AS
SELECT customer_id, min(order_date) AS first_order_date, first(campaign_id ORDER BY order_date, order_id) AS acq_campaign_id,
       CASE WHEN hash(customer_id, 9) % 15 <> 0                -- some customers without a country: filters must say what they do with them
            THEN (['DE', 'FR', 'US'])[1 + CAST(hash(customer_id, 8) % 3 AS INTEGER)] END AS country,
       -- the day of sign-up, a second anchor: up to 44 days before the first order (so in another month for many), or
       -- for one customer in eight after it (an order as a guest, then an account): those orders are before that anchor
       CASE WHEN hash(customer_id, 50) % 8 = 0 THEN min(order_date) + CAST(1 + hash(customer_id, 51) % 20 AS INTEGER)
            ELSE min(order_date) - CAST(hash(customer_id, 51) % 45 AS INTEGER) END AS signup_date
FROM orders GROUP BY customer_id;
-- the moment of the sign-up, for an axis counted in hours: a time of the sign-up day
ALTER TABLE customers ADD COLUMN signup_at TIMESTAMP;
UPDATE customers SET signup_at = signup_date + to_minutes(CAST(hash(customer_id, 52) % 1440 AS BIGINT));

CREATE TABLE ad_spend AS
SELECT c AS campaign_id, DATE '2026-01-01' + CAST(d AS INTEGER) AS day, 50 + CAST(hash(c, d) % 100 AS INTEGER) AS cost
FROM range(1, 4) a(c), range(0, 130) b(d);

-- Visits of the site: a few events each (a view, a cart, a purchase) at times minutes to hours apart, some across a day;
-- most events of a visit are about its product, every third about another one.
CREATE TABLE events AS
SELECT row_number() OVER (ORDER BY v, k) AS event_id, customer_id, v AS visit_id, 1 + CAST(hash(v, k, 16) % 6 AS INTEGER) AS campaign_id,
       t0 + to_minutes(CAST(k * (hash(v, k, 13) % 420) AS BIGINT)) AS event_time,
       (['view', 'view', 'cart', 'purchase', 'cart'])[1 + CAST(hash(v, k, 14) % 5 AS INTEGER)] AS event_type,
       1 + CAST(CASE WHEN hash(v, k, 18) % 3 = 0 THEN hash(v, k, 17) % 5 ELSE hash(v, 17) % 5 END AS INTEGER) AS product_id
FROM (SELECT v, 1 + CAST(hash(v, 11) % 400 AS INTEGER) AS customer_id,
             TIMESTAMP '2026-01-01 00:00:00' + to_minutes(CAST(hash(v, 12) % (100 * 24 * 60) AS BIGINT)) AS t0,
             unnest(range(0, 1 + CAST(hash(v, 15) % 6 AS INTEGER))) AS k
      FROM range(1, 1501) t(v));
-- A visit where two products are looked at the same minute: the cart of the first product and the view of the second
-- at 10:10, a purchase of the second only. Holding the product, the customer carted and did not buy.
INSERT INTO events VALUES (5150, 112, 1501, 1, TIMESTAMP '2026-02-10 10:00:00', 'view', 1),
                          (5151, 112, 1501, 1, TIMESTAMP '2026-02-10 10:10:00', 'cart', 1),
                          (5152, 112, 1501, 1, TIMESTAMP '2026-02-10 10:10:00', 'view', 2),
                          (5153, 112, 1501, 1, TIMESTAMP '2026-02-10 10:30:00', 'purchase', 2);
-- A visit where two products are viewed at the same second and each is carted and bought, at other times: holding the
-- product, two starts tie, and the time to convert is the shorter one of each (to the cart: product 2, to the purchase:
-- product 1). A view of a third product at the second of a purchase is not between the cart and the purchase.
INSERT INTO events VALUES (5154, 113, 1502, 2, TIMESTAMP '2026-02-12 10:00:00', 'view', 1),
                          (5155, 113, 1502, 2, TIMESTAMP '2026-02-12 10:00:00', 'view', 2),
                          (5156, 113, 1502, 2, TIMESTAMP '2026-02-12 10:20:00', 'cart', 2),
                          (5157, 113, 1502, 2, TIMESTAMP '2026-02-12 10:40:00', 'cart', 1),
                          (5158, 113, 1502, 2, TIMESTAMP '2026-02-12 11:00:00', 'purchase', 1),
                          (5159, 113, 1502, 2, TIMESTAMP '2026-02-12 11:00:00', 'view', 3),
                          (5160, 113, 1502, 2, TIMESTAMP '2026-02-12 11:30:00', 'purchase', 2);

-- Products of the events, and their categories: a product may be in several categories (a bridge table, several rows
-- per product), or in none; one pair is written twice. Two categories of one product may share a department.
CREATE TABLE products AS
SELECT * FROM (VALUES (1, 'Lamp'), (2, 'Kite'), (3, 'Atlas'), (4, 'Mug'), (5, 'Puzzle')) t(product_id, product_name);
CREATE TABLE product_categories AS
SELECT * FROM (VALUES (1, 1), (1, 3), (2, 1), (3, 2), (3, 3), (5, 2), (5, 2)) t(product_id, category_id);
CREATE TABLE categories AS
SELECT * FROM (VALUES (1, 'toys', 'kids'), (2, 'books', 'culture'), (3, 'gifts', 'kids')) t(category_id, category, department);

-- Segments of the customers: a customer may be in several, in none, or in one twice (a bridge behind the entity).
CREATE TABLE customer_segments AS
SELECT customer_id, segment FROM customers, (VALUES ('vip', 5), ('newsletter', 3), ('b2b', 7)) s(segment, m)
WHERE hash(customer_id, segment) % m = 0
UNION ALL SELECT customer_id, 'vip' FROM customers WHERE hash(customer_id, 'vip') % 5 = 0 AND customer_id % 4 = 0;

-- Subscriptions: a plan holds from started_on until ended_on, that day not included (empty: still open). Some end on
-- the first day of a month (held up to the day before only), some customers change plan on the day the old one ends,
-- and the legacy plan has no start or end at all after 2025: it is in force in months without any event of its own.
CREATE TABLE subscriptions AS
WITH f AS (
    SELECT c, DATE '2025-12-15' + CAST((c * 13) % 120 AS INTEGER) AS s1, 5 + CAST(hash(c, 22) % 70 AS INTEGER) AS len,
           CASE WHEN hash(c, 21) % 2 = 0 THEN 'basic' ELSE 'pro' END AS plan
    FROM range(1, 401) t(c) WHERE hash(c, 20) % 4 <> 0),
one AS (
    SELECT c, plan, s1 AS started_on,
           CASE hash(c, 23) % 6 WHEN 0 THEN NULL
                WHEN 1 THEN CAST(date_trunc('month', s1 + len) + INTERVAL 1 MONTH AS DATE)
                ELSE s1 + len END AS ended_on
    FROM f),
two AS (
    SELECT c, CASE WHEN plan = 'basic' THEN 'pro' ELSE 'basic' END AS plan, ended_on AS started_on,
           CASE WHEN hash(c, 26) % 3 = 0 THEN NULL ELSE ended_on + 10 + CAST(hash(c, 27) % 50 AS INTEGER) END AS ended_on
    FROM one WHERE ended_on IS NOT NULL AND hash(c, 25) % 2 = 0),
legacy AS (SELECT c, 'legacy' AS plan, DATE '2025-12-20' AS started_on, CAST(NULL AS DATE) AS ended_on FROM range(1, 8) t(c))
SELECT row_number() OVER (ORDER BY started_on, c, plan) AS subscription_id, c AS customer_id, plan,
       CASE plan WHEN 'basic' THEN 10 WHEN 'pro' THEN 25 ELSE 5 END + CAST(hash(c, plan) % 5 AS INTEGER) AS mrr, started_on, ended_on
FROM (SELECT * FROM one UNION ALL SELECT * FROM two UNION ALL SELECT * FROM legacy);
-- The tier of each plan: a table the subscriptions join (two plans share a tier).
CREATE TABLE plans AS SELECT * FROM (VALUES ('basic', 'entry'), ('pro', 'premium'), ('legacy', 'entry')) t(plan, tier);

-- Support tickets, open from opened_at until closed_at (a time of day: a ticket holds on every day it touches). Some are
-- still open, some closed exactly at midnight (not held on that day), some closed the moment they were opened (no day).
CREATE TABLE tickets AS
SELECT t AS ticket_id, customer_id, opened_at,
       CASE hash(t, 32) % 7 WHEN 0 THEN NULL
            WHEN 1 THEN CAST(date_trunc('day', opened_at) AS TIMESTAMP) + to_days(CAST(1 + hash(t, 33) % 5 AS INTEGER))
            WHEN 2 THEN opened_at
            ELSE opened_at + to_minutes(CAST(hash(t, 34) % (5 * 24 * 60) AS BIGINT)) END AS closed_at
FROM (SELECT t, 1 + CAST(hash(t, 30) % 400 AS INTEGER) AS customer_id,
             TIMESTAMP '2026-01-01 00:00:00' + to_minutes(CAST(hash(t, 31) % (100 * 24 * 60) AS BIGINT)) AS opened_at
      FROM range(1, 301) x(t));

-- A wallet: the balance after each change holds until the customer's next change (several changes on one day: the
-- last one holds at the end of the day).
CREATE TABLE wallet AS
SELECT customer_id, changed_at, balance FROM (
    SELECT w, 1 + CAST(hash(w, 40) % 120 AS INTEGER) AS customer_id,
           TIMESTAMP '2026-01-01 00:00:00' + to_minutes(CAST(hash(w, 41) % (90 * 24 * 60) AS BIGINT)) AS changed_at,
           CAST(hash(w, 42) % 50000 AS INTEGER) / 100.0 AS balance
    FROM range(1, 601) t(w))
QUALIFY row_number() OVER (PARTITION BY customer_id, changed_at ORDER BY w) = 1;

-- Currencies: an order is paid in one, and a rate (US dollars per unit) holds from its day until the next rate of the
-- same currency. EUR has rates on some days only, from 5 January, and they move every time: an order of 1-4 January in
-- EUR has no rate, an order on a day without a rate takes the last one before it. GBP has no rate at all.
CREATE TABLE currencies AS SELECT * FROM (VALUES ('USD', 'US dollar'), ('EUR', 'euro'), ('GBP', 'pound sterling')) t(currency, name);
CREATE TABLE fx_rates AS
SELECT 'USD' AS currency, DATE '2025-12-01' AS day, 1.0 AS usd_per_unit
UNION ALL
SELECT 'EUR', DATE '2026-01-05' + CAST(d AS INTEGER), round(1.0 + CAST(hash(d, 60) % 400 AS INTEGER) / 1000.0, 3)
FROM range(0, 130) t(d) WHERE hash(d, 61) % 3 <> 0;
ALTER TABLE orders ADD COLUMN currency VARCHAR;
UPDATE orders SET currency = CASE WHEN hash(order_id, 62) % 10 = 0 THEN 'GBP' WHEN hash(order_id, 62) % 2 = 0 THEN 'EUR' ELSE 'USD' END;

-- The day a refunded order was refunded: 1 to 45 days after the order (in another month for many), not recorded for one
-- refund in seven; a measure that follows this date (`date: refunded`) counts a refund in its own month, not the order's.
ALTER TABLE orders ADD COLUMN refunded_on DATE;
UPDATE orders SET refunded_on = order_date + CAST(1 + hash(order_id, 63) % 45 AS INTEGER) WHERE status = 'refunded' AND hash(order_id, 64) % 7 <> 0;

-- Prices of the products as the shop's pages showed them (a tag seen at a time): each product's price moves every ten
-- days through three values, so a price comes back to one it had before, and most tags repeat the price in force. One
-- tag in thirteen has no price, one is 0 (a placeholder). Two tags of a product at the same moment with two prices, and
-- a price at the same moment as an empty one. Every product has a tag on 31 December, the price it keeps in the first ten
-- days of January (no change there). The prices in force are derived from these tags (a fact of changes).
CREATE TABLE price_tags AS
SELECT t AS tag_id, product_id, seen_at,
       CASE hash(t, 72) % 13 WHEN 0 THEN NULL WHEN 1 THEN 0
            ELSE CAST(product_id * 10 + (date_diff('day', DATE '2026-01-01', seen_at) // 10 % 3) * 1.5 AS DOUBLE) END AS price
FROM (SELECT t, 1 + CAST(hash(t, 70) % 5 AS INTEGER) AS product_id,
             TIMESTAMP '2026-01-01 00:00:00' + to_minutes(CAST(hash(t, 71) % (100 * 24 * 60) AS BIGINT)) AS seen_at
      FROM range(1, 401) x(t));
INSERT INTO price_tags VALUES (401, 2, TIMESTAMP '2026-02-03 12:00:00', 41.00), (402, 2, TIMESTAMP '2026-02-03 12:00:00', 39.50),
                              (403, 3, TIMESTAMP '2026-03-01 00:00:00', 77.00), (404, 3, TIMESTAMP '2026-03-01 00:00:00', NULL);
INSERT INTO price_tags SELECT 404 + p, p, TIMESTAMP '2025-12-31 09:00:00', p * 10 FROM range(1, 6) x(p);

-- The calendar: one row per day, December 2025 to June 2026 (wider than the orders, so the days of a period do not
-- depend on which days have orders).
CREATE TABLE calendar AS SELECT CAST(d AS DATE) AS day FROM range(DATE '2025-12-01', DATE '2026-07-01', INTERVAL 1 DAY) t(d);

-- Exposures of two A/B tests (experiments: in the model): who saw which variant when, one table for both. new_checkout:
-- three customers in four, control or treatment, first seen between 1 February and 12 March; one in three is seen again
-- later (the first exposure counts), one in twenty also sees the other variant later (counted in none once that row is
-- known), and six exposed visitors never became customers (not in the entity table). free_shipping is planned 50/50 and
-- assigns 70/30: a sample ratio mismatch.
CREATE TABLE exposures AS
WITH x AS (
    SELECT c, CASE WHEN hash(c, 81) % 100 < 50 THEN 'control' ELSE 'treatment' END AS variant,
           TIMESTAMP '2026-02-01 00:00:00' + to_minutes(CAST(hash(c, 82) % (40 * 24 * 60) AS BIGINT)) AS t
    FROM range(1, 407) r(c) WHERE hash(c, 80) % 4 <> 0 OR c > 400)
SELECT 'new_checkout' AS experiment_id, c AS customer_id, variant, t AS exposed_at FROM x
UNION ALL SELECT 'new_checkout', c, variant, t + to_days(CAST(1 + hash(c, 84) % 20 AS INTEGER)) FROM x WHERE hash(c, 83) % 3 = 0
UNION ALL SELECT 'new_checkout', c, CASE variant WHEN 'control' THEN 'treatment' ELSE 'control' END,
                 t + to_days(CAST(1 + hash(c, 86) % 30 AS INTEGER)) FROM x WHERE hash(c, 85) % 20 = 0
UNION ALL SELECT 'free_shipping', c, CASE WHEN c % 10 < 7 THEN 'off' ELSE 'on' END,
                 TIMESTAMP '2026-02-15 00:00:00' + to_minutes(CAST(hash(c, 92) % (20 * 24 * 60) AS BIGINT))
          FROM range(1, 401) r(c) WHERE hash(c, 90) % 100 < 50;

-- Checkouts: every customer has a rate of their own (0 to 4 days in 20, by the hash of the key) and a size of their
-- own, so what a customer spent in the 14 days before an exposure goes with what they spend after it (CUPED's
-- covariate); new_checkout's treatment adds one day in 20 from the customer's first exposure on, from its moment. A
-- checkout has its moment: some customers checked out on their exposure's day before it (not the variant's doing).
CREATE TABLE checkouts AS
SELECT row_number() OVER (ORDER BY g.c, g.t) AS checkout_id, g.c AS customer_id, g.t AS checked_out_at,
       CAST(5 + hash(g.c, g.d, 97) % 20 + 15 * (hash(g.c, 95) % 5) AS DOUBLE) AS amount
FROM (SELECT c, CAST(s.d AS DATE) AS d, CAST(s.d AS TIMESTAMP) + to_minutes(CAST(hash(c, s.d, 98) % 1440 AS BIGINT)) AS t
      FROM range(1, 401) r(c), range(DATE '2026-01-01', DATE '2026-05-01', INTERVAL 1 DAY) s(d)) g
LEFT JOIN (SELECT customer_id, min(variant) AS variant, min(exposed_at) AS first_at FROM exposures
           WHERE experiment_id = 'new_checkout' GROUP BY customer_id) x ON x.customer_id = g.c
WHERE hash(g.c, g.d, 96) % 20 < hash(g.c, 95) % 5 + CASE WHEN x.variant = 'treatment' AND g.t >= x.first_at THEN 1 ELSE 0 END;
