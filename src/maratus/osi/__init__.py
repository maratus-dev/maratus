"""Apache Ossie (the Open Semantic Interchange) documents: a model written as one (`to_osi`) and one read as a model
(`from_osi`). What maps and what does not: docs/design/osi.md. `python -m maratus osi export MODEL` and
`osi import FILE` on the command line."""
from __future__ import annotations

from .read import Imported, OsiError, from_osi
from .write import VENDOR, VERSION, Exported, to_osi

__all__ = ["VENDOR", "VERSION", "Exported", "Imported", "OsiError", "from_osi", "to_osi"]
