"""Measures with context, compiled to one SQL statement.

    from maratus import Engine
    engine = Engine.from_file("model.yaml", con="shop.duckdb")
    engine.show(["revenue", "arpu@D7@paid"], by="month")                       # the same request as a mapping, for JSON:
    engine.show({"measures": ["revenue", "arpu@D7@paid"], "by": ["month"]})
"""
from __future__ import annotations

from ._version import __version__ as __version__
from .cache import Cache, CacheInfo
from .change import Split
from .check import Report
from .columnar import NotesWarning
from .compiler import QUERY_ERRORS, Compiled, Query, QueryError, RollupUse, compile_query, parse, rollup_comment_sql, rollup_sql
from .contracts import Contracts
from .data_profile import Profile
from .dialect import DuckDB
from .dialect_clickhouse import ClickHouse
from .dialect_mssql import SqlServer
from .dialect_postgres import PgDuckDB, Postgres
from .difference import Decomposition
from .difference_side import Sides
from .engine import Engine
from .errors import ModelWarning
from .features import Features, Series, SpineTable
from .model import Control, Model, ModelError, Rollup, Saved, build, load
from .model_diff import ModelDiff, model_diff
from .nearest import Alternative, Nearest, nearest
from .notes import CODES as NOTE_CODES
from .notes import Note, as_dict
from .outside import Reading
from .profile_file import load_profile, save_profile
from .reconcile import Outcome, Reconciliation
from .result import Result, answer_schema
from .revision import Revision

__all__ = [
           "NOTE_CODES",
           "QUERY_ERRORS",
           "Alternative",
           "Cache",
           "CacheInfo",
           "ClickHouse",
           "Compiled",
           "Contracts",
           "Control",
           "Decomposition",
           "DuckDB",
           "Engine",
           "Features",
           "Model",
           "ModelDiff",
           "ModelError",
           "ModelWarning",
           "Nearest",
           "Note",
           "NotesWarning",
           "Outcome",
           "PgDuckDB",
           "Postgres",
           "Profile",
           "Query",
           "QueryError",
           "Reading",
           "Reconciliation",
           "Report",
           "Result",
           "Revision",
           "Rollup",
           "RollupUse",
           "Saved",
           "Series",
           "Sides",
           "SpineTable",
           "Split",
           "SqlServer",
           "answer_schema",
           "as_dict",
           "build",
           "compile_query",
           "load",
           "load_profile",
           "model_diff",
           "nearest",
           "parse",
           "rollup_comment_sql",
           "rollup_sql",
           "save_profile",
]
