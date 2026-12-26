-- General Schedule grades: the average, the median and the share in grades 13 to 15, each September.
SELECT snapshot_yyyymm AS quarter_end, count(*) AS gs_headcount, count(try_cast(grade AS INTEGER)) AS with_grade,
       round(avg(try_cast(grade AS INTEGER)), 3) AS avg_grade,
       median(try_cast(grade AS INTEGER)) AS median_grade,
       round(100.0 * count(*) FILTER (WHERE try_cast(grade AS INTEGER) BETWEEN 13 AND 15) / count(try_cast(grade AS INTEGER)), 2) AS grades_13_15_pct
FROM read_parquet('{data}/employment.parquet')
WHERE snapshot_yyyymm IN ('202409', '202509', '202609') AND pay_plan_code = 'GS'
GROUP BY 1
ORDER BY 1;
