WITH first AS (
  SELECT pid, CAST(min(Time_utc) AS DATE) AS first_day
  FROM read_parquet('{data}/player_logged_in.parquet')
  GROUP BY 1),
act AS (
  SELECT DISTINCT pid, CAST(Time_utc AS DATE) AS d
  FROM read_parquet('{data}/player_logged_in.parquet')),
f AS (
  SELECT pid, first_day, date_trunc('week', first_day)::DATE AS cohort_week
  FROM first
  WHERE first_day BETWEEN DATE '2022-08-22' AND DATE '2023-02-26')
SELECT cohort_week,
       count(*) AS new_players,
       count(*) FILTER (WHERE EXISTS (
         SELECT 1 FROM act a
         WHERE a.pid = f.pid AND a.d > f.first_day AND a.d <= f.first_day + 7)) AS d7_players,
       round(count(*) FILTER (WHERE EXISTS (
         SELECT 1 FROM act a
         WHERE a.pid = f.pid AND a.d > f.first_day AND a.d <= f.first_day + 7)) * 1.0 / count(*), 4) AS d7_rate,
       count(*) FILTER (WHERE EXISTS (
         SELECT 1 FROM act a
         WHERE a.pid = f.pid AND a.d > f.first_day AND a.d <= f.first_day + 30)) AS d30_players,
       round(count(*) FILTER (WHERE EXISTS (
         SELECT 1 FROM act a
         WHERE a.pid = f.pid AND a.d > f.first_day AND a.d <= f.first_day + 30)) * 1.0 / count(*), 4) AS d30_rate
FROM f
GROUP BY 1
ORDER BY 1
