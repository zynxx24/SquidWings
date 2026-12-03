"""Money maths, Indonesian formats (terbilang, rupiah, phone numbers), and everyday health numbers.

The catalog entries live here; the work is done by the Rust core (``rust/core/src/tools/finance.rs``),
which reads every argument the way this module used to. ``pregnancy_dates`` stays here until the date
parser in ``units_time_tools`` moves too.
"""

from __future__ import annotations

from typing import Any

from brain.utils import rust_core

from .catalog import group, param, spec


def _fin() -> rust_core.Finance:
    """The tools' maths, in rust/core/src/tools/finance.rs."""
    return rust_core.core().finance

group("finance", "Money and business maths",
      "uang, money, bunga, interest, cicilan, angsuran, installment, kredit, credit, pinjaman, loan, kpr, mortgage, "
      "tabungan, savings, investasi, investment, deposito, roi, untung, laba, profit, rugi, loss, modal, capital, "
      "harga jual, selling price, diskon, discount, markup, margin, ppn, pajak, tax, zakat, inflasi, inflation, "
      "bep, break even, npv, irr, depresiasi, penyusutan, patungan, split bill, gaji, salary")
group("indonesia", "Indonesian formats",
      "terbilang, rupiah, rp, idr, nomor hp, nomor telepon, no hp, whatsapp, wa, +62, kode pos, plat nomor, "
      "format indonesia, bahasa indonesia, angka ke huruf, ejaan angka")
group("health", "Everyday health numbers",
      "bmi, imt, berat badan, weight, tinggi badan, height, kalori, calorie, bmr, tdee, diet, olahraga, exercise, "
      "detak jantung, heart rate, air minum, water intake, kehamilan, pregnancy, hpl")



@spec("loan_payment", "Loan or installment plan (KPR, kredit motor, pinjaman): monthly payment, total paid, total interest, "
      "and an amortization schedule. Supports annuity (fixed payment), flat interest (bunga flat, common for "
      "Indonesian vehicle loans), and effective (declining principal).",
      "finance", [param("principal", "num", "Loan amount."), param("annual_rate", "num", "Interest per year in %."),
                  param("months", "int", "Tenor in months."),
                  param("method", enum=["annuity", "flat", "effective"], required=False, default="annuity"),
                  param("schedule_rows", "int", "Rows of the schedule to return.", required=False, default=12)],
      keywords="cicilan, angsuran, installment, kredit, kpr, pinjaman, loan, bunga flat, bunga efektif, anuitas, tenor", lead=True)
def loan_payment(principal: float, annual_rate: float, months: int, method: str = "annuity",
                 schedule_rows: int = 12) -> dict[str, Any]:
    return _fin().loan_payment(principal, annual_rate, months, method, schedule_rows)



@spec("compound_interest", "Future value with compound interest and optional regular deposits (tabungan, deposito, "
      "investasi rutin), with a yearly breakdown. Also simple interest.",
      "finance", [param("principal", "num", "Starting amount."), param("annual_rate", "num", "% per year."), param("years", "num"),
                  param("deposit", "num", "Added every period.", required=False, default=0),
                  param("periods_per_year", "int", "12 monthly, 1 yearly, 365 daily.", required=False, default=12),
                  param("simple", "bool", "Simple interest instead.", required=False, default=False),
                  param("tax_percent", "num", "Tax on interest (deposito in Indonesia: 20).", required=False, default=0)],
      keywords="bunga majemuk, compound interest, bunga berbunga, deposito, tabungan, investasi, nilai masa depan, future value", lead=True)
def compound_interest(principal: float, annual_rate: float, years: float, deposit: float = 0, periods_per_year: int = 12,
                      simple: bool = False, tax_percent: float = 0) -> dict[str, Any]:
    return _fin().compound_interest(principal, annual_rate, years, deposit, periods_per_year, simple, tax_percent)


@spec("savings_goal", "How much to save each month to reach a target by a date, or how long it takes with a fixed monthly amount.",
      "finance", [param("target", "num"), param("annual_rate", "num", required=False, default=0),
                  param("months", "int", "Time available (to compute the monthly amount).", required=False),
                  param("monthly", "num", "Monthly saving (to compute the time).", required=False),
                  param("current", "num", "Already saved.", required=False, default=0)],
      keywords="target tabungan, savings goal, nabung, menabung, dana darurat, emergency fund, berapa lama nabung, dp rumah")
def savings_goal(target: float, annual_rate: float = 0, months: int | None = None, monthly: float | None = None,
                 current: float = 0) -> dict[str, Any]:
    return _fin().savings_goal(target, annual_rate, months, monthly, current)


@spec("npv_irr", "Net present value at a discount rate, internal rate of return, and payback period of a cash flow "
      "(first value is usually the negative investment).",
      "finance", [param("cash_flows", "list", "e.g. [-10000000, 3000000, 4000000, 5000000].", items="num"),
                  param("discount_rate", "num", "% per period for NPV.", required=False, default=10)],
      keywords="npv, irr, payback, kelayakan investasi, feasibility, studi kelayakan, arus kas, cash flow, discounted")
def npv_irr(cash_flows: list[float], discount_rate: float = 10) -> dict[str, Any]:
    return _fin().npv_irr(cash_flows, discount_rate)


@spec("profit_margin", "Business pricing: profit, margin %, markup %, selling price from cost and target margin or markup, "
      "and break-even quantity from fixed costs.",
      "finance", [param("cost", "num", "Cost per unit (HPP/modal)."), param("price", "num", "Selling price per unit.", required=False),
                  param("target_margin", "num", "% of the selling price.", required=False),
                  param("target_markup", "num", "% on top of cost.", required=False),
                  param("fixed_costs", "num", "For break-even.", required=False)],
      keywords="harga jual, selling price, hpp, margin, markup, laba, untung, profit, bep, break even, titik impas, modal", lead=True)
def profit_margin(cost: float, price: float | None = None, target_margin: float | None = None,
                  target_markup: float | None = None, fixed_costs: float | None = None) -> dict[str, Any]:
    return _fin().profit_margin(cost, price, target_margin, target_markup, fixed_costs)


@spec("discount_calc", "Final price after one or more stacked discounts (e.g. 50% + 20%), with the total effective discount, "
      "optional tax added after, and the saving.",
      "finance", [param("price", "num"), param("discounts", "list", "Percent discounts applied in order.", items="num"),
                  param("tax_percent", "num", "Tax added after the discount (PPN).", required=False, default=0),
                  param("cashback", "num", "Fixed amount off at the end.", required=False, default=0)],
      keywords="diskon, discount, potongan harga, promo, sale, harga setelah diskon, 50+20, cashback", lead=True)
def discount_calc(price: float, discounts: list[float], tax_percent: float = 0, cashback: float = 0) -> dict[str, Any]:
    return _fin().discount_calc(price, discounts, tax_percent, cashback)


@spec("tax_vat", "Add or remove VAT/PPN from a price. The default rate is 12% (Indonesian PPN from 2025; many goods "
      "effectively use 11% via DPP nilai lain). Give the rate that applies.",
      "finance", [param("amount", "num"), param("rate", "num", required=False, default=12),
                  param("included", "bool", "True if the amount already includes tax.", required=False, default=False)],
      keywords="ppn, pajak, vat, tax, pajak pertambahan nilai, harga termasuk pajak, sebelum pajak, dpp")
def tax_vat(amount: float, rate: float = 12, included: bool = False) -> dict[str, Any]:
    return _fin().tax_vat(amount, rate, included)


@spec("zakat_calc", "Zakat mal (2.5% of wealth above the nisab of 85 g gold held a year), zakat penghasilan (2.5% of income "
      "above the monthly nisab), or zakat fitrah (per person, 2.5 kg rice or its value).",
      "finance", [param("kind", enum=["mal", "penghasilan", "fitrah"]),
                  param("amount", "num", "Wealth (mal), monthly income (penghasilan), or people (fitrah).", required=False, default=0),
                  param("gold_price_per_gram", "num", "Current gold price, needed for the nisab.", required=False),
                  param("rice_price_per_kg", "num", "For fitrah paid in money.", required=False),
                  param("debts", "num", "Debts due now, subtracted for mal.", required=False, default=0)],
      keywords="zakat, nisab, zakat mal, zakat penghasilan, zakat profesi, zakat fitrah, fitrah")
def zakat_calc(kind: str, amount: float = 0, gold_price_per_gram: float | None = None, rice_price_per_kg: float | None = None,
               debts: float = 0) -> dict[str, Any]:
    return _fin().zakat_calc(kind, amount, gold_price_per_gram, rice_price_per_kg, debts)


@spec("inflation_adjust", "What an amount from one year is worth in another at an average inflation rate, or the future cost "
      "of something today.",
      "finance", [param("amount", "num"), param("annual_inflation", "num", "% per year (Indonesia is often 2-4%)."), param("years", "num")],
      keywords="inflasi, inflation, nilai uang, daya beli, purchasing power, harga di masa depan, future price")
def inflation_adjust(amount: float, annual_inflation: float, years: float) -> dict[str, Any]:
    return _fin().inflation_adjust(amount, annual_inflation, years)


@spec("depreciation", "Asset depreciation schedule: straight-line (garis lurus) or declining balance (saldo menurun).",
      "finance", [param("cost", "num"), param("salvage", "num", "Residual value."), param("years", "int"),
                  param("method", enum=["straight_line", "declining_balance", "double_declining"], required=False, default="straight_line")],
      keywords="penyusutan, depresiasi, depreciation, garis lurus, saldo menurun, nilai buku, book value, aset")
def depreciation(cost: float, salvage: float, years: int, method: str = "straight_line") -> dict[str, Any]:
    return _fin().depreciation(cost, salvage, years, method)


@spec("split_bill", "Split a bill fairly (patungan): equal shares, or by what each person ordered, with tax and service "
      "shared in proportion, and rounding to a chosen unit.",
      "finance", [param("total", "num", "Bill total, if splitting equally.", required=False),
                  param("people", "list", "Names (equal split) or objects {name, amount} (by order).", items="obj"),
                  param("tax_percent", "num", required=False, default=0), param("service_percent", "num", required=False, default=0),
                  param("round_to", "num", "e.g. 1000 to round each share up to Rp1.000.", required=False, default=0)],
      keywords="patungan, split bill, bagi tagihan, bayar bareng, urunan, bagi rata, traktir")
def split_bill(people: list[Any], total: float | None = None, tax_percent: float = 0, service_percent: float = 0,
               round_to: float = 0) -> dict[str, Any]:
    return _fin().split_bill(people, total, tax_percent, service_percent, round_to)


@spec("salary_net", "Monthly salary breakdown for an Indonesian employee: BPJS Kesehatan (1%), JHT (2%), JP (1%) employee "
      "parts with their caps, and the PPh 21 TER category to look up. Estimates; confirm with payroll.",
      "finance", [param("gross_monthly", "num"), param("ptkp_status", enum=["TK/0", "TK/1", "TK/2", "TK/3", "K/0", "K/1", "K/2", "K/3"],
                                                required=False, default="TK/0"),
                  param("jp_cap", "num", "Wage cap for JP (changes yearly).", required=False, default=10_547_400),
                  param("bpjs_kes_cap", "num", "Wage cap for BPJS Kesehatan.", required=False, default=12_000_000)],
      keywords="gaji bersih, take home pay, thp, potongan gaji, bpjs, jht, pph 21, pph21, slip gaji, salary")
def salary_net(gross_monthly: float, ptkp_status: str = "TK/0", jp_cap: float = 10_547_400,
               bpjs_kes_cap: float = 12_000_000) -> dict[str, Any]:
    return _fin().salary_net(gross_monthly, ptkp_status, jp_cap, bpjs_kes_cap)


# ── Indonesian formats ────────────────────────────────────────────────────────

def terbilang_int(n: int) -> str:
    return _fin().terbilang_int(n)


@spec("terbilang", "Write a number in Indonesian words (terbilang), e.g. for kuitansi or cheques: 1250000 -> 'satu juta dua "
      "ratus lima puluh ribu rupiah'. Decimals are read digit by digit ('koma').",
      "indonesia", [param("number", description="The number; dots as thousands separators are fine ('1.250.000')."),
                    param("currency", "bool", "Append 'rupiah'.", required=False, default=False),
                    param("capitalize", "bool", required=False, default=True)],
      keywords="terbilang, angka ke huruf, number to words, kuitansi, ejaan angka, dibaca", lead=True)
def terbilang(number: str, currency: bool = False, capitalize: bool = True) -> dict[str, Any]:
    return _fin().terbilang(number, currency, capitalize)


def format_rupiah_value(amount: float, decimals: int = 0) -> str:
    return _fin().format_rupiah_value(amount, decimals)


@spec("rupiah", "Format a number as Rupiah (Rp1.250.000,00), or read a Rupiah text back into a number "
      "('Rp 1,5 jt', '2,3 M', '750rb', '1.250.000'). Also abbreviates large amounts (1,25 juta).",
      "indonesia", [param("value", description="A number or a Rupiah text."),
                    param("mode", enum=["format", "parse", "short"], required=False, default="format"),
                    param("decimals", "int", required=False, default=0)],
      keywords="rupiah, rp, idr, format rupiah, format uang, juta, ribu, miliar, rb, jt", lead=True)
def rupiah(value: str, mode: str = "format", decimals: int = 0) -> dict[str, Any]:
    return _fin().rupiah(value, mode, decimals)



def parse_rupiah(text: str) -> float:
    return _fin().parse_rupiah(text)



@spec("phone_id", "Normalise Indonesian phone numbers to +62 / 08 / WhatsApp link form, validate their length, and name the "
      "likely mobile operator from the prefix (numbers can be ported, so it is a hint).",
      "indonesia", [param("numbers", "list", "One or more numbers in any format.", items="str")],
      keywords="nomor hp, no hp, nomor telepon, phone number, whatsapp, wa.me, +62, 08, operator, provider", lead=True)
def phone_id(numbers: list[str]) -> dict[str, Any]:
    return _fin().phone_id(numbers)



@spec("plat_nomor", "Which region an Indonesian vehicle plate prefix belongs to (B = Jakarta area, D = Bandung, AB = Yogyakarta...).",
      "indonesia", [param("plate", description="e.g. 'AB 1234 XY' or just 'AD'.")],
      keywords="plat nomor, plat motor, plat mobil, nomor polisi, nopol, tnkb, kode wilayah kendaraan")
def plat_nomor(plate: str) -> dict[str, Any]:
    return _fin().plat_nomor(plate)


# ── Health ────────────────────────────────────────────────────────────────────
@spec("bmi_calc", "Body mass index with the Asia-Pacific (WHO, used in Indonesia) and international categories, and the "
      "healthy weight range for the height. General information, not medical advice.",
      "health", [param("weight_kg", "num"), param("height_cm", "num")],
      keywords="bmi, imt, indeks massa tubuh, berat badan ideal, ideal weight, obesitas, overweight, kurus", lead=True)
def bmi_calc(weight_kg: float, height_cm: float) -> dict[str, Any]:
    return _fin().bmi_calc(weight_kg, height_cm)


@spec("calorie_needs", "Daily calorie needs: BMR (Mifflin-St Jeor) and TDEE for an activity level, plus a gentle deficit or "
      "surplus target. General information, not medical advice.",
      "health", [param("weight_kg", "num"), param("height_cm", "num"), param("age", "int"), param("sex", enum=["male", "female"]),
                 param("activity", enum=["sedentary", "light", "moderate", "active", "very_active"], required=False, default="light")],
      keywords="kalori, calorie, bmr, tdee, kebutuhan kalori, diet, defisit kalori, calorie deficit, bulking, cutting")
def calorie_needs(weight_kg: float, height_cm: float, age: int, sex: str, activity: str = "light") -> dict[str, Any]:
    return _fin().calorie_needs(weight_kg, height_cm, age, sex, activity)


@spec("pregnancy_dates", "Estimated due date (HPL, Naegele's rule) and current week of pregnancy from the first day of the "
      "last period (HPHT). General information; follow your midwife or doctor.",
      "health", [param("last_period", description="First day of the last menstrual period.")],
      keywords="hpl, hpht, kehamilan, hamil, pregnancy, due date, usia kehamilan, minggu kehamilan, perkiraan lahir")
def pregnancy_dates(last_period: str) -> dict[str, Any]:
    from datetime import datetime, timedelta

    from .units_time_tools import parse_date, zone

    tz = zone("WIB")
    lmp = parse_date(last_period, tz).date()
    today = datetime.now(tz).date()
    days = (today - lmp).days
    return {"due_date_hpl": (lmp + timedelta(days=280)).isoformat(), "weeks": days // 7, "days": days % 7,
            "trimester": 1 if days < 98 else 2 if days < 196 else 3, "note": "estimate only; an ultrasound date is more accurate"}


@spec("heart_rate_zones", "Training heart-rate zones from age (and resting heart rate for the Karvonen method).",
      "health", [param("age", "int"), param("resting_hr", "int", required=False)],
      keywords="detak jantung, heart rate, zona latihan, training zone, max heart rate, cardio, lari, running")
def heart_rate_zones(age: int, resting_hr: int | None = None) -> dict[str, Any]:
    return _fin().heart_rate_zones(age, resting_hr)
