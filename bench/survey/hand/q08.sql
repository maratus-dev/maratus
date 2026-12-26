SELECT
    WEEK,
    round(
        100.0 * sum(CASE WHEN INCOME IN (1, 2, 3) THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN INCOME BETWEEN 1 AND 8 THEN PWEIGHT ELSE 0 END), 3
    ) AS income_below_50k_pct,
    round(
        100.0 * sum(CASE WHEN INCOME IN (-88, -99) THEN PWEIGHT ELSE 0 END)
        / sum(PWEIGHT), 3
    ) AS income_missing_pct
FROM read_parquet('{data}/pulse_puf.parquet')
WHERE WEEK = 63
GROUP BY WEEK
ORDER BY WEEK;
