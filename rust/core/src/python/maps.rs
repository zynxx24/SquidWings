//! Python face of tools/maps.rs, for tools/toolbox/geo_maps_tools.py: Python fetches, Rust reads the answers.

use super::finance::to_py;
use crate::tools::maps::{self, Mode, Point};
use crate::value::Value;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

fn fail(message: String) -> PyErr {
    PyValueError::new_err(message)
}

fn point(lat: f64, lon: f64) -> PyResult<Point> {
    Point::new(lat, lon).map_err(fail)
}

fn optional_point(lat: Option<f64>, lon: Option<f64>) -> PyResult<Option<Point>> {
    match (lat, lon) {
        (Some(lat), Some(lon)) => point(lat, lon).map(Some),
        _ => Ok(None),
    }
}

fn known(key: &str) -> PyResult<&'static maps::Kind> {
    maps::kind_by_key(key).ok_or_else(|| fail(format!("unknown kind '{key}'")))
}

/// (key, label) of the kind of place `text` means, or None to search by name.
#[pyfunction]
fn kind(text: &str) -> Option<(&'static str, &'static str)> {
    maps::kind(text).map(|k| (k.key, k.label))
}

/// Every kind key, for the tool's description and error messages.
#[pyfunction]
fn kinds() -> Vec<&'static str> {
    maps::KINDS.iter().map(|k| k.key).collect()
}

#[pyfunction]
fn overpass_query(key: &str, lat: f64, lon: f64, radius_m: u32) -> PyResult<String> {
    Ok(maps::overpass_query(known(key)?, point(lat, lon)?, radius_m))
}

#[pyfunction]
fn photon_tags(key: &str) -> PyResult<Vec<&'static str>> {
    Ok(known(key)?.photon.to_vec())
}

/// Words to search Photon with for a kind: Photon matches words in names and in its English labels.
#[pyfunction]
fn photon_words(key: &str, said: &str) -> PyResult<Vec<String>> {
    Ok(maps::photon_words(known(key)?, said))
}

/// The places in a list of answers, each ("overpass" | "photon", json text): merged, nearest first,
/// cut to `limit`. Returns {"inside": n within radius_km, "places": [...]}.
#[pyfunction]
#[pyo3(signature = (answers, lat=None, lon=None, kind=None, radius_km=None, limit=15))]
fn places<'py>(
    py: Python<'py>,
    answers: Vec<(String, String)>,
    lat: Option<f64>,
    lon: Option<f64>,
    kind: Option<&str>,
    radius_km: Option<f64>,
    limit: usize,
) -> PyResult<Bound<'py, PyAny>> {
    let at = optional_point(lat, lon)?;
    let mut found = Vec::new();
    for (source, json) in &answers {
        let more = match source.as_str() {
            "overpass" => {
                let (Some(at), Some(key)) = (at, kind) else {
                    return Err(fail("an Overpass answer needs the point and the kind it was asked for".into()));
                };
                maps::from_overpass(json, at, known(key)?)
            }
            "photon" => maps::from_photon(json, at),
            other => return Err(fail(format!("unknown source '{other}'"))),
        };
        found.extend(more.map_err(fail)?);
    }
    let (shown, inside) = maps::nearest(found, radius_km.filter(|_| at.is_some()), limit.max(1));
    let out = Value::map(vec![
        ("inside", Value::Int(inside as i64)),
        ("places", Value::List(shown.iter().map(maps::Place::to_value).collect())),
    ]);
    to_py(py, &out, &[])
}

/// The canonical travel mode for what was asked ("motor", "jalan kaki" ...).
#[pyfunction]
fn travel_mode(text: &str) -> PyResult<&'static str> {
    Mode::parse(text).map(Mode::key).map_err(fail)
}

#[pyfunction]
fn route_path(mode: &str, from_lat: f64, from_lon: f64, to_lat: f64, to_lon: f64) -> PyResult<String> {
    Ok(maps::route_path(Mode::parse(mode).map_err(fail)?, point(from_lat, from_lon)?, point(to_lat, to_lon)?))
}

/// The route card from the router's answer.
#[pyfunction]
fn route<'py>(
    py: Python<'py>,
    json: &str,
    from_lat: f64,
    from_lon: f64,
    to_lat: f64,
    to_lon: f64,
    mode: &str,
) -> PyResult<Bound<'py, PyAny>> {
    let (from, to) = (point(from_lat, from_lon)?, point(to_lat, to_lon)?);
    let mode = Mode::parse(mode).map_err(fail)?;
    let route = maps::from_osrm(json).map_err(fail)?;
    to_py(py, &route.to_value(from, to, mode), &[])
}

/// Google Maps directions and its embeddable page, for when the road router cannot answer.
#[pyfunction]
fn route_links(from_lat: f64, from_lon: f64, to_lat: f64, to_lon: f64, mode: &str) -> PyResult<(String, String)> {
    let (from, to) = (point(from_lat, from_lon)?, point(to_lat, to_lon)?);
    let mode = Mode::parse(mode).map_err(fail)?;
    Ok((maps::directions_url(from, to, mode), maps::embed_url(from, to, mode)))
}

/// "350 m", "1,2 km".
#[pyfunction]
fn distance_text(metres: f64) -> String {
    maps::distance_text(metres)
}

#[pyfunction]
#[pyo3(signature = (text, lat=None, lon=None))]
fn search_url(text: &str, lat: Option<f64>, lon: Option<f64>) -> PyResult<String> {
    Ok(maps::search_url(text, optional_point(lat, lon)?))
}

#[pyfunction]
fn haversine_km(from_lat: f64, from_lon: f64, to_lat: f64, to_lon: f64) -> PyResult<f64> {
    Ok(maps::haversine_km(point(from_lat, from_lon)?, point(to_lat, to_lon)?))
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "maps")?;
    m.add_function(wrap_pyfunction!(kind, &m)?)?;
    m.add_function(wrap_pyfunction!(kinds, &m)?)?;
    m.add_function(wrap_pyfunction!(overpass_query, &m)?)?;
    m.add_function(wrap_pyfunction!(photon_tags, &m)?)?;
    m.add_function(wrap_pyfunction!(photon_words, &m)?)?;
    m.add_function(wrap_pyfunction!(places, &m)?)?;
    m.add_function(wrap_pyfunction!(travel_mode, &m)?)?;
    m.add_function(wrap_pyfunction!(route_path, &m)?)?;
    m.add_function(wrap_pyfunction!(route, &m)?)?;
    m.add_function(wrap_pyfunction!(route_links, &m)?)?;
    m.add_function(wrap_pyfunction!(distance_text, &m)?)?;
    m.add_function(wrap_pyfunction!(search_url, &m)?)?;
    m.add_function(wrap_pyfunction!(haversine_km, &m)?)?;
    Ok(m)
}
