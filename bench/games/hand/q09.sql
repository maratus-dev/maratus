WITH u AS (
  SELECT pid, max(CampaignProgressionAmount) AS mx FROM (
    SELECT pid, CampaignProgressionAmount FROM read_parquet('{data}/exited_game.parquet') WHERE CampaignProgressionAmount IS NOT NULL
    UNION ALL SELECT pid, CampaignProgressionAmount FROM read_parquet('{data}/job_completed.parquet') WHERE CampaignProgressionAmount IS NOT NULL
    UNION ALL SELECT pid, CampaignProgressionAmount FROM read_parquet('{data}/item_purchased.parquet') WHERE CampaignProgressionAmount IS NOT NULL
    UNION ALL SELECT pid, CampaignProgressionAmount FROM read_parquet('{data}/study_prompt_answered.parquet') WHERE CampaignProgressionAmount IS NOT NULL
    UNION ALL SELECT pid, CampaignProgressionAmount FROM read_parquet('{data}/game_saved.parquet') WHERE CampaignProgressionAmount IS NOT NULL
    UNION ALL SELECT pid, CampaignProgressionAmount FROM read_parquet('{data}/update_current_state.parquet') WHERE CampaignProgressionAmount IS NOT NULL
  ) GROUP BY pid),
b AS (
  SELECT pid, CASE
    WHEN mx >= 0.9999999 THEN '100%'
    WHEN mx >= 0.9 THEN '90-99%' WHEN mx >= 0.8 THEN '80-89%'
    WHEN mx >= 0.7 THEN '70-79%' WHEN mx >= 0.6 THEN '60-69%'
    WHEN mx >= 0.5 THEN '50-59%' WHEN mx >= 0.4 THEN '40-49%'
    WHEN mx >= 0.3 THEN '30-39%' WHEN mx >= 0.2 THEN '20-29%'
    WHEN mx >= 0.1 THEN '10-19%' ELSE '0-9%' END AS bucket
  FROM u)
SELECT bucket, count(*) AS players, round(count(*) * 1.0 / sum(count(*)) OVER (), 4) AS share
FROM b
GROUP BY bucket
ORDER BY CASE bucket
  WHEN '0-9%' THEN 1 WHEN '10-19%' THEN 2 WHEN '20-29%' THEN 3
  WHEN '30-39%' THEN 4 WHEN '40-49%' THEN 5 WHEN '50-59%' THEN 6
  WHEN '60-69%' THEN 7 WHEN '70-79%' THEN 8 WHEN '80-89%' THEN 9
  WHEN '90-99%' THEN 10 WHEN '100%' THEN 11 END
