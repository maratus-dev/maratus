-- Schools between 2013-14 (either release that has that year) and 2021-22, matched by code (dbn): kept, renamed, gone, new; district-run and charter apart.
WITH a AS (
  SELECT dbn, school_name, total_enrollment AS n
  FROM (SELECT *, 1 AS release FROM read_parquet('{data}/demographics_2011_2016.parquet')
        UNION ALL BY NAME SELECT dbn, school_name, year, total_enrollment, 2 AS release FROM read_parquet('{data}/demographics_2013_2018.parquet'))
  WHERE year = '2013-14' QUALIFY row_number() OVER (PARTITION BY dbn ORDER BY release DESC) = 1
),
     b AS (SELECT dbn, school_name, total_enrollment AS n FROM read_parquet('{data}/demographics_2017_2022.parquet') WHERE year = '2021-22'),
     j AS (
  SELECT CASE WHEN substr(dbn, 1, 2) = '84' THEN 'charter' ELSE 'district' END AS sector,
         CASE WHEN b.n IS NULL THEN 'gone' WHEN a.n IS NULL THEN 'new'
              WHEN regexp_replace(lower(a.school_name), '[^a-z0-9]', '', 'g') <> regexp_replace(lower(b.school_name), '[^a-z0-9]', '', 'g') THEN 'kept, renamed'
              ELSE 'kept, same name' END AS status,
         a.n AS n0, b.n AS n1
  FROM a FULL JOIN b USING (dbn)
)
SELECT sector, status, count(*) AS schools, sum(n0) AS students_2013_14, sum(n1) AS students_2021_22
FROM j GROUP BY sector, status ORDER BY sector, status
