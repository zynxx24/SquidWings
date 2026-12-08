"""Menu cepat buttons of a client: a ``menu.json`` in the client's project folder puts one in the web chat's menu.

    workspace/projects/<folder>/menu.json
    {"client": "Bu Sari", "title": "Tagihan listrik ke CSV", "job": "pln", "csv": "tagihan-listrik.csv"}

The button reads photos of bills with the local OCR (no model), shows the numbers, and adds them to the CSV in the
same folder. Client names and data stay in that folder, which is never in git. ``job`` is the kind of paper; only
``pln`` (brain/utils/pln_bill.py) for now.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import threading
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from brain.utils import pln_bill, workspace_context
from brain.utils.logger import get_logger

logger = get_logger(__name__)
JOBS = {"pln": "Foto rekening PLN dibaca, angkanya dicek, lalu masuk CSV"}
CSV_NAME = re.compile(r"^[\w][\w .-]{0,80}\.csv$")
# The first 17 are the client's Excel columns in order, so rows can be pasted straight into it.
HEADER = ["NO", "BULAN", "LWBP METERAN AWAL", "LWBP METERAN AKHIR", "WBP METERAN AWAL", "WBP METERAN AKHIR",
          "PEMAKAIAN LWBP", "FAKTOR KALI METER", "JUMLAH KALI METER LWBP", "PEMAKAIAN WBP", "JUMLAH KALI METER WBP",
          "TARIF LWBP", "TARIF WBP", "TAGIHAN LWBP", "TAGIHAN WBP", "PPN 7%", "SUB TOTAL", "TAHUN", "NO REKENING"]
_lock = threading.Lock()


class MenuError(ValueError):
    """A request the button cannot carry out, in words the person can act on."""


@dataclass(frozen=True)
class Menu:
    id: str                          # the project folder's name
    client: str
    title: str
    job: str
    csv: Path

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "client": self.client, "title": self.title, "blurb": JOBS[self.job], "csv": self.csv.name,
                "has_csv": self.csv.is_file()}


def _load(file: Path) -> Menu | None:
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
        name = str(raw.get("csv") or "data.csv")
        if raw.get("job") not in JOBS or not CSV_NAME.match(name):
            raise ValueError("job atau nama csv tidak dikenal")
        return Menu(file.parent.name, str(raw.get("client") or file.parent.name)[:60],
                    str(raw.get("title") or "Tambah data")[:60], raw["job"], file.parent / name)
    except (OSError, ValueError, AttributeError) as exc:
        logger.warning("[menu] %s tidak dipakai: %s", file, exc)
        return None


def menus() -> list[Menu]:
    found = (_load(file) for file in sorted(workspace_context.PROJECTS_ROOT.glob("*/menu.json")))
    return [menu for menu in found if menu is not None]


def get(menu_id: str) -> Menu:
    for menu in menus():             # compared with real folders, so an id can never be a path
        if menu.id == menu_id:
            return menu
    raise MenuError("Menu ini sudah tidak ada.")


def read_photo(data: bytes) -> dict[str, Any]:
    """The bill's fields on a photo, what does not add up, and the fields that were not found."""
    from brain.utils import local_ocr

    try:
        text = local_ocr.read_image(data)
    except Exception as exc:  # noqa: BLE001 - a broken picture or no OCR engine: the person hears why
        logger.warning("[menu] foto tidak terbaca: %s", exc)
        raise MenuError("Foto ini tidak bisa dibuka. Pakai JPG, PNG, atau WebP.") from exc
    values = pln_bill.read(text)
    missing = [label for key, label in pln_bill.LABELS.items() if key not in values]
    if len(missing) > len(pln_bill.LABELS) / 2:
        raise MenuError("Ini tidak terbaca sebagai rekening PLN. Foto ulang lebih dekat, lurus, dan terang.")
    if missing:
        return {"values": values, "problems": [f"Belum terbaca: {', '.join(missing)}. Isi dari kertasnya."]}
    return {"values": values, "problems": pln_bill.problems(pln_bill.bill(values))}


def _plain(value: Decimal) -> str:
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _cells(number: int, b: pln_bill.Bill) -> list[str]:
    s = pln_bill.sums(b)
    cost = Decimal("0.01")
    amounts = [b.lwbp_start, b.lwbp_end, b.wbp_start, b.wbp_end, s.lwbp_used, b.factor, s.lwbp_kwh, s.wbp_used, s.wbp_kwh,
               b.lwbp_price, b.wbp_price, s.lwbp_cost.quantize(cost), s.wbp_cost.quantize(cost), s.tax, s.total]
    return [str(number), pln_bill.MONTHS[b.month - 1], *map(_plain, amounts), str(b.year), b.account]


def _rows(menu: Menu) -> tuple[str, list[list[str]]]:
    if not menu.csv.is_file():
        return "", []
    try:
        content = menu.csv.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise MenuError(f"{menu.csv.name} bukan CSV UTF-8. Simpan ulang sebagai CSV UTF-8.") from exc
    rows = [row for row in csv.reader(io.StringIO(content)) if any(cell.strip() for cell in row)]
    if rows and rows[0] != HEADER:
        raise MenuError(f"Judul kolom di {menu.csv.name} sudah berubah, jadi data tidak ditambahkan. "
                        "Kembalikan judulnya atau ganti nama file itu.")
    return content, rows[1:]


def add(menu: Menu, entries: list[dict[str, Any]], accept: bool = False) -> dict[str, Any]:
    """Add bills to the CSV, oldest first. A bill already there is skipped; nothing is written when one is wrong.

    ``accept``: the person has looked at numbers that do not add up and wants them in anyway.
    """
    try:
        bills = sorted((pln_bill.bill(entry) for entry in entries), key=lambda b: (b.year, b.month))
    except pln_bill.BillError as exc:
        raise MenuError(str(exc)) from exc
    if not accept:
        for b in bills:
            if found := pln_bill.problems(b):
                raise MenuError(f"{pln_bill.MONTHS[b.month - 1]} {b.year}: {' '.join(found)}")
    with _lock:
        content, rows = _rows(menu)
        known = {row[-1] for row in rows}
        out = io.StringIO()
        writer = csv.writer(out)
        if not content.strip():
            content = ""
            writer.writerow(HEADER)
        elif not content.endswith("\n"):
            out.write("\r\n")
        added, skipped = [], []
        for b in bills:
            name = f"{pln_bill.MONTHS[b.month - 1]} {b.year}"
            if b.account in known:
                skipped.append(name)
                continue
            known.add(b.account)
            added.append(name)
            writer.writerow(_cells(len(rows) + len(added), b))
        if added:
            temporary = menu.csv.with_name(menu.csv.name + ".tmp")
            temporary.write_bytes((content + out.getvalue()).encode("utf-8"))
            os.replace(temporary, menu.csv)
    return {"added": added, "skipped": skipped, "rows": len(rows) + len(added), "csv": menu.csv.name}
