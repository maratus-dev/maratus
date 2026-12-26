-- A made-up query history of the store's analysts over the tables of prepare.py (purchases, events, users, products),
-- for `python -m maratus draft bench/store/queries.sql DATA_DIR/store/full/store.duckdb --out DIR`
-- (docs/design/drafts.md, "The real case"). Four analysts: mia (marketing), fred (finance), pat (product), gus (growth).
-- fred counts only purchases with a session (an order) in revenue and orders; mia counts every purchase, and her
-- "orders" are purchase events.

-- author: mia
SELECT CAST(event_time AS DATE) AS day, sum(price) AS revenue
FROM purchases
GROUP BY 1
ORDER BY 1;

SELECT p.category, sum(u.price) AS revenue
FROM purchases u JOIN products p ON p.product_id = u.product_id
GROUP BY 1;

SELECT date_trunc('week', u.event_time) AS week, sum(u.price) AS revenue
FROM purchases u JOIN products p ON p.product_id = u.product_id
WHERE p.category = 'electronics'
GROUP BY 1;

SELECT CAST(event_time AS DATE) AS day, count(*) AS orders
FROM purchases
GROUP BY 1;

SELECT CAST(event_time AS DATE) AS day,
       count(*) FILTER (WHERE event_type = 'view') AS views,
       count(*) FILTER (WHERE event_type = 'cart') AS carts_added
FROM events
GROUP BY 1;

SELECT p.brand, sum(u.price) AS revenue
FROM purchases u JOIN products p ON p.product_id = u.product_id
WHERE p.category = 'apparel'
GROUP BY 1;

-- author: fred
SELECT date_trunc('week', event_time) AS week, sum(price) AS revenue
FROM purchases
WHERE user_session IS NOT NULL
GROUP BY 1;

SELECT p.category, sum(u.price) AS revenue, count(DISTINCT u.user_session) AS orders
FROM purchases u JOIN products p ON p.product_id = u.product_id
WHERE u.user_session IS NOT NULL
GROUP BY 1;

SELECT CAST(event_time AS DATE) AS day, sum(price) / count(DISTINCT user_session) AS aov
FROM purchases
WHERE user_session IS NOT NULL
GROUP BY 1;

SELECT sum(price) AS revenue, count(DISTINCT user_session) AS orders
FROM purchases
WHERE user_session IS NOT NULL AND event_time >= '2019-11-01' AND event_time < '2019-11-16';

SELECT p.brand, sum(u.price) AS revenue
FROM purchases u JOIN products p ON p.product_id = u.product_id
WHERE u.user_session IS NOT NULL AND p.category = 'electronics'
GROUP BY 1;

SELECT date_trunc('month', s.first_seen) AS cohort_month, sum(u.price) AS revenue
FROM purchases u JOIN users s ON s.user_id = u.user_id
WHERE u.user_session IS NOT NULL
GROUP BY 1;

-- author: pat
SELECT CAST(event_time AS DATE) AS day, count(DISTINCT user_id) AS buyers
FROM purchases
GROUP BY 1;

SELECT CAST(event_time AS DATE) AS day, count(DISTINCT user_id) AS users
FROM events
GROUP BY 1;

SELECT p.category,
       count(*) FILTER (WHERE e.event_type = 'purchase') * 1.0 / count(*) FILTER (WHERE e.event_type = 'view') AS view_to_purchase
FROM events e JOIN products p ON p.product_id = e.product_id
GROUP BY 1;

SELECT brand, count(*) AS carts
FROM events
WHERE event_type = 'cart'
GROUP BY 1;

SELECT date_trunc('week', event_time) AS week, count(*) AS carts
FROM events
WHERE event_type = 'cart' AND event_time BETWEEN DATE '2019-11-04' AND DATE '2019-11-25'
GROUP BY 1;

SELECT hour(event_time) AS hour_of_day, count(*) AS purchases
FROM purchases
GROUP BY 1;

-- author: gus
SELECT first_seen AS day, count(*) AS users
FROM users
GROUP BY 1;

SELECT first_purchase, count(*) AS new_buyers
FROM users
WHERE first_purchase IS NOT NULL
GROUP BY 1;

SELECT p.category, count(DISTINCT u.user_id) AS buyers
FROM purchases u JOIN products p ON p.product_id = u.product_id
WHERE u.event_time >= '2019-11-15' AND u.event_time < '2019-12-01'
GROUP BY 1;

SELECT date_trunc('week', event_time) AS week, count(DISTINCT user_id) AS buyers
FROM purchases
WHERE price >= 100
GROUP BY 1;

-- buyers in their first week, by the week they were first seen (a life window: days 0-6 from first_seen)
SELECT date_trunc('week', u.first_seen) AS cohort_week, count(DISTINCT p.user_id) AS buyers_d7
FROM purchases p JOIN users u ON u.user_id = p.user_id
WHERE date_diff('day', u.first_seen, p.event_time) BETWEEN 0 AND 6
GROUP BY 1;

-- revenue of a user's first 30 days, by the month first seen, for the cohorts of 2019
SELECT date_trunc('month', u.first_seen) AS cohort_month, sum(p.price) AS revenue_d30
FROM purchases p JOIN users u ON u.user_id = p.user_id
WHERE p.event_time < u.first_seen + INTERVAL 30 DAY AND u.first_seen >= DATE '2019-10-01' AND u.first_seen < DATE '2020-01-01'
GROUP BY 1;

-- new buyers by the week of their first purchase, from a CTE of the first purchase of each user
WITH firsts AS (SELECT user_id, min(event_time) AS first_buy FROM purchases GROUP BY 1)
SELECT date_trunc('week', first_buy) AS week, count(*) AS new_buyers FROM firsts GROUP BY 1;

-- buyers by the category they bought and the category of the product they saw first (products in two roles)
SELECT p.category, f.category AS first_category, count(DISTINCT u.user_id) AS buyers
FROM purchases u JOIN products p ON p.product_id = u.product_id
JOIN users s ON s.user_id = u.user_id
JOIN products f ON f.product_id = s.first_product_id
GROUP BY 1, 2;

-- author: mia
SELECT date_trunc('week', u.event_time) AS week, sum(u.price) AS revenue
FROM purchases u JOIN products p ON p.product_id = u.product_id
WHERE p.category = 'apparel'
GROUP BY 1;

SELECT p.brand, sum(u.price) AS revenue
FROM purchases u JOIN products p ON p.product_id = u.product_id
GROUP BY 1
ORDER BY 2 DESC
LIMIT 10;

SELECT p.category, sum(u.price) AS revenue, sum(u.price) / sum(sum(u.price)) OVER () AS revenue_share
FROM purchases u JOIN products p ON p.product_id = u.product_id
GROUP BY 1;

SELECT p.brand, sum(u.price) AS revenue
FROM purchases u JOIN products p ON p.product_id = u.product_id
GROUP BY 1
HAVING sum(u.price) >= 1000000;

-- read with a reason, not drafted
SELECT CAST(event_time AS DATE) AS day, sum(price) AS revenue, avg(sum(price)) OVER (ORDER BY CAST(event_time AS DATE) ROWS 6 PRECEDING) AS revenue_7d
FROM purchases
GROUP BY 1;
