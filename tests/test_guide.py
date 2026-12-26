"""docs/guide.md, README.md and docs/tour.md run as written. The guide: its blocks in order, in a fresh folder, and every table it shows is what its code prints.

- a ```yaml block starting with `# model.yaml` writes the file; one starting with `# add to model.yaml` appends to it;
- a ```python block runs (all in one namespace); a ```text block right after it must be exactly what it printed;
- a ```bash block runs its `python -m maratus ...` lines, each must exit with 0 (`pip` lines are skipped).
"""
from __future__ import annotations

import contextlib
import io
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs" / "guide.md"
BLOCK = re.compile(r"^```(\w+)\n(.*?)^```$", re.DOTALL | re.MULTILINE)


def blocks(page: Path = GUIDE) -> list[tuple[str, str]]:
    return [(m[1], m[2]) for m in BLOCK.finditer(page.read_text(encoding="utf-8"))]


def _runs_as_written(page: Path) -> int:
    """A page's ```python blocks in order, as one script from nothing; a ```text block after one is what it printed. Its yaml blocks are
    parts of a model shown to be read, its bash blocks install."""
    namespace: dict = {}
    printed: str | None = None
    shown = 0
    for kind, code in blocks(page):
        if kind == "text" and printed is not None:
            assert printed.rstrip() == code.rstrip(), f"{page.name} shows:\n{code}\nthe code prints:\n{printed}"
            shown += 1
        printed = None
        if kind == "python":
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                exec(compile(code, page.name, "exec"), namespace)          # noqa: S102 - this repository's own code
            printed = out.getvalue()
    for con in {id(c): c for c in namespace.values() if isinstance(c, duckdb.DuckDBPyConnection)}.values():
        con.close()
    return shown


def test_the_readme_runs_as_written(tmp_path, monkeypatch):
    """The front page is short: the query one writes first with its number, then the request with its note."""
    monkeypatch.chdir(tmp_path)
    assert _runs_as_written(ROOT / "README.md") == 2


def test_the_tour_runs_as_written(tmp_path, monkeypatch):
    """docs/tour.md is the page that builds a model step by step (it was the body of README before that page became short)."""
    monkeypatch.chdir(tmp_path)
    assert _runs_as_written(ROOT / "docs" / "tour.md") >= 10


def test_the_guide_runs_as_written(tmp_path, monkeypatch):
    (tmp_path / "examples" / "shop").mkdir(parents=True)
    shutil.copy(ROOT / "examples" / "shop" / "data.sql", tmp_path / "examples" / "shop" / "data.sql")
    monkeypatch.chdir(tmp_path)
    namespace: dict = {}
    printed: str | None = None
    ran = {"yaml": 0, "python": 0, "text": 0, "bash": 0}
    for kind, code in blocks():
        if kind == "text":
            assert printed is not None, f"a text block must follow a python block:\n{code}"
            assert printed.rstrip() == code.rstrip(), f"the guide shows:\n{code}\nthe code prints:\n{printed}"
        elif kind == "yaml":
            first, _, body = code.partition("\n")
            assert first in ("# model.yaml", "# add to model.yaml"), first
            with open("model.yaml", "a" if first.startswith("# add") else "w", encoding="utf-8") as f:
                f.write(("\n" if first.startswith("# add") else "") + body)
        elif kind == "python":
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                exec(compile(code, str(GUIDE), "exec"), namespace)          # noqa: S102 - the guide is this repository's own code
            printed = out.getvalue()
        elif kind == "bash":
            for line in code.splitlines():
                if line.startswith("python -m maratus"):
                    env = os.environ | {"PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(ROOT / "src")}
                    run = subprocess.run([sys.executable, *line.split()[1:]], check=False, capture_output=True, text=True, encoding="utf-8", env=env)
                    assert run.returncode == 0, f"{line}\n{run.stdout}{run.stderr}"
        else:
            raise AssertionError(f"a block of an unknown kind: {kind}")
        if kind != "python":
            printed = None
        ran[kind] += 1
    assert ran["python"] >= 5 and ran["text"] >= 5 and ran["bash"] >= 2 and ran["yaml"] == 2, ran
    namespace["engine"].con.close()


def test_a_database_that_is_not_there_is_said_in_one_line():
    run = subprocess.run([sys.executable, "-m", "maratus", "check", str(ROOT / "examples" / "shop" / "model.yaml"), "no_such.duckdb"], check=False,
                         capture_output=True, text=True, encoding="utf-8", env=os.environ | {"PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(ROOT / "src")})
    assert run.returncode == 2 and "database does not exist" in run.stderr and len(run.stderr.splitlines()) == 1
