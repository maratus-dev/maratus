-- Register on 2019-03-01 against 2018-10-31, same schools (both days reported), and the audited snapshot of those schools.
WITH o AS (SELECT school_dbn AS dbn, enrolled FROM read_parquet('{data}/attendance_2018_2019.parquet') WHERE date = 20181031),
     m AS (SELECT school_dbn AS dbn, enrolled FROM read_parquet('{data}/attendance_2018_2019.parquet') WHERE date = 20190301),
     s AS (SELECT dbn, total_enrollment FROM read_parquet('{data}/demographics_2017_2022.parquet') WHERE year = '2018-19')
SELECT CASE WHEN grouping(substr(dbn, 1, 2)) = 1 THEN 'CITY' ELSE substr(dbn, 1, 2) END AS district,
       count(*) AS schools, sum(o.enrolled) AS register_oct31, sum(m.enrolled) AS register_mar01,
       sum(m.enrolled) - sum(o.enrolled) AS change,
       sum(s.total_enrollment) AS snapshot_2018_19
FROM o JOIN m USING (dbn) LEFT JOIN s USING (dbn)
GROUP BY GROUPING SETS ((substr(dbn, 1, 2)), ()) ORDER BY grouping(substr(dbn, 1, 2)), district
