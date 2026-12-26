SELECT
    WEEK,
    round(
        100.0 * sum(CASE WHEN TENURE = 3 AND RENTCUR = 2 THEN HWEIGHT ELSE 0 END)
        / sum(CASE WHEN TENURE = 3 AND RENTCUR IN (1, 2) THEN HWEIGHT ELSE 0 END), 3
    ) AS renters_not_caught_up_pct,
    round(
        sum(CASE WHEN TENURE = 3 AND RENTCUR = 2 THEN HWEIGHT ELSE 0 END) / 1000000.0, 3
    ) AS renter_households_behind_millions
FROM read_parquet('{data}/pulse_puf.parquet')
WHERE WEEK = 63
GROUP BY WEEK
ORDER BY WEEK;
