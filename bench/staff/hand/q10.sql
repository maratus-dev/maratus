-- Share of STEM and health occupations, 2025-09 and 2026-09.
SELECT snapshot_yyyymm AS quarter_end, count(*) AS headcount,
       count(*) FILTER (WHERE stem_occupation = 'STEM OCCUPATIONS') AS stem,
       count(*) FILTER (WHERE stem_occupation = 'HEALTH OCCUPATIONS') AS health,
       count(*) FILTER (WHERE stem_occupation = 'UNSPECIFIED') AS unspecified,
       round(100.0 * count(*) FILTER (WHERE stem_occupation = 'STEM OCCUPATIONS') / count(*), 2) AS stem_pct,
       round(100.0 * count(*) FILTER (WHERE stem_occupation = 'HEALTH OCCUPATIONS') / count(*), 2) AS health_pct
FROM read_parquet('{data}/employment.parquet')
WHERE snapshot_yyyymm IN ('202509', '202609')
GROUP BY 1
ORDER BY 1;
