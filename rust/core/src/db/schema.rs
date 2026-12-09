//! Tables, columns, indexes and relations. What SQLite cannot change in place (a column's type, the order of the
//! columns, a primary key, a relation) is done by rebuilding the table the way SQLite's own documentation describes:
//! foreign keys off, a new table, the rows copied, the old one dropped, the new one renamed, the indexes and triggers
//! made again, the relations checked, all in one transaction.

use super::{Answer, Ctx, err, ident, open, q, text};
use regex::Regex;
use rusqlite::Connection;
use serde_json::{Value, json};
use std::sync::LazyLock;

pub(super) fn call(ctx: &Ctx, action: &str, req: &Value) -> Answer {
    let db = text(req, "db");
    match action {
        "tables" => tables(&open(ctx, &db, false)?),
        "relations" => relations(&open(ctx, &db, false)?),
        "schema" => schema(&open(ctx, &db, false)?, &ident(&text(req, "table"), "tabel")?),
        _ => {
            let conn = open(ctx, &db, true)?;
            let table = ident(&text(req, "table"), "tabel")?;
            match action {
                "create_table" => create_table(&conn, &table, req),
                "drop_table" => {
                    run(&conn, &format!("DROP {} {}", kind_word(&conn, &table)?, q(&table)), json!({"dropped": table}))
                }
                "rename_table" => {
                    let to = ident(&text(req, "to"), "tabel")?;
                    run(&conn, &format!("ALTER TABLE {} RENAME TO {}", q(&table), q(&to)), json!({"table": to}))
                }
                "copy_table" => copy_table(
                    &conn,
                    &table,
                    &ident(&text(req, "to"), "tabel")?,
                    req.get("data").and_then(Value::as_bool).unwrap_or(true),
                ),
                "empty_table" => {
                    let gone = conn.execute(&format!("DELETE FROM {}", q(&table)), []).map_err(err)?;
                    Ok(json!({"deleted": gone}))
                }
                "add_column" => add_column(&conn, &table, req),
                "rename_column" => {
                    let (column, to) = (ident(&text(req, "column"), "kolom")?, ident(&text(req, "to"), "kolom")?);
                    run(
                        &conn,
                        &format!("ALTER TABLE {} RENAME COLUMN {} TO {}", q(&table), q(&column), q(&to)),
                        json!({"column": to}),
                    )
                }
                "drop_column" => drop_column(&conn, &table, &ident(&text(req, "column"), "kolom")?),
                "alter_table" => alter_table(&conn, &table, req),
                "create_index" => create_index(&conn, &table, req),
                "drop_index" => run(
                    &conn,
                    &format!("DROP INDEX {}", q(&ident(&text(req, "index"), "indeks")?)),
                    json!({"dropped": text(req, "index")}),
                ),
                "add_relation" => add_relation(&conn, &table, req),
                "drop_relation" => drop_relation(&conn, &table, &ident(&text(req, "column"), "kolom")?),
                _ => Err(format!("Aksi tabel tidak dikenal: {action}")),
            }
        }
    }
}

fn run(conn: &Connection, sql: &str, answer: Value) -> Answer {
    conn.execute(sql, []).map_err(err)?;
    Ok(answer)
}

fn kind_word(conn: &Connection, table: &str) -> Result<&'static str, String> {
    match kind(conn, table)?.as_str() {
        "view" => Ok("VIEW"),
        _ => Ok("TABLE"),
    }
}

fn kind(conn: &Connection, table: &str) -> Result<String, String> {
    conn.query_row("SELECT type FROM sqlite_schema WHERE name = ?1 AND type IN ('table','view')", [table], |r| r.get(0))
        .map_err(|_| format!("Tabel \"{table}\" tidak ditemukan."))
}

// ── reading the structure ────────────────────────────────────────────────────

#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Column {
    pub name: String,
    pub ty: String,
    pub notnull: bool,
    /// The DEFAULT as SQL, exactly as SQLite keeps it (`'abc'`, `0`, `CURRENT_TIMESTAMP`).
    pub default: Option<String>,
    /// 1-based place in the primary key, 0 when not in it.
    pub pk: i64,
    pub unique: bool,
    pub autoinc: bool,
    /// The old column the rows come from when the table is rebuilt; None for a new, empty column.
    pub from: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Relation {
    pub columns: Vec<String>,
    pub table: String,
    pub to: Vec<String>,
    pub on_delete: String,
    pub on_update: String,
}

pub(crate) struct TableDef {
    pub columns: Vec<Column>,
    pub relations: Vec<Relation>,
    pub without_rowid: bool,
    pub sql: String,
}

pub(crate) fn table_def(conn: &Connection, table: &str) -> Result<TableDef, String> {
    let sql: String = conn
        .query_row(
            "SELECT coalesce(sql, '') FROM sqlite_schema WHERE type IN ('table','view') AND name = ?1",
            [table],
            |r| r.get(0),
        )
        .map_err(|_| format!("Tabel \"{table}\" tidak ditemukan."))?;
    let upper = sql.to_ascii_uppercase();
    let mut unique_cols = Vec::new();
    {
        let mut stmt = conn.prepare(&format!("PRAGMA index_list({})", q(table))).map_err(err)?;
        let indexes: Vec<(String, String)> = stmt
            .query_map([], |r| Ok((r.get::<_, String>(1)?, r.get::<_, String>(3)?)))
            .map_err(err)?
            .filter_map(Result::ok)
            .collect();
        for (index, origin) in indexes {
            if origin != "u" {
                continue;
            }
            let cols = index_columns(conn, &index)?;
            if cols.len() == 1 {
                unique_cols.push(cols[0].clone());
            }
        }
    }
    let mut stmt = conn.prepare(&format!("PRAGMA table_info({})", q(table))).map_err(err)?;
    let mut columns: Vec<Column> = stmt
        .query_map([], |r| {
            Ok(Column {
                name: r.get(1)?,
                ty: r.get::<_, Option<String>>(2)?.unwrap_or_default(),
                notnull: r.get::<_, i64>(3)? != 0,
                default: r.get(4)?,
                pk: r.get(5)?,
                unique: false,
                autoinc: false,
                from: None,
            })
        })
        .map_err(err)?
        .filter_map(Result::ok)
        .collect();
    let pk_count = columns.iter().filter(|c| c.pk > 0).count();
    for column in &mut columns {
        column.unique = unique_cols.contains(&column.name);
        column.autoinc = pk_count == 1 && column.pk > 0 && upper.contains("AUTOINCREMENT");
        column.from = Some(column.name.clone());
    }
    let mut stmt = conn.prepare(&format!("PRAGMA foreign_key_list({})", q(table))).map_err(err)?;
    let raw: Vec<(i64, String, String, Option<String>, String, String)> = stmt
        .query_map([], |r| Ok((r.get(0)?, r.get(2)?, r.get(3)?, r.get(4)?, r.get(5)?, r.get(6)?)))
        .map_err(err)?
        .filter_map(Result::ok)
        .collect();
    let mut relations: Vec<(i64, Relation)> = Vec::new();
    for (id, parent, from, to, on_update, on_delete) in raw {
        let to = to.unwrap_or_default();
        match relations.iter_mut().find(|(i, _)| *i == id) {
            Some((_, rel)) => {
                rel.columns.push(from);
                rel.to.push(to);
            }
            None => relations
                .push((id, Relation { columns: vec![from], table: parent, to: vec![to], on_delete, on_update })),
        }
    }
    let without_rowid = upper.trim_end().trim_end_matches(';').trim_end().ends_with("WITHOUT ROWID");
    Ok(TableDef { columns, relations: relations.into_iter().map(|(_, r)| r).collect(), without_rowid, sql })
}

fn index_columns(conn: &Connection, index: &str) -> Result<Vec<String>, String> {
    let mut stmt = conn.prepare(&format!("PRAGMA index_info({})", q(index))).map_err(err)?;
    let cols = stmt
        .query_map([], |r| r.get::<_, Option<String>>(2))
        .map_err(err)?
        .filter_map(Result::ok)
        .map(Option::unwrap_or_default)
        .collect();
    Ok(cols)
}

fn count(conn: &Connection, table: &str) -> i64 {
    conn.query_row(&format!("SELECT count(*) FROM {}", q(table)), [], |r| r.get(0)).unwrap_or(-1)
}

fn tables(conn: &Connection) -> Answer {
    let mut stmt = conn
        .prepare("SELECT name, type FROM sqlite_schema WHERE type IN ('table','view') AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY type DESC, name COLLATE NOCASE")
        .map_err(err)?;
    let found: Vec<(String, String)> =
        stmt.query_map([], |r| Ok((r.get(0)?, r.get(1)?))).map_err(err)?.filter_map(Result::ok).collect();
    let items: Vec<Value> = found
        .into_iter()
        .map(|(name, kind)| {
            let columns: i64 = conn
                .query_row(&format!("SELECT count(*) FROM pragma_table_info({})", super::data::lit(&name)), [], |r| {
                    r.get(0)
                })
                .unwrap_or(0);
            json!({"name": name, "kind": kind, "rows": count(conn, &name), "columns": columns})
        })
        .collect();
    Ok(json!({"tables": items}))
}

fn column_json(c: &Column) -> Value {
    json!({"name": c.name, "type": c.ty, "notnull": c.notnull, "default_sql": c.default, "default": c.default.as_deref().map(shown_default),
           "pk": c.pk, "unique": c.unique, "autoinc": c.autoinc})
}

fn relation_json(r: &Relation) -> Value {
    json!({"columns": r.columns, "table": r.table, "to": r.to, "on_delete": r.on_delete, "on_update": r.on_update})
}

fn schema(conn: &Connection, table: &str) -> Answer {
    let def = table_def(conn, table)?;
    let mut stmt = conn.prepare(&format!("PRAGMA index_list({})", q(table))).map_err(err)?;
    let raw: Vec<(String, bool, String)> = stmt
        .query_map([], |r| Ok((r.get(1)?, r.get::<_, i64>(2)? != 0, r.get(3)?)))
        .map_err(err)?
        .filter_map(Result::ok)
        .collect();
    let mut indexes = Vec::new();
    for (name, unique, origin) in raw {
        let sql: Option<String> = conn
            .query_row("SELECT sql FROM sqlite_schema WHERE type = 'index' AND name = ?1", [&name], |r| r.get(0))
            .unwrap_or(None);
        indexes.push(json!({"name": name, "unique": unique, "origin": origin, "columns": index_columns(conn, &name)?, "sql": sql}));
    }
    Ok(
        json!({"name": table, "kind": kind(conn, table)?, "sql": def.sql, "without_rowid": def.without_rowid, "rows": count(conn, table),
              "columns": def.columns.iter().map(column_json).collect::<Vec<_>>(),
              "relations": def.relations.iter().map(relation_json).collect::<Vec<_>>(), "indexes": indexes}),
    )
}

/// Every table with its columns and relations, for the Desain canvas.
fn relations(conn: &Connection) -> Answer {
    let listed = tables(conn)?;
    let mut out = Vec::new();
    for item in listed["tables"].as_array().into_iter().flatten() {
        let name = item["name"].as_str().unwrap_or_default();
        let def = table_def(conn, name)?;
        out.push(json!({"name": name, "kind": item["kind"], "rows": item["rows"],
                        "columns": def.columns.iter().map(|c| json!({"name": c.name, "type": c.ty, "pk": c.pk, "notnull": c.notnull})).collect::<Vec<_>>(),
                        "relations": def.relations.iter().map(relation_json).collect::<Vec<_>>()}));
    }
    Ok(json!({"tables": out}))
}

// ── writing the structure ────────────────────────────────────────────────────

static TYPE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"^[A-Za-z][A-Za-z0-9_ ]{0,40}(\(\s*[0-9]+\s*(,\s*[0-9]+\s*)?\))?$").expect("type pattern")
});
static NUMBER: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$").expect("number pattern"));
const KEYWORDS: [&str; 6] = ["NULL", "CURRENT_TIMESTAMP", "CURRENT_DATE", "CURRENT_TIME", "TRUE", "FALSE"];
const ACTIONS: [&str; 5] = ["NO ACTION", "CASCADE", "SET NULL", "SET DEFAULT", "RESTRICT"];

/// A default a person typed, as SQL: numbers and the keywords stay, anything else becomes quoted text.
pub(crate) fn default_literal(value: &str) -> String {
    let trimmed = value.trim();
    if NUMBER.is_match(trimmed) || KEYWORDS.contains(&trimmed.to_ascii_uppercase().as_str()) {
        trimmed.to_ascii_uppercase().replace("TRUE", "1").replace("FALSE", "0")
    } else {
        format!("'{}'", value.replace('\'', "''"))
    }
}

/// A DEFAULT as SQL kept by SQLite, shown back as the value a person would type.
fn shown_default(sql: &str) -> String {
    let s = sql.trim();
    if s.len() >= 2 && s.starts_with('\'') && s.ends_with('\'') {
        s[1..s.len() - 1].replace("''", "'")
    } else {
        s.to_string()
    }
}

/// A DEFAULT given back as SQL (`default_sql`): only what SQLite itself writes there is accepted, so nothing else
/// can be slipped into the CREATE TABLE.
fn default_sql_ok(sql: &str) -> bool {
    let s = sql.trim();
    if NUMBER.is_match(s) || KEYWORDS.contains(&s.to_ascii_uppercase().as_str()) {
        return true;
    }
    if s.len() >= 2 && s.starts_with('\'') && s.ends_with('\'') {
        return !s[1..s.len() - 1].replace("''", "").contains('\'');
    }
    if s.starts_with('(') && s.ends_with(')') && !s.contains(';') {
        let mut depth = 0i32;
        let mut quoted = false;
        for ch in s.chars() {
            match ch {
                '\'' => quoted = !quoted,
                '(' if !quoted => depth += 1,
                ')' if !quoted => depth -= 1,
                _ => {}
            }
            if depth < 0 {
                return false;
            }
        }
        return depth == 0 && !quoted;
    }
    false
}

fn flag(value: &Value, key: &str) -> bool {
    match value.get(key) {
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_i64().unwrap_or(0) != 0,
        _ => false,
    }
}

/// A column as the page sends it: name, type, pk, autoinc, notnull, unique, default (typed) or default_sql (kept),
/// from (the old name when the table is rebuilt).
pub(crate) fn column_from(value: &Value, place: i64) -> Result<Column, String> {
    let name = ident(&text(value, "name"), "kolom")?;
    let ty = text(value, "type");
    if !ty.is_empty() && !TYPE.is_match(&ty) {
        return Err(format!(
            "Tipe kolom \"{ty}\" tidak dikenal. Contoh: INTEGER, TEXT, REAL, NUMERIC, BLOB, VARCHAR(100)."
        ));
    }
    let default = match (value.get("default_sql"), value.get("default")) {
        (Some(Value::String(sql)), _) if !sql.trim().is_empty() => {
            if !default_sql_ok(sql) {
                return Err(format!("Nilai bawaan kolom {name} tidak bisa dipakai."));
            }
            Some(sql.trim().to_string())
        }
        (_, Some(Value::String(typed))) if !typed.is_empty() => Some(default_literal(typed)),
        (_, Some(Value::Number(n))) => Some(n.to_string()),
        (_, Some(Value::Bool(b))) => Some(i64::from(*b).to_string()),
        _ => None,
    };
    let pk =
        if flag(value, "pk") { value.get("pk").and_then(Value::as_i64).filter(|n| *n > 0).unwrap_or(place) } else { 0 };
    let from = value.get("from").and_then(Value::as_str).filter(|s| !s.is_empty()).map(str::to_string);
    Ok(Column {
        name,
        ty: ty.to_ascii_uppercase(),
        notnull: flag(value, "notnull"),
        default,
        pk,
        unique: flag(value, "unique"),
        autoinc: flag(value, "autoinc"),
        from,
    })
}

fn relation_from(value: &Value) -> Result<Relation, String> {
    let list = |key: &str| -> Result<Vec<String>, String> {
        match value.get(key) {
            Some(Value::Array(items)) => items.iter().map(|v| ident(v.as_str().unwrap_or_default(), "kolom")).collect(),
            Some(Value::String(one)) => Ok(vec![ident(one, "kolom")?]),
            _ => Ok(Vec::new()),
        }
    };
    let columns = list("columns").and_then(|c| if c.is_empty() { list("column") } else { Ok(c) })?;
    let to = list("to")?;
    let action = |key: &str| -> Result<String, String> {
        let raw = text(value, key).to_ascii_uppercase();
        if raw.is_empty() {
            Ok("NO ACTION".into())
        } else if ACTIONS.contains(&raw.as_str()) {
            Ok(raw)
        } else {
            Err(format!("Aturan relasi \"{raw}\" tidak dikenal."))
        }
    };
    if columns.is_empty() || (!to.is_empty() && to.len() != columns.len()) {
        return Err("Relasi butuh kolom asal dan kolom tujuan yang sama banyak.".into());
    }
    Ok(Relation {
        columns,
        table: ident(&text(value, "table"), "tabel")?,
        to,
        on_delete: action("on_delete")?,
        on_update: action("on_update")?,
    })
}

pub(crate) fn create_sql(
    table: &str,
    columns: &[Column],
    relations: &[Relation],
    without_rowid: bool,
) -> Result<String, String> {
    if columns.is_empty() {
        return Err("Tabel butuh minimal satu kolom.".into());
    }
    let mut seen = std::collections::HashSet::new();
    for c in columns {
        if !seen.insert(c.name.to_lowercase()) {
            return Err(format!("Kolom \"{}\" ada dua kali.", c.name));
        }
    }
    let mut keys: Vec<&Column> = columns.iter().filter(|c| c.pk > 0).collect();
    keys.sort_by_key(|c| c.pk);
    let mut parts = Vec::new();
    for c in columns {
        let mut part = q(&c.name);
        if !c.ty.is_empty() {
            part.push(' ');
            part.push_str(&c.ty);
        }
        if keys.len() == 1 && c.pk > 0 {
            part.push_str(" PRIMARY KEY");
            if c.autoinc {
                if c.ty != "INTEGER" {
                    return Err(format!("AUTOINCREMENT hanya untuk kolom INTEGER (kolom {}).", c.name));
                }
                part.push_str(" AUTOINCREMENT");
            }
        }
        if c.notnull {
            part.push_str(" NOT NULL");
        }
        if c.unique && c.pk == 0 {
            part.push_str(" UNIQUE");
        }
        if let Some(default) = &c.default {
            part.push_str(" DEFAULT ");
            part.push_str(default);
        }
        parts.push(part);
    }
    if keys.len() > 1 {
        parts.push(format!("PRIMARY KEY ({})", keys.iter().map(|c| q(&c.name)).collect::<Vec<_>>().join(", ")));
    }
    for r in relations {
        let to = if r.to.is_empty() {
            String::new()
        } else {
            format!(" ({})", r.to.iter().map(|c| q(c)).collect::<Vec<_>>().join(", "))
        };
        parts.push(format!(
            "FOREIGN KEY ({}) REFERENCES {}{to} ON DELETE {} ON UPDATE {}",
            r.columns.iter().map(|c| q(c)).collect::<Vec<_>>().join(", "),
            q(&r.table),
            r.on_delete,
            r.on_update
        ));
    }
    if without_rowid && keys.is_empty() {
        return Err("Tabel WITHOUT ROWID butuh primary key.".into());
    }
    Ok(format!(
        "CREATE TABLE {} (\n  {}\n){}",
        q(table),
        parts.join(",\n  "),
        if without_rowid { " WITHOUT ROWID" } else { "" }
    ))
}

fn columns_of(req: &Value) -> Result<Vec<Column>, String> {
    let list = req.get("columns").and_then(Value::as_array).ok_or("Daftar kolom belum diisi.")?;
    if list.len() > 2000 {
        return Err("Terlalu banyak kolom (paling banyak 2000).".into());
    }
    let mut place = 0;
    list.iter()
        .map(|v| {
            if flag(v, "pk") {
                place += 1;
            }
            column_from(v, place)
        })
        .collect()
}

fn relations_of(req: &Value) -> Result<Vec<Relation>, String> {
    req.get("relations")
        .and_then(Value::as_array)
        .map(|items| items.iter().map(relation_from).collect())
        .unwrap_or(Ok(Vec::new()))
}

fn create_table(conn: &Connection, table: &str, req: &Value) -> Answer {
    let sql = create_sql(table, &columns_of(req)?, &relations_of(req)?, flag(req, "without_rowid"))?;
    conn.execute(&sql, []).map_err(err)?;
    Ok(json!({"table": table, "sql": sql}))
}

fn copy_table(conn: &Connection, table: &str, to: &str, data: bool) -> Answer {
    let def = table_def(conn, table)?;
    if kind(conn, table)? == "view" {
        return Err("View tidak bisa disalin sebagai tabel.".into());
    }
    let sql = create_sql(to, &def.columns, &def.relations, def.without_rowid)?;
    let tx = conn.unchecked_transaction().map_err(err)?;
    tx.execute(&sql, []).map_err(err)?;
    let copied = if data {
        tx.execute(&format!("INSERT INTO {} SELECT * FROM {}", q(to), q(table)), []).map_err(err)?
    } else {
        0
    };
    tx.commit().map_err(err)?;
    Ok(json!({"table": to, "rows": copied}))
}

/// Rebuild `table` with `columns` (each with `from`, its old column) and `relations`. Indexes and triggers come
/// back when their columns still exist; the ones that cannot are named in `dropped`.
pub(crate) fn rebuild(conn: &Connection, table: &str, columns: &[Column], relations: &[Relation]) -> Answer {
    let old = table_def(conn, table)?;
    let old_names: Vec<&str> = old.columns.iter().map(|c| c.name.as_str()).collect();
    for c in columns {
        if let Some(from) = &c.from
            && !old_names.contains(&from.as_str())
        {
            return Err(format!("Kolom lama \"{from}\" tidak ada di tabel {table}."));
        }
    }
    let temp =
        format!("__sq_rebuild_{}", table.chars().filter(char::is_ascii_alphanumeric).take(40).collect::<String>());
    let sql = create_sql(&temp, columns, relations, old.without_rowid)?;
    let target_sql = create_sql(table, columns, relations, old.without_rowid)?;
    let mut extras_stmt = conn.prepare("SELECT name, sql FROM sqlite_schema WHERE tbl_name = ?1 AND type IN ('index','trigger') AND sql IS NOT NULL").map_err(err)?;
    let extras: Vec<(String, String)> =
        extras_stmt.query_map([table], |r| Ok((r.get(0)?, r.get(1)?))).map_err(err)?.filter_map(Result::ok).collect();
    drop(extras_stmt);
    conn.execute_batch("PRAGMA foreign_keys = OFF").map_err(err)?;
    let result = (|| -> Answer {
        let tx = conn.unchecked_transaction().map_err(err)?;
        tx.execute(&sql, []).map_err(err)?;
        let moved: Vec<&Column> = columns.iter().filter(|c| c.from.is_some()).collect();
        if !moved.is_empty() {
            let into = moved.iter().map(|c| q(&c.name)).collect::<Vec<_>>().join(", ");
            let from = moved.iter().map(|c| q(c.from.as_deref().unwrap_or_default())).collect::<Vec<_>>().join(", ");
            tx.execute(&format!("INSERT INTO {} ({into}) SELECT {from} FROM {}", q(&temp), q(table)), [])
                .map_err(err)?;
        }
        tx.execute(&format!("DROP TABLE {}", q(table)), []).map_err(err)?;
        tx.execute(&format!("ALTER TABLE {} RENAME TO {}", q(&temp), q(table)), []).map_err(err)?;
        let mut dropped = Vec::new();
        for (name, extra) in &extras {
            if tx.execute_batch(extra).is_err() {
                dropped.push(name.clone());
            }
        }
        let broken: i64 =
            tx.query_row("SELECT count(*) FROM pragma_foreign_key_check", [], |r| r.get(0)).map_err(err)?;
        if broken > 0 {
            return Err(format!(
                "{broken} baris tidak cocok dengan relasinya (nilainya tidak ada di tabel tujuan). Perubahan dibatalkan."
            ));
        }
        tx.commit().map_err(err)?;
        Ok(json!({"table": table, "sql": target_sql, "dropped": dropped}))
    })();
    conn.execute_batch("PRAGMA foreign_keys = ON").map_err(err)?;
    result
}

fn alter_table(conn: &Connection, table: &str, req: &Value) -> Answer {
    let columns = columns_of(req)?;
    let relations = match req.get("relations") {
        Some(_) => relations_of(req)?,
        None => {
            let kept: Vec<&str> = columns.iter().filter_map(|c| c.from.as_deref()).collect();
            table_def(conn, table)?
                .relations
                .into_iter()
                .filter(|r| r.columns.iter().all(|c| kept.contains(&c.as_str())))
                .collect()
        }
    };
    rebuild(conn, table, &columns, &relations)
}

fn add_column(conn: &Connection, table: &str, req: &Value) -> Answer {
    let spec = req.get("column").ok_or("Kolom baru belum diisi.")?;
    let mut column = column_from(spec, 0)?;
    column.from = None;
    let after = text(req, "after");
    let constant = column
        .default
        .as_deref()
        .is_none_or(|d| !d.to_ascii_uppercase().starts_with("CURRENT_") && !d.starts_with('('));
    let simple = column.pk == 0
        && !column.unique
        && !column.autoinc
        && (!column.notnull || column.default.is_some())
        && constant
        && after.is_empty();
    if simple {
        let mut sql = create_sql("x", std::slice::from_ref(&column), &[], false)?;
        sql = sql.trim_start_matches("CREATE TABLE \"x\" (\n  ").trim_end_matches("\n)").to_string();
        conn.execute(&format!("ALTER TABLE {} ADD COLUMN {sql}", q(table)), []).map_err(err)?;
        return Ok(json!({"column": column.name}));
    }
    if column.pk > 0 {
        return Err(
            "Primary key tidak bisa ditambahkan ke tabel yang sudah ada. Ubah kolom yang ada lewat Struktur.".into()
        );
    }
    let def = table_def(conn, table)?;
    let mut columns = def.columns.clone();
    let place = if after.is_empty() {
        columns.len()
    } else if after == "^" {
        0
    } else {
        columns.iter().position(|c| c.name == after).map(|i| i + 1).ok_or(format!("Kolom \"{after}\" tidak ada."))?
    };
    columns.insert(place, column.clone());
    rebuild(conn, table, &columns, &def.relations).map(|mut a| {
        a["column"] = json!(column.name);
        a
    })
}

fn drop_column(conn: &Connection, table: &str, column: &str) -> Answer {
    if conn.execute(&format!("ALTER TABLE {} DROP COLUMN {}", q(table), q(column)), []).is_ok() {
        return Ok(json!({"dropped": column}));
    }
    let def = table_def(conn, table)?;
    if !def.columns.iter().any(|c| c.name == column) {
        return Err(format!("Kolom \"{column}\" tidak ada."));
    }
    let columns: Vec<Column> = def.columns.into_iter().filter(|c| c.name != column).collect();
    let relations: Vec<Relation> =
        def.relations.into_iter().filter(|r| !r.columns.iter().any(|c| c == column)).collect();
    rebuild(conn, table, &columns, &relations).map(|mut a| {
        a["dropped_column"] = json!(column);
        a
    })
}

fn create_index(conn: &Connection, table: &str, req: &Value) -> Answer {
    let columns: Vec<String> = req
        .get("columns")
        .and_then(Value::as_array)
        .map(|c| c.iter().filter_map(Value::as_str).map(|c| ident(c, "kolom")).collect::<Result<_, _>>())
        .unwrap_or(Ok(Vec::new()))?;
    if columns.is_empty() {
        return Err("Pilih minimal satu kolom untuk indeks.".into());
    }
    let unique = flag(req, "unique");
    let name = match text(req, "index") {
        n if n.is_empty() => format!("idx_{}_{}", table, columns.join("_")).chars().take(64).collect(),
        n => ident(&n, "indeks")?,
    };
    let sql = format!(
        "CREATE {}INDEX {} ON {} ({})",
        if unique { "UNIQUE " } else { "" },
        q(&name),
        q(table),
        columns.iter().map(|c| q(c)).collect::<Vec<_>>().join(", ")
    );
    conn.execute(&sql, []).map_err(err)?;
    Ok(json!({"index": name, "sql": sql}))
}

fn add_relation(conn: &Connection, table: &str, req: &Value) -> Answer {
    let relation = relation_from(req.get("relation").ok_or("Relasi belum diisi.")?)?;
    let def = table_def(conn, table)?;
    for c in &relation.columns {
        if !def.columns.iter().any(|x| &x.name == c) {
            return Err(format!("Kolom \"{c}\" tidak ada di tabel {table}."));
        }
    }
    let target = table_def(conn, &relation.table)?;
    let wanted = if relation.to.is_empty() {
        target.columns.iter().filter(|c| c.pk > 0).map(|c| c.name.clone()).collect()
    } else {
        relation.to.clone()
    };
    for c in &wanted {
        let Some(col) = target.columns.iter().find(|x| &x.name == c) else {
            return Err(format!("Kolom \"{c}\" tidak ada di tabel {}.", relation.table));
        };
        let keyed = col.pk > 0 || col.unique || index_on(conn, &relation.table, c);
        if !keyed {
            return Err(format!(
                "Kolom tujuan {}.{c} harus primary key atau UNIQUE supaya bisa jadi tujuan relasi.",
                relation.table
            ));
        }
    }
    let mut relations: Vec<Relation> = def.relations.into_iter().filter(|r| r.columns != relation.columns).collect();
    relations.push(relation);
    rebuild(conn, table, &def.columns, &relations)
}

fn index_on(conn: &Connection, table: &str, column: &str) -> bool {
    let Ok(mut stmt) = conn.prepare(&format!("PRAGMA index_list({})", q(table))) else { return false };
    let unique: Vec<String> = stmt
        .query_map([], |r| Ok((r.get::<_, String>(1)?, r.get::<_, i64>(2)?)))
        .map(|rows| rows.filter_map(Result::ok).filter(|(_, u)| *u != 0).map(|(n, _)| n).collect())
        .unwrap_or_default();
    unique.iter().any(|index| index_columns(conn, index).is_ok_and(|cols| cols == [column]))
}

fn drop_relation(conn: &Connection, table: &str, column: &str) -> Answer {
    let def = table_def(conn, table)?;
    let before = def.relations.len();
    let relations: Vec<Relation> =
        def.relations.into_iter().filter(|r| !r.columns.iter().any(|c| c == column)).collect();
    if relations.len() == before {
        return Err(format!("Kolom \"{column}\" tidak punya relasi."));
    }
    rebuild(conn, table, &def.columns, &relations)
}
