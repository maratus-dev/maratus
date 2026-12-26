SELECT
    WEEK,
    round(sum(CASE WHEN FDBENEFIT1 = 1 THEN HWEIGHT ELSE 0 END))::BIGINT AS snap_households_weighted,
    round(
        100.0 * sum(CASE WHEN FDBENEFIT1 = 1 THEN HWEIGHT ELSE 0 END)
        / sum(CASE WHEN FDBENEFIT1 <> -88 THEN HWEIGHT ELSE 0 END), 3
    ) AS snap_household_pct,
    round(
        sum(CASE WHEN FDBENEFIT1 = 1 THEN HWEIGHT ELSE 0 END) / 1000000.0, 3
    ) AS snap_households_millions
FROM read_parquet('{data}/pulse_puf.parquet')
WHERE WEEK = 63
GROUP BY WEEK
ORDER BY WEEK;
