WITH last AS (
  SELECT pid, balance FROM (
    SELECT pid, CurrentCreditAmount AS balance,
           row_number() OVER (PARTITION BY pid ORDER BY Time_utc DESC, CurrentCreditAmount DESC) AS rn
    FROM read_parquet('{data}/exited_game.parquet')
    WHERE CurrentCreditAmount IS NOT NULL)
  WHERE rn = 1),
agg AS (
  SELECT count(*) AS n, median(balance) AS med, avg(balance) AS mean, sum(balance) AS total,
         count(*) FILTER (WHERE balance >= 1000000) AS ge1m
  FROM last),
ranked AS (
  SELECT balance, row_number() OVER (ORDER BY balance DESC, pid) AS rnk
  FROM last)
SELECT (SELECT n FROM agg) AS players,
       round((SELECT med FROM agg), 2) AS median_balance,
       round((SELECT mean FROM agg), 2) AS mean_balance,
       round((SELECT total FROM agg), 2) AS total_credits,
       (SELECT ge1m FROM agg) AS players_ge_1m,
       (SELECT round(sum(balance) / (SELECT total FROM agg), 6)
        FROM ranked WHERE rnk <= ceil(0.01 * (SELECT n FROM agg))) AS top_1pct_share
