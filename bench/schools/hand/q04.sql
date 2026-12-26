-- Schools that reported on Fri 2019-05-31 but have no row on Mon 2019-06-03, by district.
WITH f AS (SELECT school_dbn, enrolled FROM read_parquet('{data}/attendance_2018_2019.parquet') WHERE date = 20190531),
     m AS (SELECT school_dbn FROM read_parquet('{data}/attendance_2018_2019.parquet') WHERE date = 20190603)
SELECT CASE WHEN grouping(substr(f.school_dbn, 1, 2)) = 1 THEN 'CITY' ELSE substr(f.school_dbn, 1, 2) END AS district,
       count(*) AS expected_schools,
       count(*) FILTER (WHERE m.school_dbn IS NULL) AS missing_schools,
       coalesce(sum(f.enrolled) FILTER (WHERE m.school_dbn IS NULL), 0) AS missing_register
FROM f LEFT JOIN m USING (school_dbn)
GROUP BY GROUPING SETS ((substr(f.school_dbn, 1, 2)), ()) ORDER BY grouping(substr(f.school_dbn, 1, 2)), district
