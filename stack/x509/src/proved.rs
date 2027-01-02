// Copyright 2026 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

// As in http, keep the text check outside the tests whose failures controls.py counts.
#[cfg(panic = "unwind")]
#[path = "../../crypto/src/proved.rs"]
mod check;

#[cfg(panic = "unwind")]
#[test]
fn text_is_that_of_der_rt() {
    let rust = include_str!("der.rs").replace("\r\n", "\n");
    let error = include_str!("error.rs").replace("\r\n", "\n");
    let rt = include_str!("../der/src/der.rt").replace("\r\n", "\n");

    // The proof crate contains the types from both modules and just one method.
    let (_, errors) = error.split_once("use std::fmt;\n\n").unwrap();
    let (errors, _) = errors.split_once("\n\nimpl Error").unwrap();
    let alias = error.lines().last().unwrap();
    let (_, types) = rust.split_once("// Types shared with der/src/der.rt.\n").unwrap();
    let (types, _) = types.split_once("    pub fn new(").unwrap();
    let (_, definitions) = rt.split_once("#![targets(\"x86_64-linux\")]\n\n").unwrap();
    let read = definitions.strip_prefix(&format!("{errors}\n\n{alias}\n\n{types}")).unwrap();
    let read = read.strip_suffix("}\n").unwrap();

    // Both prove! hints fit on one line. same_text handles the contract.
    let lines: Vec<_> = read.lines().filter(|line| {
        !(line.trim_start().starts_with("prove! { ") && line.ends_with(" };"))
    }).collect();
    check::same_text(&rust, &lines.join("\n"), "der/src/der.rt");
}

#[test]
fn a_position_past_the_end_is_refused_without_moving() {
    let mut r = super::Reader { data: &[], pos: 1 };
    assert_eq!(r.read(), Err(super::Error::Truncated));
    assert_eq!(r.pos, 1);
}
