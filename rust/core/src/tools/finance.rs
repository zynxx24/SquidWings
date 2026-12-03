//! Port of tools/toolbox/finance_id_tools.py: money maths, Indonesian formats (terbilang, rupiah, phone
//! numbers, plates), and everyday health numbers.
//!
//! Arguments arrive already converted the way the Python code converted them (`float(x)`, `int(x)`,
//! truthiness), in the binding; an argument Python converted only on some paths comes as a `Result`, so
//! a bad value fails exactly where it failed before. `Value::Echo(n)` hands the caller's own argument back.

use crate::pytext;
use crate::value::{Fail, Value, ceil, div, max0, min, pow, round, round_int};

fn money(v: f64) -> Value {
    Value::Float(round(v, 2))
}

/// `int` arguments read by the binding; bigger ones than i64 are refused there.
type Arg<T> = Result<T, Fail>;

/// Loan or installment plan with an amortization schedule.
pub fn loan_payment(
    p: f64,
    n: i64,
    annual_rate: Arg<f64>,
    method: &str,
    schedule_rows: Arg<i64>,
) -> Result<Value, Fail> {
    if p <= 0.0 || n <= 0 {
        return Err("principal and months must be positive".into());
    }
    let rate = annual_rate?;
    let r = rate / 100.0 / 12.0;
    let nf = n as f64;
    let (mut rows, mut balance, mut total) = (Vec::new(), p, 0.0);
    let mut rows_wanted: Option<i64> = None;
    for k in 1..=n {
        let (interest, principal_part) = match method {
            "flat" => (p * rate / 100.0 / 12.0, p / nf),
            "effective" => (balance * r, p / nf),
            _ => {
                let pay = if r == 0.0 { p / nf } else { div(p * r, 1.0 - pow(1.0 + r, -nf)?)? };
                let interest = balance * r;
                (interest, pay - interest)
            }
        };
        let payment = principal_part + interest;
        balance -= principal_part;
        total += payment;
        let wanted = match rows_wanted {
            Some(w) => w,
            None => *rows_wanted.insert(schedule_rows.clone()?),
        };
        if k <= wanted || k == n {
            rows.push(Value::map(vec![
                ("month", Value::Int(k)),
                ("payment", money(payment)),
                ("principal", money(principal_part)),
                ("interest", money(interest)),
                ("balance", money(max0(balance))),
            ]));
        }
    }
    let first = match &rows[0] {
        Value::Map(fields) => match fields[1].1 {
            Value::Float(v) => v,
            _ => 0.0,
        },
        _ => 0.0,
    };
    let mut out = vec![
        ("method", Value::Echo(0)),
        ("first_payment", Value::Float(first)),
        ("total_paid", money(total)),
        ("total_interest", money(total - p)),
        ("schedule", Value::List(rows)),
    ];
    if method == "flat" {
        out.push(("effective_annual_rate_equivalent", Value::Float(round(flat_to_effective(p, first, n)?, 2))));
    }
    Ok(Value::map(out))
}

fn flat_to_effective(p: f64, pay: f64, n: i64) -> Result<f64, Fail> {
    let nf = n as f64;
    let (mut lo, mut hi) = (0.0_f64, 1.0_f64);
    if pay * nf <= p {
        return Ok(0.0);
    }
    for _ in 0..200 {
        let mid = (lo + hi) / 2.0;
        let value = if mid != 0.0 { div(p * mid, 1.0 - pow(1.0 + mid, -nf)?)? } else { p / nf };
        if value < pay {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    Ok(lo * 12.0 * 100.0)
}

/// Compound (or simple) interest with regular deposits and a yearly breakdown.
#[allow(clippy::too_many_arguments)]
pub fn compound_interest(
    principal: Arg<f64>,
    annual_rate: f64,
    years: Arg<f64>,
    deposit: Arg<f64>,
    periods_per_year: Arg<i64>,
    simple: bool,
    tax_percent: f64,
) -> Result<Value, Fail> {
    let rate = annual_rate / 100.0 * (1.0 - tax_percent / 100.0);
    if simple {
        let p = principal?;
        let interest = p * rate * years?;
        return Ok(Value::map(vec![
            ("final", money(p + interest)),
            ("interest", money(interest)),
            ("mode", Value::str("simple")),
        ]));
    }
    let m = periods_per_year?.max(1);
    let total = years? * m as f64;
    let periods = match round_int(total)? {
        Value::IntF(v) => v,
        _ => 0.0,
    };
    let p = principal?;
    let (mut balance, mut contributed, mut yearly) = (p, p, Vec::new());
    let mut k: i64 = 1;
    while (k as f64) <= periods {
        let d = deposit.clone()?;
        balance = balance * (1.0 + rate / m as f64) + d;
        contributed += d;
        if k % m == 0 {
            yearly.push(Value::map(vec![("year", Value::Int(k / m)), ("balance", money(balance))]));
        }
        k += 1;
    }
    yearly.truncate(50);
    Ok(Value::map(vec![
        ("final", money(balance)),
        ("contributed", money(contributed)),
        ("interest_earned", money(balance - contributed)),
        ("yearly", Value::List(yearly)),
        ("effective_annual_rate", Value::Float(round((pow(1.0 + rate / m as f64, m as f64)? - 1.0) * 100.0, 4))),
    ]))
}

/// Monthly saving for a target by a date, or the time a fixed monthly saving takes.
pub fn savings_goal(
    target: f64,
    annual_rate: f64,
    months: Option<Arg<i64>>,
    monthly: Option<Arg<f64>>,
    current: f64,
) -> Result<Value, Fail> {
    let r = annual_rate / 100.0 / 12.0;
    let (t, c) = (target, current);
    if let Some(months) = months {
        let n = months?;
        let grown = c * pow(1.0 + r, n as f64)?;
        let need = if r == 0.0 {
            if n == 0 {
                return Err(crate::value::ZERO_DIVISION.into());
            }
            (t - grown) / n as f64
        } else {
            div((t - grown) * r, pow(1.0 + r, n as f64)? - 1.0)?
        };
        return Ok(Value::map(vec![("monthly_needed", money(max0(need))), ("months", Value::Int(n))]));
    }
    if let Some(monthly) = monthly {
        let (mut balance, mut n) = (c, 0_i64);
        while balance < t && n < 1200 {
            balance = balance * (1.0 + r) + monthly.clone()?;
            n += 1;
        }
        return Ok(Value::map(vec![
            ("months_needed", if balance >= t { Value::Int(n) } else { Value::None }),
            ("years", Value::Float(round(n as f64 / 12.0, 2))),
            ("final", money(balance)),
        ]));
    }
    Err("give months or monthly".into())
}

fn present_value(flows: &[f64], rate: f64) -> Result<f64, Fail> {
    let mut parts = Vec::with_capacity(flows.len());
    for (t, cf) in flows.iter().enumerate() {
        parts.push(div(*cf, pow(1.0 + rate, t as f64)?)?);
    }
    Ok(pytext::fsum_like_python(parts))
}

/// NPV at a discount rate, IRR and payback period of a cash flow.
pub fn npv_irr(flows: &[f64], discount_rate: Arg<f64>) -> Result<Value, Fail> {
    if flows.len() < 2 {
        return Err("give at least two cash flows".into());
    }
    let d = discount_rate? / 100.0;
    let npv = present_value(flows, d)?;
    let f = |rate: f64| present_value(flows, rate);
    let mut irr = Value::None;
    let (mut lo, mut hi) = (-0.99_f64, 10.0_f64);
    if f(lo)? * f(hi)? < 0.0 {
        let mut mid = 0.0;
        for _ in 0..300 {
            mid = (lo + hi) / 2.0;
            if f(lo)? * f(mid)? <= 0.0 {
                hi = mid;
            } else {
                lo = mid;
            }
        }
        irr = Value::Float(round(mid * 100.0, 4));
    }
    let (mut cumulative, mut payback) = (0.0_f64, Value::None);
    for (t, &cf) in flows.iter().enumerate() {
        let previous = cumulative;
        cumulative += cf;
        if payback == Value::None && cumulative >= 0.0 && t > 0 {
            payback = if cf != 0.0 {
                Value::Float(round((t as f64 - 1.0) + (-previous / cf), 2))
            } else {
                Value::Int(t as i64 - 1)
            };
        }
    }
    Ok(Value::map(vec![
        ("npv", money(npv)),
        ("irr_percent", irr),
        ("payback_periods", payback),
        ("decision", Value::str(if npv > 0.0 { "accept" } else { "reject" })),
    ]))
}

/// How the selling price was given to `profit_margin`.
pub enum PriceFrom {
    Price(Arg<f64>),
    /// `target_margin` (already checked to be below 100 by the binding).
    Margin(Arg<f64>),
    Markup(Arg<f64>),
    Nothing,
}

/// Profit, margin and markup, and break-even from fixed costs.
pub fn profit_margin(cost: f64, price: PriceFrom, fixed_costs: Option<Arg<f64>>) -> Result<Value, Fail> {
    let c = cost;
    let p = match price {
        PriceFrom::Price(p) => p?,
        PriceFrom::Margin(m) => div(c, 1.0 - m? / 100.0)?,
        PriceFrom::Markup(m) => c * (1.0 + m? / 100.0),
        PriceFrom::Nothing => return Err("give price, target_margin, or target_markup".into()),
    };
    let profit = p - c;
    let mut out = vec![
        ("price", money(p)),
        ("profit_per_unit", money(profit)),
        ("margin_percent", if p != 0.0 { Value::Float(round(profit / p * 100.0, 2)) } else { Value::None }),
        ("markup_percent", if c != 0.0 { Value::Float(round(profit / c * 100.0, 2)) } else { Value::None }),
    ];
    if let Some(fixed) = fixed_costs {
        // float(fixed_costs) is read only when there is a profit, as before.
        let units = if profit > 0.0 { ceil(fixed? / profit)? } else { Value::None };
        let revenue = match units {
            Value::IntF(u) if u != 0.0 => money(u * p),
            _ => Value::None,
        };
        out.push(("break_even_units", units));
        out.push(("break_even_revenue", revenue));
    }
    Ok(Value::map(out))
}

/// Stacked discounts, tax after, cashback, and the saving. `price_truthy` is Python's `if price`.
pub fn discount_calc(
    price: f64,
    discounts: &[Arg<f64>],
    tax_percent: Arg<f64>,
    cashback: Arg<f64>,
    price_truthy: bool,
) -> Result<Value, Fail> {
    let mut p = price;
    let mut steps = Vec::new();
    for d in discounts {
        p *= 1.0 - d.clone()? / 100.0;
        steps.push(money(p));
    }
    let after = p;
    let tax = tax_percent?;
    let cash = cashback?;
    p = p * (1.0 + tax / 100.0) - cash;
    let effective =
        if price_truthy { Value::Float(round((1.0 - div(after, price)?) * 100.0, 4)) } else { Value::Int(0) };
    Ok(Value::map(vec![
        ("after_discounts", money(after)),
        ("final", money(max0(p))),
        ("steps", Value::List(steps)),
        ("effective_discount_percent", effective),
        ("you_save", money(price - after + cash)),
    ]))
}

/// Add or remove VAT; the rate given comes back as it was (`Echo(0)`).
pub fn tax_vat(a: f64, rate: f64, included: bool) -> Result<Value, Fail> {
    let r = rate / 100.0;
    if included {
        let base = div(a, 1.0 + r)?;
        return Ok(Value::map(vec![
            ("base_dpp", money(base)),
            ("tax", money(a - base)),
            ("total", money(a)),
            ("rate_percent", Value::Echo(0)),
        ]));
    }
    Ok(Value::map(vec![
        ("base_dpp", money(a)),
        ("tax", money(a * r)),
        ("total", money(a * (1.0 + r))),
        ("rate_percent", Value::Echo(0)),
    ]))
}

/// What `zakat_calc` needs, by kind.
pub enum Zakat {
    /// People (already `max(int(amount or 1), 1)`) and the rice price when given.
    Fitrah { people: i64, rice_price: Option<Arg<f64>> },
    /// Mal or penghasilan: gold price (None when not given or falsy), amount, debts.
    Wealth { mal: bool, gold: Option<Arg<f64>>, amount: Arg<f64>, debts: Arg<f64> },
}

pub fn zakat_calc(kind: Zakat) -> Result<Value, Fail> {
    match kind {
        Zakat::Fitrah { people, rice_price } => {
            let mut out = vec![("people", Value::Int(people)), ("rice_kg", Value::Float(2.5 * people as f64))];
            if let Some(price) = rice_price {
                out.push(("money", money(2.5 * people as f64 * price?)));
            }
            Ok(Value::map(out))
        }
        Zakat::Wealth { mal, gold, amount, debts } => {
            let Some(gold) = gold else {
                return Err("give gold_price_per_gram so the nisab (85 g gold) can be computed".into());
            };
            let nisab_year = 85.0 * gold?;
            if mal {
                let net = amount? - debts?;
                let due = net >= nisab_year;
                return Ok(Value::map(vec![
                    ("net_wealth", money(net)),
                    ("nisab", money(nisab_year)),
                    ("due", Value::Bool(due)),
                    ("zakat", if due { money(net * 0.025) } else { Value::Int(0) }),
                ]));
            }
            let nisab_month = nisab_year / 12.0;
            let a = amount?;
            let due = a >= nisab_month;
            Ok(Value::map(vec![
                ("monthly_income", money(a)),
                ("nisab_monthly", money(nisab_month)),
                ("due", Value::Bool(due)),
                ("zakat_monthly", if due { money(a * 0.025) } else { Value::Int(0) }),
            ]))
        }
    }
}

/// An amount's worth across years of inflation.
pub fn inflation_adjust(amount: Arg<f64>, annual_inflation: f64, years: f64) -> Result<Value, Fail> {
    let f = match pow(1.0 + annual_inflation / 100.0, years) {
        Ok(f) => f,
        // The complex result only failed once float(amount) was multiplied by it.
        Err(e) if e == crate::value::COMPLEX => return Err(amount.err().unwrap_or(e)),
        Err(e) => return Err(e),
    };
    let amount = amount?;
    Ok(Value::map(vec![
        ("future_cost", money(amount * f)),
        ("today_value_of_future_amount", money(div(amount, f)?)),
        ("factor", Value::Float(round(f, 6))),
    ]))
}

/// Straight-line or declining-balance depreciation; the method comes back as given (`Echo(0)`).
pub fn depreciation(c: f64, s: f64, n: i64, method: &str) -> Result<Value, Fail> {
    if n <= 0 {
        return Err("years must be positive".into());
    }
    let nf = n as f64;
    let rate = if method == "double_declining" {
        2.0 / nf
    } else if c > 0.0 && s > 0.0 {
        1.0 - pow(s / c, 1.0 / nf)?
    } else {
        1.0 / nf
    };
    let straight = method == "straight_line";
    let (mut rows, mut book) = (Vec::new(), c);
    for y in 1..=n {
        let mut dep = if straight { (c - s) / nf } else { min(book * rate, max0(book - s)) };
        if y == n && !straight {
            dep = max0(book - s);
        }
        book -= dep;
        rows.push(Value::map(vec![("year", Value::Int(y)), ("depreciation", money(dep)), ("book_value", money(book))]));
    }
    Ok(Value::map(vec![("method", Value::Echo(0)), ("schedule", Value::List(rows))]))
}

/// How `split_bill` rounds each share: `math.ceil(share / x) * x` keeps x's type.
pub enum RoundTo {
    No,
    Int(i64),
    Float(f64),
}

/// Shares rounded, and their sum. `shares` are the amounts after tax and service.
pub fn split_bill_shares(shares: &[f64], round_to: &RoundTo) -> Result<(Vec<Value>, Value), Fail> {
    let mut out = Vec::new();
    for &share in shares {
        out.push(match round_to {
            RoundTo::No => money(share),
            RoundTo::Float(x) => match ceil(div(share, *x)?)? {
                Value::IntF(q) => Value::Float(q * x),
                other => other,
            },
            RoundTo::Int(x) => match ceil(div(share, *x as f64)?)? {
                Value::IntF(q) => Value::IntF(q * *x as f64),
                other => other,
            },
        });
    }
    let sum = match round_to {
        RoundTo::Int(_) => out.iter().map(|v| if let Value::IntF(q) = v { *q } else { 0.0 }).sum::<f64>(),
        _ => pytext::fsum_like_python(out.iter().map(|v| if let Value::Float(q) = v { *q } else { 0.0 })),
    };
    Ok((out, money(sum)))
}

/// BPJS and the PPh 21 TER category for an Indonesian monthly salary.
pub fn salary_net(g: f64, ptkp_status: &str, jp_cap: f64, bpjs_kes_cap: f64) -> Value {
    let kes = min(g, bpjs_kes_cap) * 0.01;
    let jht = g * 0.02;
    let jp = min(g, jp_cap) * 0.01;
    let category = match ptkp_status {
        "TK/0" | "TK/1" | "K/0" => "A",
        "TK/2" | "TK/3" | "K/1" | "K/2" => "B",
        _ => "C",
    };
    Value::map(vec![
        ("gross", money(g)),
        ("bpjs_kesehatan", money(kes)),
        ("jht", money(jht)),
        ("jp", money(jp)),
        ("after_bpjs", money(g - kes - jht - jp)),
        ("pph21_ter_category", Value::str(category)),
        (
            "note",
            Value::str(
                "PPh 21 uses the TER table for this category and gross; rates and caps change, so check the current PMK",
            ),
        ),
    ])
}

// ── Indonesian formats ────────────────────────────────────────────────────────

const SATUAN: [&str; 12] =
    ["", "satu", "dua", "tiga", "empat", "lima", "enam", "tujuh", "delapan", "sembilan", "sepuluh", "sebelas"];
const SCALES: [(i128, &str); 4] =
    [(1_000_000_000_000, "triliun"), (1_000_000_000, "miliar"), (1_000_000, "juta"), (1000, "ribu")];

/// A whole number in Indonesian words.
pub fn terbilang_int(n: i128) -> String {
    let unit = |i: i128| SATUAN[i as usize];
    if n < 0 {
        return format!("minus {}", terbilang_int(-n));
    }
    if n < 12 {
        return if n == 0 { "nol".into() } else { unit(n).into() };
    }
    if n < 20 {
        return format!("{} belas", unit(n - 10));
    }
    if n < 100 {
        let (tens, rest) = (n / 10, n % 10);
        return format!("{} puluh{}", unit(tens), if rest != 0 { format!(" {}", unit(rest)) } else { String::new() });
    }
    if n < 200 {
        return format!("seratus{}", if n > 100 { format!(" {}", terbilang_int(n - 100)) } else { String::new() });
    }
    if n < 1000 {
        let (h, rest) = (n / 100, n % 100);
        return format!(
            "{} ratus{}",
            unit(h),
            if rest != 0 { format!(" {}", terbilang_int(rest)) } else { String::new() }
        );
    }
    if n < 2000 {
        return format!("seribu{}", if n > 1000 { format!(" {}", terbilang_int(n - 1000)) } else { String::new() });
    }
    for (scale, name) in SCALES {
        if n >= scale {
            let (head, rest) = (n / scale, n % scale);
            let tail = if rest != 0 { format!(" {}", terbilang_int(rest)) } else { String::new() };
            return format!("{} {name}{tail}", terbilang_int(head));
        }
    }
    String::new()
}

/// `\d` of Python's `re` on str: a Unicode decimal digit.
fn d(c: char) -> bool {
    pytext::is_decimal(c)
}

/// `-?\d{1,3}(\.\d{3})+(,\d+)?` as a full match; `signed` allows the leading minus.
fn dotted_thousands(text: &str, signed: bool, sep: char, dec: char) -> bool {
    let chars: Vec<char> = text.chars().collect();
    let mut i = 0;
    if signed && chars.first() == Some(&'-') {
        i = 1;
    }
    let lead = chars[i..].iter().take_while(|&&c| d(c)).count();
    // The lead group is 1 to 3 digits; backtracking cannot help since a separator must follow.
    if !(1..=3).contains(&lead) {
        return false;
    }
    i += lead;
    let mut groups = 0;
    while i + 3 < chars.len() && chars[i] == sep && chars[i + 1..i + 4].iter().all(|&c| d(c)) {
        i += 4;
        groups += 1;
    }
    if groups == 0 {
        return false;
    }
    if i == chars.len() {
        return true;
    }
    if chars[i] == dec {
        let rest = &chars[i + 1..];
        return !rest.is_empty() && rest.iter().all(|&c| d(c));
    }
    false
}

/// `-?\d+` as a full match.
fn signed_digits(text: &str) -> bool {
    let body = text.strip_prefix('-').unwrap_or(text);
    !body.is_empty() && body.chars().all(d)
}

/// What `int(text)` does with a string of `-?` and decimal digits: the number, or Python's refusal of
/// very long strings. None when it is 10**15 or more either way (the caller refuses those).
fn small_int(text: &str) -> Result<Option<i128>, Fail> {
    let negative = text.starts_with('-');
    let digits: String = pytext::ascii_digits(text.trim_start_matches('-'));
    if digits.len() > 4300 {
        return Err(format!(
            "Exceeds the limit (4300 digits) for integer string conversion: value has {} digits; use sys.set_int_max_str_digits() to increase the limit",
            digits.len()
        ));
    }
    let trimmed = digits.trim_start_matches('0');
    if trimmed.len() > 16 {
        return Ok(None);
    }
    let n: i128 = if trimmed.is_empty() { 0 } else { trimmed.parse().map_err(|_| "not a number".to_string())? };
    Ok(Some(if negative { -n } else { n }))
}

/// A number in Indonesian words; `shown` is `str(number)`, used in the error.
pub fn terbilang(shown: &str, currency: bool, capitalize: bool) -> Result<Value, Fail> {
    let mut text = pytext::strip(shown).replace("Rp", "").replace(' ', "");
    if dotted_thousands(&text, true, '.', ',') {
        text = text.replace('.', "").replace(',', ".");
    } else if text.matches(',').count() == 1 && !text.contains('.') {
        text = text.replace(',', ".");
    }
    let (whole, frac) = text.split_once('.').unwrap_or((text.as_str(), ""));
    let frac_ok = frac.is_empty() || frac.chars().all(pytext::is_digit);
    if !signed_digits(whole) || !frac_ok {
        return Err(format!("'{shown}' is not a number"));
    }
    let n = match small_int(whole)? {
        Some(n) if n.abs() < 1_000_000_000_000_000 => n,
        _ => return Err("numbers up to 999 triliun".into()),
    };
    let mut words = terbilang_int(n);
    if !frac.is_empty() {
        let mut parts = Vec::new();
        for c in frac.chars() {
            let Some(v) = pytext::decimal_value(c) else {
                return Err(format!("invalid literal for int() with base 10: '{c}'"));
            };
            parts.push(if v == 0 { "nol" } else { SATUAN[v as usize] });
        }
        words = format!("{words} koma {}", parts.join(" "));
    }
    if currency {
        words.push_str(" rupiah");
    }
    if capitalize {
        let mut chars = words.chars();
        if let Some(first) = chars.next() {
            words = format!("{}{}", first.to_uppercase(), chars.as_str());
        }
    }
    Ok(Value::map(vec![("terbilang", Value::Str(words))]))
}

/// `f"{x:,.{decimals}f}"` with Indonesian separators and an Rp in front.
pub fn format_rupiah_value(amount: f64, decimals: i64) -> Result<String, Fail> {
    if decimals < 0 {
        return Err("Format specifier missing precision".into());
    }
    let sign = if amount < 0.0 { "-" } else { "" };
    let a = amount.abs();
    let plain = if a.is_nan() {
        "nan".to_string()
    } else if a.is_infinite() {
        "inf".to_string()
    } else {
        let fixed = format!("{a:.prec$}", prec = decimals as usize);
        let (int_part, frac_part) = match fixed.split_once('.') {
            Some((i, f)) => (i.to_string(), Some(f.to_string())),
            None => (fixed.clone(), None),
        };
        let mut grouped = String::new();
        for (i, c) in int_part.chars().enumerate() {
            if i > 0 && (int_part.len() - i).is_multiple_of(3) {
                grouped.push('.');
            }
            grouped.push(c);
        }
        match frac_part {
            Some(f) => format!("{grouped},{f}"),
            None => grouped,
        }
    };
    Ok(format!("{sign}Rp{plain}"))
}

/// `float(text)` for the characters `parse_rupiah` lets through (`-`, digits, `.`, `,`-free).
fn py_float(text: &str) -> Result<f64, Fail> {
    let ascii = pytext::ascii_digits(text);
    let ok = !ascii.is_empty()
        && ascii.trim_start_matches('-').chars().all(|c| c.is_ascii_digit() || c == '.')
        && ascii.matches('-').count() <= 1
        && (!ascii.contains('-') || ascii.starts_with('-'))
        && ascii.matches('.').count() <= 1
        && ascii.trim_start_matches('-').chars().any(|c| c.is_ascii_digit());
    if !ok {
        return Err(format!("could not convert string to float: '{text}'"));
    }
    ascii.parse::<f64>().map_err(|_| format!("could not convert string to float: '{text}'"))
}

const RP_SCALE: [(&str, f64); 10] = [
    ("rb", 1e3),
    ("ribu", 1e3),
    ("k", 1e3),
    ("jt", 1e6),
    ("juta", 1e6),
    ("m", 1e9),
    ("miliar", 1e9),
    ("milyar", 1e9),
    ("t", 1e12),
    ("triliun", 1e12),
];

/// A Rupiah text ("Rp 1,5 jt", "750rb", "1.250.000") as a number.
pub fn parse_rupiah(text: &str) -> Result<f64, Fail> {
    let lowered = text.to_lowercase().replace("rp", "").replace("idr", "").replace(' ', "");
    let t = lowered.trim_matches(|c| c == '.' || c == ':');
    let split = t.char_indices().find(|&(_, c)| c.is_ascii_lowercase()).map_or(t.len(), |(i, _)| i);
    let (digits, unit) = t.split_at(split);
    let well_formed = {
        let body = digits.strip_prefix('-').unwrap_or(digits);
        !body.is_empty()
            && body.chars().all(|c| d(c) || c == '.' || c == ',')
            && unit.chars().all(|c| c.is_ascii_lowercase())
    };
    if !well_formed {
        return Err(format!("cannot read '{text}' as Rupiah"));
    }
    let scale = if unit.is_empty() {
        None
    } else {
        match RP_SCALE.iter().find(|(name, _)| *name == unit) {
            Some(&(_, s)) => Some(s),
            None => return Err(format!("unknown unit '{unit}'")),
        }
    };
    let number = if dotted_thousands(digits, false, '.', ',') {
        py_float(&digits.replace('.', "").replace(',', "."))?
    } else if dotted_thousands(digits, false, ',', '.') {
        py_float(&digits.replace(',', ""))?
    } else {
        py_float(&digits.replace(',', "."))?
    };
    Ok(scale.map_or(number, |s| number * s))
}

/// `rupiah(mode="short")`: "Rp1,25 juta".
pub fn rupiah_short(n: f64) -> Result<String, Fail> {
    for (scale, name) in [(1e12, "triliun"), (1e9, "miliar"), (1e6, "juta"), (1e3, "ribu")] {
        if n.abs() >= scale {
            let fixed = format!("{:.2}", n / scale);
            let short = fixed.trim_end_matches('0').trim_end_matches('.').replace('.', ",");
            return Ok(format!("Rp{short} {name}"));
        }
    }
    format_rupiah_value(n, 0)
}

const OPERATORS: [(&str, &str); 40] = [
    ("811", "Telkomsel"),
    ("812", "Telkomsel"),
    ("813", "Telkomsel"),
    ("821", "Telkomsel"),
    ("822", "Telkomsel"),
    ("823", "Telkomsel"),
    ("851", "Telkomsel"),
    ("852", "Telkomsel"),
    ("853", "Telkomsel"),
    ("814", "Indosat"),
    ("815", "Indosat"),
    ("816", "Indosat"),
    ("855", "Indosat"),
    ("856", "Indosat"),
    ("857", "Indosat"),
    ("858", "Indosat"),
    ("817", "XL"),
    ("818", "XL"),
    ("819", "XL"),
    ("859", "XL"),
    ("877", "XL"),
    ("878", "XL"),
    ("831", "Axis"),
    ("832", "Axis"),
    ("833", "Axis"),
    ("838", "Axis"),
    ("895", "Tri"),
    ("896", "Tri"),
    ("897", "Tri"),
    ("898", "Tri"),
    ("899", "Tri"),
    ("881", "Smartfren"),
    ("882", "Smartfren"),
    ("883", "Smartfren"),
    ("884", "Smartfren"),
    ("885", "Smartfren"),
    ("886", "Smartfren"),
    ("887", "Smartfren"),
    ("888", "Smartfren"),
    ("889", "Smartfren"),
];

/// One phone number (`str(raw)`), normalised; `input` is the caller's own value (`Echo(0)`).
pub fn phone_number(shown: &str) -> Value {
    let digits: String = shown.chars().filter(|&c| d(c)).collect();
    let local: &str = if let Some(rest) = digits.strip_prefix("62") {
        rest
    } else if let Some(rest) = digits.strip_prefix('0') {
        rest
    } else {
        &digits
    };
    let mobile = local.starts_with('8');
    let len = local.chars().count();
    let valid = (mobile && (9..=12).contains(&len)) || (!mobile && (7..=11).contains(&len));
    let mut item = vec![
        ("input", Value::Echo(0)),
        ("valid", Value::Bool(valid)),
        ("e164", Value::Str(format!("+62{local}"))),
        ("local", Value::Str(format!("0{local}"))),
        ("mobile", Value::Bool(mobile)),
    ];
    if mobile {
        let prefix: String = local.chars().take(3).collect();
        let operator = OPERATORS.iter().find(|(p, _)| *p == prefix).map_or("unknown", |(_, name)| name);
        item.push(("whatsapp", Value::Str(format!("https://wa.me/62{local}"))));
        item.push(("operator_hint", Value::str(operator)));
    }
    Value::map(item)
}

const PLATES: [(&str, &str); 55] = [
    ("A", "Banten"),
    ("B", "Jakarta, Bogor, Depok, Tangerang, Bekasi"),
    ("D", "Bandung"),
    ("E", "Cirebon, Indramayu, Majalengka, Kuningan"),
    ("F", "Bogor, Cianjur, Sukabumi"),
    ("T", "Karawang, Purwakarta, Subang"),
    ("Z", "Garut, Tasikmalaya, Sumedang, Ciamis, Banjar"),
    ("G", "Pekalongan, Tegal, Brebes, Pemalang, Batang"),
    ("H", "Semarang, Kendal, Salatiga, Demak"),
    ("K", "Pati, Kudus, Jepara, Rembang, Blora, Grobogan"),
    ("R", "Banyumas, Cilacap, Purbalingga, Banjarnegara"),
    ("AA", "Magelang, Purworejo, Kebumen, Temanggung, Wonosobo"),
    ("AD", "Surakarta (Solo), Sukoharjo, Boyolali, Klaten, Wonogiri, Sragen, Karanganyar"),
    ("AB", "Yogyakarta"),
    ("L", "Surabaya"),
    ("M", "Madura"),
    ("N", "Malang, Pasuruan, Probolinggo"),
    ("P", "Besuki, Bondowoso, Situbondo, Jember, Banyuwangi"),
    ("S", "Bojonegoro, Tuban, Lamongan, Mojokerto, Jombang"),
    ("W", "Sidoarjo, Gresik"),
    ("AE", "Madiun, Ngawi, Magetan, Ponorogo, Pacitan"),
    ("AG", "Kediri, Blitar, Tulungagung, Nganjuk, Trenggalek"),
    ("BL", "Aceh"),
    ("BB", "Sumatera Utara (west)"),
    ("BK", "Sumatera Utara (east), Medan"),
    ("BA", "Sumatera Barat"),
    ("BM", "Riau"),
    ("BP", "Kepulauan Riau"),
    ("BH", "Jambi"),
    ("BG", "Sumatera Selatan"),
    ("BN", "Bangka Belitung"),
    ("BD", "Bengkulu"),
    ("BE", "Lampung"),
    ("DK", "Bali"),
    ("DR", "Lombok"),
    ("EA", "Sumbawa"),
    ("DH", "Timor"),
    ("EB", "Flores"),
    ("ED", "Sumba"),
    ("KB", "Kalimantan Barat"),
    ("DA", "Kalimantan Selatan"),
    ("KH", "Kalimantan Tengah"),
    ("KT", "Kalimantan Timur"),
    ("KU", "Kalimantan Utara"),
    ("DB", "Sulawesi Utara"),
    ("DL", "Sangihe, Talaud"),
    ("DM", "Gorontalo"),
    ("DN", "Sulawesi Tengah"),
    ("DD", "Sulawesi Selatan"),
    ("DC", "Sulawesi Barat"),
    ("DT", "Sulawesi Tenggara"),
    ("DE", "Maluku"),
    ("DG", "Maluku Utara"),
    ("PA", "Papua"),
    ("PB", "Papua Barat"),
];

fn plate_region(code: &str) -> Option<&'static str> {
    PLATES.iter().find(|(c, _)| *c == code).map(|(_, r)| *r)
}

/// Which region a plate prefix belongs to.
pub fn plat_nomor(plate: &str) -> Result<Value, Fail> {
    let rest = plate.trim_start_matches(pytext::is_space);
    let code: String = rest.chars().take_while(|c| c.is_ascii_alphabetic()).take(2).collect();
    if code.is_empty() {
        return Err("a plate starts with one or two letters".into());
    }
    let code = code.to_ascii_uppercase();
    let region = plate_region(&code)
        .or_else(|| if code.len() == 2 && plate_region(&code).is_none() { plate_region(&code[..1]) } else { None });
    Ok(Value::map(vec![
        ("prefix", Value::Str(code)),
        ("region", Value::str(region.unwrap_or("unknown"))),
        ("note", Value::str("regional codes are periodically revised")),
    ]))
}

// ── Health ────────────────────────────────────────────────────────────────────

/// Body mass index with Asia-Pacific and international categories.
pub fn bmi_calc(weight_kg: Arg<f64>, height_cm: f64) -> Result<Value, Fail> {
    let h = height_cm / 100.0;
    let refused = || Err("height in cm and weight in kg, both positive".to_string());
    if h <= 0.5 {
        return refused();
    }
    let weight_kg = weight_kg?;
    if weight_kg <= 0.0 {
        return refused();
    }
    let bmi = weight_kg / (h * h);
    let asia = if bmi < 18.5 {
        "underweight"
    } else if bmi < 23.0 {
        "normal"
    } else if bmi < 25.0 {
        "overweight"
    } else if bmi < 30.0 {
        "obese I"
    } else {
        "obese II"
    };
    let intl = if bmi < 18.5 {
        "underweight"
    } else if bmi < 25.0 {
        "normal"
    } else if bmi < 30.0 {
        "overweight"
    } else {
        "obese"
    };
    Ok(Value::map(vec![
        ("bmi", Value::Float(round(bmi, 1))),
        ("category_asia_pacific", Value::str(asia)),
        ("category_international", Value::str(intl)),
        (
            "healthy_weight_kg_asia",
            Value::List(vec![Value::Float(round(18.5 * h * h, 1)), Value::Float(round(22.9 * h * h, 1))]),
        ),
        ("note", Value::str("general information, not a diagnosis")),
    ]))
}

/// Activity factors for `calorie_needs`.
pub fn activity_factor(activity: &str) -> Option<f64> {
    match activity {
        "sedentary" => Some(1.2),
        "light" => Some(1.375),
        "moderate" => Some(1.55),
        "active" => Some(1.725),
        "very_active" => Some(1.9),
        _ => None,
    }
}

/// BMR (Mifflin-St Jeor), TDEE and targets; `factor` from `activity_factor`.
pub fn calorie_needs(weight_kg: f64, height_cm: f64, age: i64, male: bool, factor: f64) -> Result<Value, Fail> {
    let bmr = 10.0 * weight_kg + 6.25 * height_cm - (5 * age) as f64 + if male { 5.0 } else { -161.0 };
    let tdee = bmr * factor;
    Ok(Value::map(vec![
        ("bmr", round_int(bmr)?),
        ("tdee", round_int(tdee)?),
        ("lose_weight", round_int(tdee - 500.0)?),
        ("gain_weight", round_int(tdee + 300.0)?),
        ("water_liters", Value::Float(round(weight_kg * 0.033, 1))),
        ("note", Value::str("general information, not medical advice")),
    ]))
}

/// Training heart-rate zones (Tanaka max, Karvonen with a resting rate).
pub fn heart_rate_zones(age: i64, resting_hr: Option<i64>) -> Result<Value, Fail> {
    let mx = 208.0 - 0.7 * age as f64;
    let zones = [
        ("1 recovery", 0.5, 0.6),
        ("2 endurance", 0.6, 0.7),
        ("3 tempo", 0.7, 0.8),
        ("4 threshold", 0.8, 0.9),
        ("5 max", 0.9, 1.0),
    ];
    let mut out = Vec::new();
    for (name, lo, hi) in zones {
        let pair = match resting_hr {
            Some(rest) => {
                let reserve = mx - rest as f64;
                vec![round_int(rest as f64 + lo * reserve)?, round_int(rest as f64 + hi * reserve)?]
            }
            None => vec![round_int(lo * mx)?, round_int(hi * mx)?],
        };
        out.push((name, Value::List(pair)));
    }
    Ok(Value::map(vec![
        ("max_hr", round_int(mx)?),
        ("zones_bpm", Value::map(out)),
        ("method", Value::str(if resting_hr.is_some() { "Karvonen" } else { "percent of max (Tanaka)" })),
    ]))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn indonesian_formats() {
        assert_eq!(terbilang_int(1_250_000), "satu juta dua ratus lima puluh ribu");
        assert_eq!(terbilang_int(11), "sebelas");
        assert_eq!(terbilang_int(1100), "seribu seratus");
        assert_eq!(parse_rupiah("Rp 1,5 jt"), Ok(1_500_000.0));
        assert_eq!(parse_rupiah("1.250.000"), Ok(1_250_000.0));
        assert_eq!(parse_rupiah("1,250,000.5"), Ok(1_250_000.5));
        assert_eq!(format_rupiah_value(-1234567.891, 2).unwrap(), "-Rp1.234.567,89");
        assert_eq!(rupiah_short(1_250_000.0).unwrap(), "Rp1,25 juta");
        assert!(dotted_thousands("-1.250,5", true, '.', ','));
        assert!(!dotted_thousands("1250", true, '.', ','));
    }
}
