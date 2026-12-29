// Copyright 2026 Open Rattle contributors
// SPDX-License-Identifier: Apache-2.0
//! `db FILE SQL`: runs one statement on the database file FILE and prints
//! what it returns, one row a line, values split by tabs.

use std::path::Path;

use db::value::Value;

/// Text as it may go to a terminal: a tab or a new line is a space, and every other control character, which
/// could move the cursor or write over what is there, is written out.
fn shown(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        match c {
            '\t' | '\n' => out.push(' '),
            c if c.is_control() => out.extend(c.escape_default()),
            c => out.push(c),
        }
    }
    out
}

fn main() {
    let words: Vec<String> = std::env::args().skip(1).collect();
    let [file, sql] = words.as_slice() else {
        eprintln!("usage: db FILE SQL");
        std::process::exit(2);
    };
    let result = db::store::Database::open(Path::new(file)).and_then(|mut db| db.execute(sql, &[]));
    match result {
        Ok(output) => {
            if !output.columns.is_empty() {
                println!("{}", output.columns.iter().map(|name| shown(name)).collect::<Vec<_>>().join("\t"));
            }
            for row in output.rows {
                let cells: Vec<String> = row
                    .iter()
                    .map(|v| match v {
                        Value::Null => "NULL".to_string(),
                        Value::Int(n) => n.to_string(),
                        Value::Text(t) => shown(t),
                    })
                    .collect();
                println!("{}", cells.join("\t"));
            }
            if output.changed > 0 {
                println!("{} rows changed", output.changed);
            }
        }
        Err(e) => {
            eprintln!("db: {}", shown(&e));
            std::process::exit(1);
        }
    }
}
