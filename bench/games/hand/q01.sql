WITH d AS (
  SELECT CAST(Time_utc AS DATE) AS day, count(*) AS sessions, count(DISTINCT pid) AS dau
  FROM read_parquet('{data}/player_logged_in.parquet')
  WHERE Time_utc >= TIMESTAMP '2023-03-15' AND Time_utc < TIMESTAMP '2023-03-29'
  GROUP BY 1),
n AS (
  SELECT CAST(first_login AS DATE) AS day, count(*) AS new_players
  FROM read_parquet('{data}/demographics.parquet')
  WHERE first_login >= TIMESTAMP '2023-03-15' AND first_login < TIMESTAMP '2023-03-29'
  GROUP BY 1)
SELECT d.day, d.dau, d.sessions, coalesce(n.new_players, 0) AS new_players
FROM d LEFT JOIN n USING (day)
ORDER BY d.day
