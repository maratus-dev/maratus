WITH p AS (
  SELECT CAST(Time_utc AS DATE) AS day, LastItemPurchased AS item, pid
  FROM read_parquet('{data}/item_purchased.parquet')
  WHERE Time_utc >= TIMESTAMP '2023-03-15' AND Time_utc < TIMESTAMP '2023-03-29'),
d AS (
  SELECT day, count(*) AS purchases, count(DISTINCT pid) AS buyers
  FROM p GROUP BY day),
r AS (
  SELECT day, item, count(*) AS n,
         row_number() OVER (PARTITION BY day ORDER BY count(*) DESC, item) AS rn
  FROM p GROUP BY day, item)
SELECT d.day, d.purchases, d.buyers, r.item AS top_item, r.n AS top_item_purchases
FROM d JOIN r USING (day)
WHERE r.rn = 1
ORDER BY d.day
