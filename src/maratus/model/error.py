"""ModelError: what every check of a model raises."""
from __future__ import annotations


class ModelError(ValueError):
    """The model file is inconsistent. From `load`, the text starts with the file and the line (`model.yaml:12: ...`),
    also in `line`, when the error names something found in the file; `path` is that file (a base's, for an error in
    what a model takes from the model it extends)."""
    line: int | None = None
    path: str | None = None
