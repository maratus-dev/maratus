SELECT
    WEEK,
    round(
        100.0 * sum(CASE WHEN SPND_SRCRV2 = 1 THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN SPND_SRCRV2 <> -88 THEN PWEIGHT ELSE 0 END), 3
    ) AS credit_loans_pct,
    round(
        100.0 * sum(CASE WHEN SPND_SRCRV3 = 1 THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN SPND_SRCRV3 <> -88 THEN PWEIGHT ELSE 0 END), 3
    ) AS savings_assets_pct
FROM read_parquet('{data}/pulse_puf.parquet')
WHERE WEEK = 63
GROUP BY WEEK
ORDER BY WEEK;
