"""A client's button in Menu cepat: a PLN bill from OCR text to a checked CSV row. Every number here is made up."""

from __future__ import annotations

import csv
import json
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.utils import client_menu, local_ocr, pln_bill, workspace_context
from web import quick_api

# As the OCR gives it: commas and dots mixed up, a tick read as a letter, other columns on the same line.
BILL = """RINCIAN REKENING PT. PERUSAHAAN LISTRIK NEGARA (PERSERO)
Rekening 02-2026/ No:111122223333-0226
Total Yang Harus Dibayarkan* Rp 428.161
Alamat Pelanggan JL CONTOH 1 Total Tagihan** Rp 428,161
Faktor Kali Meter :1.00/ 100
LWBP WBP kVArh Twitter @pln123
Stand Akhir (01-02-2026) 1.012,500 506.000 969.523 Facebook PLN 123
Stand Awal (01-01-2026)  1,010.000  505,000  956.827
kWh LWBP  250  Tarif LWBP:Rp 1,000.50√
kWh WBP:  100  Tarif WBP: Rp 1.500.25
"""
VALUES = {"month": 1, "year": 2026, "account": "111122223333-0226", "lwbp_start": "1010.000", "lwbp_end": "1012.500",
          "wbp_start": "505.000", "wbp_end": "506.000", "factor": "100", "lwbp_price": "1000.50", "wbp_price": "1500.25",
          "total": "428161"}


@pytest.fixture
def menu(tmp_path, monkeypatch):
    folder = tmp_path / "toko-contoh"
    folder.mkdir()
    (folder / "menu.json").write_text(json.dumps({"client": "Bu Contoh", "title": "Listrik", "job": "pln", "csv": "listrik.csv"}))
    monkeypatch.setattr(workspace_context, "PROJECTS_ROOT", tmp_path)
    return client_menu.get("toko-contoh")


def rows(menu):
    with menu.csv.open(newline="", encoding="utf-8") as file:
        return list(csv.reader(file))


def test_a_bill_is_read_whatever_the_ocr_did_to_its_commas():
    assert pln_bill.read(BILL) == VALUES
    assert pln_bill.problems(pln_bill.bill(VALUES)) == []


def test_the_sums_round_where_pln_rounds():
    s = pln_bill.sums(pln_bill.bill(VALUES))
    assert (s.lwbp_kwh, s.wbp_kwh, s.tax, s.total) == (Decimal(250), Decimal(100), Decimal(28011), Decimal(428161))


@pytest.mark.parametrize("key", ["lwbp_start", "lwbp_end", "wbp_start", "wbp_end", "factor", "lwbp_price", "wbp_price", "total"])
def test_one_wrong_digit_is_noticed(key):
    wrong = {**VALUES, key: VALUES[key].replace("1", "7", 1) if "1" in VALUES[key] else VALUES[key].replace("5", "8", 1)}
    assert pln_bill.problems(pln_bill.bill(wrong))


@pytest.mark.parametrize("value", ["", "1,010.5", "1.010.000", "-5", "=1+1", "nan", "1e9", "٣"])
def test_a_number_can_only_be_written_one_way(value):
    with pytest.raises(pln_bill.BillError):
        pln_bill.bill({**VALUES, "lwbp_start": value})


def test_rows_go_in_oldest_first_and_only_once(menu):
    later = {**VALUES, "month": 2, "account": "111122223333-0326"}
    result = client_menu.add(menu, [later, VALUES])
    assert result["added"] == ["Januari 2026", "Februari 2026"]
    again = client_menu.add(menu, [VALUES])
    assert again["added"] == [] and again["skipped"] == ["Januari 2026"]
    found = rows(menu)
    assert found[0] == client_menu.HEADER and len(found) == 3
    assert found[1] == ["1", "Januari", "1010", "1012.5", "505", "506", "2.5", "100", "250", "1", "100", "1000.5", "1500.25",
                        "250125", "150025", "28011", "428161", "2026", "111122223333-0226"]


def test_one_wrong_bill_leaves_the_file_alone_unless_the_person_insists(menu):
    wrong = {**VALUES, "month": 2, "account": "111122223333-0326", "total": "1"}
    with pytest.raises(client_menu.MenuError, match="Februari 2026"):
        client_menu.add(menu, [VALUES, wrong])
    assert not menu.csv.exists()
    assert len(client_menu.add(menu, [VALUES, wrong], accept=True)["added"]) == 2


def test_a_file_changed_by_hand_is_kept(menu):
    client_menu.add(menu, [VALUES])
    before = menu.csv.read_text(encoding="utf-8").rstrip() + "\r\n\r\n"
    menu.csv.write_text("﻿" + before.rstrip(), encoding="utf-8", newline="")     # saved by Excel, no last line end
    client_menu.add(menu, [{**VALUES, "account": "111122223333-0326"}])
    assert [row[0] for row in rows(menu)] == ["NO", "1", "2"]
    menu.csv.write_text("apa,saja\r\n1,2\r\n", encoding="utf-8")
    with pytest.raises(client_menu.MenuError, match="Judul kolom"):
        client_menu.add(menu, [VALUES])
    assert menu.csv.read_text(encoding="utf-8").startswith("apa,saja")


def test_a_bad_menu_file_is_left_out(menu):
    for name, content in {"a": "bukan json", "b": '{"job": "lain"}', "c": '{"job": "pln", "csv": "../../x.csv"}', "d": "[]"}.items():
        (workspace_context.PROJECTS_ROOT / name).mkdir()
        (workspace_context.PROJECTS_ROOT / name / "menu.json").write_text(content)
    assert [m.id for m in client_menu.menus()] == ["toko-contoh"]


def test_the_api_from_photo_to_csv(menu, monkeypatch):
    app = FastAPI()
    app.include_router(quick_api.router)
    client = TestClient(app)
    base = "/api/quick/clients"
    assert client.get(base).json()["clients"][0] == {"id": "toko-contoh", "client": "Bu Contoh", "title": "Listrik",
                                                      "blurb": client_menu.JOBS["pln"], "csv": "listrik.csv", "has_csv": False}
    monkeypatch.setattr(local_ocr, "read_image", lambda data: BILL if data == b"rekening" else "foto kucing")
    read = client.post(f"{base}/toko-contoh/read", content=b"rekening").json()
    assert read == {"values": VALUES, "problems": []}
    assert client.post(f"{base}/toko-contoh/read", content=b"kucing").status_code == 422
    assert client.post(f"{base}/toko-contoh/read", content=b"").status_code == 400
    assert client.get(f"{base}/toko-contoh/csv").status_code == 404
    assert client.post(f"{base}/toko-contoh/rows", json={"rows": [read["values"]]}).json()["added"] == ["Januari 2026"]
    assert client.get(f"{base}/toko-contoh/csv").text.startswith("NO,BULAN,")
    for bad in ("..", "%2e%2e", "lain"):
        assert client.post(f"{base}/{bad}/rows", json={"rows": [VALUES]}).status_code == 404


def test_a_missing_field_is_named(menu, monkeypatch):
    monkeypatch.setattr(local_ocr, "read_image", lambda data: BILL.replace("Tarif WBP", "Tar1f"))
    found = client_menu.read_photo(b"x")
    assert "tarif WBP" in found["problems"][0] and "wbp_price" not in found["values"]


def test_rows_of_a_tilted_photo_stay_together():
    """The right end of a row sits 31 pixels lower, more than the 24 pixels between two rows."""
    def cell(x: float, row: int, text: str) -> local_ocr.Box:
        y = 100 + row * 24 + 0.035 * x
        return [[x, y], [x + 200, y + 7], [x + 200, y + 27], [x, y + 20]], text, 0.99

    boxes = [box for row in range(6) for box in (cell(50, row, f"label{row}"), cell(950, row, f"{row}00"))]
    text = local_ocr._text(local_ocr.Reading(boxes))
    assert text == "  \n".join(f"label{row}  {row}00" for row in range(6))


def test_a_straight_page_is_not_moved():
    boxes = [([[0, 40 * r], [300, 40 * r + 1], [300, 40 * r + 21], [0, 40 * r + 20]], "baris", 0.9) for r in range(6)]
    assert local_ocr._straightened(boxes) is boxes
