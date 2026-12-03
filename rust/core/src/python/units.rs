//! Python face of tools/units.rs. Arguments are read in the order units_time_tools.py read them; one
//! Python read only on some paths is read lazily, and its own error (TypeError included) is raised.

use super::finance::{float, int, py_str, to_py};
use crate::tools::units;
use crate::value::Fail;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::cell::RefCell;

/// A read the core asks for when it gets there; a failed one keeps Python's error to raise as is.
struct Lazy<'a, 'py> {
    arg: &'a Bound<'py, PyAny>,
    error: RefCell<Option<PyErr>>,
}

impl<'a, 'py> Lazy<'a, 'py> {
    fn new(arg: &'a Bound<'py, PyAny>) -> Self {
        Lazy { arg, error: RefCell::new(None) }
    }

    fn read<T>(&self, convert: fn(&Bound<'py, PyAny>) -> PyResult<T>) -> Result<T, Fail> {
        convert(self.arg).map_err(|e| {
            *self.error.borrow_mut() = Some(e);
            String::new()
        })
    }

    /// The core's failure: the kept Python error, or the core's own message as ValueError.
    fn fail(&self, message: Fail) -> PyErr {
        self.error.borrow_mut().take().unwrap_or_else(|| PyValueError::new_err(message))
    }
}

#[pyfunction]
fn unit_convert<'py>(
    value: &Bound<'py, PyAny>,
    from_unit: &Bound<'py, PyAny>,
    to_unit: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let (from, to) = (py_str(from_unit)?, py_str(to_unit)?);
    let lazy = Lazy::new(value);
    let out = units::unit_convert(|| lazy.read(float), &from, &to).map_err(|e| lazy.fail(e))?;
    to_py(value.py(), &out, &[from_unit, to_unit])
}

#[pyfunction]
fn unit_list<'py>(dimension: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let py = dimension.py();
    let by = PyDict::new(py);
    for (name, members) in units::unit_groups() {
        by.set_item(name, PyList::new(py, members)?)?;
    }
    let units = if dimension.is_truthy()? {
        let one = PyDict::new(py);
        let members = match by.get_item(dimension)? {
            Some(found) => found,
            None => PyList::empty(py).into_any(),
        };
        one.set_item(dimension, members)?;
        one
    } else {
        by
    };
    let out = PyDict::new(py);
    out.set_item("units", units)?;
    Ok(out.into_any())
}

#[pyfunction]
fn calendar_month<'py>(year: &Bound<'py, PyAny>, month: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let month_number = int(month)?;
    let lazy = Lazy::new(year);
    let out = units::calendar_month(month_number, || lazy.read(int)).map_err(|e| lazy.fail(e))?;
    to_py(year.py(), &out, &[])
}

#[pyfunction]
fn hijri_date(py: Python<'_>, year: i64, month: i64, day: i64) -> PyResult<Bound<'_, PyAny>> {
    let out = units::hijri_date(year, month, day).map_err(PyValueError::new_err)?;
    to_py(py, &out, &[])
}

#[pyfunction]
fn weton(py: Python<'_>, year: i64, month: i64, day: i64) -> PyResult<Bound<'_, PyAny>> {
    to_py(py, &units::weton(year, month, day), &[])
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "units")?;
    m.add_function(wrap_pyfunction!(unit_convert, &m)?)?;
    m.add_function(wrap_pyfunction!(unit_list, &m)?)?;
    m.add_function(wrap_pyfunction!(calendar_month, &m)?)?;
    m.add_function(wrap_pyfunction!(hijri_date, &m)?)?;
    m.add_function(wrap_pyfunction!(weton, &m)?)?;
    Ok(m)
}
