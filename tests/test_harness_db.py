"""The harness database from Python: the module, the Database page's API, and the agent's hdb_* tools.

The Rust side is tested in rust/core/src/db/tests.rs; these check the glue: where the databases live, the read-only
harness stores, the router-PIN guard on every change, downloads and uploads, and the tools inside the workspace.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.utils import harness_db
from brain.utils.datastore import access
from tools.toolbox import CATALOG
from web import db_api, pending_uploads


@pytest.fixture(autouse=True)
def stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Databases in a temp folder, and one harness store with a row in it."""
    monkeypatch.setattr(harness_db, "root", lambda: tmp_path / "databases")
    usage = tmp_path / "usage.db"
    with sqlite3.connect(usage) as conn:
        conn.execute("CREATE TABLE usage (model TEXT, tokens INTEGER)")
        conn.execute("INSERT INTO usage VALUES ('m', 5)")
    monkeypatch.setattr(harness_db, "system_stores",
                        lambda: [{"name": "sistem-router", "path": str(usage), "note": "Router"}])
    return tmp_path


def shop() -> None:
    harness_db.call("create_db", name="toko")
    harness_db.call("create_table", db="toko", table="produk", columns=[
        {"name": "id", "type": "INTEGER", "pk": True, "autoinc": True},
        {"name": "nama", "type": "TEXT", "notnull": True},
        {"name": "harga", "type": "INTEGER", "default": 0}])
    harness_db.call("insert", db="toko", table="produk", rows=[{"nama": "Arabika", "harga": 45000}, {"nama": "Teh"}])


def test_databases_live_in_the_data_folder_and_stores_stay_read_only(stores: Path) -> None:
    shop()
    assert (stores / "databases" / "toko.sqlite3").is_file()
    listed = harness_db.call("databases")
    assert [d["name"] for d in listed["databases"]] == ["toko"]
    assert listed["system"][0]["system"] is True and listed["system"][0]["exists"] is True
    rows = harness_db.call("rows", db="toko", table="produk", sort="harga", desc=True)
    assert rows["rows"] == [[1, "Arabika", 45000], [2, "Teh", 0]] and rows["total"] == 2
    assert harness_db.call("rows", db="sistem-router", table="usage")["rows"] == [["m", 5]]
    for action, extra in [("insert", {"table": "usage", "values": {"model": "x"}}), ("drop_table", {"table": "usage"})]:
        with pytest.raises(harness_db.DbError, match="hanya bisa dibaca"):
            harness_db.call(action, db="sistem-router", **extra)
    with pytest.raises(harness_db.DbError, match="tidak bisa dihapus"):
        harness_db.call("drop_db", name="sistem-router")


def test_typed_sql_cannot_reach_other_files(stores: Path) -> None:
    shop()
    outside = stores / "luar.db"
    with pytest.raises(harness_db.DbError, match="ATTACH"):
        harness_db.call("query", db="toko", sql=f"ATTACH DATABASE '{outside}' AS luar")
    half = harness_db.call("query", db="toko", sql=f"SELECT count(*) FROM produk; VACUUM INTO '{outside}'")
    assert half["results"][0]["rows"] == [[2]] and half["failed"]["at"] == 2
    assert not outside.exists()


# ── web/db_api.py ───────────────────────────────────────────────────────────


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    app = FastAPI()
    app.include_router(db_api.router)
    return TestClient(app)


def test_reads_are_open_and_changes_need_the_router_pin(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    shop()
    monkeypatch.setattr(db_api, "can_edit", lambda request, pin: pin == "1234")
    assert client.post("/api/db/call", json={"action": "tables", "db": "toko"}).json()["tables"][0]["rows"] == 2
    refused = client.post("/api/db/call", json={"action": "insert", "db": "toko", "table": "produk", "values": {"nama": "Susu"}})
    assert refused.status_code == 403 and "PIN router" in refused.json()["detail"]
    sql = client.post("/api/db/call", json={"action": "query", "db": "toko", "sql": "DELETE FROM produk"})
    assert sql.status_code == 403
    done = client.post("/api/db/call", json={"action": "insert", "db": "toko", "table": "produk", "values": {"nama": "Susu"}},
                       headers={"X-Router-Pin": "1234"})
    assert done.status_code == 200 and done.json()["inserted"] == 1
    assert client.post("/api/db/call", json={"action": "format_disk"}).status_code == 400
    bad = client.post("/api/db/call", json={"action": "rows", "db": "toko", "table": "tidak_ada"})
    assert bad.status_code == 422 and "tidak_ada" in bad.json()["detail"]


def test_export_downloads_and_import_takes_an_upload(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    shop()
    monkeypatch.setattr(db_api, "can_edit", lambda request, pin: True)
    got = client.get("/api/db/export", params={"db": "toko", "table": "produk", "format": "csv"})
    assert got.status_code == 200 and "toko-produk.csv" in got.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(got.content.decode("utf-8-sig"))))
    assert rows[0] == ["id", "nama", "harga"] and rows[1] == ["1", "Arabika", "45000"]
    assert client.get("/api/db/export", params={"db": "toko", "format": "exe"}).status_code == 400

    token = pending_uploads.put("pelanggan.csv", b"nama;kota;kode\nAyu;Denpasar;007\nBagus;Gianyar;012\n")
    out = client.post("/api/db/import", json={"db": "toko", "table": "pelanggan", "format": "csv", "file": token}).json()
    assert out["rows"] == 2 and out["created"] is True
    kode = harness_db.call("rows", db="toko", table="pelanggan")["rows"][0][2]
    assert kode == "007"   # leading zeros stay text
    again = client.post("/api/db/import", json={"db": "toko", "table": "pelanggan", "format": "csv", "file": token})
    assert again.status_code == 410


# ── tools/toolbox/harness_db_tools.py ───────────────────────────────────────


def tool(tool_name: str, /, **kwargs: Any) -> dict[str, Any]:
    out: dict[str, Any] = CATALOG[tool_name].func(**kwargs)
    return out


def test_agent_tools_make_fill_and_move_data_inside_the_workspace(tmp_path: Path) -> None:
    work = tmp_path / "ws"
    work.mkdir()
    (work / "stok.csv").write_text("barang,jumlah\nkopi,12\nteh,4\n", encoding="utf-8")
    assert tool("hdb_create_db", name="gudang")["ok"]
    imported = tool("hdb_import", db="gudang", path="stok.csv", table="stok", workspace_path=str(work))
    assert imported["ok"] and imported["rows"] == 2
    assert tool("hdb_schema", db="gudang")["tables"][0]["name"] == "stok"
    assert tool("hdb_rows", db="gudang", table="stok", filters=[{"column": "jumlah", "op": ">", "value": 5}])["rows"] == [["kopi", 12]]
    assert tool("hdb_insert", db="gudang", table="stok", rows=[{"barang": "gula", "jumlah": 7}])["inserted"] == 1
    assert tool("hdb_sql", db="gudang", sql="SELECT sum(jumlah) FROM stok")["results"][0]["rows"] == [[23]]
    exported = tool("hdb_export", db="gudang", path="keluar/gudang.sql", workspace_path=str(work))
    assert exported["ok"] and exported["path"] == "keluar/gudang.sql"
    assert "INSERT INTO" in (work / "keluar" / "gudang.sql").read_text(encoding="utf-8")
    escaped = tool("hdb_export", db="gudang", path="../luar.sql", workspace_path=str(work))
    assert not escaped["ok"] and not (tmp_path / "luar.sql").exists()
    assert not tool("hdb_import", db="gudang", path="stok.exe", workspace_path=str(work))["ok"]


def test_a_team_agent_with_limited_rights_gets_no_database(tmp_path: Path) -> None:
    shop()
    with access.restrict(access.Access(grants={})):
        out = tool("hdb_rows", db="toko", table="produk")
    assert not out["ok"] and "tab Data" in out["error"]
