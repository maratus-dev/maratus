WITH fb AS (
  SELECT pid, min(Time_utc) AS first_purchase
  FROM read_parquet('{data}/item_purchased.parquet')
  GROUP BY 1),
w AS (
  SELECT date_trunc('week', Time_utc)::DATE AS week_start, count(DISTINCT pid) AS wau
  FROM read_parquet('{data}/player_logged_in.parquet')
  WHERE Time_utc >= TIMESTAMP '2023-01-30' AND Time_utc < TIMESTAMP '2023-03-27'
  GROUP BY 1),
nb AS (
  SELECT date_trunc('week', first_purchase)::DATE AS week_start, count(*) AS new_buyers
  FROM fb
  WHERE first_purchase >= TIMESTAMP '2023-01-30' AND first_purchase < TIMESTAMP '2023-03-27'
  GROUP BY 1)
SELECT w.week_start,
       coalesce(nb.new_buyers, 0) AS new_buyers,
       w.wau,
       round(coalesce(nb.new_buyers, 0) * 1.0 / w.wau, 4) AS new_buyer_rate
FROM w LEFT JOIN nb USING (week_start)
ORDER BY w.week_start
