//! Python face of tools/finance.rs: the arguments are read here the way finance_id_tools.py read them
//! (`float(x)`, `int(x)`, truthiness, `str(x)`, in the same order), so a bad argument fails with
//! Python's own message.

use crate::tools::finance as fin;
use crate::value::{Fail, Value};
use pyo3::exceptions::{PyKeyError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyByteArray, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString};

/// `float(x)`, raising what Python raises.
pub(super) fn float(x: &Bound<'_, PyAny>) -> PyResult<f64> {
    x.py().get_type::<PyFloat>().call1((x,))?.extract()
}

/// `int(x)`, raising what Python raises.
pub(super) fn int(x: &Bound<'_, PyAny>) -> PyResult<i64> {
    x.py().get_type::<PyInt>().call1((x,))?.extract()
}

/// `str(exc)` of a Python error, for a conversion Python did later than the binding reads it.
fn message(err: PyErr, py: Python<'_>) -> Fail {
    err.value(py).str().map(|s| s.to_string()).unwrap_or_default()
}

fn lazy_float(x: &Bound<'_, PyAny>) -> Result<f64, Fail> {
    float(x).map_err(|e| message(e, x.py()))
}

fn lazy_int(x: &Bound<'_, PyAny>) -> Result<i64, Fail> {
    int(x).map_err(|e| message(e, x.py()))
}

/// The argument as a str, or "" for anything else (it then equals none of the names compared with).
fn name(x: &Bound<'_, PyAny>) -> String {
    x.cast::<PyString>().map(|s| s.to_string()).unwrap_or_default()
}

pub(super) fn py_str(x: &Bound<'_, PyAny>) -> PyResult<String> {
    Ok(x.str()?.to_string())
}

fn fail(msg: Fail) -> PyErr {
    PyValueError::new_err(msg)
}

thread_local! {
    /// Dict keys made once: a tool answers with the same few keys every call, and a kept str also
    /// keeps its hash, so the dict insert does not hash it again (Python's own literals work this way).
    static KEYS: std::cell::RefCell<std::collections::HashMap<String, Py<PyString>>> = Default::default();
}

/// The str for a dict key, made once per name (at most 4,096 names are kept).
fn key<'py>(py: Python<'py>, name: &str) -> Bound<'py, PyString> {
    KEYS.with_borrow_mut(|keys| {
        if let Some(known) = keys.get(name) {
            return known.bind(py).clone();
        }
        let made = PyString::intern(py, name);
        if keys.len() < 4096 {
            keys.insert(name.to_string(), made.clone().unbind());
        }
        made
    })
}

/// A Value as the Python object the old code returned; `Echo(n)` is `echoes[n]`.
pub(super) fn to_py<'py>(py: Python<'py>, value: &Value, echoes: &[&Bound<'py, PyAny>]) -> PyResult<Bound<'py, PyAny>> {
    Ok(match value {
        Value::None => py.None().into_bound(py),
        Value::Bool(b) => PyBool::new(py, *b).to_owned().into_any(),
        Value::Int(i) => i.into_pyobject(py)?.into_any(),
        Value::IntF(f) => py.get_type::<PyInt>().call1((*f,))?,
        Value::Float(f) => PyFloat::new(py, *f).into_any(),
        Value::Str(s) => PyString::new(py, s).into_any(),
        Value::List(items) => {
            let list = PyList::empty(py);
            for item in items {
                list.append(to_py(py, item, echoes)?)?;
            }
            list.into_any()
        }
        Value::Map(pairs) => {
            let dict = PyDict::new(py);
            for (k, v) in pairs {
                dict.set_item(key(py, k), to_py(py, v, echoes)?)?;
            }
            dict.into_any()
        }
        Value::Echo(n) => echoes[*n].clone(),
    })
}

fn answer<'py>(
    py: Python<'py>,
    result: Result<Value, Fail>,
    echoes: &[&Bound<'py, PyAny>],
) -> PyResult<Bound<'py, PyAny>> {
    to_py(py, &result.map_err(fail)?, echoes)
}

#[pyfunction]
fn loan_payment<'py>(
    principal: &Bound<'py, PyAny>,
    annual_rate: &Bound<'py, PyAny>,
    months: &Bound<'py, PyAny>,
    method: &Bound<'py, PyAny>,
    schedule_rows: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let (p, n) = (float(principal)?, int(months)?);
    let out = fin::loan_payment(p, n, lazy_float(annual_rate), &name(method), lazy_int(schedule_rows));
    answer(principal.py(), out, &[method])
}

#[pyfunction]
fn compound_interest<'py>(
    principal: &Bound<'py, PyAny>,
    annual_rate: &Bound<'py, PyAny>,
    years: &Bound<'py, PyAny>,
    deposit: &Bound<'py, PyAny>,
    periods_per_year: &Bound<'py, PyAny>,
    simple: &Bound<'py, PyAny>,
    tax_percent: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let (rate, tax) = (float(annual_rate)?, float(tax_percent)?);
    let out = fin::compound_interest(
        lazy_float(principal),
        rate,
        lazy_float(years),
        lazy_float(deposit),
        lazy_int(periods_per_year),
        simple.is_truthy()?,
        tax,
    );
    answer(principal.py(), out, &[])
}

#[pyfunction]
fn savings_goal<'py>(
    target: &Bound<'py, PyAny>,
    annual_rate: &Bound<'py, PyAny>,
    months: &Bound<'py, PyAny>,
    monthly: &Bound<'py, PyAny>,
    current: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let rate = float(annual_rate)?;
    let (t, c) = (float(target)?, float(current)?);
    let months = if months.is_truthy()? { Some(lazy_int(months)) } else { None };
    let monthly = if monthly.is_truthy()? { Some(lazy_float(monthly)) } else { None };
    answer(target.py(), fin::savings_goal(t, rate, months, monthly, c), &[])
}

#[pyfunction]
fn npv_irr<'py>(cash_flows: &Bound<'py, PyAny>, discount_rate: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let mut flows = Vec::new();
    for item in cash_flows.try_iter()? {
        flows.push(float(&item?)?);
    }
    answer(cash_flows.py(), fin::npv_irr(&flows, lazy_float(discount_rate)), &[])
}

#[pyfunction]
fn profit_margin<'py>(
    cost: &Bound<'py, PyAny>,
    price: &Bound<'py, PyAny>,
    target_margin: &Bound<'py, PyAny>,
    target_markup: &Bound<'py, PyAny>,
    fixed_costs: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let c = float(cost)?;
    let from = if !price.is_none() {
        fin::PriceFrom::Price(lazy_float(price))
    } else if !target_margin.is_none() {
        if target_margin.ge(100)? {
            return Err(fail("margin must be below 100%".into()));
        }
        fin::PriceFrom::Margin(lazy_float(target_margin))
    } else if !target_markup.is_none() {
        fin::PriceFrom::Markup(lazy_float(target_markup))
    } else {
        fin::PriceFrom::Nothing
    };
    let fixed = if fixed_costs.is_none() { None } else { Some(lazy_float(fixed_costs)) };
    answer(cost.py(), fin::profit_margin(c, from, fixed), &[])
}

#[pyfunction]
fn discount_calc<'py>(
    price: &Bound<'py, PyAny>,
    discounts: &Bound<'py, PyAny>,
    tax_percent: &Bound<'py, PyAny>,
    cashback: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let p = float(price)?;
    let mut steps = Vec::new();
    for item in discounts.try_iter()? {
        steps.push(lazy_float(&item?));
    }
    let out = fin::discount_calc(p, &steps, lazy_float(tax_percent), lazy_float(cashback), price.is_truthy()?);
    answer(price.py(), out, &[])
}

#[pyfunction]
fn tax_vat<'py>(
    amount: &Bound<'py, PyAny>,
    rate: &Bound<'py, PyAny>,
    included: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let (a, r) = (float(amount)?, float(rate)?);
    answer(amount.py(), fin::tax_vat(a, r, included.is_truthy()?), &[rate])
}

#[pyfunction]
fn zakat_calc<'py>(
    kind: &Bound<'py, PyAny>,
    amount: &Bound<'py, PyAny>,
    gold_price_per_gram: &Bound<'py, PyAny>,
    rice_price_per_kg: &Bound<'py, PyAny>,
    debts: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let kind_name = name(kind);
    let zakat = if kind_name == "fitrah" {
        let people = if amount.is_truthy()? { int(amount)? } else { 1 };
        let rice = if rice_price_per_kg.is_truthy()? { Some(lazy_float(rice_price_per_kg)) } else { None };
        fin::Zakat::Fitrah { people: people.max(1), rice_price: rice }
    } else {
        let gold = if gold_price_per_gram.is_truthy()? { Some(lazy_float(gold_price_per_gram)) } else { None };
        fin::Zakat::Wealth { mal: kind_name == "mal", gold, amount: lazy_float(amount), debts: lazy_float(debts) }
    };
    answer(kind.py(), fin::zakat_calc(zakat), &[])
}

#[pyfunction]
fn inflation_adjust<'py>(
    amount: &Bound<'py, PyAny>,
    annual_inflation: &Bound<'py, PyAny>,
    years: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let (rate, span) = (float(annual_inflation)?, float(years)?);
    answer(amount.py(), fin::inflation_adjust(lazy_float(amount), rate, span), &[])
}

#[pyfunction]
fn depreciation<'py>(
    cost: &Bound<'py, PyAny>,
    salvage: &Bound<'py, PyAny>,
    years: &Bound<'py, PyAny>,
    method: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let (c, s, n) = (float(cost)?, float(salvage)?, int(years)?);
    answer(cost.py(), fin::depreciation(c, s, n, &name(method)), &[method])
}

#[pyfunction]
fn split_bill<'py>(
    people: &Bound<'py, PyAny>,
    total: &Bound<'py, PyAny>,
    tax_percent: &Bound<'py, PyAny>,
    service_percent: &Bound<'py, PyAny>,
    round_to: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = people.py();
    let extra = 1.0 + (float(tax_percent)? + float(service_percent)?) / 100.0;
    let by_order = people.is_truthy()? && {
        let first = people.get_item(0)?;
        first.is_instance_of::<PyDict>() && first.contains("amount")?
    };
    let mut names: Vec<Bound<'py, PyAny>> = Vec::new();
    let mut shares: Vec<f64> = Vec::new();
    if by_order {
        for p in people.try_iter()? {
            let p = p?;
            names.push(p.call_method1("get", ("name", "?"))?);
            shares.push(float(&p.get_item("amount")?)? * extra);
        }
    } else {
        if total.is_none() {
            return Err(fail("an equal split needs total".into()));
        }
        for p in people.try_iter()? {
            let p = p?;
            names.push(if p.is_instance_of::<PyDict>() {
                p.call_method1("get", ("name", "?"))?
            } else {
                PyString::new(py, &py_str(&p)?).into_any()
            });
        }
        let each = float(total)? * extra / names.len().max(1) as f64;
        shares = vec![each; names.len()];
    }
    let rounding = if shares.is_empty() || !round_to.is_truthy()? {
        fin::RoundTo::No
    } else if round_to.is_instance_of::<PyInt>() {
        fin::RoundTo::Int(round_to.extract()?)
    } else if round_to.is_instance_of::<PyFloat>() {
        fin::RoundTo::Float(round_to.extract()?)
    } else {
        let kind = round_to.get_type().name()?;
        return Err(PyTypeError::new_err(format!("unsupported operand type(s) for /: 'float' and '{kind}'")));
    };
    let (values, sum) = fin::split_bill_shares(&shares, &rounding).map_err(fail)?;
    let list = PyList::empty(py);
    for (who, value) in names.iter().zip(&values) {
        let row = PyDict::new(py);
        row.set_item("name", who)?;
        row.set_item("share", to_py(py, value, &[])?)?;
        list.append(row)?;
    }
    let out = PyDict::new(py);
    out.set_item("shares", list)?;
    out.set_item("sum", to_py(py, &sum, &[])?)?;
    Ok(out.into_any())
}

#[pyfunction]
fn salary_net<'py>(
    gross_monthly: &Bound<'py, PyAny>,
    ptkp_status: &Bound<'py, PyAny>,
    jp_cap: &Bound<'py, PyAny>,
    bpjs_kes_cap: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let g = float(gross_monthly)?;
    let kes_cap = float(bpjs_kes_cap)?;
    let jp = float(jp_cap)?;
    to_py(gross_monthly.py(), &fin::salary_net(g, &name(ptkp_status), jp, kes_cap), &[])
}

#[pyfunction]
fn terbilang<'py>(
    number: &Bound<'py, PyAny>,
    currency: &Bound<'py, PyAny>,
    capitalize: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let out = fin::terbilang(&py_str(number)?, currency.is_truthy()?, capitalize.is_truthy()?);
    answer(number.py(), out, &[])
}

/// The words for a whole number (finance_id_tools.terbilang_int).
#[pyfunction]
fn terbilang_int(n: i128) -> String {
    fin::terbilang_int(n)
}

#[pyfunction]
#[pyo3(signature = (amount, decimals = 0))]
fn format_rupiah_value(amount: f64, decimals: i64) -> PyResult<String> {
    fin::format_rupiah_value(amount, decimals).map_err(fail)
}

#[pyfunction]
fn parse_rupiah(text: &str) -> PyResult<f64> {
    fin::parse_rupiah(text).map_err(fail)
}

#[pyfunction]
fn rupiah<'py>(
    value: &Bound<'py, PyAny>,
    mode: &Bound<'py, PyAny>,
    decimals: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = value.py();
    let mode = name(mode);
    let shown = py_str(value)?;
    let has_letters = shown.replace("Rp", "").replace("rp", "").chars().any(|c| c.is_ascii_alphabetic());
    let out = PyDict::new(py);
    if mode == "parse" || (mode == "format" && has_letters) {
        out.set_item("number", fin::parse_rupiah(&shown).map_err(fail)?)?;
        return Ok(out.into_any());
    }
    let n = if value.is_instance_of::<PyString>() { fin::parse_rupiah(&shown).map_err(fail)? } else { float(value)? };
    if mode == "short" {
        out.set_item("result", fin::rupiah_short(n).map_err(fail)?)?;
        return Ok(out.into_any());
    }
    out.set_item("result", fin::format_rupiah_value(n, int(decimals)?).map_err(fail)?)?;
    out.set_item("number", n)?;
    Ok(out.into_any())
}

#[pyfunction]
fn phone_id<'py>(numbers: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let py = numbers.py();
    let items: Vec<Bound<'py, PyAny>> = if numbers.is_instance_of::<PyList>() {
        numbers.try_iter()?.collect::<PyResult<_>>()?
    } else {
        vec![numbers.clone()]
    };
    let list = PyList::empty(py);
    for raw in &items {
        list.append(to_py(py, &fin::phone_number(&py_str(raw)?), &[raw])?)?;
    }
    let out = PyDict::new(py);
    out.set_item("numbers", list)?;
    Ok(out.into_any())
}

#[pyfunction]
fn plat_nomor<'py>(plate: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let Ok(text) = plate.cast::<PyString>() else {
        if plate.is_instance_of::<PyBytes>() || plate.is_instance_of::<PyByteArray>() {
            return Err(PyTypeError::new_err("cannot use a string pattern on a bytes-like object"));
        }
        let kind = plate.get_type().name()?;
        return Err(PyTypeError::new_err(format!("expected string or bytes-like object, got '{kind}'")));
    };
    answer(plate.py(), fin::plat_nomor(&text.to_string()), &[])
}

#[pyfunction]
fn bmi_calc<'py>(weight_kg: &Bound<'py, PyAny>, height_cm: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let h = float(height_cm)?;
    answer(weight_kg.py(), fin::bmi_calc(lazy_float(weight_kg), h), &[])
}

#[pyfunction]
fn calorie_needs<'py>(
    weight_kg: &Bound<'py, PyAny>,
    height_cm: &Bound<'py, PyAny>,
    age: &Bound<'py, PyAny>,
    sex: &Bound<'py, PyAny>,
    activity: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let (w, h, a) = (float(weight_kg)?, float(height_cm)?, int(age)?);
    let factor = match activity.cast::<PyString>().ok().and_then(|s| fin::activity_factor(&s.to_string())) {
        Some(f) => f,
        None => {
            activity.hash()?; // an unhashable key fails as the dict lookup did
            return Err(PyKeyError::new_err(activity.clone().unbind()));
        }
    };
    answer(weight_kg.py(), fin::calorie_needs(w, h, a, name(sex) == "male", factor), &[])
}

#[pyfunction]
fn heart_rate_zones<'py>(age: &Bound<'py, PyAny>, resting_hr: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let a = int(age)?;
    let rest = if resting_hr.is_truthy()? { Some(int(resting_hr)?) } else { None };
    answer(age.py(), fin::heart_rate_zones(a, rest), &[])
}

/// The finance tools, under `squidwings_core.finance`.
pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "finance")?;
    m.add_function(wrap_pyfunction!(loan_payment, &m)?)?;
    m.add_function(wrap_pyfunction!(compound_interest, &m)?)?;
    m.add_function(wrap_pyfunction!(savings_goal, &m)?)?;
    m.add_function(wrap_pyfunction!(npv_irr, &m)?)?;
    m.add_function(wrap_pyfunction!(profit_margin, &m)?)?;
    m.add_function(wrap_pyfunction!(discount_calc, &m)?)?;
    m.add_function(wrap_pyfunction!(tax_vat, &m)?)?;
    m.add_function(wrap_pyfunction!(zakat_calc, &m)?)?;
    m.add_function(wrap_pyfunction!(inflation_adjust, &m)?)?;
    m.add_function(wrap_pyfunction!(depreciation, &m)?)?;
    m.add_function(wrap_pyfunction!(split_bill, &m)?)?;
    m.add_function(wrap_pyfunction!(salary_net, &m)?)?;
    m.add_function(wrap_pyfunction!(terbilang, &m)?)?;
    m.add_function(wrap_pyfunction!(terbilang_int, &m)?)?;
    m.add_function(wrap_pyfunction!(format_rupiah_value, &m)?)?;
    m.add_function(wrap_pyfunction!(parse_rupiah, &m)?)?;
    m.add_function(wrap_pyfunction!(rupiah, &m)?)?;
    m.add_function(wrap_pyfunction!(phone_id, &m)?)?;
    m.add_function(wrap_pyfunction!(plat_nomor, &m)?)?;
    m.add_function(wrap_pyfunction!(bmi_calc, &m)?)?;
    m.add_function(wrap_pyfunction!(calorie_needs, &m)?)?;
    m.add_function(wrap_pyfunction!(heart_rate_zones, &m)?)?;
    Ok(m)
}
