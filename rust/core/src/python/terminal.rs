//! Python face of terminal.rs (brain/utils/web_terminal.py's shell and text) and webapp.rs (Telegram Mini App
//! data).

use crate::{terminal, webapp};
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use std::path::PathBuf;

/// Terminal bytes as plain text: no colours, cursor moves, or carriage-return redraws.
#[pyfunction]
fn clean(py: Python<'_>, raw: &[u8]) -> String {
    py.detach(|| terminal::clean(raw))
}

/// Whether the last line of terminal text is a password prompt.
#[pyfunction]
fn waiting_for_password(text: &Bound<'_, PyAny>) -> PyResult<bool> {
    Ok(terminal::waiting_for_password(&super::text(text)?))
}

/// Why the agent may not type `command`, or "" when it may.
#[pyfunction]
fn forbidden(command: &Bound<'_, PyAny>) -> PyResult<&'static str> {
    Ok(terminal::forbidden(&super::text(command)?))
}

/// What a shell printed: ``feed(data)`` takes a read and gives the exit code when the prompt came back.
#[pyclass(name = "Output", module = "squidwings_core.terminal")]
struct Output(terminal::Output);

#[pymethods]
impl Output {
    #[new]
    fn new() -> Self {
        Output(terminal::Output::new())
    }

    /// The exit code of the last prompt marker that ends in this read, else None.
    fn feed<'py>(&mut self, py: Python<'py>, data: &[u8]) -> PyResult<Option<Bound<'py, PyAny>>> {
        match self.0.feed(data) {
            Some(digits) => Ok(Some(py.import("builtins")?.getattr("int")?.call1((digits,))?)),
            None => Ok(None),
        }
    }

    #[getter]
    fn total(&self) -> u64 {
        self.0.total()
    }

    fn screen<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new(py, self.0.screen())
    }

    fn since<'py>(&self, py: Python<'py>, offset: i128) -> Bound<'py, PyBytes> {
        PyBytes::new(py, self.0.since(offset))
    }
}

/// A shell on a pty (ConPTY on Windows). ``read()`` blocks without holding the GIL, so a thread reads.
#[pyclass(name = "Shell", module = "squidwings_core.terminal", frozen)]
struct Shell(terminal::Shell);

#[pymethods]
impl Shell {
    #[new]
    #[pyo3(signature = (argv, cwd, env, rows = 30, cols = 110))]
    fn new(argv: Vec<String>, cwd: PathBuf, env: Vec<(String, String)>, rows: u16, cols: u16) -> PyResult<Self> {
        terminal::Shell::spawn(&argv, &cwd, &env, rows, cols).map(Shell).map_err(|e| PyOSError::new_err(e.to_string()))
    }

    #[getter]
    fn pid(&self) -> u32 {
        self.0.pid()
    }

    /// The next output (up to ``limit`` bytes), waiting for it; b"" once the shell is gone.
    #[pyo3(signature = (limit = 65536))]
    fn read<'py>(&self, py: Python<'py>, limit: usize) -> Bound<'py, PyBytes> {
        let data = py.detach(|| self.0.read(limit));
        PyBytes::new(py, &data)
    }

    fn write(&self, py: Python<'_>, data: &[u8]) -> PyResult<()> {
        py.detach(|| self.0.write(data)).map_err(|e| PyOSError::new_err(e.to_string()))
    }

    fn resize(&self, rows: u16, cols: u16) -> PyResult<()> {
        self.0.resize(rows, cols).map_err(|e| PyOSError::new_err(e.to_string()))
    }

    fn alive(&self) -> bool {
        self.0.alive()
    }

    fn close(&self) {
        self.0.close()
    }

    /// True when the program reading the terminal is the real sudo (root), False when it is not, None where
    /// this cannot be told (no /proc).
    fn sudo_asking(&self) -> Option<bool> {
        self.0.sudo_asking()
    }
}

/// ``(user_id, "")`` when Telegram signed ``init_data`` for the bot with ``bot_token`` at most ``max_age``
/// seconds before ``now``; ``(None, why)`` otherwise.
#[pyfunction]
fn verify_webapp(init_data: &str, bot_token: &str, now: i64, max_age: i64) -> (Option<i64>, &'static str) {
    match webapp::verify(init_data, bot_token, now, max_age) {
        Ok(user) => (Some(user), ""),
        Err(refusal) => (None, refusal.reason()),
    }
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "terminal")?;
    m.add_function(wrap_pyfunction!(clean, &m)?)?;
    m.add_function(wrap_pyfunction!(waiting_for_password, &m)?)?;
    m.add_function(wrap_pyfunction!(forbidden, &m)?)?;
    m.add_function(wrap_pyfunction!(verify_webapp, &m)?)?;
    m.add_class::<Output>()?;
    m.add_class::<Shell>()?;
    m.add("BUFFER_BYTES", terminal::BUFFER_BYTES)?;
    m.add("RC", terminal::RC)?;
    m.add("RC_PS", terminal::RC_PS)?;
    Ok(m)
}
