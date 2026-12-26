-- Top 15 district-run schools, math 2023, at least 30 tested.
SELECT geographic_division AS dbn, school_name, number_tested AS tested, try_cast(num_level_3_and_4 AS INTEGER) AS proficient,
       round(100.0 * try_cast(num_level_3_and_4 AS INTEGER) / number_tested, 1) AS pct
FROM read_parquet('{data}/math_2013_2023.parquet')
WHERE report_category = 'School' AND year = 2023 AND grade = 'All Grades' AND student_category = 'All Students'
  AND number_tested >= 30 AND try_cast(num_level_3_and_4 AS INTEGER) IS NOT NULL
ORDER BY 1.0 * proficient / tested DESC, tested DESC, dbn LIMIT 15
