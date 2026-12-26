SELECT
    WEEK,
    round(
        100.0 * sum(CASE WHEN RECVDVACC = 1 THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN RECVDVACC IN (1, 2) THEN PWEIGHT ELSE 0 END), 3
    ) AS vaccinated_pct,
    round(
        sum(CASE WHEN RECVDVACC IN (1, 2) THEN PWEIGHT ELSE 0 END) / 1000000.0, 3
    ) AS valid_adults_millions
FROM read_parquet('{data}/pulse_puf.parquet')
WHERE WEEK = 63
GROUP BY WEEK
ORDER BY WEEK;
