"""Unit conversion, dates, time zones, calendars, and cron.

The catalog entries live here; the work is done by the Rust core: units, the month calendar, the Hijri date,
the weton and cron in ``rust/core/src/tools/units.rs``, dates and time zones in ``rust/core/src/tools/time.rs``
(Python's datetime, zoneinfo and dateutil, ported to the character).
"""

from __future__ import annotations

from typing import Any

from brain.utils import rust_core

from .catalog import group, param, spec

group("units", "Unit conversion",
      "konversi, convert, ubah, satuan, unit, meter, km, kilometer, mil, mile, inch, inci, kaki, feet, kg, gram, ons, "
      "pon, pound, liter, ml, galon, gallon, celsius, fahrenheit, kelvin, derajat, km/jam, mph, knot, byte, kb, mb, gb, tb, "
      "hektar, hectare, are, kalori, joule, kwh, psi, bar, atm")
group("time", "Dates, time zones and calendars",
      "tanggal, date, hari, day, minggu, week, bulan, month, tahun, year, jam, hour, menit, minute, detik, second, "
      "zona waktu, timezone, wib, wita, wit, utc, gmt, umur, usia, age, kalender, calendar, deadline, tenggat, "
      "hari kerja, workday, cron, jadwal, schedule, hijriah, hijri, unix, timestamp, epoch, sekarang, now")

def _units() -> rust_core.Units:
    """The tools' logic, in rust/core/src/tools/units.rs."""
    return rust_core.core().units


def _time() -> rust_core.Time:
    """The date tools, in rust/core/src/tools/time.rs."""
    return rust_core.core().time


# A fixed clock for tests: (UNIX seconds, microseconds, local zone key); None is the system clock.
CLOCK: tuple[int, int, str] | None = None


@spec("unit_convert", "Convert a value between units: length, mass, volume, area, speed, time, data size, energy, pressure, "
      "power, angle, fuel economy, and temperature (C, F, K, Reamur). Indonesian units included (ons, kuintal, sdm, hektar).",
      "units", [param("value", "num"), param("from_unit", description="e.g. 'km', 'lb', 'celsius', 'km/jam'."),
                param("to_unit", description="e.g. 'mi', 'kg', 'fahrenheit', 'm/s'.")],
      keywords="konversi, convert, ubah satuan, unit", lead=True)
def unit_convert(value: float, from_unit: str, to_unit: str) -> dict[str, Any]:
    return _units().unit_convert(value, from_unit, to_unit)


@spec("unit_list", "List the units unit_convert knows, grouped by dimension.", "units",
      [param("dimension", description="Optional: length, mass, volume, area, speed, time, data, energy, pressure, power, angle.",
         required=False, default="")])
def unit_list(dimension: str = "") -> dict[str, Any]:
    return _units().unit_list(dimension)


# ── Time ──────────────────────────────────────────────────────────────────────
@spec("date_info", "Everything about one date: weekday (English and Indonesian), ISO week, day of year, leap year, "
      "days until or since today. Accepts '2026-08-17', '17 Agustus 2026', '17/08/2026', 'besok', '+10 hari'.",
      "time", [param("value", description="The date."), param("timezone", required=False, default="WIB")],
      keywords="hari apa, what day, tanggal berapa, weekday, minggu ke, week number", lead=True)
def date_info(value: str, timezone: str = "WIB") -> dict[str, Any]:
    return _time().date_info(value, timezone, CLOCK)


@spec("date_diff", "Exact difference between two dates or datetimes: days, weeks, months, years, hours, and a "
      "'X years Y months Z days' breakdown. Optionally counts working days (Mon-Fri).",
      "time", [param("start"), param("end", required=False, default="today"),
               param("timezone", required=False, default="WIB")],
      keywords="selisih, selisih hari, berapa hari, berapa lama, how many days, difference, jarak tanggal, between", lead=True)
def date_diff(start: str, end: str = "today", timezone: str = "WIB") -> dict[str, Any]:
    return _time().date_diff(start, end, timezone, CLOCK)


@spec("date_add", "Add or subtract time from a date: days, weeks, months, years, hours, minutes, or working days "
      "(skipping Saturday, Sunday, and any holidays given).",
      "time", [param("start", required=False, default="today"), param("amount", "num", "Negative to go back."),
               param("unit", enum=["days", "weeks", "months", "years", "hours", "minutes", "workdays"], required=False, default="days"),
               param("holidays", "list", "Dates to skip for workdays (YYYY-MM-DD).", required=False),
               param("timezone", required=False, default="WIB")],
      keywords="tambah hari, add days, setelah, after, sebelum, before, kemudian, later, deadline, jatuh tempo, due date")
def date_add(amount: float, start: str = "today", unit: str = "days", holidays: list[str] | None = None,
             timezone: str = "WIB") -> dict[str, Any]:
    return _time().date_add(amount, start, unit, holidays, timezone, CLOCK)


@spec("timezone_convert", "Convert a time between time zones (WIB, WITA, WIT, UTC, or IANA names like Europe/London). "
      "Also shows the same moment in several zones.",
      "time", [param("value", description="e.g. '2026-11-09 19:30' or 'now'."), param("from_tz", required=False, default="WIB"),
               param("to_tz", "list", "Target zones.", required=False, items="str")],
      keywords="zona waktu, timezone, time zone, wib, wita, wit, utc, gmt, jam di, time in, selisih waktu", lead=True)
def timezone_convert(value: str, from_tz: str = "WIB", to_tz: list[str] | None = None) -> dict[str, Any]:
    return _time().timezone_convert(value, from_tz, to_tz, CLOCK)


@spec("unix_time", "Convert between Unix timestamps (seconds or milliseconds) and readable dates.",
      "time", [param("value", description="A timestamp like 1762700000 (or ms), or a date to turn into one."),
               param("timezone", required=False, default="WIB")],
      keywords="unix, timestamp, epoch, unixtime")
def unix_time(value: str, timezone: str = "WIB") -> dict[str, Any]:
    return _time().unix_time(value, timezone, CLOCK)


@spec("age_calc", "Exact age from a birth date: years, months, days, total days, next birthday and weekday of birth.",
      "time", [param("birth_date"), param("on_date", required=False, default="today")],
      keywords="umur, usia, age, lahir, born, ulang tahun, birthday")
def age_calc(birth_date: str, on_date: str = "today") -> dict[str, Any]:
    return _time().age_calc(birth_date, on_date, CLOCK)


@spec("calendar_month", "A month's calendar as text (Monday first), with Indonesian day names, and the weekday of the 1st.",
      "time", [param("year", "int"), param("month", "int", "1-12")], keywords="kalender, calendar, bulan ini, month view")
def calendar_month(year: int, month: int) -> dict[str, Any]:
    return _units().calendar_month(year, month)


@spec("hijri_date", "Convert a Gregorian date to the Islamic (Hijri) calendar using the arithmetical (tabular) calendar. "
      "The official date in Indonesia (rukyat/hisab) can differ by a day.",
      "time", [param("value", required=False, default="today")], keywords="hijriah, hijri, islam, ramadan, puasa, lebaran, muharram")
def hijri_date(value: str = "today") -> dict[str, Any]:
    return _time().hijri_date(value, CLOCK)


@spec("weton", "Javanese weton of a date: weekday plus pasaran (Legi, Pahing, Pon, Wage, Kliwon) and neptu.",
      "time", [param("value")], keywords="weton, pasaran, neptu, jawa, legi, pahing, pon, wage, kliwon")
def weton(value: str) -> dict[str, Any]:
    return _time().weton(value, CLOCK)


# ── Cron ──────────────────────────────────────────────────────────────────────
@spec("cron_next", "Explain a 5-field cron expression and list its next run times (Vixie cron rules: when both day-of-month "
      "and weekday are set, either may match).",
      "time", [param("expression", description="e.g. '*/15 9-17 * * mon-fri' or '@daily'."),
               param("count", "int", required=False, default=5), param("timezone", required=False, default="WIB"),
               param("start", required=False, default="now")],
      keywords="cron, crontab, jadwal, schedule, setiap, every, berkala, recurring")
def cron_next(expression: str, count: int = 5, timezone: str = "WIB", start: str = "now") -> dict[str, Any]:
    cron = _units().cron(expression)
    return cron.next_runs(expression, _time().cron_start(start, timezone, CLOCK), count)


@spec("countdown", "Time left until a moment (or since it), in days, hours and minutes.",
      "time", [param("target"), param("timezone", required=False, default="WIB")],
      keywords="countdown, hitung mundur, berapa lama lagi, how long until, sisa waktu, tinggal berapa hari")
def countdown(target: str, timezone: str = "WIB") -> dict[str, Any]:
    return _time().countdown(target, timezone, CLOCK)
