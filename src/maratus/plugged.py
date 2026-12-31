"""Commands of other installed packages: `python -m maratus NAME ...` runs what a package offers under NAME.

A package offers a command by an entry point (docs/development.md, "A command of your own package"):

    [project.entry-points."maratus.commands"]
    lint = "my_package.cli:main"

`main` takes the arguments after the name, a list of texts, and returns the exit code (None is 0). Installed is enough:
nothing is registered in a file of ours. The code of a package is imported when its command is asked for and never for
`--help`, which reads the names alone. The library's own commands come first: no package takes the place of `check`.
"""
from __future__ import annotations

import sys
from collections.abc import Iterable
from importlib.metadata import EntryPoint, entry_points

GROUP = f"{__package__}.commands"


def offered() -> dict[str, list[EntryPoint]]:
    """Name -> the entry points under it, one for each package that offers it. The same package found twice on the path is one."""
    out: dict[str, dict[tuple[str, str], EntryPoint]] = {}
    for e in sorted(entry_points(group=GROUP), key=lambda e: (e.name, _package(e))):
        out.setdefault(e.name, {}).setdefault((_package(e), e.value), e)
    return {name: list(found.values()) for name, found in out.items()}


def _package(e: EntryPoint) -> str:
    return f"{e.dist.name} {e.dist.version}" if e.dist is not None else e.value


def told(own: Iterable[str]) -> str:
    """The lines of --help: each command of a package and whose it is, a name the library has itself told as not reached. Empty with no such package."""
    found, taken = offered(), set(own)
    if not found:
        return ""
    width = max(28, *map(len, found))
    lines = [f"  {name:<{width}}  {' and '.join(map(_package, those))}{': not reached, the library has a command of this name' if name in taken else ''}" for name, those in found.items()]
    return "\n\nCommands of installed packages:\n" + "\n".join(lines)


def run(those: list[EntryPoint], argv: list[str]) -> int:
    """The command, given the arguments after its name; 2 and one line on stderr when two packages offer it or its package cannot be loaded."""
    name = those[0].name
    if len(those) > 1:
        print(f"{name}: offered by {' and '.join(map(_package, those))}: uninstall one of them", file=sys.stderr)
        return 2
    try:
        command = those[0].load()
    except Exception as e:          # noqa: BLE001  whatever its import raises is its own
        print(f"{name}: the package {_package(those[0])} cannot be loaded: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    code = command(argv)
    return 0 if code is None else int(code)
