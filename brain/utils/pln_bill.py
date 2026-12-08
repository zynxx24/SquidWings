"""A PLN bill (Rincian Rekening, meters with LWBP and WBP) from OCR text to numbers, checked by its own sums.

OCR often swaps the comma and the dot on a photo, so a number is read by its digits and how the bill prints it:
meter stands always have three decimals, tariffs two, rupiah and kWh none. A misread digit cannot hide: usage times
tariff plus tax has to give the total printed on the bill (``problems``). No model is involved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

MONTHS = ("Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
          "November", "Desember")
TAX = Decimal("0.07")                 # PBJT-TL, the "PPN 7%" column of the client's sheet
NUMBER = r"(\d[\d.,]*)"
ACCOUNT = re.compile(r"^\d{6,15}-\d{4}$")
LIMIT = Decimal(10) ** 12


class BillError(ValueError):
    """What is missing or wrong, in words the person can act on."""


@dataclass
class Bill:
    """What is typed over from a bill; everything else in the sheet is calculated from it."""

    month: int
    year: int
    account: str                      # "No" on the bill: customer number and period, unique per bill
    lwbp_start: Decimal
    lwbp_end: Decimal
    wbp_start: Decimal
    wbp_end: Decimal
    factor: Decimal
    lwbp_price: Decimal
    wbp_price: Decimal
    total: Decimal

    def public(self) -> dict[str, Any]:
        return {f.name: str(v) if isinstance(v := getattr(self, f.name), Decimal) else v for f in fields(self)}


LABELS = {"month": "bulan", "year": "tahun", "account": "nomor rekening", "lwbp_start": "LWBP awal",
          "lwbp_end": "LWBP akhir", "wbp_start": "WBP awal", "wbp_end": "WBP akhir", "factor": "faktor kali meter",
          "lwbp_price": "tarif LWBP", "wbp_price": "tarif WBP", "total": "total tagihan"}


def rupiah(value: Decimal) -> Decimal:
    return value.quantize(Decimal(1), rounding=ROUND_HALF_UP)


def _digits(text: str, decimals: int) -> str:
    return str(Decimal(re.sub(r"\D", "", text)).scaleb(-decimals))


def read(text: str) -> dict[str, Any]:
    """The fields found in the OCR text of a bill, as strings ready for a form. A field not found is absent."""
    found: dict[str, Any] = {}

    def take(key: str, pattern: str, decimals: int) -> None:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            found[key] = _digits(match.group(1), decimals)

    for when, suffix in (("Awal", "start"), ("Akhir", "end")):
        row = re.search(rf"Stand\s*{when}\s*\(?\s*\d\d-(\d\d)-(\d{{4}})\s*\)?[^\d\n]*{NUMBER}[^\d\n]+{NUMBER}", text, re.IGNORECASE)
        if not row:
            continue
        found[f"lwbp_{suffix}"], found[f"wbp_{suffix}"] = _digits(row.group(3), 3), _digits(row.group(4), 3)
        if when == "Awal" and 1 <= int(row.group(1)) <= 12:       # the month the power was used in
            found["month"], found["year"] = int(row.group(1)), int(row.group(2))
    take("factor", rf"Faktor\s*Kali\s*Meter[^\d\n]*{NUMBER}", 0)
    take("lwbp_price", rf"Tarif\s*LWBP[^\d\n]*{NUMBER}", 2)
    take("wbp_price", rf"Tarif\s*WBP[^\d\n]*{NUMBER}", 2)
    take("total", rf"Total\s*Tagihan[^\d\n]*Rp\s*{NUMBER}", 0)
    account = re.search(r"\bNo\s*[:.]?\s*(\d{6,15}\s?-\s?\d{4})\b", text)
    if account:
        found["account"] = re.sub(r"\s", "", account.group(1))
    return found


def bill(values: dict[str, Any]) -> Bill:
    """The form's values as a Bill.

    Raises:
        BillError: A field is empty or not a number.
    """
    clean: dict[str, Any] = {}
    for field in fields(Bill):
        raw = str(values.get(field.name) if values.get(field.name) is not None else "").strip()
        label = LABELS[field.name]
        if not raw:
            raise BillError(f"Isi {label} dulu.")
        if field.name == "account":
            if not ACCOUNT.match(raw):
                raise BillError("Nomor rekening ditulis seperti di tagihan, contoh 123456789012-0126.")
            clean["account"] = raw
        elif field.name in ("month", "year"):
            if not re.fullmatch(r"[0-9]{1,4}", raw):
                raise BillError(f"Isian {label} harus angka.")
            clean[field.name] = int(raw)
        else:
            # One way to write a number, or 1.967 would be two different things.
            if not re.fullmatch(r"[0-9]{1,15}(\.[0-9]{1,6})?", raw):
                raise BillError(f"Isian {label} ditulis tanpa pemisah ribuan, dengan titik untuk desimal. Contoh 1234.567.")
            clean[field.name] = Decimal(raw)
            if clean[field.name] >= LIMIT:
                raise BillError(f"Isian {label} terlalu besar.")
    made = Bill(**clean)
    if not 1 <= made.month <= 12 or not 2000 <= made.year <= 2100:
        raise BillError("Bulan atau tahunnya tidak benar.")
    return made


@dataclass
class Sums:
    lwbp_used: Decimal
    lwbp_kwh: Decimal
    wbp_used: Decimal
    wbp_kwh: Decimal
    lwbp_cost: Decimal
    wbp_cost: Decimal
    tax: Decimal
    total: Decimal


def sums(b: Bill) -> Sums:
    """The calculated columns, rounded where PLN rounds: the energy charge, then the tax on it."""
    lwbp_used, wbp_used = b.lwbp_end - b.lwbp_start, b.wbp_end - b.wbp_start
    lwbp_kwh, wbp_kwh = lwbp_used * b.factor, wbp_used * b.factor
    lwbp_cost, wbp_cost = lwbp_kwh * b.lwbp_price, wbp_kwh * b.wbp_price
    energy = rupiah(lwbp_cost + wbp_cost)
    tax = rupiah(energy * TAX)
    return Sums(lwbp_used, lwbp_kwh, wbp_used, wbp_kwh, lwbp_cost, wbp_cost, tax, energy + tax)


def problems(b: Bill) -> list[str]:
    """What does not add up; empty when the numbers give the total on the bill to the rupiah."""
    out = []
    if b.lwbp_end < b.lwbp_start:
        out.append("LWBP akhir lebih kecil dari LWBP awal.")
    if b.wbp_end < b.wbp_start:
        out.append("WBP akhir lebih kecil dari WBP awal.")
    counted = sums(b).total
    if abs(counted - b.total) > 1:
        out.append(f"Hitungannya Rp {counted:,.0f}, di tagihan Rp {b.total:,.0f}. Cek angka meter, tarif, dan totalnya.")
    return out
