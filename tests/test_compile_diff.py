"""tests/compile_diff.py finds a difference planted in the SQL, and only a real one: DuckDB's text is compared as sqlglot
prints it again, the other dialects' byte for byte, the notes and refusals as they are."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from compile_diff import differences

ROOT = Path(__file__).resolve().parents[1]
SQL = 'SELECT a, "b" FROM t WHERE x > 1'


def answers(**changes):
    base = {"r|duckdb": {"sql": SQL, "notes": ["N"], "columns": ["a"]}, "r|postgres": {"sql": SQL, "notes": ["N"], "columns": ["a"]},
            "q|postgres": {"error": "QueryError: no"}}
    for k, v in changes.items():
        base[k.replace("__", "|")] = {**base[k.replace("__", "|")], **v}
    return base


def test_only_real_differences_count():
    same = answers()
    assert list(differences(same, answers())) == []
    # DuckDB: the same statement spaced or written in other letters is the same
    assert list(differences(same, answers(r__duckdb={"sql": 'select a,  "b"\nFROM t where x > 1'}))) == []
    assert [k for k, _ in differences(same, answers(r__duckdb={"sql": 'SELECT a, "b" FROM t WHERE x >= 1'}))] == ["r|duckdb"]
    # the others: byte for byte
    assert [k for k, _ in differences(same, answers(r__postgres={"sql": SQL + " "}))] == ["r|postgres"]
    assert [w for _, w in differences(same, answers(r__postgres={"notes": ["M"]}))] == ["notes: ['N'] -> ['M']"]
    assert [k for k, _ in differences(same, answers(q__postgres={"error": "QueryError: other"}))] == ["q|postgres"]
    assert [k for k, _ in differences(same, {k: v for k, v in same.items() if k != "q|postgres"})] == ["q|postgres"]


def test_a_planted_change_of_the_compiler_is_found(tmp_path):
    """The tool run on two checkouts: this one against itself (no difference), and against a copy whose `finish` adds a
    space to every statement of the other databases (each of them differs, DuckDB's do not)."""
    run = [sys.executable, str(ROOT / "tests" / "compile_diff.py"), "--n", "3", "--no-controls", "--show", "0"]
    same = subprocess.run([*run, "--ref", str(ROOT)], check=False, capture_output=True, text=True, cwd=ROOT, timeout=600)
    assert same.returncode == 0, same.stdout + same.stderr
    assert " 0 differ" in same.stdout
    planted = tmp_path / "planted"
    shutil.copytree(ROOT / "src", planted / "src", ignore=shutil.ignore_patterns("__pycache__"))
    dialect = planted / "src" / "maratus" / "dialect.py"
    text = dialect.read_text(encoding="utf-8")
    end = ".sql(dialect=self.write, copy=False)\n"
    assert text.count(end) == 1
    dialect.write_text(text.replace(end, end[:-1] + ' + " "\n'), encoding="utf-8")
    found = subprocess.run([*run[:-1], "1000", "--ref", str(planted)], check=False, capture_output=True, text=True, cwd=ROOT, timeout=600)
    assert found.returncode == 1, found.stdout + found.stderr
    shown = [line[3:].rsplit(": ", 1) for line in found.stdout.splitlines() if line.startswith("== ")]
    differ = int(found.stdout.strip().splitlines()[-1].split("), ")[1].split()[0])     # "<n> statements (<r> refusals), <d> differ; ..."
    assert differ == len(shown) > 0
    assert {what for _, what in shown} == {"sql", "probe"}          # the statement `run` sends is finished the same way
    assert not any(key.endswith("|duckdb") for key, _ in shown), shown
    assert {key.rsplit("|", 1)[1] for key, _ in shown} == {"postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"}
