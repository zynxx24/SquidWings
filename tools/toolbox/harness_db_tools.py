"""The harness database for agents: the same SQLite databases the owner sees on the Database page.

Everything goes through ``brain.utils.harness_db`` (the Rust core does the work), so the agent and the page share one
set of rules: the harness's own stores (``sistem-*``) are read-only, typed SQL cannot ATTACH other files, and every
answer names what changed. A team agent with limited data rights (``datastore.access``) gets none of these tools:
its owner grants it data sources on the Data tab instead.
"""

from __future__ import annotations

from typing import Any

from brain.utils import harness_db
from brain.utils.datastore import access

from . import _files
from .catalog import group, param, spec

group("harness_db", "Harness database (SQLite in the Rust core): make databases and tables, rows, SQL, import and export",
      "database harness, harness database, buat database, bikin database, buat tabel, bikin tabel, sqlite, sql, query, "
      "select, insert, simpan data, tabel baru, kolom, relasi, foreign key, impor csv ke database, ekspor database, "
      "phpmyadmin, database sendiri, catat data")

_MAX_ROWS = 100
_FORMATS = {"csv", "json", "sql"}


def _call(action: str, **request: Any) -> dict[str, Any]:
    if access.current() is not None:
        raise harness_db.DbError("Agent tim ini hanya boleh memakai sumber data yang diberikan pemiliknya (tab Data).")
    return harness_db.call(action, **request)


@spec("hdb_list", "List the harness databases: the owner's own (editable) and the harness's system stores (read-only, "
      "names start with sistem-), with table counts and sizes. Start here, then hdb_schema.",
      "harness_db", [], keywords="daftar database, database apa saja, lihat database, list database", lead=True)
def hdb_list() -> dict[str, Any]:
    return _call("databases")


@spec("hdb_create_db", "Make a new empty database. Name: letters, digits, _ or -, up to 64 characters.",
      "harness_db", [param("name", description="Database name, e.g. toko or keuangan_2026.")],
      keywords="buat database, bikin database baru, database baru, create database", read_only=False)
def hdb_create_db(name: str) -> dict[str, Any]:
    return _call("create_db", name=name)


@spec("hdb_schema", "Without table: every table of a database with row and column counts. With table: its columns (type, "
      "pk, notnull, unique, default), relations, indexes and CREATE statement.",
      "harness_db", [param("db", description="Database name from hdb_list."),
                     param("table", description="Table name; leave empty for the list of tables.", required=False, default="")],
      keywords="struktur tabel, kolom tabel, skema, schema, daftar tabel, relasi tabel")
def hdb_schema(db: str, table: str = "") -> dict[str, Any]:
    return _call("schema", db=db, table=table) if table.strip() else _call("tables", db=db)


@spec("hdb_create_table", "Make a table. columns: list of {name, type (INTEGER, TEXT, REAL, NUMERIC, BLOB, DATE, ...), pk, "
      "autoinc, notnull, unique, default}. relations (optional): list of {column, table, to, on_delete} where to is the "
      "target column (a primary key or UNIQUE column of the other table).",
      "harness_db", [param("db", description="Database name."), param("table", description="New table name."),
                     param("columns", "list", "Column definitions.", items="obj"),
                     param("relations", "list", "Foreign keys to other tables.", required=False, items="obj")],
      keywords="buat tabel, bikin tabel, tabel baru, create table", read_only=False)
def hdb_create_table(db: str, table: str, columns: list[dict[str, Any]],
                     relations: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return _call("create_table", db=db, table=table, columns=columns, relations=relations or [])


@spec("hdb_rows", "Read rows of a table, a page at a time. search looks in every column; filters is a list of {column, op, "
      "value} with op one of = != > < >= <= contains starts ends empty not_empty null not_null.",
      "harness_db", [param("db", description="Database name."), param("table", description="Table name."),
                     param("search", description="Words to look for in any column.", required=False, default=""),
                     param("filters", "list", "Conditions on columns.", required=False, items="obj"),
                     param("sort", description="Column to sort by.", required=False, default=""),
                     param("desc", "bool", "Sort descending.", required=False, default=False),
                     param("limit", "int", f"Rows to return (at most {_MAX_ROWS}).", required=False, default=20),
                     param("offset", "int", "Rows to skip.", required=False, default=0)],
      keywords="baca tabel, lihat isi tabel, isi database, cari di tabel, data di database")
def hdb_rows(db: str, table: str, search: str = "", filters: list[dict[str, Any]] | None = None, sort: str = "",
             desc: bool = False, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    return _call("rows", db=db, table=table, search=search, filters=filters or [], sort=sort, desc=bool(desc),
                 limit=max(1, min(int(limit), _MAX_ROWS)), offset=max(0, int(offset)))


@spec("hdb_insert", "Add rows to a table in one transaction: rows is a list of {column: value}. Columns left out get "
      "their default. Answers how many rows went in and the last rowid.",
      "harness_db", [param("db", description="Database name."), param("table", description="Table name."),
                     param("rows", "list", "Rows to add, each {column: value}.", items="obj")],
      keywords="tambah data, simpan ke database, insert, masukkan data, catat ke tabel", read_only=False)
def hdb_insert(db: str, table: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    return _call("insert", db=db, table=table, rows=rows)


@spec("hdb_sql", "Run SQL on a database, several statements separated by semicolons. Answers rows for each SELECT (up to "
      "1000) and changed-row counts for the rest; when a later statement fails, the ones before it have already run. "
      "System stores (sistem-*) only accept reading statements. ATTACH and VACUUM are refused.",
      "harness_db", [param("db", description="Database name."), param("sql", description="SQL statements.")],
      keywords="jalankan sql, query sql, select, update sql, delete sql, alter table, join tabel", read_only=False)
def hdb_sql(db: str, sql: str) -> dict[str, Any]:
    return _call("query", db=db, sql=sql)


@spec("hdb_import", "Load a CSV, JSON or SQL file from the workspace into a database. CSV and JSON fill a table (made from "
      "the header when it does not exist, types guessed from the values); a .sql file runs in one transaction.",
      "harness_db", [param("db", description="Database name."), param("path", description="File in the workspace."),
                     param("table", description="Target table for CSV or JSON.", required=False, default="")],
      keywords="impor csv ke database, import csv, masukkan csv ke tabel, load file ke database", workspace=True,
      read_only=False)
def hdb_import(db: str, path: str, table: str = "", workspace_path: str | None = None) -> dict[str, Any]:
    file = _files.source(path, workspace_path)
    kind = file.suffix.lower().lstrip(".")
    if kind not in _FORMATS:
        raise harness_db.DbError("Impor menerima file .csv, .json, atau .sql.")
    return _call("import", db=db, table=table, format=kind, path=str(file))


@spec("hdb_export", "Write a database (or one table) to a file in the workspace as CSV (one table), JSON or SQL, and answer "
      "its path, so it can be shared or opened.",
      "harness_db", [param("db", description="Database name."), param("path", description="Output file in the workspace."),
                     param("table", description="One table; empty for the whole database (JSON or SQL).", required=False,
                           default="")],
      keywords="ekspor database, export database, backup database, simpan tabel ke csv, unduh database", workspace=True,
      read_only=False)
def hdb_export(db: str, path: str, table: str = "", workspace_path: str | None = None) -> dict[str, Any]:
    file = _files.destination(path, workspace_path)
    kind = file.suffix.lower().lstrip(".")
    if kind not in _FORMATS:
        raise harness_db.DbError("Nama file ekspor harus berakhiran .csv, .json, atau .sql.")
    answer = _call("export", db=db, table=table, format=kind, path=str(file))
    return {**answer, "path": _files.relative(file, workspace_path)}
