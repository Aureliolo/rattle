// Copyright 2026 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

//! `antt reads FILE NAME` — which fields of one argument a checked definition reads.
//!
//! It walks the body the kernel HOLDS, with nothing reduced. That is deliberate and is the whole
//! contract: a β-reduction can drop a name the term does write, so a consumer that asks "did any
//! proof use this fact" must be shown the unreduced body. `let f : Q → P = λ ignored. k.inside in
//! f k.slack` reads `slack` here and does not in its normal form; a report that called `slack`
//! unused on the strength of the normal form would invite an author to delete a fact their proof
//! mentions. Reading the held body can only ever report a field as read when it is not needed,
//! never the other way round (`docs/kernel/core.md` for the forms; rattle-foundation/rattle#1593).
//!
//! The walk is structural. No name is parsed out of printed text, so no binder's name, no depth of
//! nesting and no quoting of a field that would not read back bare can change the answer.
//!
//! A path is the field names from the argument's root, as an array, so a field whose name holds a
//! dot or a hyphen needs no escaping and no rule for splitting it. The root itself is the empty
//! path, and it means EVERYTHING BENEATH MAY BE READ: the walk reports it whenever the argument
//! appears other than under a projection — handed to a function, bound by a `let`, or never bound
//! at all because the body is not a `λ` (`answer = helper`). For a clause at path `P`, a consumer
//! can count a body read at `R` when either path is a prefix of the other, including equality.
//! A read inside a clause then counts for that clause, and the empty path counts for every clause.

use antt_elab::session::Checked;
use antt_terms::globals::{DefBody, ItemRef};
use antt_terms::syntax::{Ix, Terms, Tm, TmId};
use antt_text::hashed::Set;
use std::collections::BTreeMap;

/// Where a path was read. A path read only in the type is one the STATEMENT names, not one the
/// proof used, so the two are kept apart and never merged.
#[derive(Clone, Copy, Default)]
struct Seen {
    body: bool,
    ty: bool,
}

/// The read paths of `root`, keyed by path so that two runs give the same order.
type Paths = BTreeMap<Vec<String>, Seen>;

/// Notes `path` as read, in the body or in the type.
fn mark(into: &mut Paths, path: Vec<String>, in_body: bool) {
    let seen = into.entry(path).or_default();
    match in_body {
        true => seen.body = true,
        false => seen.ty = true,
    }
}

/// The field names of the projection spine at `t`, outermost last, when the spine is rooted at the
/// variable bound `under` binders out; `None` when it is rooted at anything else. Every node of a
/// spine stands at the same depth, since a projection binds nothing.
fn spine(ts: &Terms, t: TmId, under: u32) -> Option<Vec<String>> {
    let (mut fields, mut at) = (Vec::new(), t);
    loop {
        match ts.get(at) {
            Tm::Proj(u, f) => {
                fields.push(ts.name_str(f).to_string());
                at = u;
            }
            Tm::Var(Ix(i)) if i == under => {
                fields.reverse();
                return Some(fields);
            }
            _ => return None,
        }
    }
}

/// Every path that `root` reads off the variable bound just outside it, into `into`.
///
/// The variable is `Var(under)` at depth `under`, since `Ix(0)` is the nearest binder and
/// [`Terms::push_children_under`] raises the count at each binder it goes under — a `let`'s body, a
/// Π's codomain, a λ's body, and a record type's later fields.
///
/// A spine that is rooted at the argument is recorded whole and its inner nodes are not visited
/// again; one rooted at anything else is walked like any other term, which costs a second look at
/// the spine and reports nothing. A BARE occurrence of the argument — as a call's argument, as a
/// `let`'s definition, anywhere that is not under a projection — is the empty path. That is what
/// keeps an alias safe: in `let k = known in k.requires.cap` the definition `known` stands bare at
/// this depth, so the empty path is reported and every field of the argument counts as read. The
/// answer is coarse there and never wrong in the direction that matters.
fn collect(ts: &Terms, root: TmId, in_body: bool, into: &mut Paths) {
    let mut work = vec![(root, 0u32)];
    let mut visited = Set::new();
    while let Some((t, under)) = work.pop() {
        // A shared term can refer to different binders at different depths.
        if !visited.insert((t, under)) {
            continue;
        }
        match ts.get(t) {
            Tm::Var(Ix(i)) if i == under => mark(into, Vec::new(), in_body),
            Tm::Proj(..) => match spine(ts, t, under) {
                Some(path) => mark(into, path, in_body),
                None => ts.push_children_under(t, under, &mut work),
            },
            _ => ts.push_children_under(t, under, &mut work),
        }
    }
}

/// Goes under `n + 1` binders of `t`, each of `form`, and gives what stands under the last: the
/// body or codomain in which argument `n` is `Var(0)`. `None` when `t` does not bind that far,
/// which is not an error — `answer = helper` binds nothing and still reads the argument.
fn under_argument(ts: &Terms, t: TmId, n: usize, lambdas: bool) -> Option<TmId> {
    let mut at = t;
    for _ in 0..=n {
        at = match (ts.get(at), lambdas) {
            (Tm::Lam(_, b), true) => b,
            (Tm::Pi(_, _, b), false) => b,
            _ => return None,
        };
    }
    Some(at)
}

/// What `antt reads FILE NAME --argument N` prints: one JSON object, or why it could not.
///
/// `complete` is false when the body is not a checked term — a hole under `--allow-holes`, a
/// definition admitted on its type alone, or one whose body has not arrived. Then `reads` is a
/// lower bound and no consumer may turn it into "unused". An axiom is NOT counted here: a proof
/// that hands `known.requires.cap` to an axiom still reads it in the term, so nothing is hidden,
/// and folding the two together would leave a consumer unable to tell which had happened.
pub(crate) fn reads_json(checked: &Checked, name: &str, argument: usize) -> Result<String, String> {
    // A surface definition `f` is held as three items: the symbol `@{f}`, a SEALED `f` with no
    // body, and `f.@unfolding`, which holds the checked term. The body is what we are after, so
    // take the entry that has one and fall back to the first, whose missing body `complete` then
    // reports (`docs/kernel/sealed.md`).
    let defs = |of: &str| -> Vec<antt_terms::syntax::DefId> {
        (checked.items_written(of).into_iter())
            .filter_map(|it| match it {
                ItemRef::Def(d) => Some(d),
                _ => None,
            })
            .collect()
    };
    let has_body = |d: &antt_terms::syntax::DefId| {
        (checked.globals.def(*d)).is_some_and(|it| matches!(it.body, DefBody::Checked(_)))
    };
    // A surface definition `f` is held as a SEALED `f` with no body beside `f.@unfolding`, which
    // holds the checked term (`docs/kernel/sealed.md`). The body is what we read, so look under the
    // unfolding when the name itself has none, and let the caller write either.
    let here = defs(name);
    let d = (here.iter().find(|d| has_body(d)).copied())
        .or_else(|| {
            defs(&format!("{name}.@unfolding"))
                .into_iter()
                .find(has_body)
        })
        .or_else(|| here.first().copied())
        .ok_or_else(|| format!("`{name}` is not a definition of this file"))?;
    let def = (checked.globals.def(d)).ok_or_else(|| format!("`{name}` has no entry"))?;
    let ts = checked.globals.terms();

    let mut ty = def.ty;
    let mut paths = Paths::new();
    let complete = match def.body {
        DefBody::Checked(mut body) => {
            // An explicit unfolding adds a proof binder before the source arguments.
            if let (Tm::LamP(_, under), Tm::Pi(.., rest)) = (ts.get(body), ts.get(ty)) {
                (body, ty) = (under, rest);
            }
            match under_argument(ts, body, argument, true) {
                Some(under) => collect(ts, under, true, &mut paths),
                // it binds no such argument, so whatever it is leans on the whole of it
                None => mark(&mut paths, Vec::new(), true),
            }
            true
        }
        _ => false,
    };
    // The type is unfolded no further than the argument: go under its Π binders and read what
    // stands there. A statement names a field to SAY what the goal is, which is not a proof using
    // it, so these are reported apart.
    if let Some(rest) = under_argument(ts, ty, argument, false) {
        collect(ts, rest, false, &mut paths);
    }

    let reads: Vec<serde_json::Value> = (paths.iter())
        .map(|(path, seen)| {
            let mut whence = Vec::new();
            if seen.body {
                whence.push("body");
            }
            if seen.ty {
                whence.push("type");
            }
            serde_json::json!({ "path": path, "in": whence })
        })
        .collect();
    let out = serde_json::json!({
        "format": "antt-reads/1",
        "definition": name,
        "argument": { "position": argument },
        "term": "held",
        "complete": complete,
        "reads": reads,
    });
    Ok(format!("{out:#}\n"))
}
