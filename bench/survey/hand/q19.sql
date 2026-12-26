WITH base AS (
    SELECT
        p.SCRAM,
        p.WEEK,
        CAST(p.PWEIGHT AS DOUBLE) AS w0,
        p.EST_ST,
        p.CURFOODSUF,
        r.* EXCLUDE (SCRAM, WEEK)
    FROM read_parquet('{data}/pulse_puf.parquet') p
    JOIN read_parquet('{data}/pulse_repwgt.parquet') r
      USING (SCRAM, WEEK)
    WHERE p.WEEK = 63
),
areas AS (
    SELECT 'United States' AS area, * FROM base
    UNION ALL
    SELECT 'Georgia' AS area, * FROM base WHERE EST_ST = '13'
    UNION ALL
    SELECT 'Wyoming' AS area, * FROM base WHERE EST_ST = '56'
),
j AS (
    SELECT
        area,
        CAST(CASE WHEN CURFOODSUF IN (3, 4) THEN 1 ELSE 0 END AS DOUBLE) AS num,
        CAST(CASE WHEN CURFOODSUF BETWEEN 1 AND 4 THEN 1 ELSE 0 END AS DOUBLE) AS den,
        w0,
        * EXCLUDE (area, SCRAM, WEEK, w0, EST_ST, CURFOODSUF)
    FROM areas
),
long AS (
    UNPIVOT j ON COLUMNS('^PWEIGHT[0-9]+$')
    INTO NAME rep_name VALUE w
),
est AS (
    SELECT area, sum(w0 * num) / sum(w0 * den) AS theta
    FROM j
    GROUP BY area
),
rep AS (
    SELECT area, sum(w * num) / sum(w * den) AS repval
    FROM long
    GROUP BY area, rep_name
),
stats AS (
    SELECT
        e.area,
        e.theta,
        sqrt(sum((rep.repval - e.theta) * (rep.repval - e.theta)) / (80.0 * 0.25)) AS se
    FROM est e
    JOIN rep ON rep.area = e.area
    GROUP BY e.area, e.theta
)
SELECT
    area,
    round(100.0 * theta, 3) AS food_insufficient_pct,
    round(100.0 * se, 4) AS se_pct,
    round(100.0 * CAST(1.6448536269514722 AS DOUBLE) * se, 4) AS moe90_pct,
    round(100.0 * (theta - CAST(1.6448536269514722 AS DOUBLE) * se), 2) AS ci90_low_pct,
    round(100.0 * (theta + CAST(1.6448536269514722 AS DOUBLE) * se), 2) AS ci90_high_pct
FROM stats
ORDER BY CASE area
    WHEN 'United States' THEN 1
    WHEN 'Georgia' THEN 2
    WHEN 'Wyoming' THEN 3
END;
