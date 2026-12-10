//! Rows and SQL: a page of a table (sorted, searched, filtered), adding, changing and deleting rows, and running
//! SQL typed by a person, one statement after another.

use super::{Answer, Ctx, cell, err, ident, open, param, q, text};
use rusqlite::{Connection, ToSql};
use serde_json::{Map, Value, json};
use std::ffi::CString;
use std::time::Instant;

const PAGE_MAX: i64 = 500;
const QUERY_ROWS: usize = 1000;
const STATEMENTS_SHOWN: usize = 20;

pub(super) fn call(ctx: &Ctx, action: &str, req: &Value) -> Answer {
    let db = text(req, "db");
    match action {
        "rows" => rows(&open(ctx, &db, false)?, &ident(&text(req, "table"), "tabel")?, req),
        "query" => {
            let conn = super::sealed(open(ctx, &db, !super::is_system(ctx, &db))?);
            let _running = super::time_limit(&conn, super::QUERY_TIME);
            let limit = req.get("limit").and_then(Value::as_u64).map_or(QUERY_ROWS, |n| (n as usize).clamp(1, 10_000));
            query(&conn, &text(req, "sql"), limit)
        }
        _ => {
            let conn = open(ctx, &db, true)?;
            let table = ident(&text(req, "table"), "tabel")?;
            match action {
                "insert" => insert(&conn, &table, req),
                "update" => update(&conn, &table, req),
                "delete" => delete(&conn, &table, req),
                _ => Err(format!("Aksi data tidak dikenal: {action}")),
            }
        }
    }
}

/// A SQL string literal.
pub(crate) fn lit(value: &str) -> String {
    format!("'{}'", value.replace('\'', "''"))
}

fn has_rowid(conn: &Connection, table: &str) -> bool {
    conn.prepare(&format!("SELECT rowid FROM {} LIMIT 0", q(table))).is_ok()
}

fn column_names(conn: &Connection, table: &str) -> Result<Vec<(String, String, i64)>, String> {
    let mut stmt = conn.prepare(&format!("PRAGMA table_info({})", q(table))).map_err(err)?;
    let cols: Vec<(String, String, i64)> = stmt
        .query_map([], |r| Ok((r.get(1)?, r.get::<_, Option<String>>(2)?.unwrap_or_default(), r.get(5)?)))
        .map_err(err)?
        .filter_map(Result::ok)
        .collect();
    if cols.is_empty() {
        return Err(format!("Tabel \"{table}\" tidak ditemukan."));
    }
    Ok(cols)
}

/// One condition of the filter bar: `{column, op, value}`.
fn condition(column: &str, op: &str, value: &Value, args: &mut Vec<rusqlite::types::Value>) -> Result<String, String> {
    let col = q(column);
    let mut bind = |v: &Value| {
        args.push(param(v));
        "?".to_string()
    };
    Ok(match op {
        "=" | "!=" | ">" | "<" | ">=" | "<=" => format!("{col} {op} {}", bind(value)),
        "contains" => format!("CAST({col} AS TEXT) LIKE '%' || {} || '%'", bind(value)),
        "starts" => format!("CAST({col} AS TEXT) LIKE {} || '%'", bind(value)),
        "ends" => format!("CAST({col} AS TEXT) LIKE '%' || {}", bind(value)),
        "empty" => format!("({col} IS NULL OR {col} = '')"),
        "not_empty" => format!("({col} IS NOT NULL AND {col} != '')"),
        "null" => format!("{col} IS NULL"),
        "not_null" => format!("{col} IS NOT NULL"),
        other => return Err(format!("Operator filter \"{other}\" tidak dikenal.")),
    })
}

fn rows(conn: &Connection, table: &str, req: &Value) -> Answer {
    let cols = column_names(conn, table)?;
    let names: Vec<&str> = cols.iter().map(|c| c.0.as_str()).collect();
    let rowid = has_rowid(conn, table);
    let mut wheres = Vec::new();
    let mut args: Vec<rusqlite::types::Value> = Vec::new();
    let search = text(req, "search");
    if !search.is_empty() {
        let parts: Vec<String> = names.iter().map(|n| format!("CAST({} AS TEXT) LIKE ?", q(n))).collect();
        for _ in &names {
            args.push(rusqlite::types::Value::Text(format!("%{search}%")));
        }
        wheres.push(format!("({})", parts.join(" OR ")));
    }
    for f in req.get("filters").and_then(Value::as_array).into_iter().flatten().take(20) {
        let column = text(f, "column");
        if !names.contains(&column.as_str()) {
            return Err(format!("Kolom \"{column}\" tidak ada di tabel ini."));
        }
        wheres.push(condition(&column, &text(f, "op"), f.get("value").unwrap_or(&Value::Null), &mut args)?);
    }
    let filter = if wheres.is_empty() { String::new() } else { format!(" WHERE {}", wheres.join(" AND ")) };
    let sort = text(req, "sort");
    let order = if sort.is_empty() {
        if rowid { " ORDER BY rowid".to_string() } else { String::new() }
    } else if names.contains(&sort.as_str()) {
        format!(
            " ORDER BY {}{}",
            q(&sort),
            if req.get("desc").and_then(Value::as_bool).unwrap_or(false) { " DESC" } else { "" }
        )
    } else {
        return Err(format!("Kolom \"{sort}\" tidak ada untuk diurutkan."));
    };
    let limit = req.get("limit").and_then(Value::as_i64).unwrap_or(50).clamp(1, PAGE_MAX);
    let offset = req.get("offset").and_then(Value::as_i64).unwrap_or(0).max(0);
    let refs: Vec<&dyn ToSql> = args.iter().map(|a| a as &dyn ToSql).collect();
    let total: i64 = conn
        .query_row(&format!("SELECT count(*) FROM {}{filter}", q(table)), refs.as_slice(), |r| r.get(0))
        .map_err(err)?;
    let select = format!(
        "SELECT {}{} FROM {}{filter}{order} LIMIT {limit} OFFSET {offset}",
        if rowid { "rowid, " } else { "" },
        names.iter().map(|n| q(n)).collect::<Vec<_>>().join(", "),
        q(table)
    );
    let mut stmt = conn.prepare(&select).map_err(err)?;
    let width = names.len() + usize::from(rowid);
    let mut found = stmt.query(refs.as_slice()).map_err(err)?;
    let (mut values, mut ids) = (Vec::new(), Vec::new());
    while let Some(row) = found.next().map_err(err)? {
        let start = usize::from(rowid);
        if rowid {
            ids.push(row.get::<_, i64>(0).map_err(err)?);
        }
        values.push((start..width).map(|i| row.get_ref(i).map(cell).unwrap_or(Value::Null)).collect::<Vec<_>>());
    }
    let pk: Vec<&str> = cols.iter().filter(|c| c.2 > 0).map(|c| c.0.as_str()).collect();
    Ok(
        json!({"columns": names, "types": cols.iter().map(|c| c.1.clone()).collect::<Vec<_>>(), "pk": pk, "rowid": rowid,
              "rowids": ids, "rows": values, "total": total, "offset": offset, "limit": limit}),
    )
}

fn values_of(req: &Value) -> Result<&Map<String, Value>, String> {
    req.get("values").and_then(Value::as_object).ok_or_else(|| "Isi baris belum diisi.".to_string())
}

fn insert(conn: &Connection, table: &str, req: &Value) -> Answer {
    let known: Vec<String> = column_names(conn, table)?.into_iter().map(|c| c.0).collect();
    let mut many: Vec<&Map<String, Value>> = Vec::new();
    match req.get("rows").and_then(Value::as_array) {
        Some(list) => {
            for item in list.iter().take(10_000) {
                many.push(item.as_object().ok_or("Tiap baris harus berupa objek {kolom: nilai}.")?);
            }
        }
        None => many.push(values_of(req)?),
    }
    let tx = conn.unchecked_transaction().map_err(err)?;
    let mut last = 0;
    for values in &many {
        let cols: Vec<&String> = values.keys().collect();
        for c in &cols {
            if !known.contains(c) {
                return Err(format!("Kolom \"{c}\" tidak ada di tabel {table}."));
            }
        }
        let sql = if cols.is_empty() {
            format!("INSERT INTO {} DEFAULT VALUES", q(table))
        } else {
            format!(
                "INSERT INTO {} ({}) VALUES ({})",
                q(table),
                cols.iter().map(|c| q(c)).collect::<Vec<_>>().join(", "),
                vec!["?"; cols.len()].join(", ")
            )
        };
        let args: Vec<rusqlite::types::Value> = cols.iter().map(|c| param(&values[c.as_str()])).collect();
        tx.execute(&sql, rusqlite::params_from_iter(args.iter())).map_err(err)?;
        last = tx.last_insert_rowid();
    }
    tx.commit().map_err(err)?;
    Ok(json!({"inserted": many.len(), "rowid": last}))
}

/// Which row a change is for: `rowid`, or `key` ({primary key column: value}) for a table without rowids.
fn target(
    conn: &Connection,
    table: &str,
    req: &Value,
    args: &mut Vec<rusqlite::types::Value>,
) -> Result<String, String> {
    if let Some(id) = req.get("rowid").and_then(Value::as_i64) {
        args.push(rusqlite::types::Value::Integer(id));
        return Ok("rowid = ?".into());
    }
    let key = req.get("key").and_then(Value::as_object).ok_or("Baris mana yang diubah? Kirim rowid atau key.")?;
    let pk: Vec<String> = column_names(conn, table)?.into_iter().filter(|c| c.2 > 0).map(|c| c.0).collect();
    if pk.is_empty() || pk.iter().any(|c| !key.contains_key(c)) {
        return Err("Kunci baris tidak lengkap.".into());
    }
    let mut parts = Vec::new();
    for c in &pk {
        parts.push(format!("{} IS ?", q(c)));
        args.push(param(&key[c.as_str()]));
    }
    Ok(parts.join(" AND "))
}

fn update(conn: &Connection, table: &str, req: &Value) -> Answer {
    let values = values_of(req)?;
    let known: Vec<String> = column_names(conn, table)?.into_iter().map(|c| c.0).collect();
    let mut args = Vec::new();
    let mut sets = Vec::new();
    for (c, v) in values {
        if !known.contains(c) {
            return Err(format!("Kolom \"{c}\" tidak ada di tabel {table}."));
        }
        sets.push(format!("{} = ?", q(c)));
        args.push(param(v));
    }
    if sets.is_empty() {
        return Err("Tidak ada yang diubah.".into());
    }
    let wh = target(conn, table, req, &mut args)?;
    let changed = conn
        .execute(
            &format!("UPDATE {} SET {} WHERE {wh}", q(table), sets.join(", ")),
            rusqlite::params_from_iter(args.iter()),
        )
        .map_err(err)?;
    if changed == 0 {
        return Err("Baris itu sudah tidak ada. Muat ulang tabelnya.".into());
    }
    Ok(json!({"updated": changed}))
}

fn delete(conn: &Connection, table: &str, req: &Value) -> Answer {
    let tx = conn.unchecked_transaction().map_err(err)?;
    let mut gone = 0;
    if let Some(ids) = req.get("rowids").and_then(Value::as_array) {
        for id in ids.iter().filter_map(Value::as_i64).take(10_000) {
            gone += tx.execute(&format!("DELETE FROM {} WHERE rowid = ?1", q(table)), [id]).map_err(err)?;
        }
    } else {
        let mut args = Vec::new();
        let wh = target(&tx, table, req, &mut args)?;
        gone += tx
            .execute(&format!("DELETE FROM {} WHERE {wh}", q(table)), rusqlite::params_from_iter(args.iter()))
            .map_err(err)?;
    }
    tx.commit().map_err(err)?;
    Ok(json!({"deleted": gone}))
}

/// SQL text cut into whole statements, using SQLite's own sqlite3_complete (it knows strings, comments and
/// CREATE TRIGGER ... END).
pub(crate) fn statements(sql: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut current = String::new();
    for ch in sql.chars() {
        current.push(ch);
        if ch == ';' && complete(&current) {
            let stmt = current.trim().to_string();
            if !stmt.trim_end_matches(';').trim().is_empty() && !only_comments(&stmt) {
                out.push(stmt);
            }
            current.clear();
        }
    }
    let rest = current.trim();
    if !rest.is_empty() && !only_comments(rest) {
        out.push(rest.to_string());
    }
    out
}

fn complete(sql: &str) -> bool {
    let Ok(text) = CString::new(sql) else { return false };
    // SAFETY: sqlite3_complete only reads the NUL-terminated string it is given.
    unsafe { rusqlite::ffi::sqlite3_complete(text.as_ptr()) != 0 }
}

fn only_comments(sql: &str) -> bool {
    let mut rest = sql.trim();
    loop {
        if let Some(after) = rest.strip_prefix("--") {
            rest = after.split_once('\n').map_or("", |(_, r)| r).trim();
        } else if let Some(after) = rest.strip_prefix("/*") {
            rest = after.split_once("*/").map_or("", |(_, r)| r).trim();
        } else {
            return rest.trim_matches(';').trim().is_empty();
        }
    }
}

fn query(conn: &Connection, sql: &str, limit: usize) -> Answer {
    let list = statements(sql);
    if list.is_empty() {
        return Err("Tulis perintah SQL dulu.".into());
    }
    if list.len() > 500 {
        return Err("Terlalu banyak perintah sekaligus (paling banyak 500). Pakai Impor untuk file .sql besar.".into());
    }
    let started = Instant::now();
    let mut results = Vec::new();
    let mut failed = Value::Null;
    for (i, statement) in list.iter().enumerate() {
        match run_one(conn, statement, limit) {
            Ok(result) => results.push(result),
            // The statements before it already ran (each commits by itself): show them with the error.
            Err(e) if i > 0 => {
                failed = json!({"at": i + 1, "sql": statement, "error": format!("Perintah ke-{}: {e}", i + 1)});
                break;
            }
            Err(e) => return Err(format!("Perintah ke-1: {e}")),
        }
    }
    let skipped = results.len().saturating_sub(STATEMENTS_SHOWN);
    let shown: Vec<Value> = results.into_iter().skip(skipped).collect();
    Ok(
        json!({"results": shown, "statements": list.len(), "hidden": skipped, "failed": failed, "ms": started.elapsed().as_secs_f64() * 1000.0}),
    )
}

/// One statement: its rows (at most `limit`), or how many rows it changed.
fn run_one(conn: &Connection, statement: &str, limit: usize) -> Answer {
    let began = Instant::now();
    let mut stmt = conn.prepare(statement).map_err(err)?;
    let columns: Vec<String> = stmt.column_names().map(|c| c.to_string()).collect();
    if columns.is_empty() {
        let changed = stmt.raw_execute().map_err(err)?;
        return Ok(json!({"sql": statement, "changes": changed, "ms": began.elapsed().as_secs_f64() * 1000.0}));
    }
    let mut found = stmt.raw_query();
    let mut rows = Vec::new();
    let mut more = false;
    while let Some(row) = found.next().map_err(err)? {
        if rows.len() == limit {
            more = true;
            break;
        }
        rows.push((0..columns.len()).map(|c| row.get_ref(c).map(cell).unwrap_or(Value::Null)).collect::<Vec<_>>());
    }
    Ok(
        json!({"sql": statement, "columns": columns, "rows": rows, "truncated": more, "ms": began.elapsed().as_secs_f64() * 1000.0}),
    )
}
