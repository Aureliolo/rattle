# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""The planter's own cases: where a fault goes, and that none is lost in silence."""

import re

import plant


def place(text, part, nth=0):
    at = [m.start() for m in re.finditer(re.escape(part), text)][nth]
    line = text.count("\n", 0, at) + 1
    column = at - (text.rfind("\n", 0, at) + 1) + 1
    return line, column


def fault(text, genre, part, new, nth=0):
    """As cargo-mutants lists it: `part` becomes `new`."""
    line, column = place(text, part, nth)
    return {
        "genre": genre,
        "replacement": new,
        "function": {"return_type": ""},
        "span": {"start": {"line": line, "column": column}, "end": {"line": line, "column": column + len(part)}},
    }


def bare(text):
    """Without the marks, and with single spaces."""
    return re.sub(r"\s+", " ", re.sub(r"/\*[<>].*?\*/", "", text))


# what it is about, a text, its faults, and what has to stand in the planted text
CASES = [
    (
        "an operand ends where a weaker operator begins",
        "fn f() -> bool { a + b < c * d && e }",
        [("BinaryOperator", "<", "<=")],
        "{ (if on(1) {a + b <= c * d} else {a + b < c * d}) && e }",
    ),
    (
        "what begins a statement is no operand",
        "fn f() { if x { y } z - w; }",
        [("BinaryOperator", "-", "+")],
        "if x { y } (if on(1) {z + w} else {z - w});",
    ),
    (
        "two faults of one operator stand together",
        "fn f() { x(a - b) }",
        [("BinaryOperator", "-", "+"), ("BinaryOperator", "-", "/")],
        "(if on(1) {a + b} else if on(2) {a / b} else {a - b})",
    ),
    (
        "a fault inside another's operand stands where that one sleeps",
        "fn f() -> bool { a * b == c }",
        [("BinaryOperator", "==", "!="), ("BinaryOperator", "*", "+")],
        "(if on(1) {a * b != c} else {(if on(2) {a + b} else {a * b}) == c})",
    ),
    (
        "an operator that becomes a weaker one takes its place among the others",
        "fn f() { x(a - 2 * b) }",
        [("BinaryOperator", "*", "+"), ("BinaryOperator", "-", "+")],
        "x((if on(1) {a - 2 + b} else if on(2) {a + 2 * b} else {a - 2 * b}))",
    ),
    (
        "and one that becomes a stronger one",
        "fn f() { x(a - b + c) }",
        [("BinaryOperator", "+", "*")],
        "x((if on(1) {a - b * c} else {a - b + c}))",
    ),
    (
        "so do `and` and `or`",
        "fn f() { x(a || b && c) }",
        [("BinaryOperator", "&&", "||"), ("BinaryOperator", "||", "&&")],
        "x((if on(1) {a || b || c} else if on(2) {a && b && c} else {a || b && c}))",
    ),
    (
        "the block of an `if` is no struct",
        "fn f() { if a > MOST { b } }",
        [("BinaryOperator", ">", "<")],
        "if (if on(1) {a < MOST} else {a > MOST}) { b } }",
    ),
    (
        "nor is that of a `for`",
        "fn f() { { for i in 0..n - ONE { y(); } } }",
        [("BinaryOperator", "-", "+")],
        "for i in 0..(if on(1) {n + ONE} else {n - ONE}) { y(); } }",
    ),
    (
        "a struct elsewhere is an operand",
        "fn f() { x(a == S { b }) }",
        [("BinaryOperator", "==", "!=")],
        "x((if on(1) {a != S { b }} else {a == S { b }}))",
    ),
    (
        "a guard that is one comparison has the faults of both",
        "fn f() { match x { _ if a == b => 1, _ => 2 } }",
        [("MatchArmGuard", "a == b", "true"), ("MatchArmGuard", "a == b", "false"), ("BinaryOperator", "==", "!=")],
        "_ if (!on(2) && (on(1) || ((if on(3) {a != b} else {a == b})))) => 1",
    ),
    (
        "an arm without a guard gets one",
        "fn f() { match x { A | B => 1, _ => 2 } }",
        [("MatchArm", "A | B => 1", "")],
        "A | B if !on(1) => 1",
    ),
    (
        "a whole body, before one that begins with an operator",
        "fn f() -> bool { !a }",
        [("FnValue", "!a", "true"), ("UnaryOperator", "!", "")],
        "{ if on(1) { return true; }(if on(2) {a} else {!a}) }",
    ),
    (
        "an assignment is a statement",
        "fn f() { a.b |= c && d; }",
        [("BinaryOperator", "|=", "&=")],
        "{if on(1) {a.b &= c && d;} else {a.b |= c && d;}}",
    ),
]


def run():
    wrong = 0
    for what, text, faults, want in CASES:
        given = {n: fault(text, *f) for n, f in enumerate(faults, 1)}
        got, lost = plant.planted(text, given, on="on")
        if lost or bare(want) not in bare(got):
            wrong += 1
            print("%s:\n  wanted %s\n  got    %s\n  left out %s" % (what, want, got, lost))
    # what can't be placed is counted
    text = "fn f() -> impl Fn() { g }"
    it = fault(text, "FnValue", "g }", "h")
    it["function"]["return_type"] = "-> impl Fn()"
    if plant.planted(text, {1: it}, on="on")[1].keys() != {1}:
        wrong += 1
        print("a fault that can't be placed isn't counted")
    print("kernel-faults --self-test: %s: %d cases" % ("FAILED" if wrong else "ok", len(CASES) + 1))
    return 1 if wrong else 0
