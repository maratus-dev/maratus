"""Commands of other installed packages (plugged.py): a package is a folder with its .dist-info, put on the path as pip leaves it."""
from __future__ import annotations

import sys

import pytest
from conftest import MODEL

from maratus.__main__ import COMMANDS, main
from maratus.plugged import GROUP

CLI = "def main(argv):\n    print('lint got', argv)\n    return CODE\n"


@pytest.fixture
def package(tmp_path, monkeypatch):
    """package(name, command, code): an installed package whose module `name` offers `command`."""
    def make(name: str, command: str, code: str) -> None:
        site = tmp_path / name                               # a folder of its own on the path, as two environments' site-packages
        info = site / f"{name}-1.2.dist-info"
        info.mkdir(parents=True)
        (site / f"{name}.py").write_text(code, encoding="utf-8")
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.2\n", encoding="utf-8")
        (info / "entry_points.txt").write_text(f"[maratus.commands]\n{command} = {name}:main\n", encoding="utf-8")
        monkeypatch.syspath_prepend(str(site))
        monkeypatch.delitem(sys.modules, name, raising=False)
    return make


def test_the_group_is_named_after_the_package():
    assert GROUP == "maratus.commands"


@pytest.mark.parametrize("returned, code", [("None", 0), ("0", 0), ("3", 3)])
def test_a_command_of_a_package_is_offered_and_run(package, capsys, returned, code):
    """--help names the command and its package and imports nothing of it; the command gets the arguments after its name, options of ours among them."""
    package("lintpack", "lint", CLI.replace("CODE", returned))
    with pytest.raises(SystemExit) as end:
        main(["--help"])
    shown = capsys.readouterr().out
    assert end.value.code == 0 and "Commands of installed packages:" in shown and "lintpack 1.2" in shown.split("  lint ")[1].splitlines()[0]
    assert "lintpack" not in sys.modules
    assert main(["lint", "query.sql", "--only", "x"]) == code
    assert capsys.readouterr().out == "lint got ['query.sql', '--only', 'x']\n"


def test_no_package_takes_the_place_of_a_command_of_the_library(package, capsys):
    package("greedy", "check", "raise RuntimeError('imported')")
    assert main(["check", str(MODEL)]) == 0
    assert "the model loads" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["-h"])
    assert "greedy 1.2: not reached, the library has a command of this name" in capsys.readouterr().out


def test_a_name_offered_twice_is_refused_with_both_packages(package, capsys):
    package("one", "lint", CLI.replace("CODE", "0"))
    package("two", "lint", CLI.replace("CODE", "0"))
    assert main(["lint"]) == 2
    said = capsys.readouterr()
    assert said.out == "" and said.err == "lint: offered by one 1.2 and two 1.2: uninstall one of them\n"


def test_a_package_that_cannot_be_imported_is_one_line(package, capsys):
    package("broken", "lint", "import a_module_nobody_has\n")
    assert main(["lint"]) == 2
    assert capsys.readouterr().err == "lint: the package broken 1.2 cannot be loaded: ModuleNotFoundError: No module named 'a_module_nobody_has'\n"


def test_with_no_such_package_nothing_changes(monkeypatch, capsys):
    """An unknown command is argparse's error with the library's names; --help has no empty heading."""
    monkeypatch.setattr("maratus.plugged.entry_points", lambda group: ())
    with pytest.raises(SystemExit) as end:
        main(["lint"])
    said = capsys.readouterr().err
    assert end.value.code == 2 and all(c in said for c in COMMANDS)  # Python 3.12.16 writes them without quotes
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "installed packages" not in capsys.readouterr().out
