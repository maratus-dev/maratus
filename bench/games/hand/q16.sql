SELECT count(*) AS sessions_valid,
       round(median(c), 1) AS median_minutes,
       round(avg(c), 1) AS mean_minutes,
       round(quantile_cont(c, 0.9), 1) AS p90_minutes,
       round(sum(c) / 60.0, 1) AS total_hours
FROM (
  SELECT CurrentSessionLength AS c
  FROM read_parquet('{data}/exited_game.parquet')
  WHERE CurrentSessionLength BETWEEN 0 AND 1440)
