WITH j AS (
    SELECT
        p.WEEK,
        CAST(p.PWEIGHT AS DOUBLE) AS w0,
        CAST(CASE WHEN p.CURFOODSUF IN (3, 4) THEN 1 ELSE 0 END AS DOUBLE) AS num,
        CAST(CASE WHEN p.CURFOODSUF BETWEEN 1 AND 4 THEN 1 ELSE 0 END AS DOUBLE) AS den,
        r.* EXCLUDE (SCRAM, WEEK)
    FROM read_parquet('{data}/pulse_puf.parquet') p
    JOIN read_parquet('{data}/pulse_repwgt.parquet') r
      USING (SCRAM, WEEK)
    WHERE p.WEEK = 63
),
long AS (
    UNPIVOT j ON COLUMNS('^PWEIGHT[0-9]+$')
    INTO NAME rep_name VALUE w
),
est AS (
    SELECT
        sum(w0 * num) / sum(w0 * den) AS theta_share,
        sum(w0 * num) AS theta_count
    FROM j
),
rep AS (
    SELECT
        sum(w * num) / sum(w * den) AS rep_share,
        sum(w * num) AS rep_count
    FROM long
    GROUP BY rep_name
),
stats AS (
    SELECT
        theta_share,
        theta_count,
        sqrt(sum((rep_share - theta_share) * (rep_share - theta_share)) / (80.0 * 0.25)) AS se_share,
        sqrt(sum((rep_count - theta_count) * (rep_count - theta_count)) / (80.0 * 0.25)) AS se_count
    FROM est CROSS JOIN rep
    GROUP BY theta_share, theta_count
)
SELECT
    63 AS week,
    round(100.0 * theta_share, 3) AS food_insufficient_pct,
    round(100.0 * se_share, 4) AS se_pct,
    round(100.0 * CAST(1.6448536269514722 AS DOUBLE) * se_share, 4) AS moe90_pct,
    round(100.0 * (theta_share - CAST(1.6448536269514722 AS DOUBLE) * se_share), 3) AS ci90_low_pct,
    round(100.0 * (theta_share + CAST(1.6448536269514722 AS DOUBLE) * se_share), 3) AS ci90_high_pct,
    round(theta_count / 1000000.0, 3) AS adults_millions,
    round(se_count / 1000000.0, 4) AS se_adults_millions,
    round(CAST(1.6448536269514722 AS DOUBLE) * se_count / 1000000.0, 4) AS moe90_adults_millions
FROM stats;
