SELECT
    REGION,
    CASE REGION
        WHEN 1 THEN 'Northeast'
        WHEN 2 THEN 'South'
        WHEN 3 THEN 'Midwest'
        WHEN 4 THEN 'West'
    END AS region_name,
    round(
        100.0 * sum(CASE WHEN EXPNS_DIF IN (3, 4) THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN EXPNS_DIF BETWEEN 1 AND 4 THEN PWEIGHT ELSE 0 END), 3
    ) AS expenses_difficult_pct,
    round(
        100.0 * sum(CASE WHEN EXPNS_DIF = 4 THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN EXPNS_DIF BETWEEN 1 AND 4 THEN PWEIGHT ELSE 0 END), 3
    ) AS expenses_very_difficult_pct
FROM read_parquet('{data}/pulse_puf.parquet')
WHERE WEEK = 63
GROUP BY REGION
ORDER BY REGION;
