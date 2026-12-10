//! Export a table or a whole database (CSV, JSON, SQL dump) to a file, and import CSV, JSON or a .sql file. Files
//! are paths chosen by the Python side (a temporary download, an upload), so big tables never pass through JSON.

use super::schema::{Column, create_sql};
use super::{Answer, Ctx, cell, err, ident, is_system, open, param, q, text};
use rusqlite::Connection;
use rusqlite::types::ValueRef;
use serde_json::{Map, Value, json};
use std::fs::File;
use std::io::{BufWriter, Write};
use std::path::Path;

const IMPORT_BYTES: u64 = 512 * 1024 * 1024;

pub(super) fn call(ctx: &Ctx, action: &str, req: &Value) -> Answer {
    let db = text(req, "db");
    let path = text(req, "path");
    if path.is_empty() {
        return Err("Lokasi file belum diisi.".into());
    }
    let format = text(req, "format").to_ascii_lowercase();
    match action {
        "export" => {
            let conn = open(ctx, &db, false)?;
            let table = text(req, "table");
            let table = if table.is_empty() { None } else { Some(ident(&table, "tabel")?) };
            export(&conn, table.as_deref(), &format, Path::new(&path))
        }
        _ => {
            if is_system(ctx, &db) {
                return Err("Database sistem hanya bisa dibaca.".into());
            }
            let conn = super::sealed(open(ctx, &db, true)?);
            let _running = super::time_limit(&conn, super::IMPORT_TIME);
            import(&conn, &text(req, "table"), &format, Path::new(&path))
        }
    }
}

/// A table or view of this database (a view exports its rows like a table).
fn readable(conn: &Connection, name: &str) -> bool {
    conn.query_row("SELECT 1 FROM sqlite_schema WHERE type IN ('table', 'view') AND name = ?1", [name], |_| Ok(()))
        .is_ok()
}

fn user_tables(conn: &Connection) -> Result<Vec<String>, String> {
    let mut stmt = conn.prepare("SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name").map_err(err)?;
    let names = stmt.query_map([], |r| r.get(0)).map_err(err)?.filter_map(Result::ok).collect();
    Ok(names)
}

/// A text cell Excel or Sheets would run as a formula (OWASP CSV injection). Numbers written as text, such as
/// "-5000" or "+62 812-3456", are not formulas and stay as they are.
fn formula_like(raw: &str) -> bool {
    match raw.chars().next() {
        Some('=' | '@' | '\t' | '\r') => true,
        Some('+' | '-') => !raw[1..].chars().all(|c| c.is_ascii_digit() || " .,-()".contains(c)),
        _ => false,
    }
}

/// Text for a CSV cell, with an apostrophe before anything a spreadsheet would execute.
fn inert(raw: String) -> String {
    if formula_like(&raw) { format!("'{raw}") } else { raw }
}

/// The reverse of `inert`, so an exported file imports back as it was.
fn from_inert(cell: &str) -> &str {
    cell.strip_prefix('\'').filter(|rest| formula_like(rest)).unwrap_or(cell)
}

fn csv_field(value: ValueRef<'_>) -> String {
    let raw = match value {
        ValueRef::Null => return String::new(),
        ValueRef::Integer(i) => i.to_string(),
        ValueRef::Real(f) => f.to_string(),
        ValueRef::Text(t) => inert(String::from_utf8_lossy(t).into_owned()),
        ValueRef::Blob(b) => b.iter().map(|x| format!("{x:02x}")).collect(),
    };
    if raw.contains([',', '"', '\n', '\r']) || raw.starts_with(' ') || raw.ends_with(' ') {
        format!("\"{}\"", raw.replace('"', "\"\""))
    } else {
        raw
    }
}

fn sql_value(value: ValueRef<'_>) -> String {
    match value {
        ValueRef::Null => "NULL".into(),
        ValueRef::Integer(i) => i.to_string(),
        ValueRef::Real(f) => {
            if f.is_finite() {
                format!("{f:?}")
            } else {
                "NULL".into()
            }
        }
        ValueRef::Text(t) => format!("'{}'", String::from_utf8_lossy(t).replace('\'', "''")),
        ValueRef::Blob(b) => format!("X'{}'", b.iter().map(|x| format!("{x:02x}")).collect::<String>()),
    }
}

fn export(conn: &Connection, table: Option<&str>, format: &str, path: &Path) -> Answer {
    let tables = match table {
        Some(t) if readable(conn, t) => vec![t.to_string()],
        Some(t) => return Err(format!("Tabel \"{t}\" tidak ada di database ini.")),
        None => user_tables(conn)?,
    };
    let file = File::create(path).map_err(|e| format!("File ekspor tidak bisa dibuat: {e}"))?;
    let mut out = BufWriter::new(file);
    let w = |e: std::io::Error| e.to_string();
    let mut rows = 0usize;
    match format {
        "csv" => {
            let table = table.ok_or("CSV butuh satu tabel. Pilih tabelnya dulu.")?;
            let mut stmt = conn.prepare(&format!("SELECT * FROM {}", q(table))).map_err(err)?;
            let names: Vec<String> = stmt.column_names().map(|c| c.to_string()).collect();
            out.write_all("\u{feff}".as_bytes()).map_err(w)?; // Excel reads UTF-8 only with the mark
            writeln!(
                out,
                "{}",
                names
                    .iter()
                    .map(|n| inert(n.clone()))
                    .map(|n| if n.contains([',', '"']) { format!("\"{}\"", n.replace('"', "\"\"")) } else { n })
                    .collect::<Vec<_>>()
                    .join(",")
            )
            .map_err(w)?;
            let mut found = stmt.query([]).map_err(err)?;
            while let Some(row) = found.next().map_err(err)? {
                let line: Vec<String> =
                    (0..names.len()).map(|i| row.get_ref(i).map(csv_field).unwrap_or_default()).collect();
                writeln!(out, "{}", line.join(",")).map_err(w)?;
                rows += 1;
            }
        }
        "json" => {
            let mut all = Map::new();
            for t in &tables {
                let mut stmt = conn.prepare(&format!("SELECT * FROM {}", q(t))).map_err(err)?;
                let names: Vec<String> = stmt.column_names().map(|c| c.to_string()).collect();
                let mut found = stmt.query([]).map_err(err)?;
                let mut list = Vec::new();
                while let Some(row) = found.next().map_err(err)? {
                    let mut item = Map::new();
                    for (i, n) in names.iter().enumerate() {
                        item.insert(n.clone(), row.get_ref(i).map(cell).unwrap_or(Value::Null));
                    }
                    list.push(Value::Object(item));
                    rows += 1;
                }
                all.insert(t.clone(), Value::Array(list));
            }
            let value = if table.is_some() {
                all.into_iter().next().map(|(_, v)| v).unwrap_or(json!([]))
            } else {
                Value::Object(all)
            };
            serde_json::to_writer_pretty(&mut out, &value).map_err(|e| e.to_string())?;
        }
        "sql" => {
            writeln!(out, "-- SquidWings database export\nPRAGMA foreign_keys = OFF;\nBEGIN TRANSACTION;")
                .map_err(w)?;
            for t in &tables {
                let sql: String =
                    conn.query_row("SELECT sql FROM sqlite_schema WHERE name = ?1", [t], |r| r.get(0)).map_err(err)?;
                writeln!(out, "\nDROP TABLE IF EXISTS {};\n{sql};", q(t)).map_err(w)?;
                let mut stmt = conn.prepare(&format!("SELECT * FROM {}", q(t))).map_err(err)?;
                let width = stmt.column_count();
                let mut found = stmt.query([]).map_err(err)?;
                while let Some(row) = found.next().map_err(err)? {
                    let line: Vec<String> =
                        (0..width).map(|i| row.get_ref(i).map(sql_value).unwrap_or_else(|_| "NULL".into())).collect();
                    writeln!(out, "INSERT INTO {} VALUES ({});", q(t), line.join(", ")).map_err(w)?;
                    rows += 1;
                }
            }
            let mut stmt = conn
                .prepare("SELECT sql FROM sqlite_schema WHERE type IN ('index','trigger','view') AND sql IS NOT NULL")
                .map_err(err)?;
            let extras: Vec<String> = stmt.query_map([], |r| r.get(0)).map_err(err)?.filter_map(Result::ok).collect();
            if table.is_none() {
                for extra in extras {
                    writeln!(out, "{extra};").map_err(w)?;
                }
            }
            writeln!(out, "COMMIT;\nPRAGMA foreign_keys = ON;").map_err(w)?;
        }
        other => return Err(format!("Format ekspor \"{other}\" tidak dikenal. Pilih csv, json, atau sql.")),
    }
    out.flush().map_err(w)?;
    Ok(json!({"rows": rows, "tables": tables.len(), "format": format}))
}

// ── import ───────────────────────────────────────────────────────────────────

/// RFC 4180 CSV, with the delimiter guessed from the first line (comma, semicolon as Excel writes it in Indonesia, or tab).
pub(crate) fn parse_csv(text: &str) -> Vec<Vec<String>> {
    let text = text.strip_prefix('\u{feff}').unwrap_or(text);
    let first = text.lines().next().unwrap_or_default();
    let delimiter = [',', ';', '\t'].into_iter().max_by_key(|d| first.matches(*d).count()).unwrap_or(',');
    let mut rows = Vec::new();
    let mut row = Vec::new();
    let mut field = String::new();
    let mut quoted = false;
    let mut chars = text.chars().peekable();
    while let Some(ch) = chars.next() {
        if quoted {
            if ch == '"' {
                if chars.peek() == Some(&'"') {
                    field.push('"');
                    chars.next();
                } else {
                    quoted = false;
                }
            } else {
                field.push(ch);
            }
        } else if ch == '"' && field.is_empty() {
            quoted = true;
        } else if ch == delimiter {
            row.push(std::mem::take(&mut field));
        } else if ch == '\n' || ch == '\r' {
            if ch == '\r' && chars.peek() == Some(&'\n') {
                chars.next();
            }
            row.push(std::mem::take(&mut field));
            if !(row.len() == 1 && row[0].is_empty()) {
                rows.push(std::mem::take(&mut row));
            }
            row.clear();
        } else {
            field.push(ch);
        }
    }
    if !field.is_empty() || !row.is_empty() {
        row.push(field);
        rows.push(row);
    }
    rows
}

/// The type a column of text values fits: INTEGER, REAL, or TEXT. Empty cells do not count.
fn infer(values: impl Iterator<Item = String>) -> &'static str {
    let mut kind = "INTEGER";
    let mut any = false;
    for v in values {
        let v = v.trim().to_string();
        if v.is_empty() {
            continue;
        }
        any = true;
        let leading_zero = v.len() > 1 && v.starts_with('0') && !v.starts_with("0.");
        if kind == "INTEGER" && (v.parse::<i64>().is_err() || leading_zero) {
            kind = "REAL";
        }
        if kind == "REAL" && (v.parse::<f64>().map_or(true, |f| !f.is_finite()) || leading_zero) {
            return "TEXT";
        }
    }
    if any { kind } else { "TEXT" }
}

fn typed(value: &str, kind: &str) -> rusqlite::types::Value {
    use rusqlite::types::Value as V;
    if value.is_empty() {
        return V::Null;
    }
    match kind {
        "INTEGER" => value.trim().parse().map(V::Integer).unwrap_or_else(|_| V::Text(value.into())),
        "REAL" => value.trim().parse().map(V::Real).unwrap_or_else(|_| V::Text(value.into())),
        _ => V::Text(value.into()),
    }
}

fn exists(conn: &Connection, table: &str) -> bool {
    conn.query_row("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?1", [table], |_| Ok(())).is_ok()
}

fn import(conn: &Connection, table: &str, format: &str, path: &Path) -> Answer {
    let size = std::fs::metadata(path).map_err(|e| format!("File impor tidak bisa dibaca: {e}"))?.len();
    if size > IMPORT_BYTES {
        return Err("File impor terlalu besar (paling besar 512 MB).".into());
    }
    let raw = std::fs::read(path).map_err(|e| e.to_string())?;
    let body = String::from_utf8_lossy(&raw);
    match format {
        "sql" => {
            let list = super::data::statements(&body);
            let tx = conn.unchecked_transaction().map_err(err)?;
            for (i, statement) in list.iter().enumerate() {
                let upper = statement.trim_start().to_ascii_uppercase();
                if upper.starts_with("BEGIN")
                    || upper.starts_with("COMMIT")
                    || upper.starts_with("END")
                    || upper.starts_with("PRAGMA FOREIGN_KEYS")
                {
                    continue;
                }
                tx.execute_batch(statement).map_err(|e| format!("Perintah ke-{} gagal: {}", i + 1, err(e)))?;
            }
            tx.commit().map_err(err)?;
            Ok(json!({"statements": list.len()}))
        }
        "csv" => {
            let table = ident(table, "tabel")?;
            let rows = parse_csv(&body);
            let (header, data) = rows.split_first().ok_or("File CSV kosong.")?;
            let header: Vec<String> =
                header
                    .iter()
                    .enumerate()
                    .map(|(i, h)| {
                        if h.trim().is_empty() { format!("kolom_{}", i + 1) } else { from_inert(h.trim()).to_string() }
                    })
                    .collect();
            fill(
                conn,
                &table,
                &header,
                data.iter().map(|r| r.iter().map(|c| Value::String(from_inert(c).to_string())).collect()).collect(),
            )
        }
        "json" => {
            let table = ident(table, "tabel")?;
            let value: Value = serde_json::from_str(&body).map_err(|e| format!("JSON tidak terbaca: {e}"))?;
            let list = value.as_array().ok_or("JSON harus berupa daftar objek: [{\"kolom\": nilai}, ...].")?;
            let mut header: Vec<String> = Vec::new();
            for item in list {
                for key in item.as_object().ok_or("Tiap isi daftar JSON harus objek.")?.keys() {
                    if !header.contains(key) {
                        header.push(key.clone());
                    }
                }
            }
            let data = list
                .iter()
                .map(|item| header.iter().map(|h| item.get(h).cloned().unwrap_or(Value::Null)).collect())
                .collect();
            fill(conn, &table, &header, data)
        }
        other => Err(format!("Format impor \"{other}\" tidak dikenal. Pilih csv, json, atau sql.")),
    }
}

/// Put rows in `table`, making it first (types read from the values) when it does not exist yet.
fn fill(conn: &Connection, table: &str, header: &[String], data: Vec<Vec<Value>>) -> Answer {
    for (i, h) in header.iter().enumerate() {
        ident(h, "kolom")?;
        if header[..i].iter().any(|x| x.eq_ignore_ascii_case(h)) {
            return Err(format!("Kolom \"{h}\" muncul dua kali di baris judul."));
        }
    }
    let created = !exists(conn, table);
    let mut kinds = vec!["TEXT"; header.len()];
    let tx = conn.unchecked_transaction().map_err(err)?;
    if created {
        for (i, kind) in kinds.iter_mut().enumerate() {
            *kind = infer(data.iter().map(|r| match r.get(i) {
                Some(Value::String(s)) => s.clone(),
                Some(Value::Null) | None => String::new(),
                Some(other) => other.to_string(),
            }));
        }
        let columns: Vec<Column> = header
            .iter()
            .zip(&kinds)
            .map(|(h, k)| Column {
                name: h.clone(),
                ty: (*k).to_string(),
                notnull: false,
                default: None,
                pk: 0,
                unique: false,
                autoinc: false,
                from: None,
            })
            .collect();
        tx.execute(&create_sql(table, &columns, &[], false)?, []).map_err(err)?;
    } else {
        let known: Vec<String> = {
            let mut stmt = tx.prepare(&format!("PRAGMA table_info({})", q(table))).map_err(err)?;
            stmt.query_map([], |r| r.get::<_, String>(1)).map_err(err)?.filter_map(Result::ok).collect()
        };
        if let Some(missing) = header.iter().find(|h| !known.contains(h)) {
            return Err(format!(
                "Kolom \"{missing}\" tidak ada di tabel {table}. Samakan judul kolomnya, atau impor ke tabel baru."
            ));
        }
    }
    let sql = format!(
        "INSERT INTO {} ({}) VALUES ({})",
        q(table),
        header.iter().map(|h| q(h)).collect::<Vec<_>>().join(", "),
        vec!["?"; header.len()].join(", ")
    );
    let mut stmt = tx.prepare(&sql).map_err(err)?;
    let mut count = 0usize;
    for (n, row) in data.iter().enumerate() {
        let args: Vec<rusqlite::types::Value> = (0..header.len())
            .map(|i| match row.get(i) {
                Some(Value::String(s)) => typed(s, kinds[i]),
                Some(other) => param(other),
                None => rusqlite::types::Value::Null,
            })
            .collect();
        stmt.execute(rusqlite::params_from_iter(args.iter()))
            .map_err(|e| format!("Baris data ke-{} gagal: {}", n + 1, err(e)))?;
        count += 1;
    }
    drop(stmt);
    tx.commit().map_err(err)?;
    Ok(json!({"table": table, "rows": count, "created": created, "columns": header, "types": kinds}))
}
