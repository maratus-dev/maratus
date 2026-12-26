"""OULAD (Open University Learning Analytics Dataset, UCI, CC BY 4.0) -> DATA_DIR/oulad.duckdb with typed tables.

    python bench/oulad/prepare.py DATA_DIR        # reads DATA_DIR/raw/*.csv, writes DATA_DIR/oulad.duckdb

The CSVs quote every value and write a missing one as `?`. They are read as data only.

Time. Every date of OULAD is a whole number of days from the start of the module presentation (day 0), which can be
negative. The questions are about the day of the course, not the calendar, so each day d is mapped to the date
COURSE_EPOCH + d, the same for every course run: 2000-01-03, a Monday, is day 0 of every run. Then the engine's `day`
is the day of the course, its `week` (weeks start on Monday) is the course week floor(d / 7), and every course run
lies on the same dates, so a breakdown by week and course run compares runs week by week. `month`, `quarter` and
`year` on these dates mean nothing. This is a workaround (the engine has dates, not a relative time axis), and the
calendar of the real presentations (2013J started in October 2013) is lost; it is not needed by the questions.

Tables (one per raw table, joined to a registration where the raw table has the student):

- `registrations`: one row per student on one course run (32,593), studentRegistration with studentInfo (1:1 on
  module, presentation and student) and the run's length. `reg_id` = 'AAA-2013J-11391' is the entity key: the engine's
  entity has one key column, and a student's results, clicks and withdrawal belong to one run, not to the person.
  `course_start` is day 0 (the anchor), `registered_on` the mapped registration day: the start of the model's fact
  of intervals, whose `from` must be a column (its end and its latest_end, the run's last day, are SQL in the model over
  `date_unregistration` and `length_days`).
- `student_vle`: the daily clicks (10,655,280 rows), with `reg_id`, `day` and `click_on`. Rows are not de-duplicated:
  the raw file repeats (student, site, day) in 1,614,505 groups, and each row's clicks count.
- `vle`: the course materials (`activity_type`), key `id_site`.
- `assessments`: key `id_assessment`, `due_day` / `due_on` (empty for 11 exams), `seq_in_type`: 1 for the earliest
  assessment of its type in its run (by due day, then id). This column is added here, not in the model (a window
  function is not a dimension's expression).
- `submissions`: studentAssessment with `reg_id` of the assessment's run, `submitted_on`, and the due date copied from
  the assessment (`due_on`, `days_late`), so that a fact can be dated by the due day.

Oddities found (printed by the script too): 45 registrations have no registration day, 39 of them have an
unregistration day; 93 `Withdrawn` final results have no unregistration day; 9 registrations with an unregistration
day are not `Withdrawn`; 3,097 unregistered on or before day 0 (some a year before); one unregistered after the end of
its run; 35,834 click rows are on or after the student's unregistration day; 173 submissions have no score; 1,909 are
banked (carried from an earlier presentation).
"""

import sys
import time
from pathlib import Path

import duckdb

COURSE_EPOCH = "2000-01-03"  # a Monday: day 0 of every course run


def csv(raw: Path, name: str) -> str:
    path = (raw / f"{name}.csv").as_posix().replace("'", "''")
    return f"read_csv('{path}', header = true, nullstr = '?', quote = '\"')"


def build(con: duckdb.DuckDBPyConnection, raw: Path) -> None:
    epoch = f"DATE '{COURSE_EPOCH}'"
    con.execute(f"""
        CREATE OR REPLACE TABLE courses AS
        SELECT code_module, code_presentation, code_module || '-' || code_presentation AS course_run,
               CAST(module_presentation_length AS INTEGER) AS length_days
        FROM {csv(raw, 'courses')}""")
    con.execute(f"""
        CREATE OR REPLACE TABLE registrations AS
        SELECT r.code_module || '-' || r.code_presentation || '-' || CAST(r.id_student AS VARCHAR) AS reg_id,
               r.code_module, r.code_presentation, c.course_run, CAST(r.id_student AS INTEGER) AS id_student,
               CAST(r.date_registration AS INTEGER) AS date_registration,
               CAST(r.date_unregistration AS INTEGER) AS date_unregistration,
               {epoch} AS course_start,
               {epoch} + CAST(r.date_registration AS INTEGER) AS registered_on,
               c.length_days,
               i.gender, i.region, i.highest_education, i.imd_band, i.age_band,
               CAST(i.num_of_prev_attempts AS INTEGER) AS num_of_prev_attempts,
               CAST(i.studied_credits AS INTEGER) AS studied_credits, i.disability, i.final_result
        FROM {csv(raw, 'studentRegistration')} r
        JOIN {csv(raw, 'studentInfo')} i USING (code_module, code_presentation, id_student)
        JOIN courses c USING (code_module, code_presentation)""")
    con.execute(f"""
        CREATE OR REPLACE TABLE vle AS
        SELECT CAST(id_site AS INTEGER) AS id_site, code_module || '-' || code_presentation AS course_run, activity_type,
               CAST(week_from AS INTEGER) AS week_from, CAST(week_to AS INTEGER) AS week_to
        FROM {csv(raw, 'vle')}""")
    con.execute(f"""
        CREATE OR REPLACE TABLE student_vle AS
        SELECT code_module || '-' || code_presentation || '-' || CAST(id_student AS VARCHAR) AS reg_id,
               CAST(id_site AS INTEGER) AS id_site, CAST(date AS INTEGER) AS day,
               {epoch} + CAST(date AS INTEGER) AS click_on, CAST(sum_click AS INTEGER) AS sum_click
        FROM {csv(raw, 'studentVle')}""")
    con.execute(f"""
        CREATE OR REPLACE TABLE assessments AS
        SELECT CAST(id_assessment AS INTEGER) AS id_assessment, code_module || '-' || code_presentation AS course_run,
               assessment_type, CAST(date AS INTEGER) AS due_day, {epoch} + CAST(date AS INTEGER) AS due_on,
               CAST(weight AS DOUBLE) AS weight,
               row_number() OVER (PARTITION BY code_module, code_presentation, assessment_type
                                  ORDER BY CAST(date AS INTEGER) NULLS LAST, CAST(id_assessment AS INTEGER)) AS seq_in_type
        FROM {csv(raw, 'assessments')}""")
    con.execute(f"""
        CREATE OR REPLACE TABLE submissions AS
        SELECT a.course_run || '-' || CAST(s.id_student AS VARCHAR) AS reg_id, CAST(s.id_assessment AS INTEGER) AS id_assessment,
               CAST(s.date_submitted AS INTEGER) AS date_submitted, {epoch} + CAST(s.date_submitted AS INTEGER) AS submitted_on,
               a.due_on, CAST(s.date_submitted AS INTEGER) - a.due_day AS days_late, a.weight,
               CAST(s.is_banked AS INTEGER) = 1 AS is_banked, CAST(s.score AS DOUBLE) AS score
        FROM {csv(raw, 'studentAssessment')} s JOIN assessments a ON a.id_assessment = CAST(s.id_assessment AS INTEGER)""")


ODDITIES = {
    "registrations": "SELECT count(*) FROM registrations",
    "no registration day": "SELECT count(*) FROM registrations WHERE date_registration IS NULL",
    "no registration day, but an unregistration day": "SELECT count(*) FROM registrations WHERE date_registration IS NULL AND date_unregistration IS NOT NULL",
    "unregistered before registered": "SELECT count(*) FROM registrations WHERE date_unregistration < date_registration",
    "Withdrawn without an unregistration day": "SELECT count(*) FROM registrations WHERE final_result = 'Withdrawn' AND date_unregistration IS NULL",
    "unregistration day, not Withdrawn": "SELECT count(*) FROM registrations WHERE final_result <> 'Withdrawn' AND date_unregistration IS NOT NULL",
    "unregistered on or before day 0": "SELECT count(*) FROM registrations WHERE date_unregistration <= 0",
    "unregistered after the run's end": "SELECT count(*) FROM registrations WHERE date_unregistration > length_days",
    "click rows": "SELECT count(*) FROM student_vle",
    "click rows without a registration": "SELECT count(*) FROM student_vle LEFT JOIN registrations r USING (reg_id) WHERE r.reg_id IS NULL",
    "click rows on or after unregistration": "SELECT count(*) FROM student_vle v JOIN registrations r USING (reg_id) WHERE v.day >= r.date_unregistration",
    "submissions": "SELECT count(*) FROM submissions",
    "submissions without a registration": "SELECT count(*) FROM submissions LEFT JOIN registrations r USING (reg_id) WHERE r.reg_id IS NULL",
    "submissions without a score": "SELECT count(*) FROM submissions WHERE score IS NULL",
    "banked submissions": "SELECT count(*) FROM submissions WHERE is_banked",
    "assessments without a due day": "SELECT count(*) FROM assessments WHERE due_day IS NULL",
}


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    data = Path(sys.argv[1])
    out = data / "oulad.duckdb"
    started = time.time()
    con = duckdb.connect(str(out))
    con.execute("SET threads = 2; SET memory_limit = '3GB'")
    build(con, data / "raw")
    for name, sql in ODDITIES.items():
        print(f"{name}: {con.execute(sql).fetchone()[0]:,}")
    con.close()
    print(f"{out} in {time.time() - started:.0f} s")


if __name__ == "__main__":
    main()
