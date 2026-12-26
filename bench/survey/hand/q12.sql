SELECT
    WEEK,
    round(
        100.0 * sum(CASE WHEN FDBENEFIT1 = 1 AND FREEFOOD = 1 THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN FDBENEFIT1 = 1 AND FREEFOOD IN (1, 2) THEN PWEIGHT ELSE 0 END), 3
    ) AS pantry_use_among_snap_pct,
    round(
        100.0 * sum(CASE WHEN FDBENEFIT1 = 1 AND FREEFOOD = 1 THEN 1.0 ELSE 0 END)
        / sum(CASE WHEN FDBENEFIT1 = 1 AND FREEFOOD IN (1, 2) THEN 1.0 ELSE 0 END), 3
    ) AS pantry_use_among_snap_unweighted_pct,
    round(
        sum(CASE WHEN FDBENEFIT1 = 1 AND FREEFOOD = 1 THEN PWEIGHT ELSE 0 END) / 1000000.0, 3
    ) AS snap_pantry_adults_millions
FROM read_parquet('{data}/pulse_puf.parquet')
WHERE WEEK = 63
GROUP BY WEEK
ORDER BY WEEK;
