WITH ans AS (
  SELECT pid, Time_utc FROM read_parquet('{data}/study_prompt_answered.parquet')),
un AS (
  SELECT pid, Time_utc, RewardId,
         row_number() OVER (PARTITION BY pid ORDER BY Time_utc, RewardId) AS rnk
  FROM read_parquet('{data}/study_reward_unlocked.parquet')),
cnt AS (
  SELECT u.pid, u.rnk, count(a.pid) AS answers_before
  FROM un u
  LEFT JOIN ans a ON a.pid = u.pid AND a.Time_utc <= u.Time_utc
  WHERE u.rnk <= 6
  GROUP BY u.pid, u.rnk)
SELECT rnk AS unlock_rank,
       count(*) AS players,
       round(median(answers_before), 1) AS median_answers_before,
       round(avg(CASE WHEN abs(answers_before - 12 * rnk) <= 1 THEN 1.0 ELSE 0.0 END), 4) AS share_within_one_of_rule
FROM cnt
GROUP BY rnk
ORDER BY rnk
