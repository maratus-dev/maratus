WITH ev AS (
  SELECT DISTINCT turbine, "Timestamp start" AS s, "Timestamp end" AS e, Message
  FROM read_parquet('{data}/status.parquet')
  WHERE Status = 'Warning' AND "Timestamp end" IS NOT NULL
    AND "Timestamp start" < TIMESTAMP '2021-03-22 00:00:00'
    AND "Timestamp end"   > TIMESTAMP '2021-03-15 00:00:00'
),
c AS (
  SELECT turbine, Message,
         epoch(least(e, TIMESTAMP '2021-03-22 00:00:00')) -
         epoch(greatest(s, TIMESTAMP '2021-03-15 00:00:00')) AS dur_sec
  FROM ev
)
SELECT Message,
       count(DISTINCT turbine) AS turbines,
       round(sum(dur_sec) / 3600.0, 2) AS turbine_hours
FROM c
GROUP BY Message
HAVING sum(dur_sec) >= 60
ORDER BY turbine_hours DESC, Message;
