use super::*;
use serde_json::json;

fn ctx() -> (tempfile::TempDir, Ctx) {
    let dir = tempfile::tempdir().expect("temp dir");
    let system_path = dir.path().join("usage.db");
    let conn = Connection::open(&system_path).expect("system db");
    conn.execute_batch("CREATE TABLE usage (model TEXT, tokens INTEGER); INSERT INTO usage VALUES ('m', 5);")
        .expect("fill");
    let ctx = Ctx {
        root: dir.path().join("databases"),
        system: vec![SystemDb { name: "usage".into(), path: system_path, note: "router".into() }],
    };
    (dir, ctx)
}

fn ok(ctx: &Ctx, req: Value) -> Value {
    call(ctx, &req).unwrap_or_else(|e| panic!("{req}: {e}"))
}

fn shop(ctx: &Ctx) {
    ok(ctx, json!({"action": "create_db", "name": "toko"}));
    ok(
        ctx,
        json!({"action": "create_table", "db": "toko", "table": "kategori", "columns": [
        {"name": "id", "type": "INTEGER", "pk": true, "autoinc": true},
        {"name": "nama", "type": "TEXT", "notnull": true, "unique": true}]}),
    );
    ok(
        ctx,
        json!({"action": "create_table", "db": "toko", "table": "produk", "columns": [
        {"name": "id", "type": "INTEGER", "pk": true},
        {"name": "nama", "type": "TEXT", "notnull": true},
        {"name": "harga", "type": "INTEGER", "default": "0"},
        {"name": "kategori_id", "type": "INTEGER"}]}),
    );
    ok(
        ctx,
        json!({"action": "insert", "db": "toko", "table": "kategori", "rows": [{"nama": "Kopi"}, {"nama": "Teh"}]}),
    );
    ok(
        ctx,
        json!({"action": "insert", "db": "toko", "table": "produk", "rows": [
        {"nama": "Arabika 200 g", "harga": 45000, "kategori_id": 1},
        {"nama": "Robusta 200 g", "harga": 28000, "kategori_id": 1},
        {"nama": "Teh melati", "kategori_id": 2}]}),
    );
}

#[test]
fn databases_are_made_listed_renamed_copied_and_dropped() {
    let (_dir, ctx) = ctx();
    shop(&ctx);
    let list = ok(&ctx, json!({"action": "databases"}));
    assert_eq!(list["databases"][0]["name"], "toko");
    assert_eq!(list["databases"][0]["tables"], 2);
    assert_eq!(list["system"][0]["name"], "usage");
    assert!(call(&ctx, &json!({"action": "create_db", "name": "toko"})).unwrap_err().contains("sudah ada"));
    assert!(call(&ctx, &json!({"action": "create_db", "name": "../x"})).is_err());
    assert!(call(&ctx, &json!({"action": "create_db", "name": "usage"})).is_err());
    ok(&ctx, json!({"action": "rename_db", "name": "toko", "to": "warung"}));
    ok(&ctx, json!({"action": "copy_db", "name": "warung", "to": "cadangan"}));
    assert_eq!(ok(&ctx, json!({"action": "rows", "db": "cadangan", "table": "produk"}))["total"], 3);
    ok(&ctx, json!({"action": "drop_db", "name": "cadangan"}));
    let names: Vec<Value> = ok(&ctx, json!({"action": "databases"}))["databases"]
        .as_array()
        .unwrap()
        .iter()
        .map(|d| d["name"].clone())
        .collect();
    assert_eq!(names, vec![json!("warung")]);
}

#[test]
fn system_stores_are_read_only_but_can_be_copied() {
    let (_dir, ctx) = ctx();
    assert_eq!(ok(&ctx, json!({"action": "rows", "db": "usage", "table": "usage"}))["rows"], json!([["m", 5]]));
    assert_eq!(
        ok(&ctx, json!({"action": "query", "db": "usage", "sql": "SELECT sum(tokens) AS t FROM usage"}))["results"][0]
            ["rows"],
        json!([[5]])
    );
    for req in [
        json!({"action": "insert", "db": "usage", "table": "usage", "values": {"model": "x"}}),
        json!({"action": "drop_table", "db": "usage", "table": "usage"}),
        json!({"action": "drop_db", "name": "usage"}),
    ] {
        assert!(call(&ctx, &req).is_err(), "{req}");
    }
    assert!(call(&ctx, &json!({"action": "query", "db": "usage", "sql": "DELETE FROM usage"})).is_err());
    ok(&ctx, json!({"action": "copy_db", "name": "usage", "to": "salinan"}));
    ok(&ctx, json!({"action": "insert", "db": "salinan", "table": "usage", "values": {"model": "y", "tokens": 1}}));
    assert_eq!(ok(&ctx, json!({"action": "rows", "db": "usage", "table": "usage"}))["total"], 1);
}

#[test]
fn rows_page_sort_search_filter_and_edit() {
    let (_dir, ctx) = ctx();
    shop(&ctx);
    let page =
        ok(&ctx, json!({"action": "rows", "db": "toko", "table": "produk", "sort": "harga", "desc": true, "limit": 2}));
    assert_eq!(page["total"], 3);
    assert_eq!(page["rows"][0][1], "Arabika 200 g");
    assert_eq!(page["rows"].as_array().unwrap().len(), 2);
    assert_eq!(page["columns"], json!(["id", "nama", "harga", "kategori_id"]));
    let found = ok(&ctx, json!({"action": "rows", "db": "toko", "table": "produk", "search": "robusta"}));
    assert_eq!(found["total"], 1);
    let cheap = ok(
        &ctx,
        json!({"action": "rows", "db": "toko", "table": "produk", "filters": [{"column": "harga", "op": "<", "value": 30000}]}),
    );
    assert_eq!(cheap["total"], 2, "the tea took the default 0");
    let id = found["rowids"][0].as_i64().unwrap();
    ok(&ctx, json!({"action": "update", "db": "toko", "table": "produk", "rowid": id, "values": {"harga": 30000}}));
    assert!(
        call(&ctx, &json!({"action": "update", "db": "toko", "table": "produk", "rowid": 999, "values": {"harga": 1}}))
            .unwrap_err()
            .contains("sudah tidak ada")
    );
    ok(&ctx, json!({"action": "delete", "db": "toko", "table": "produk", "rowids": [id]}));
    assert_eq!(ok(&ctx, json!({"action": "rows", "db": "toko", "table": "produk"}))["total"], 2);
    assert!(
        call(&ctx, &json!({"action": "rows", "db": "toko", "table": "produk", "sort": "harga; DROP TABLE produk"}))
            .is_err()
    );
    assert!(
        call(&ctx, &json!({"action": "insert", "db": "toko", "table": "produk", "values": {"nama": null}}))
            .unwrap_err()
            .contains("NOT NULL")
    );
}

#[test]
fn structure_changes_keep_the_rows() {
    let (_dir, ctx) = ctx();
    shop(&ctx);
    ok(
        &ctx,
        json!({"action": "add_column", "db": "toko", "table": "produk", "column": {"name": "stok", "type": "INTEGER", "default": "10"}}),
    );
    ok(
        &ctx,
        json!({"action": "rename_column", "db": "toko", "table": "produk", "column": "nama", "to": "nama_produk"}),
    );
    ok(&ctx, json!({"action": "create_index", "db": "toko", "table": "produk", "columns": ["nama_produk"]}));
    // Reorder, change a type, make a column required: a rebuild that keeps rows and the index.
    let schema = ok(&ctx, json!({"action": "schema", "db": "toko", "table": "produk"}));
    let mut columns: Vec<Value> = schema["columns"]
        .as_array()
        .unwrap()
        .iter()
        .map(|c| {
            let mut c = c.clone();
            c["from"] = c["name"].clone();
            c
        })
        .collect();
    columns.swap(1, 2);
    columns[1]["type"] = json!("REAL");
    let answer = ok(&ctx, json!({"action": "alter_table", "db": "toko", "table": "produk", "columns": columns}));
    assert_eq!(answer["dropped"], json!([]));
    let after = ok(&ctx, json!({"action": "schema", "db": "toko", "table": "produk"}));
    let names: Vec<&str> = after["columns"].as_array().unwrap().iter().map(|c| c["name"].as_str().unwrap()).collect();
    assert_eq!(names, ["id", "harga", "nama_produk", "kategori_id", "stok"]);
    assert_eq!(after["columns"][1]["type"], "REAL");
    assert_eq!(after["columns"][4]["default"], "10");
    assert_eq!(after["indexes"].as_array().unwrap().len(), 1);
    let rows = ok(&ctx, json!({"action": "rows", "db": "toko", "table": "produk", "sort": "id"}));
    assert_eq!(rows["rows"][0], json!([1, 45000.0, "Arabika 200 g", 1, 10]));
    // A column with a constraint ALTER TABLE cannot add goes through a rebuild, in the place asked for.
    ok(
        &ctx,
        json!({"action": "add_column", "db": "toko", "table": "produk", "after": "id", "column": {"name": "sku", "type": "TEXT", "unique": true}}),
    );
    let names: Vec<String> = ok(&ctx, json!({"action": "schema", "db": "toko", "table": "produk"}))["columns"]
        .as_array()
        .unwrap()
        .iter()
        .map(|c| c["name"].as_str().unwrap().to_string())
        .collect();
    assert_eq!(names[1], "sku");
    ok(&ctx, json!({"action": "drop_column", "db": "toko", "table": "produk", "column": "sku"}));
    ok(&ctx, json!({"action": "copy_table", "db": "toko", "table": "produk", "to": "produk_lama"}));
    ok(&ctx, json!({"action": "empty_table", "db": "toko", "table": "produk_lama"}));
    ok(&ctx, json!({"action": "rename_table", "db": "toko", "table": "produk_lama", "to": "arsip"}));
    assert_eq!(ok(&ctx, json!({"action": "rows", "db": "toko", "table": "arsip"}))["total"], 0);
    ok(&ctx, json!({"action": "drop_table", "db": "toko", "table": "arsip"}));
    assert!(call(&ctx, &json!({"action": "create_table", "db": "toko", "table": "x", "columns": [{"name": "a", "type": "TEXT); DROP TABLE produk; --"}]})).is_err());
    assert!(call(&ctx, &json!({"action": "create_table", "db": "toko", "table": "x", "columns": [{"name": "a", "default_sql": "1); DROP TABLE produk; --"}]})).is_err());
    let odd = ok(
        &ctx,
        json!({"action": "create_table", "db": "toko", "table": "x", "columns": [{"name": "a b\"c", "default": "it's"}]}),
    );
    assert!(odd["sql"].as_str().unwrap().contains("\"a b\"\"c\" DEFAULT 'it''s'"));
}

#[test]
fn relations_are_added_checked_and_removed() {
    let (_dir, ctx) = ctx();
    shop(&ctx);
    let rel = json!({"action": "add_relation", "db": "toko", "table": "produk", "relation": {"column": "kategori_id", "table": "kategori", "to": "id", "on_delete": "cascade"}});
    ok(&ctx, rel.clone());
    let map = ok(&ctx, json!({"action": "relations", "db": "toko"}));
    let produk = map["tables"].as_array().unwrap().iter().find(|t| t["name"] == "produk").unwrap();
    assert_eq!(produk["relations"][0]["table"], "kategori");
    assert_eq!(produk["relations"][0]["on_delete"], "CASCADE");
    assert!(
        call(
            &ctx,
            &json!({"action": "insert", "db": "toko", "table": "produk", "values": {"nama": "x", "kategori_id": 99}})
        )
        .unwrap_err()
        .contains("relasi")
    );
    ok(&ctx, json!({"action": "delete", "db": "toko", "table": "kategori", "rowids": [2]}));
    assert_eq!(
        ok(&ctx, json!({"action": "rows", "db": "toko", "table": "produk"}))["total"],
        2,
        "cascade removed the tea"
    );
    // A relation to a column that is not a key, and rows that would not match, are refused.
    assert!(call(&ctx, &json!({"action": "add_relation", "db": "toko", "table": "kategori", "relation": {"column": "nama", "table": "produk", "to": "nama"}})).unwrap_err().contains("primary key"));
    ok(&ctx, json!({"action": "drop_relation", "db": "toko", "table": "produk", "column": "kategori_id"}));
    ok(&ctx, json!({"action": "insert", "db": "toko", "table": "produk", "values": {"nama": "y", "kategori_id": 77}}));
    assert!(call(&ctx, &rel).unwrap_err().contains("tidak cocok"));
    assert_eq!(
        ok(&ctx, json!({"action": "rows", "db": "toko", "table": "produk"}))["total"],
        3,
        "the refused rebuild was rolled back"
    );
    assert!(ok(&ctx, json!({"action": "check", "db": "toko"}))["ok"].as_bool().unwrap());
}

#[test]
fn sql_runs_statement_by_statement() {
    let (_dir, ctx) = ctx();
    shop(&ctx);
    let out = ok(
        &ctx,
        json!({"action": "query", "db": "toko", "sql":
        "-- harga naik\nUPDATE produk SET harga = harga + 1000 WHERE kategori_id = 1;\nSELECT nama, harga FROM produk WHERE harga > 0 ORDER BY harga; /* selesai */"}),
    );
    assert_eq!(out["statements"], 2);
    assert_eq!(out["results"][0]["changes"], 2);
    assert_eq!(out["results"][1]["rows"], json!([["Robusta 200 g", 29000], ["Arabika 200 g", 46000]]));
    let trigger = "CREATE TRIGGER t AFTER INSERT ON kategori BEGIN UPDATE kategori SET nama = upper(new.nama) WHERE id = new.id; END; INSERT INTO kategori (nama) VALUES ('susu'); SELECT nama FROM kategori WHERE nama = 'SUSU'";
    assert_eq!(
        ok(&ctx, json!({"action": "query", "db": "toko", "sql": trigger}))["results"][2]["rows"],
        json!([["SUSU"]])
    );
    let half = ok(&ctx, json!({"action": "query", "db": "toko", "sql": "SELECT 1; SELEC 2"}));
    assert_eq!(half["results"][0]["rows"], json!([[1]]));
    assert_eq!(half["failed"]["at"], 2);
    let err = call(&ctx, &json!({"action": "query", "db": "toko", "sql": "SELEC 1; SELECT 2"})).unwrap_err();
    assert!(err.starts_with("Perintah ke-1"), "{err}");
    let big = ok(
        &ctx,
        json!({"action": "query", "db": "toko", "sql": "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n LIMIT 50) SELECT i FROM n", "limit": 10}),
    );
    assert_eq!(big["results"][0]["truncated"], true);
    assert_eq!(data::statements("SELECT ';'; -- a;b\n"), vec!["SELECT ';';"]);
    let outside = ctx.root.join("../luar.db");
    for sql in
        [format!("ATTACH DATABASE '{}' AS luar", outside.display()), format!("VACUUM INTO '{}'", outside.display())]
    {
        let refused = call(&ctx, &json!({"action": "query", "db": "toko", "sql": sql})).unwrap_err();
        assert!(refused.starts_with("Perintah ke-1"), "{refused}");
        assert!(refused.contains("ATTACH dan VACUUM"), "{refused}");
    }
    assert!(!outside.exists());
    ok(&ctx, json!({"action": "vacuum", "db": "toko"}));
}

#[test]
fn export_and_import_round_trip() {
    let (dir, ctx) = ctx();
    shop(&ctx);
    let path = |n: &str| dir.path().join(n).to_string_lossy().to_string();
    ok(&ctx, json!({"action": "export", "db": "toko", "table": "produk", "format": "csv", "path": path("p.csv")}));
    let csv = std::fs::read_to_string(path("p.csv")).unwrap();
    assert!(csv.starts_with("\u{feff}id,nama,harga,kategori_id\n1,Arabika 200 g,45000,1\n"), "{csv}");
    let imported =
        ok(&ctx, json!({"action": "import", "db": "toko", "table": "salinan", "format": "csv", "path": path("p.csv")}));
    assert_eq!(imported["created"], true);
    assert_eq!(imported["types"], json!(["INTEGER", "TEXT", "INTEGER", "INTEGER"]));
    assert_eq!(imported["rows"], 3);
    std::fs::write(path("semi.csv"), "kode;harga;catatan\n007;1,5;\"ada; titik koma\"\n008;2;\"baris\nbaru\"\n")
        .unwrap();
    let semi =
        ok(&ctx, json!({"action": "import", "db": "toko", "table": "semi", "format": "csv", "path": path("semi.csv")}));
    assert_eq!(semi["types"], json!(["TEXT", "TEXT", "TEXT"]), "leading zeros and decimal commas stay text");
    assert_eq!(ok(&ctx, json!({"action": "rows", "db": "toko", "table": "semi"}))["rows"][1][2], "baris\nbaru");
    ok(&ctx, json!({"action": "export", "db": "toko", "format": "sql", "path": path("all.sql")}));
    ok(&ctx, json!({"action": "create_db", "name": "pulih"}));
    ok(&ctx, json!({"action": "import", "db": "pulih", "format": "sql", "path": path("all.sql")}));
    assert_eq!(ok(&ctx, json!({"action": "rows", "db": "pulih", "table": "produk"}))["total"], 3);
    ok(&ctx, json!({"action": "export", "db": "toko", "table": "kategori", "format": "json", "path": path("k.json")}));
    let k: Value = serde_json::from_str(&std::fs::read_to_string(path("k.json")).unwrap()).unwrap();
    assert_eq!(k, json!([{"id": 1, "nama": "Kopi"}, {"id": 2, "nama": "Teh"}]));
    std::fs::write(path("k2.json"), r#"[{"nama": "Gula"}]"#).unwrap();
    assert_eq!(
        ok(
            &ctx,
            json!({"action": "import", "db": "toko", "table": "kategori", "format": "json", "path": path("k2.json")})
        )["created"],
        false
    );
    assert_eq!(ok(&ctx, json!({"action": "rows", "db": "toko", "table": "kategori"}))["total"], 3);
    let missing =
        call(&ctx, &json!({"action": "export", "db": "toko", "table": "hilang", "format": "csv", "path": "/dev/null"}));
    assert_eq!(missing.unwrap_err(), "Tabel \"hilang\" tidak ada di database ini.");
}

#[test]
fn layout_is_kept_beside_the_database() {
    let (_dir, ctx) = ctx();
    shop(&ctx);
    ok(
        &ctx,
        json!({"action": "layout_set", "db": "toko", "positions": {"produk": [120.4, 80], "bad": ["x", 1], "inf": [1e9, 0]}}),
    );
    assert_eq!(ok(&ctx, json!({"action": "layout_get", "db": "toko"})), json!({"produk": [120.0, 80.0]}));
    ok(&ctx, json!({"action": "layout_set", "db": "usage", "positions": {"usage": [1, 2]}}));
    assert_eq!(ok(&ctx, json!({"action": "layout_get", "db": "usage"}))["usage"], json!([1.0, 2.0]));
    let stats = ok(&ctx, json!({"action": "stats", "db": "toko"}));
    assert_eq!(stats["tables"], 2);
    assert!(stats["sqlite"].as_str().unwrap().starts_with('3'));
}

#[test]
fn csv_export_never_hands_a_spreadsheet_a_formula() {
    let (dir, ctx) = ctx();
    let path = dir.path().join("rumus.csv").to_string_lossy().to_string();
    ok(&ctx, json!({"action": "create_db", "name": "jahat"}));
    ok(
        &ctx,
        json!({"action": "query", "db": "jahat", "sql": "CREATE TABLE t (isi TEXT); INSERT INTO t VALUES \
        ('=HYPERLINK(\"http://x\",\"klik\")'), ('-2+3*cmd|'' /C calc''!A0'), ('@SUM(A1)'), ('+62 812-3456'), ('-5000')"}),
    );
    ok(&ctx, json!({"action": "export", "db": "jahat", "table": "t", "format": "csv", "path": path}));
    let csv = std::fs::read_to_string(&path).unwrap();
    assert!(csv.contains("\n\"'=HYPERLINK(") && csv.contains("\n'-2+3*cmd|") && csv.contains("\n'@SUM(A1)"), "{csv}");
    assert!(csv.contains("\n+62 812-3456\n-5000\n"), "numbers stay as they are: {csv}");
    ok(&ctx, json!({"action": "import", "db": "jahat", "table": "balik", "format": "csv", "path": path}));
    let rows = ok(&ctx, json!({"action": "rows", "db": "jahat", "table": "balik"}));
    assert_eq!(rows["rows"][0][0], "=HYPERLINK(\"http://x\",\"klik\")");
    assert_eq!(rows["rows"][2][0], "@SUM(A1)");
}

#[test]
fn sql_that_never_ends_is_stopped() {
    let (_dir, ctx) = ctx();
    shop(&ctx);
    let forever = "WITH RECURSIVE x(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM x) SELECT count(*) FROM x";
    let started = std::time::Instant::now();
    let why =
        call(&ctx, &json!({"action": "query", "db": "toko", "sql": forever})).expect_err("never returns on its own");
    assert!(why.contains("terlalu lama"), "{why}");
    assert!(started.elapsed() < QUERY_TIME * 3);
    // The next query on the same database runs as usual.
    ok(&ctx, json!({"action": "query", "db": "toko", "sql": "SELECT count(*) FROM produk"}));
}
