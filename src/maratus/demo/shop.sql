-- A small shop, 1 January to 29 March 2026: 240 customers, their orders, the campaigns that brought the orders, what the campaigns cost a day.
-- No random numbers: the same shop every time.
CREATE TABLE customers AS
SELECT i AS customer_id,
       CASE WHEN i % 10 < 6 THEN 'DE' WHEN i % 10 < 9 THEN 'FR' ELSE 'CH' END AS country,
       DATE '2026-01-01' + CAST(i * 88 // 240 AS INTEGER) AS first_order
FROM range(240) AS r(i);

CREATE TABLE orders AS
SELECT row_number() OVER (ORDER BY customer_id, k) AS order_id, customer_id, 1 + (customer_id + k) % 4 AS campaign_id,
       first_order + CAST(k * (11 + customer_id % 7) AS INTEGER) AS day,
       (20 + (customer_id * 7 + k * 11) % 40) * CASE country WHEN 'CH' THEN 4 WHEN 'FR' THEN 2 ELSE 1 END AS amount
FROM customers, range(5) AS n(k)
WHERE k <= customer_id % 5 AND first_order + CAST(k * (11 + customer_id % 7) AS INTEGER) <= DATE '2026-03-29';

-- campaign 3 was exported twice: a table that is "one row per campaign" until it is not
CREATE TABLE campaigns AS
SELECT * FROM (VALUES (1, 'search'), (2, 'social'), (3, 'email'), (4, 'search'), (3, 'email')) AS c(campaign_id, channel);

CREATE TABLE ad_spend AS
SELECT DATE '2026-01-01' + CAST(d AS INTEGER) AS day, c AS campaign_id, 15 + c * 10 + d % 7 AS cost
FROM range(88) AS days(d), range(1, 5) AS ids(c);
