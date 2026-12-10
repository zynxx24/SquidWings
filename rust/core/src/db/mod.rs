//! The harness database: SQLite databases the owner and the agents make, kept in one folder, plus the harness's
//! own stores shown read-only. Everything the Database page and the `hdb_*` tools do goes through [`call`]: one JSON
//! request in, one JSON answer out, so the Python side stays a thin wrapper (brain/utils/harness_db.py).
//!
//! SQLite is compiled into this library (rusqlite, `bundled`), so no system SQLite is needed and every machine runs
//! the same version. A user database is `<root>/<name>.sqlite3`; where its tables sit on the Desain canvas is kept
//! next to it in `<name>.layout.json`, never inside the database.

mod data;
mod io;
mod schema;

use rusqlite::types::ValueRef;
use rusqlite::{Connection, OpenFlags};
use serde_json::{Map, Value, json};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::mpsc;
use std::time::{Duration, UNIX_EPOCH};

pub type Answer = Result<Value, String>;

/// Where the databases live, and the harness stores that may be read but never changed.
pub struct Ctx {
    pub root: PathBuf,
    pub system: Vec<SystemDb>,
}

pub struct SystemDb {
    pub name: String,
    pub path: PathBuf,
    pub note: String,
}

/// Run one request: `{"action": "...", "db": "...", ...}`.
pub fn call(ctx: &Ctx, req: &Value) -> Answer {
    let action = text(req, "action");
    match action.as_str() {
        "databases" => databases(ctx),
        "create_db" => create_db(ctx, &text(req, "name")),
        "drop_db" => drop_db(ctx, &text(req, "name")),
        "rename_db" => rename_db(ctx, &text(req, "name"), &text(req, "to")),
        "copy_db" => copy_db(ctx, &text(req, "name"), &text(req, "to")),
        "stats" => stats(ctx, &text(req, "db")),
        "check" => check(ctx, &text(req, "db")),
        "vacuum" => vacuum(ctx, &text(req, "db")),
        "layout_get" => layout_get(ctx, &text(req, "db")),
        "layout_set" => layout_set(ctx, &text(req, "db"), req.get("positions").unwrap_or(&Value::Null)),
        "tables" | "schema" | "relations" | "create_table" | "drop_table" | "rename_table" | "copy_table"
        | "empty_table" | "add_column" | "rename_column" | "drop_column" | "alter_table" | "create_index"
        | "drop_index" | "add_relation" | "drop_relation" => schema::call(ctx, &action, req),
        "rows" | "insert" | "update" | "delete" | "query" => data::call(ctx, &action, req),
        "export" | "import" => io::call(ctx, &action, req),
        "" => Err("Aksi database belum diisi.".into()),
        other => Err(format!("Aksi database tidak dikenal: {other}")),
    }
}

// ── names and paths ──────────────────────────────────────────────────────────

pub(crate) fn text(req: &Value, key: &str) -> String {
    match req.get(key) {
        Some(Value::String(s)) => s.trim().to_string(),
        Some(Value::Number(n)) => n.to_string(),
        _ => String::new(),
    }
}

/// A database name: letters, digits, `_` and `-`, starting with a letter or digit, at most 64.
pub(crate) fn db_name(name: &str) -> Result<String, String> {
    let ok = !name.is_empty()
        && name.len() <= 64
        && name.chars().next().is_some_and(|c| c.is_ascii_alphanumeric())
        && name.chars().all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-');
    if ok {
        Ok(name.to_string())
    } else {
        Err(format!("Nama database \"{name}\" tidak bisa dipakai. Pakai huruf, angka, _ atau -, paling banyak 64."))
    }
}

/// A table, column or index name as written by a person: any text without control characters, at most 64,
/// and not one of SQLite's own `sqlite_` names.
pub(crate) fn ident(name: &str, what: &str) -> Result<String, String> {
    let name = name.trim();
    if name.is_empty() {
        return Err(format!("Nama {what} belum diisi."));
    }
    if name.chars().count() > 64 || name.chars().any(char::is_control) {
        return Err(format!("Nama {what} \"{name}\" terlalu panjang atau berisi karakter kontrol."));
    }
    if name.to_ascii_lowercase().starts_with("sqlite_") {
        return Err(format!("Nama {what} tidak boleh diawali sqlite_ (dipakai SQLite sendiri)."));
    }
    Ok(name.to_string())
}

/// An identifier inside SQL, always quoted.
pub(crate) fn q(name: &str) -> String {
    format!("\"{}\"", name.replace('"', "\"\""))
}

fn user_path(ctx: &Ctx, name: &str) -> Result<PathBuf, String> {
    Ok(ctx.root.join(format!("{}.sqlite3", db_name(name)?)))
}

fn layout_path(ctx: &Ctx, name: &str) -> PathBuf {
    match ctx.system.iter().find(|s| s.name == name) {
        Some(_) => ctx.root.join(format!(".system-{name}.layout.json")),
        None => ctx.root.join(format!("{name}.layout.json")),
    }
}

pub(crate) fn is_system(ctx: &Ctx, name: &str) -> bool {
    ctx.system.iter().any(|s| s.name == name)
}

/// Open a database. A harness store opens read-only and refuses `write`.
pub(crate) fn open(ctx: &Ctx, name: &str, write: bool) -> Result<Connection, String> {
    if let Some(system) = ctx.system.iter().find(|s| s.name == name) {
        if write {
            return Err(format!(
                "\"{name}\" adalah database sistem harness: hanya bisa dibaca. Salin dulu ke database milikmu untuk mengubahnya."
            ));
        }
        if !system.path.exists() {
            return Err(format!("Database sistem \"{name}\" belum ada (fiturnya belum pernah dipakai)."));
        }
        let conn = Connection::open_with_flags(
            &system.path,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
        )
        .map_err(|e| format!("Database sistem \"{name}\" tidak bisa dibuka: {e}"))?;
        conn.busy_timeout(Duration::from_secs(3)).map_err(err)?;
        conn.execute_batch("PRAGMA query_only = ON").map_err(err)?;
        return Ok(conn);
    }
    let path = user_path(ctx, name)?;
    if !path.exists() {
        return Err(format!("Database \"{name}\" tidak ditemukan."));
    }
    let conn = Connection::open(&path).map_err(|e| format!("Database \"{name}\" tidak bisa dibuka: {e}"))?;
    conn.busy_timeout(Duration::from_secs(3)).map_err(err)?;
    conn.execute_batch("PRAGMA foreign_keys = ON").map_err(err)?;
    Ok(conn)
}

/// Typed SQL may not reach other files: ATTACH (and VACUUM INTO, which attaches its target) could read or write any
/// path the app can. The Operasi buttons copy and vacuum through their own connections.
pub(crate) fn sealed(conn: Connection) -> Connection {
    // SAFETY: the handle is this live connection's; sqlite3_limit only sets a per-connection number.
    unsafe { rusqlite::ffi::sqlite3_limit(conn.handle(), rusqlite::ffi::SQLITE_LIMIT_ATTACHED, 0) };
    conn
}

/// How long typed SQL may run: a statement that never ends (a recursive CTE with no LIMIT) would hold a CPU core
/// until the app is restarted. An imported file may be large, so it gets longer.
#[cfg(not(test))]
pub(crate) const QUERY_TIME: Duration = Duration::from_secs(30);
#[cfg(test)]
pub(crate) const QUERY_TIME: Duration = Duration::from_secs(2);
pub(crate) const IMPORT_TIME: Duration = Duration::from_secs(600);

/// Interrupts the connection's SQL once `limit` has passed. Dropping the returned sender stands the timer down.
#[must_use]
pub(crate) fn time_limit(conn: &Connection, limit: Duration) -> mpsc::Sender<()> {
    let handle = conn.get_interrupt_handle();
    let (done, wait) = mpsc::channel::<()>();
    std::thread::spawn(move || {
        if wait.recv_timeout(limit) == Err(mpsc::RecvTimeoutError::Timeout) {
            handle.interrupt();
        }
    });
    done
}

/// A SQLite error, in the words SQLite uses (they name the table or column at fault).
pub(crate) fn err(e: rusqlite::Error) -> String {
    match e {
        rusqlite::Error::SqliteFailure(code, Some(message)) => {
            let hint = match code.code {
                rusqlite::ErrorCode::ConstraintViolation => {
                    " (aturan kolom dilanggar: cek NOT NULL, UNIQUE, atau relasi)"
                }
                rusqlite::ErrorCode::DatabaseBusy | rusqlite::ErrorCode::DatabaseLocked => {
                    " (database sedang dipakai, coba lagi)"
                }
                rusqlite::ErrorCode::ReadOnly => " (database ini hanya bisa dibaca)",
                rusqlite::ErrorCode::OperationInterrupted => {
                    " (dihentikan karena terlalu lama: tambahkan LIMIT atau persempit WHERE)"
                }
                _ if message.starts_with("too many attached") => {
                    " (ATTACH dan VACUUM tidak bisa dari SQL di sini; pakai tombol Salin atau Kecilkan file di Operasi)"
                }
                _ => "",
            };
            format!("{message}{hint}")
        }
        other => other.to_string(),
    }
}

// ── values ───────────────────────────────────────────────────────────────────

const CELL_CHARS: usize = 100_000;

/// A cell as JSON. Text longer than 100k characters is cut; a blob is described, not sent.
pub(crate) fn cell(value: ValueRef<'_>) -> Value {
    match value {
        ValueRef::Null => Value::Null,
        ValueRef::Integer(i) => json!(i),
        ValueRef::Real(f) => serde_json::Number::from_f64(f).map(Value::Number).unwrap_or_else(|| json!(f.to_string())),
        ValueRef::Text(t) => {
            let s = String::from_utf8_lossy(t);
            if s.chars().count() > CELL_CHARS {
                json!(format!("{}…", s.chars().take(CELL_CHARS).collect::<String>()))
            } else {
                json!(s)
            }
        }
        ValueRef::Blob(b) => {
            json!({"$blob": b.len(), "hex": b.iter().take(32).map(|x| format!("{x:02x}")).collect::<String>()})
        }
    }
}

/// A JSON value as a SQL parameter: true/false become 1/0, lists and objects their JSON text.
pub(crate) fn param(value: &Value) -> rusqlite::types::Value {
    use rusqlite::types::Value as V;
    match value {
        Value::Null => V::Null,
        Value::Bool(b) => V::Integer(i64::from(*b)),
        Value::Number(n) => n.as_i64().map(V::Integer).unwrap_or_else(|| V::Real(n.as_f64().unwrap_or(0.0))),
        Value::String(s) => V::Text(s.clone()),
        other => V::Text(other.to_string()),
    }
}

// ── databases ────────────────────────────────────────────────────────────────

fn modified(path: &Path) -> f64 {
    fs::metadata(path)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map_or(0.0, |d| d.as_secs_f64())
}

fn size(path: &Path) -> u64 {
    ["", "-wal"].iter().map(|suffix| fs::metadata(format!("{}{suffix}", path.display())).map_or(0, |m| m.len())).sum()
}

fn table_count(conn: &Connection) -> i64 {
    conn.query_row(
        "SELECT count(*) FROM sqlite_schema WHERE type IN ('table','view') AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'",
        [],
        |r| r.get(0),
    )
    .unwrap_or(0)
}

fn databases(ctx: &Ctx) -> Answer {
    fs::create_dir_all(&ctx.root).map_err(|e| format!("Folder database tidak bisa dibuat: {e}"))?;
    let mut mine = Vec::new();
    let mut entries: Vec<PathBuf> =
        fs::read_dir(&ctx.root).map_err(|e| e.to_string())?.filter_map(|e| e.ok().map(|e| e.path())).collect();
    entries.sort();
    for path in entries {
        let Some(name) = path.file_name().and_then(|n| n.to_str()).and_then(|n| n.strip_suffix(".sqlite3")) else {
            continue;
        };
        if db_name(name).is_err() {
            continue;
        }
        let tables = open(ctx, name, false).map(|c| table_count(&c)).unwrap_or(0);
        mine.push(
            json!({"name": name, "size": size(&path), "tables": tables, "modified": modified(&path), "system": false}),
        );
    }
    let system: Vec<Value> = ctx
        .system
        .iter()
        .map(|s| {
            let tables = if s.path.exists() { open(ctx, &s.name, false).map(|c| table_count(&c)).unwrap_or(0) } else { 0 };
            json!({"name": s.name, "size": size(&s.path), "tables": tables, "modified": modified(&s.path), "system": true,
                   "note": s.note, "exists": s.path.exists()})
        })
        .collect();
    Ok(json!({"databases": mine, "system": system}))
}

fn create_db(ctx: &Ctx, name: &str) -> Answer {
    let path = user_path(ctx, name)?;
    if is_system(ctx, name) {
        return Err(format!("\"{name}\" sudah dipakai database sistem. Pilih nama lain."));
    }
    if path.exists() {
        return Err(format!("Database \"{name}\" sudah ada."));
    }
    fs::create_dir_all(&ctx.root).map_err(|e| e.to_string())?;
    let conn = Connection::open(&path).map_err(err)?;
    // An empty SQLite file is 0 bytes until something is written; this makes it a real database at once.
    conn.execute_batch("PRAGMA user_version = 1").map_err(err)?;
    Ok(json!({"name": name, "created": true}))
}

fn remove_files(path: &Path) {
    for suffix in ["", "-wal", "-shm", "-journal"] {
        let _ = fs::remove_file(format!("{}{suffix}", path.display()));
    }
}

fn drop_db(ctx: &Ctx, name: &str) -> Answer {
    if is_system(ctx, name) {
        return Err("Database sistem tidak bisa dihapus dari sini.".into());
    }
    let path = user_path(ctx, name)?;
    if !path.exists() {
        return Err(format!("Database \"{name}\" tidak ditemukan."));
    }
    remove_files(&path);
    let _ = fs::remove_file(layout_path(ctx, name));
    Ok(json!({"name": name, "dropped": true}))
}

fn rename_db(ctx: &Ctx, name: &str, to: &str) -> Answer {
    if is_system(ctx, name) || is_system(ctx, to) {
        return Err("Database sistem tidak bisa diganti namanya.".into());
    }
    let (from, target) = (user_path(ctx, name)?, user_path(ctx, to)?);
    if !from.exists() {
        return Err(format!("Database \"{name}\" tidak ditemukan."));
    }
    if target.exists() {
        return Err(format!("Database \"{to}\" sudah ada."));
    }
    // Fold a write-ahead log back in first, so the rename moves one complete file.
    open(ctx, name, true)?.execute_batch("PRAGMA wal_checkpoint(TRUNCATE)").map_err(err)?;
    fs::rename(&from, &target).map_err(|e| e.to_string())?;
    remove_files(&from);
    let _ = fs::rename(layout_path(ctx, name), layout_path(ctx, to));
    Ok(json!({"name": to, "renamed_from": name}))
}

/// A copy made by SQLite itself (VACUUM INTO), consistent even while the source is in use. A harness store can be
/// copied into the owner's databases this way and then changed there.
fn copy_db(ctx: &Ctx, name: &str, to: &str) -> Answer {
    let target = user_path(ctx, to)?;
    if target.exists() || is_system(ctx, to) {
        return Err(format!("Database \"{to}\" sudah ada."));
    }
    // A harness store opens read-only without query_only, which would also stop VACUUM INTO writing the copy.
    let conn = match ctx.system.iter().find(|s| s.name == name) {
        Some(system) if system.path.exists() => Connection::open_with_flags(
            &system.path,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
        )
        .map_err(err)?,
        _ => open(ctx, name, false)?,
    };
    fs::create_dir_all(&ctx.root).map_err(|e| format!("Folder database tidak bisa dibuat: {e}"))?;
    let into = target.to_string_lossy().to_string();
    conn.execute("VACUUM INTO ?1", [into]).map_err(err)?;
    if let Ok(layout) = fs::read(layout_path(ctx, name)) {
        let _ = fs::write(layout_path(ctx, to), layout);
    }
    Ok(json!({"name": to, "copied_from": name}))
}

fn stats(ctx: &Ctx, name: &str) -> Answer {
    let conn = open(ctx, name, false)?;
    let page_size = conn.query_row("PRAGMA page_size", [], |r| r.get::<_, i64>(0)).unwrap_or(0);
    let pages = conn.query_row("PRAGMA page_count", [], |r| r.get::<_, i64>(0)).unwrap_or(0);
    let free = conn.query_row("PRAGMA freelist_count", [], |r| r.get::<_, i64>(0)).unwrap_or(0);
    let version: String = conn.query_row("SELECT sqlite_version()", [], |r| r.get(0)).unwrap_or_default();
    Ok(json!({"db": name, "page_size": page_size, "pages": pages, "free_pages": free, "bytes": page_size * pages,
              "tables": table_count(&conn), "sqlite": version, "system": is_system(ctx, name)}))
}

fn check(ctx: &Ctx, name: &str) -> Answer {
    let conn = open(ctx, name, false)?;
    let mut stmt = conn.prepare("PRAGMA integrity_check(50)").map_err(err)?;
    let integrity: Vec<String> = stmt.query_map([], |r| r.get(0)).map_err(err)?.filter_map(Result::ok).collect();
    let mut stmt = conn.prepare("PRAGMA foreign_key_check").map_err(err)?;
    let broken: Vec<Value> = stmt
        .query_map([], |r| Ok(json!({"table": r.get::<_, String>(0)?, "rowid": r.get::<_, Option<i64>>(1)?, "parent": r.get::<_, String>(2)?})))
        .map_err(err)?
        .filter_map(Result::ok)
        .take(200)
        .collect();
    let ok = integrity == ["ok"] && broken.is_empty();
    Ok(json!({"ok": ok, "integrity": integrity, "foreign_keys": broken}))
}

fn vacuum(ctx: &Ctx, name: &str) -> Answer {
    let before = size(&user_path(ctx, name)?);
    open(ctx, name, true)?.execute_batch("VACUUM").map_err(err)?;
    let after = size(&user_path(ctx, name)?);
    Ok(json!({"before": before, "after": after}))
}

fn layout_get(ctx: &Ctx, name: &str) -> Answer {
    if !is_system(ctx, name) {
        db_name(name)?;
    }
    let raw = fs::read_to_string(layout_path(ctx, name)).unwrap_or_default();
    Ok(serde_json::from_str::<Value>(&raw).ok().filter(Value::is_object).unwrap_or_else(|| json!({})))
}

/// Where each table's card sits on the Desain canvas: `{"table": [x, y]}`. Only finite numbers are kept.
fn layout_set(ctx: &Ctx, name: &str, positions: &Value) -> Answer {
    if !is_system(ctx, name) {
        db_name(name)?;
        if !user_path(ctx, name)?.exists() {
            return Err(format!("Database \"{name}\" tidak ditemukan."));
        }
    }
    let mut kept = Map::new();
    if let Some(items) = positions.as_object() {
        for (table, at) in items.iter().take(2000) {
            let xy: Vec<f64> = at.as_array().map(|a| a.iter().filter_map(Value::as_f64).collect()).unwrap_or_default();
            if xy.len() == 2 && xy.iter().all(|v| v.is_finite() && v.abs() < 1e6) {
                kept.insert(table.chars().take(64).collect(), json!([xy[0].round(), xy[1].round()]));
            }
        }
    }
    fs::create_dir_all(&ctx.root).map_err(|e| e.to_string())?;
    let value = Value::Object(kept);
    fs::write(layout_path(ctx, name), value.to_string()).map_err(|e| e.to_string())?;
    Ok(value)
}

#[cfg(test)]
mod tests;
