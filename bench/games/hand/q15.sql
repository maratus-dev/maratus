WITH c AS (
  SELECT RewardId, count(*) AS claim_events, count(DISTINCT pid) AS claimers
  FROM read_parquet('{data}/study_reward_claimed.parquet')
  GROUP BY 1),
u AS (
  SELECT RewardId, count(*) AS unlock_events, count(DISTINCT pid) AS unlockers
  FROM read_parquet('{data}/study_reward_unlocked.parquet')
  GROUP BY 1)
SELECT coalesce(u.RewardId, c.RewardId) AS reward_id,
       coalesce(u.unlock_events, 0) AS unlock_events,
       coalesce(u.unlockers, 0) AS unlockers,
       coalesce(c.claim_events, 0) AS claim_events,
       coalesce(c.claimers, 0) AS claimers
FROM u FULL OUTER JOIN c USING (RewardId)
ORDER BY claim_events DESC, reward_id
