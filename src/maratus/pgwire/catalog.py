"""PostgreSQL's catalog as a BI tool reads it: the tables of pg_catalog and information_schema that drivers and tools
query to list tables, columns and types (Npgsql loads every type from pg_type when it connects; Power BI lists tables
and columns from information_schema). They live in an SQLite database in memory (the standard library's), filled from
the model's table; a query is translated from PostgreSQL's SQL to SQLite's by sqlglot, with PostgreSQL's functions a
tool asks for (version(), format_type(), current_setting(), casts to regclass) given by Python.

A client's query runs here with bounds (limits.py): at most `catalog_timeout` seconds (SQLite's progress handler),
an answer of at most `catalog_rows` rows and `catalog_bytes` bytes, a text of at most a million characters, no write
(the database is read-only once filled); its regular expressions are matched by regex.py's automaton, never by
backtracking."""
from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.qualify import qualify

from .limits import Limits
from .messages import Field, Notice
from .pgtypes import BY_NAME, TYPES, PgType, from_value, shown
from .regex import PatternError, matches
from .table import Table
from .translate import output_names

VERSION = "PostgreSQL 14.0 (maratus pgwire endpoint)"
SERVER_VERSION = "14.0"
NAMESPACES = {"pg_catalog": 11, "public": 2200, "information_schema": 13_000}
FIRST_OID = 16_384                     # the OIDs of the model's tables: 16384, 16386, ...; their row types one more
MAX_TEXT = 1_000_000                   # characters of a text or bytes of a blob in a catalog query (SQLite's SQLITE_LIMIT_LENGTH)

def _pair(spec: str) -> tuple[str, str]:
    name, _, pgtype = spec.partition(":")
    return name, pgtype


# schema -> table -> "column:type ..." (the columns tools read; PostgreSQL has more)
SCHEMA: dict[str, dict[str, str]] = {
    "pg_catalog": {
        "pg_namespace": "oid:oid nspname:name nspowner:oid nspacl:text",
        "pg_type": "oid:oid typname:name typnamespace:oid typowner:oid typlen:int2 typbyval:bool typtype:char typcategory:char typispreferred:bool "
                   "typisdefined:bool typdelim:char typrelid:oid typsubscript:oid typelem:oid typarray:oid typinput:oid typoutput:oid typreceive:oid "
                   "typsend:oid typmodin:oid typmodout:oid typanalyze:oid typalign:char typstorage:char typnotnull:bool typbasetype:oid typtypmod:int4 "
                   "typndims:int4 typcollation:oid typdefaultbin:text typdefault:text typacl:text",
        "pg_class": "oid:oid relname:name relnamespace:oid reltype:oid reloftype:oid relowner:oid relam:oid relfilenode:oid reltablespace:oid "
                    "relpages:int4 reltuples:float4 relallvisible:int4 reltoastrelid:oid relhasindex:bool relisshared:bool relpersistence:char "
                    "relkind:char relnatts:int2 relchecks:int2 relhasrules:bool relhastriggers:bool relhassubclass:bool relrowsecurity:bool "
                    "relforcerowsecurity:bool relispopulated:bool relreplident:char relispartition:bool relrewrite:oid relacl:text reloptions:text "
                    "relpartbound:text relhasoids:bool",
        "pg_attribute": "attrelid:oid attname:name atttypid:oid attstattarget:int4 attlen:int2 attnum:int2 attndims:int4 attcacheoff:int4 "
                        "atttypmod:int4 attbyval:bool attalign:char attstorage:char attcompression:char attnotnull:bool atthasdef:bool "
                        "atthasmissing:bool attidentity:char attgenerated:char attisdropped:bool attislocal:bool attinhcount:int4 "
                        "attcollation:oid attacl:text attoptions:text attfdwoptions:text",
        "pg_proc": "oid:oid proname:name pronamespace:oid proowner:oid prolang:oid prorettype:oid proargtypes:text prokind:char proretset:bool",
        "pg_range": "rngtypid:oid rngsubtype:oid rngmultitypid:oid rngcollation:oid rngsubopc:oid rngcanonical:oid rngsubdiff:oid",
        "pg_enum": "oid:oid enumtypid:oid enumsortorder:float4 enumlabel:name",
        "pg_database": "oid:oid datname:name datdba:oid encoding:int4 datcollate:name datctype:name datistemplate:bool datallowconn:bool "
                       "datconnlimit:int4 dattablespace:oid datacl:text",
        "pg_roles": "oid:oid rolname:name rolsuper:bool rolinherit:bool rolcreaterole:bool rolcreatedb:bool rolcanlogin:bool rolreplication:bool "
                    "rolconnlimit:int4 rolpassword:text rolvaliduntil:timestamptz rolbypassrls:bool rolconfig:text",
        "pg_user": "usename:name usesysid:oid usecreatedb:bool usesuper:bool userepl:bool usebypassrls:bool passwd:text valuntil:timestamptz useconfig:text",
        "pg_settings": "name:text setting:text unit:text category:text short_desc:text extra_desc:text context:text vartype:text source:text",
        "pg_description": "objoid:oid classoid:oid objsubid:int4 description:text",
        "pg_constraint": "oid:oid conname:name connamespace:oid contype:char condeferrable:bool condeferred:bool convalidated:bool conrelid:oid "
                         "contypid:oid conindid:oid confrelid:oid confupdtype:char confdeltype:char confmatchtype:char conkey:text confkey:text "
                         "conbin:text",
        "pg_index": "indexrelid:oid indrelid:oid indnatts:int2 indnkeyatts:int2 indisunique:bool indisprimary:bool indisexclusion:bool "
                    "indimmediate:bool indisclustered:bool indisvalid:bool indkey:text indexprs:text indpred:text",
        "pg_inherits": "inhrelid:oid inhparent:oid inhseqno:int4",
        "pg_attrdef": "oid:oid adrelid:oid adnum:int2 adbin:text",
        "pg_am": "oid:oid amname:name amhandler:oid amtype:char",
        "pg_tablespace": "oid:oid spcname:name spcowner:oid spcacl:text spcoptions:text",
        "pg_collation": "oid:oid collname:name collnamespace:oid collowner:oid collprovider:char collencoding:int4 collcollate:name collctype:name",
        "pg_extension": "oid:oid extname:name extowner:oid extnamespace:oid extrelocatable:bool extversion:text",
        "pg_tables": "schemaname:name tablename:name tableowner:name tablespace:name hasindexes:bool hasrules:bool hastriggers:bool rowsecurity:bool",
        "pg_views": "schemaname:name viewname:name viewowner:name definition:text",
        "pg_matviews": "schemaname:name matviewname:name matviewowner:name tablespace:name hasindexes:bool ispopulated:bool definition:text",
        "pg_sequence": "seqrelid:oid seqtypid:oid seqstart:int8 seqincrement:int8 seqmax:int8 seqmin:int8 seqcache:int8 seqcycle:bool",
        "pg_trigger": "oid:oid tgrelid:oid tgname:name tgenabled:char tgisinternal:bool",
        "pg_rewrite": "oid:oid rulename:name ev_class:oid ev_type:char is_instead:bool",
        "pg_foreign_table": "ftrelid:oid ftserver:oid ftoptions:text",
        "pg_partitioned_table": "partrelid:oid partstrat:char partnatts:int2",
    },
    "information_schema": {
        "schemata": "catalog_name:name schema_name:name schema_owner:name default_character_set_catalog:name default_character_set_schema:name "
                    "default_character_set_name:name sql_path:text",
        "tables": "table_catalog:name table_schema:name table_name:name table_type:varchar self_referencing_column_name:name "
                  "reference_generation:varchar user_defined_type_catalog:name user_defined_type_schema:name user_defined_type_name:name "
                  "is_insertable_into:varchar is_typed:varchar commit_action:varchar",
        "columns": "table_catalog:name table_schema:name table_name:name column_name:name ordinal_position:int4 column_default:varchar "
                   "is_nullable:varchar data_type:varchar character_maximum_length:int4 character_octet_length:int4 numeric_precision:int4 "
                   "numeric_precision_radix:int4 numeric_scale:int4 datetime_precision:int4 interval_type:varchar interval_precision:int4 "
                   "character_set_catalog:name character_set_schema:name character_set_name:name collation_catalog:name collation_schema:name "
                   "collation_name:name domain_catalog:name domain_schema:name domain_name:name udt_catalog:name udt_schema:name udt_name:name "
                   "scope_catalog:name scope_schema:name scope_name:name maximum_cardinality:int4 dtd_identifier:name is_self_referencing:varchar "
                   "is_identity:varchar identity_generation:varchar identity_start:varchar identity_increment:varchar identity_maximum:varchar "
                   "identity_minimum:varchar identity_cycle:varchar is_generated:varchar generation_expression:varchar is_updatable:varchar",
        "views": "table_catalog:name table_schema:name table_name:name view_definition:varchar check_option:varchar is_updatable:varchar "
                 "is_insertable_into:varchar",
        "table_constraints": "constraint_catalog:name constraint_schema:name constraint_name:name table_catalog:name table_schema:name "
                             "table_name:name constraint_type:varchar is_deferrable:varchar initially_deferred:varchar enforced:varchar",
        "key_column_usage": "constraint_catalog:name constraint_schema:name constraint_name:name table_catalog:name table_schema:name "
                            "table_name:name column_name:name ordinal_position:int4 position_in_unique_constraint:int4",
        "referential_constraints": "constraint_catalog:name constraint_schema:name constraint_name:name unique_constraint_catalog:name "
                                   "unique_constraint_schema:name unique_constraint_name:name match_option:varchar update_rule:varchar delete_rule:varchar",
        "constraint_column_usage": "table_catalog:name table_schema:name table_name:name column_name:name constraint_catalog:name "
                                   "constraint_schema:name constraint_name:name",
        "routines": "specific_catalog:name specific_schema:name specific_name:name routine_catalog:name routine_schema:name routine_name:name "
                    "routine_type:varchar data_type:varchar",
        "parameters": "specific_catalog:name specific_schema:name specific_name:name ordinal_position:int4 parameter_mode:varchar "
                      "parameter_name:name data_type:varchar",
    },
}
COLUMNS: dict[tuple[str, str], list[tuple[str, str]]] = {(s, t): [_pair(c) for c in spec.split()] for s, tables in SCHEMA.items() for t, spec in tables.items()}
TABLES = {t: s for (s, t) in COLUMNS}           # a catalog table -> its schema (the names do not repeat)
_SQLGLOT = {"oid": "BIGINT", "int2": "SMALLINT", "int4": "INT", "int8": "BIGINT", "bool": "BOOLEAN", "float4": "FLOAT", "float8": "DOUBLE",
            "timestamptz": "TIMESTAMPTZ", "text": "TEXT", "varchar": "VARCHAR", "name": "VARCHAR", "char": "VARCHAR"}
_BACK = {"SMALLINT": "int2", "INT": "int4", "BIGINT": "int8", "BOOLEAN": "bool", "FLOAT": "float4", "DOUBLE": "float8", "TEXT": "text",
         "VARCHAR": "text", "CHAR": "text", "DATE": "date", "TIMESTAMP": "timestamp", "TIMESTAMPTZ": "timestamptz", "DECIMAL": "numeric"}


SPELLED = {"semantic.as_of": "as_of", "transaction isolation level": "transaction_isolation", "time zone": "timezone"}      # other names of a setting


@dataclass(slots=True)
class Session:
    """What a connection says about itself: its user and database, and its settings. `day`: the day its requests are answered as of when it set none."""
    user: str
    database: str
    settings: dict[str, str]
    day: str = ""

    def shown(self) -> dict[str, str]:
        """The settings by name, `as_of` always among them: the day in force."""
        return {"as_of": self.day, **self.settings}


Give = Callable[[str, str | None, bool], tuple[Notice, ...]]          # set_config(): a setting's name, its value, for this transaction alone


def _setting_rows(s: Session) -> list[dict[str, Any]]:
    return [{"name": k, "setting": v, "context": "user", "vartype": "string", "source": "default"} for k, v in s.shown().items()]


class CatalogError(Exception):
    def __init__(self, notice: Notice):
        super().__init__(notice.message)
        self.notice = notice


def is_catalog(table: exp.Table) -> bool:
    db = table.db.lower()
    return db in ("pg_catalog", "information_schema") or (not db and table.name.lower() in TABLES)


class Catalog:
    """The catalog of one connection (an SQLite database in memory), for the model's tables."""

    def __init__(self, tables: list[Table], session: Session, limits: Limits | None = None, give: Give | None = None):
        self.tables, self.session, self.limits, self.give = tables, session, limits or Limits(), give
        self.failure = ""                  # why the last regular expression was refused
        self.refused: Exception | None = None         # why set_config() refused its setting
        self.notices: tuple[Notice, ...] = ()         # what the last query's set_config() has to say
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        for schema in SCHEMA:
            self.db.execute(f"ATTACH DATABASE ':memory:' AS {schema}")
        for (schema, table), cols in COLUMNS.items():
            self.db.execute(f"CREATE TABLE {schema}.{table} ({', '.join(f'{c} {_affinity(t)}' for c, t in cols)})")
        for (schema, table), rows in _rows(tables, session).items():
            names = [c for c, _ in COLUMNS[(schema, table)]]
            for r in rows:
                self.db.execute(f"INSERT INTO {schema}.{table} ({', '.join(r)}) VALUES ({', '.join('?' * len(r))})", list(r.values()))
            assert all(set(r) <= set(names) for r in rows), (table, rows[:1])
        self._functions()
        self.descriptions = {(o, n): d for o, n, d in self.db.execute("SELECT objoid, objsubid, description FROM pg_catalog.pg_description")}
        self.db.execute("PRAGMA query_only = ON")
        self.db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_TEXT)
        self.db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_TEXT)
        self.db.setlimit(sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH, 10_000)

    def run(self, tree: exp.Expr) -> tuple[list[Field], list[tuple[Any, ...]]]:
        """The answer of a SELECT over the catalog."""
        sql = _sqlite(tree.copy()).sql(dialect="sqlite")
        deadline = time.monotonic() + self.limits.catalog_timeout
        late = [False]

        def stop() -> bool:
            late[0] = late[0] or time.monotonic() > deadline
            return late[0]
        self.failure, self.refused, self.notices = "", None, ()
        if any(t.name.lower() == "pg_settings" for t in tree.find_all(exp.Table)):
            self._settings()
        self.db.set_progress_handler(stop, 10_000)
        try:
            cur = self.db.execute(sql)
            rows = self._fetch(cur)
        except sqlite3.Error as e:
            raise (self.refused or self._error(e, sql, late[0])) from e
        finally:
            self.db.set_progress_handler(None, 0)
        names = [d[0] for d in cur.description or ()]
        if isinstance(tree, exp.Select) and len(tree.expressions) == len(names) and not any(isinstance(p, exp.Star) for p in tree.expressions):
            names = output_names(tree)
        types = _types(tree, len(names))
        fields = [Field(n, types[i] or from_value([r[i] for r in rows])) for i, n in enumerate(names)]
        return fields, [tuple(_value(f.type, v) for f, v in zip(fields, r)) for r in rows]

    def _settings(self) -> None:
        """pg_settings as the settings stand now: they change while the connection lives."""
        self.db.execute("PRAGMA query_only = OFF")
        self.db.execute("DELETE FROM pg_catalog.pg_settings")
        for r in _setting_rows(self.session):
            self.db.execute(f"INSERT INTO pg_catalog.pg_settings ({', '.join(r)}) VALUES ({', '.join('?' * len(r))})", list(r.values()))
        self.db.execute("PRAGMA query_only = ON")

    def _set_config(self, name: Any, value: Any, local: Any = False) -> str | None:
        """set_config(): SET as a function; its answer is the value now in force."""
        try:
            if self.give is not None:
                self.notices += self.give(str(name), None if value is None else str(value), bool(local))
        except Exception as e:
            self.refused = e
            raise
        return self.session.shown().get(SPELLED.get(str(name).lower(), str(name).lower()))

    def _fetch(self, cur: sqlite3.Cursor) -> list[Any]:
        """The rows of a query, refused (54000) past `catalog_rows` rows or `catalog_bytes` bytes."""
        rows: list[Any] = []
        size = 0
        while batch := cur.fetchmany(1000):
            rows += batch
            size += sum(len(v) if isinstance(v, (str, bytes)) else 8 for r in batch for v in r)
            if len(rows) > self.limits.catalog_rows or size > self.limits.catalog_bytes:
                raise CatalogError(Notice("54000", f"the answer of a catalog query holds more than {self.limits.catalog_rows:,} rows or "
                                                  f"{self.limits.catalog_bytes:,} bytes", hint="ask for fewer rows (WHERE, LIMIT)"))
        return rows

    def _error(self, e: sqlite3.Error, sql: str, late: bool) -> CatalogError:
        if late:
            return CatalogError(Notice("57014", "canceling statement due to statement timeout",
                                       detail=f"a query over the catalog runs at most {self.limits.catalog_timeout:g} s"))
        if self.failure:
            return CatalogError(Notice("2201B", f"invalid regular expression: {self.failure}"))
        if "too big" in str(e) or "too long" in str(e):
            return CatalogError(Notice("54000", f"{e}: a text in a catalog query holds at most {MAX_TEXT:,} characters"))
        return CatalogError(Notice("0A000", f"this catalog query is not supported by the endpoint: {e}", detail=sql))

    def _regexp(self, pattern: Any, value: Any) -> bool:
        """`value ~ pattern` (SQLite's REGEXP), by regex.py's automaton."""
        if value is None or pattern is None:
            return False
        try:
            return matches(str(pattern), str(value))
        except PatternError as e:
            self.failure = str(e)
            raise

    def _functions(self) -> None:
        s, db = self.session, self.db
        oid_of = {t.name: FIRST_OID + 2 * i for i, t in enumerate(self.tables)}
        name_of = {v: k for k, v in oid_of.items()}
        fixed: dict[str, Callable[..., Any]] = {
            "format_type": lambda oid, mod=None: None if oid is None else shown(int(oid)),
            "pg_get_userbyid": lambda oid: s.user,
            "pg_get_expr": lambda *a: None, "pg_get_indexdef": lambda *a: None, "pg_get_constraintdef": lambda *a: None,
            "pg_get_viewdef": lambda *a: None, "pg_get_triggerdef": lambda *a: None, "pg_get_function_result": lambda *a: None,
            "pg_get_function_arguments": lambda *a: None, "shobj_description": lambda *a: None,
            "pg_table_is_visible": lambda oid: True, "pg_type_is_visible": lambda oid: True, "pg_function_is_visible": lambda oid: True,
            "has_table_privilege": lambda *a: True, "has_schema_privilege": lambda *a: True, "has_database_privilege": lambda *a: True,
            "has_column_privilege": lambda *a: True, "has_any_column_privilege": lambda *a: True,
            "pg_encoding_to_char": lambda n: "UTF8", "pg_is_in_recovery": lambda: False, "pg_backend_pid": lambda: 1,
            "pg_relation_size": lambda *a: 0, "pg_total_relation_size": lambda *a: 0, "pg_table_size": lambda *a: 0, "pg_indexes_size": lambda *a: 0,
            "pg_size_pretty": lambda n: f"{n} bytes", "txid_current": lambda: 1, "inet_server_addr": lambda: None, "inet_server_port": lambda: None,
            "current_setting": lambda name, missing_ok=False: s.shown().get(SPELLED.get(str(name).lower(), str(name).lower())),
            "quote_ident": lambda x: x if re.fullmatch(r"[a-z_][a-z0-9_]*", str(x)) else '"' + str(x).replace('"', '""') + '"',
            "regexp": self._regexp,
            "obj_description": lambda oid, cat=None: self.descriptions.get((oid, 0)),
            "col_description": lambda oid, n: self.descriptions.get((oid, n)),
            "pgw_regclass": lambda v: _reg(v, oid_of, name_of),
            "to_regclass": lambda v: _reg(str(v), oid_of, name_of),
            "pgw_regtype": lambda v: _regtype(v),
            "pgw_regproc": lambda v: v,
            "pgw_regnamespace": lambda v: ({v: k for k, v in NAMESPACES.items()}.get(v, v) if isinstance(v, int) else NAMESPACES.get(str(v), v)),
            "pgw_bool": lambda v: None if v is None else str(v).lower() in ("t", "true", "1", "y", "yes", "on"),
            "array_to_string": lambda a, sep, *rest: a,
            "pg_postmaster_start_time": lambda: "2026-01-01 00:00:00",
        }
        for name, fn in fixed.items():
            db.create_function(name, -1, fn, deterministic=True)
        db.create_function("set_config", -1, self._set_config)


def _affinity(pgtype: str) -> str:
    return {"int2": "INTEGER", "int4": "INTEGER", "int8": "INTEGER", "oid": "INTEGER", "bool": "INTEGER", "float4": "REAL", "float8": "REAL"}.get(pgtype, "TEXT")


def _reg(v: Any, oid_of: dict[str, int], name_of: dict[int, str]) -> Any:
    """A cast to regclass: a name (schema-qualified or not, quoted or not) gives its OID, an OID its name."""
    if v is None:
        return None
    if isinstance(v, int):
        return name_of.get(v, str(v))
    name = str(v).split(".")[-1].strip('"')
    return oid_of.get(name, oid_of.get(name.lower()))


def _regtype(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, int):
        return shown(v)
    t = BY_NAME.get(str(v).lower().removeprefix("pg_catalog."))
    if t is None and str(v).startswith("_") and (e := BY_NAME.get(str(v)[1:])):
        return e.shown + "[]"
    return t.shown if t else str(v)


def _rows(tables: list[Table], s: Session) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """The rows of the catalog: the built-in types, the three schemas, and the model's tables with their columns."""
    pc, info = "pg_catalog", "information_schema"
    out: dict[tuple[str, str], list[dict[str, Any]]] = {k: [] for k in COLUMNS}
    out[(pc, "pg_namespace")] = [{"oid": o, "nspname": n, "nspowner": 10} for n, o in NAMESPACES.items()]
    out[(pc, "pg_proc")] = [{"oid": 2400, "proname": "array_recv", "pronamespace": 11, "prokind": "f", "proretset": False}]
    for i, ty in enumerate(TYPES):
        out[(pc, "pg_proc")].append({"oid": 5000 + i, "proname": f"{ty.name}recv", "pronamespace": 11, "prokind": "f", "proretset": False})
        out[(pc, "pg_type")].append(_type_row(ty.oid, ty.name, ty.length, ty.kind, ty.category, 5000 + i, elem=0, array=ty.array))
        if ty.array:
            out[(pc, "pg_type")].append(_type_row(ty.array, "_" + ty.name, -1, "b", "A", 2400, elem=ty.oid, array=0))
    out[(pc, "pg_database")] = [{"oid": 16_383, "datname": s.database, "datdba": 10, "encoding": 6, "datcollate": "C", "datctype": "C",
                                 "datistemplate": False, "datallowconn": True, "datconnlimit": -1, "dattablespace": 1663}]
    out[(pc, "pg_roles")] = [{"oid": 10, "rolname": s.user, "rolsuper": False, "rolinherit": True, "rolcreaterole": False, "rolcreatedb": False,
                              "rolcanlogin": True, "rolreplication": False, "rolconnlimit": -1, "rolbypassrls": False}]
    out[(pc, "pg_user")] = [{"usename": s.user, "usesysid": 10, "usecreatedb": False, "usesuper": False, "userepl": False, "usebypassrls": False}]
    out[(pc, "pg_settings")] = _setting_rows(s)
    out[(pc, "pg_am")] = [{"oid": 2, "amname": "heap", "amtype": "t"}, {"oid": 403, "amname": "btree", "amtype": "i"}]
    out[(pc, "pg_tablespace")] = [{"oid": 1663, "spcname": "pg_default", "spcowner": 10}, {"oid": 1664, "spcname": "pg_global", "spcowner": 10}]
    out[(pc, "pg_collation")] = [{"oid": 100, "collname": "default", "collnamespace": 11, "collowner": 10, "collprovider": "d", "collencoding": -1}]
    out[(info, "schemata")] = [{"catalog_name": s.database, "schema_name": n, "schema_owner": s.user} for n in NAMESPACES]
    for i, t in enumerate(tables):
        oid = FIRST_OID + 2 * i
        out[(pc, "pg_class")].append({"oid": oid, "relname": t.name, "relnamespace": 2200, "reltype": oid + 1, "reloftype": 0, "relowner": 10,
                                      "relam": 2, "relfilenode": oid, "reltablespace": 0, "relpages": 0, "reltuples": -1, "relallvisible": 0,
                                      "reltoastrelid": 0, "relhasindex": False, "relisshared": False, "relpersistence": "p", "relkind": "r",
                                      "relnatts": len(t.columns), "relchecks": 0, "relhasrules": False, "relhastriggers": False, "relhassubclass": False,
                                      "relrowsecurity": False, "relforcerowsecurity": False, "relispopulated": True, "relreplident": "d",
                                      "relispartition": False, "relrewrite": 0, "relhasoids": False})
        out[(pc, "pg_type")].append(_type_row(oid + 1, t.name, -1, "c", "C", 0, elem=0, array=0, namespace=2200, relid=oid))
        out[(pc, "pg_tables")].append({"schemaname": "public", "tablename": t.name, "tableowner": s.user, "hasindexes": False, "hasrules": False,
                                       "hastriggers": False, "rowsecurity": False})
        out[(info, "tables")].append({"table_catalog": s.database, "table_schema": "public", "table_name": t.name, "table_type": "BASE TABLE",
                                      "is_insertable_into": "NO", "is_typed": "NO"})
        if t.description:
            out[(pc, "pg_description")].append({"objoid": oid, "classoid": 1259, "objsubid": 0, "description": t.description})
        for n, c in enumerate(t.columns, 1):
            out[(pc, "pg_attribute")].append({"attrelid": oid, "attname": c.name, "atttypid": c.type.oid, "attstattarget": -1, "attlen": c.type.length,
                                              "attnum": n, "attndims": 0, "attcacheoff": -1, "atttypmod": -1, "attbyval": 0 < c.type.length <= 8,
                                              "attalign": "i", "attstorage": "p", "attcompression": "", "attnotnull": False, "atthasdef": False,
                                              "atthasmissing": False, "attidentity": "", "attgenerated": "", "attisdropped": False, "attislocal": True,
                                              "attinhcount": 0, "attcollation": 100 if c.type.category == "S" else 0})
            out[(info, "columns")].append(_column_row(s.database, t.name, n, c.name, c.type))
            if c.description:
                out[(pc, "pg_description")].append({"objoid": oid, "classoid": 1259, "objsubid": n, "description": c.description})
    return out


def _type_row(oid: int, name: str, length: int, kind: str, category: str, receive: int, elem: int, array: int,
              namespace: int = 11, relid: int = 0) -> dict[str, Any]:
    return {"oid": oid, "typname": name, "typnamespace": namespace, "typowner": 10, "typlen": length, "typbyval": 0 < length <= 8,
            "typtype": kind, "typcategory": category, "typispreferred": False, "typisdefined": True, "typdelim": ",", "typrelid": relid,
            "typsubscript": 0, "typelem": elem, "typarray": array, "typinput": 0, "typoutput": 0, "typreceive": receive, "typsend": 0,
            "typmodin": 0, "typmodout": 0, "typanalyze": 0, "typalign": "i", "typstorage": "p", "typnotnull": False, "typbasetype": 0,
            "typtypmod": -1, "typndims": 0, "typcollation": 100 if category == "S" else 0}


def _column_row(database: str, table: str, n: int, name: str, t: PgType) -> dict[str, Any]:
    precision = {"int2": (16, 2, 0), "int4": (32, 2, 0), "int8": (64, 2, 0), "float4": (24, 2, None), "float8": (53, 2, None)}.get(t.name)
    return {"table_catalog": database, "table_schema": "public", "table_name": table, "column_name": name, "ordinal_position": n,
            "is_nullable": "YES", "data_type": t.shown, "numeric_precision": precision and precision[0],
            "numeric_precision_radix": 10 if t.name == "numeric" else precision and precision[1], "numeric_scale": precision and precision[2],
            "datetime_precision": 0 if t.name == "date" else 6 if t.category == "D" else None, "udt_catalog": database, "udt_schema": "pg_catalog",
            "udt_name": t.name, "dtd_identifier": str(n), "is_self_referencing": "NO", "is_identity": "NO", "is_generated": "NEVER", "is_updatable": "NO"}


# ---------------------------------------------------------------------------------------------------- PostgreSQL -> SQLite

TEXTUAL = {"TEXT", "VARCHAR", "CHAR", "NAME", "BPCHAR", "NCHAR", "NVARCHAR"}
WHOLE = {"INT", "SMALLINT", "BIGINT", "TINYINT", "UINT", "UBIGINT"}


def _sqlite(tree: exp.Expr) -> exp.Expr:
    """PostgreSQL's words SQLite has not: qualified functions, casts to reg* types and booleans, = ANY(ARRAY[...]),
    COLLATE, the session's functions (current_user, version())."""
    def fix(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Dot) and isinstance(node.expression, (exp.Func, exp.Anonymous)) and node.this.name.lower() == "pg_catalog":
            func: exp.Expr = node.expression
            return func
        if isinstance(node, exp.Collate):
            collated: exp.Expr = node.this
            return collated
        if isinstance(node, exp.Cast):
            return _cast(node)
        if isinstance(node, exp.EQ) and isinstance(node.expression, exp.Any) and isinstance(node.expression.this.unnest(), exp.Array):
            return exp.In(this=node.this, expressions=list(node.expression.this.unnest().expressions))
        match node:
            case exp.CurrentUser() | exp.SessionUser():
                return exp.Anonymous(this="current_setting", expressions=[exp.Literal.string("session_authorization")])
            case exp.CurrentDatabase() | exp.CurrentCatalog():
                return exp.Anonymous(this="current_setting", expressions=[exp.Literal.string("pgwire.database")])
            case exp.CurrentSchema():
                return exp.Literal.string("public")
            case exp.CurrentVersion():
                return exp.Literal.string(VERSION)
            case exp.Anonymous() if node.name.lower() == "version":
                return exp.Literal.string(VERSION)
        return node
    out: exp.Expr = tree.transform(fix)
    return out


def _cast(node: exp.Cast) -> exp.Expr:
    to = node.to
    name = (str(to.this) if isinstance(to, exp.ObjectIdentifier) else to.sql(dialect="postgres")).upper().split("(")[0]
    if name in ("REGCLASS", "REGTYPE", "REGPROC", "REGPROCEDURE", "REGNAMESPACE"):
        fn = {"REGPROCEDURE": "REGPROC"}.get(name, name).lower()
        return exp.Anonymous(this=f"pgw_{fn}", expressions=[node.this])
    if name in ("BOOLEAN", "BOOL"):
        return exp.Anonymous(this="pgw_bool", expressions=[node.this])
    if name in TEXTUAL or name.startswith("VARCHAR") or name == "\"CHAR\"":
        return exp.cast(node.this, "TEXT")
    if name in WHOLE or name in ("OID", "INT2", "INT4", "INT8", "INTEGER"):
        return exp.cast(node.this, "INTEGER")
    if name in ("FLOAT", "DOUBLE", "REAL", "FLOAT4", "FLOAT8", "DOUBLE PRECISION", "DECIMAL", "NUMERIC"):
        return exp.cast(node.this, "REAL")
    inner: exp.Expr = node.this
    return inner


def _types(tree: exp.Expr, n: int) -> list[PgType | None]:
    """The PostgreSQL type of each column of a catalog query: the declared type of a column read as it is, else the type
    sqlglot derives; None where neither knows (then the values decide)."""
    out: list[PgType | None] = [None] * n
    try:
        schema: dict[str, object] = {s: {t: {c: _SQLGLOT.get(ty, ty.upper()) for c, ty in COLUMNS[(s, t)]} for t in tables} for s, tables in SCHEMA.items()}
        q = annotate_types(qualify(_sqlite(tree.copy()), schema=schema, dialect="postgres", validate_qualify_columns=False),
                           schema=schema)
    except (SqlglotError, KeyError, ValueError, AttributeError):
        return out
    if not isinstance(q, exp.Select) or len(q.expressions) != n:
        return out
    sources = {s.alias_or_name: s for s in q.find_all(exp.Table)}
    for i, p in enumerate(q.expressions):
        col = p.unalias()
        if isinstance(col, exp.Column) and (src := sources.get(col.table)) is not None and (key := (src.db.lower(), src.name.lower())) in COLUMNS:
            declared = dict(COLUMNS[key]).get(col.name.lower())
            if declared is not None:
                out[i] = BY_NAME["text"] if declared in ("text",) else BY_NAME[declared]
                continue
        kind = p.type.this.name if p.type is not None else ""
        out[i] = BY_NAME[_BACK[kind]] if kind in _BACK else None
    return out


def _value(t: PgType, v: Any) -> Any:
    """SQLite's value as the column's type: its booleans are 0 and 1."""
    if v is None:
        return None
    if t.name == "bool":
        return bool(v) if not isinstance(v, str) else v.lower() in ("t", "true", "1")
    if t.category == "N" and isinstance(v, str):
        return None if not v.strip() else float(v) if t.name in ("float4", "float8", "numeric") else int(float(v))
    return v
