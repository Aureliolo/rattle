// Copyright 2026 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

//! Decoder adapter for `github.com/toml-lang/toml-test` (MIT).
//!
//! Reads a TOML document from stdin and prints the typed JSON description
//! expected by `toml-test` on stdout, or writes the refusal to stderr and
//! exits with status 1.

use std::fmt::Write as _;
use std::io::{self, Read, Write};
use std::process::ExitCode;
use toml::{parse, Value, MAX_SIZE};

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            let _ = writeln!(io::stderr(), "{message}");
            ExitCode::FAILURE
        }
    }
}

fn run() -> Result<(), String> {
    let mut input = Vec::new();
    let limit = (MAX_SIZE as u64).saturating_add(1);
    io::stdin().take(limit).read_to_end(&mut input).map_err(|e| format!("stdin: {e}"))?;
    if input.len() > MAX_SIZE {
        return Err("input too large".to_string());
    }
    let text = std::str::from_utf8(&input).map_err(|e| format!("utf8: {e}"))?;
    let doc = parse(text).map_err(|e| e.to_string())?;
    let mut out = String::new();
    write_table(doc.entries(), &mut out);
    out.push('\n');
    io::stdout().write_all(out.as_bytes()).map_err(|e| format!("stdout: {e}"))
}

fn write_table(entries: &[(String, Value)], out: &mut String) {
    out.push('{');
    for (i, (key, value)) in entries.iter().enumerate() {
        if i > 0 {
            out.push(',');
        }
        quote(key, out);
        out.push(':');
        write_value(value, out);
    }
    out.push('}');
}

fn write_value(value: &Value, out: &mut String) {
    match value {
        Value::String(s) => typed("string", s, out),
        Value::Integer(n) => typed("integer", &n.to_string(), out),
        Value::Float(f) => {
            let text = if f.is_nan() {
                "nan".to_string()
            } else if f.is_infinite() {
                if f.is_sign_negative() { "-inf".to_string() } else { "inf".to_string() }
            } else {
                format!("{f}")
            };
            typed("float", &text, out);
        }
        Value::Boolean(b) => typed("bool", if *b { "true" } else { "false" }, out),
        Value::Datetime(s) => typed(datetime_kind(s), &normalize_datetime(s), out),
        Value::Array(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_value(item, out);
            }
            out.push(']');
        }
        Value::Table(entries) => write_table(entries, out),
    }
}

fn datetime_kind(s: &str) -> &'static str {
    let bytes = s.as_bytes();
    let has_date = bytes.len() >= 10 && bytes[4] == b'-' && bytes[7] == b'-';
    let has_time = s.contains(':');
    let has_offset = has_date
        && has_time
        && s.get(11..).is_some_and(|tail| tail.contains(['Z', 'z', '+', '-']));
    match (has_date, has_time, has_offset) {
        (true, true, true) => "datetime",
        (true, true, false) => "datetime-local",
        (true, false, _) => "date-local",
        (false, true, _) => "time-local",
        _ => "datetime",
    }
}

fn normalize_datetime(s: &str) -> String {
    // `toml-test` expects `:00` when TOML 1.1 omits seconds; the library keeps
    // the original text as written.
    let time_at = if s.len() >= 10 && s.as_bytes()[4] == b'-' && s.as_bytes()[7] == b'-' {
        if s.len() >= 16 && matches!(s.as_bytes()[10], b'T' | b't' | b' ') { 11 } else { return s.to_string() }
    } else {
        0
    };
    let tail = s.as_bytes();
    if tail.len() >= time_at + 5 && tail[time_at + 2] == b':' && tail.get(time_at + 5) != Some(&b':') {
        let mut out = String::with_capacity(s.len() + 3);
        out.push_str(&s[..time_at + 5]);
        out.push_str(":00");
        out.push_str(&s[time_at + 5..]);
        out
    } else {
        s.to_string()
    }
}

fn typed(kind: &str, value: &str, out: &mut String) {
    out.push_str("{\"type\":");
    quote(kind, out);
    out.push_str(",\"value\":");
    quote(value, out);
    out.push('}');
}

fn quote(s: &str, out: &mut String) {
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => {
                let _ = write!(out, "\\u{:04x}", c as u32);
            }
            c => out.push(c),
        }
    }
    out.push('"');
}
