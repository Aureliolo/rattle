// Copyright 2026 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

//! `antt reads FILE NAME` through the built binary: which fields of one argument a checked body
//! reads, as JSON with whole paths.
//!
//! The answers are pinned against `fixtures/native/accept/WhichFactsATermReads.antt`, whose comment
//! says what each shape is for. Three of them carry the contract:
//!
//! * `discarded` names `slack` in a position a reduction throws away. It is reported, because the
//!   walk is over the body the kernel HOLDS. Were it over the normal form the field would come back
//!   unread, and a report built on that would invite an author to delete a fact their proof
//!   mentions. This is the one assertion that would catch a switch to the reduced term.
//! * `answers_by_helper` binds no argument at all, so the empty path is the whole answer: a
//!   consumer must read it as "every field may be read" (rattle-foundation/rattle#1593).
//! * `names_a_field_in_its_type` names a field in its statement and not in its proof, so the field
//!   comes back under `type` alone. A report that merged the two could not tell an author that a
//!   clause is only ever restated and never used.
//!
//! The paths are arrays, never a dotted string, so a field whose name holds a dot or a hyphen needs
//! no escaping and no rule for splitting it.

mod common;

use std::path::PathBuf;
use std::process::{Command, Output};

fn antt(args: &[&str]) -> Output {
    Command::new(common::antt_program())
        .env(
            "ANTT_CACHE_DIR",
            option_env!("CARGO_TARGET_TMPDIR")
                .map_or_else(std::env::temp_dir, std::path::PathBuf::from)
                .join(format!("antt-test-cache-{}", common::unique())),
        )
        .args(args)
        .output()
        .expect("antt runs")
}

fn fixture() -> PathBuf {
    (PathBuf::from(env!("CARGO_MANIFEST_DIR")))
        .join("../../fixtures/native/accept/WhichFactsATermReads.antt")
}

/// `antt reads` on one definition of the fixture, as a JSON document.
fn reads(name: &str, argument: &str) -> serde_json::Value {
    let file = fixture();
    let out = antt(&[
        "reads",
        "--argument",
        argument,
        "--allow-native-ext",
        "nat,char,string",
        &file.to_string_lossy(),
        name,
    ]);
    assert!(
        out.status.success(),
        "antt reads {name} failed: {}",
        common::said(&out.stderr)
    );
    serde_json::from_slice(&out.stdout).unwrap_or_else(|e| {
        panic!(
            "antt reads {name} did not print JSON ({e}): {}",
            common::said(&out.stdout)
        )
    })
}

/// The read paths of one definition, as `(path, where)` pairs in the order printed.
fn paths(name: &str, argument: &str) -> Vec<(Vec<String>, Vec<String>)> {
    let doc = reads(name, argument);
    assert_eq!(doc["complete"], true, "{name} has a checked body");
    assert_eq!(doc["term"], "held", "{name} is read as the kernel holds it");
    let read = |r: &serde_json::Value| {
        let of = |k| {
            (r[k].as_array().expect("an array").iter())
                .map(|s| s.as_str().expect("a string").to_string())
                .collect::<Vec<_>>()
        };
        (of("path"), of("in"))
    };
    (doc["reads"].as_array().expect("reads is an array").iter())
        .map(read)
        .collect()
}

fn body(path: &[&str]) -> (Vec<String>, Vec<String>) {
    (
        path.iter().map(|s| (*s).to_string()).collect(),
        vec!["body".to_string()],
    )
}

#[test]
fn a_projection_is_the_one_field_it_names() {
    assert_eq!(paths("plain", "3"), vec![body(&["inside"])]);
}

#[test]
fn a_projection_inside_a_clause_keeps_its_full_path() {
    assert_eq!(
        paths("reads_part_of_a_clause", "2"),
        vec![body(&["requires", "cap", "0"])]
    );
}

#[test]
fn an_arithmetic_proof_reads_only_the_bound_it_uses() {
    assert_eq!(paths("by_omega", "2"), vec![body(&["inside"])]);
}

/// The contract: the held body names `slack`, so it is read. Its NORMAL FORM is `known.inside`
/// alone, and this assertion is what fails if the walk ever moves to the reduced term.
#[test]
fn a_name_in_a_discarded_position_is_still_read() {
    assert_eq!(
        paths("discarded", "3"),
        vec![body(&["inside"]), body(&["slack"])]
    );
}

/// An answer that binds no argument reads all of it, and says so as the empty path.
#[test]
fn an_answer_that_binds_nothing_reads_the_whole_argument() {
    let whole = vec![body(&[])];
    assert_eq!(paths("answers_by_helper", "3"), whole, "no argument bound");
    assert_eq!(paths("handed", "3"), whole, "the record is given away");
    assert_eq!(paths("aliased", "3"), whole, "the same, through a `let`");
}

/// A field a statement names is not a field a proof used.
#[test]
fn a_field_named_in_the_type_is_reported_apart() {
    assert_eq!(
        paths("names_a_field_in_its_type", "0"),
        vec![(vec!["one".to_string()], vec!["type".to_string()])]
    );
}

/// The unfolding holds the term, and either name finds it.
#[test]
fn the_name_and_its_unfolding_read_alike() {
    assert_eq!(paths("plain", "3"), paths("plain.@unfolding", "3"));
}

/// An argument the definition does not take is not an error: whatever stands there leans on the
/// whole of it, so the empty path is the answer.
#[test]
fn an_argument_that_is_not_bound_is_the_whole_argument() {
    assert_eq!(paths("plain", "9"), vec![body(&[])]);
}

#[test]
fn a_name_that_is_no_definition_is_a_usage_error() {
    let file = fixture();
    let out = antt(&[
        "reads",
        "--allow-native-ext",
        "nat,char,string",
        &file.to_string_lossy(),
        "Known",
    ]);
    assert_eq!(out.status.code(), Some(2), "a record type is not a body");
    assert!(
        common::said(&out.stderr).contains("not a definition"),
        "it says why: {}",
        common::said(&out.stderr)
    );
    assert!(out.stdout.is_empty(), "and prints no JSON");
}

#[test]
fn which_argument_must_be_a_number() {
    let file = fixture();
    let out = antt(&[
        "reads",
        "--argument",
        "first",
        &file.to_string_lossy(),
        "plain",
    ]);
    assert_eq!(out.status.code(), Some(2));
    assert!(
        common::said(&out.stderr).contains("counted from 0"),
        "it says how to write it: {}",
        common::said(&out.stderr)
    );
}

#[test]
fn an_unfolding_binder_does_not_count_as_a_body_argument() {
    assert_eq!(paths("reads_with_unfolding", "3"), vec![body(&["inside"])]);
}

#[test]
fn an_unfolding_binder_does_not_count_as_a_type_argument() {
    assert_eq!(
        paths("states_with_unfolding", "0"),
        vec![(vec!["one".to_string()], vec!["type".to_string()])]
    );
    assert_eq!(paths("states_with_unfolding", "1"), vec![body(&[])]);
}

#[test]
fn a_core_file_is_a_usage_error() {
    let file = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../fixtures/accept/core/ADefinitionNamedUnderscore.core.antt");
    let out = antt(&["reads", &file.to_string_lossy(), "a-use"]);
    assert_eq!(out.status.code(), Some(2));
    assert!(common::said(&out.stderr).contains("expects a surface"));
    assert!(out.stdout.is_empty());
}
