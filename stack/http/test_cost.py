#!/usr/bin/env python3
# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Tests of cost.py: changed copies of the two files, of which it has to refuse each.

    python3 stack/http/test_cost.py
"""
import unittest
from pathlib import Path

import cost

HERE = Path(__file__).resolve().parent
HEAD = (HERE / "src/head.rt").read_text(encoding="utf8")
TWIN = (HERE / "cost/src/cost.rt").read_text(encoding="utf8")
IN_A_LOOP, IN_A_FUNCTION = "        t.tick();\n", "    t.tick();\n"
BODY = "    let body = name_end + 1;"


def changed(text, old, new):
    assert text.count(old) == 1, f"{text.count(old)} times: {old}"
    return text.replace(old, new)


def without_tick(twin, function, tick):
    at = twin.index(tick, twin.index(f"fn {function}("))
    return twin[:at] + twin[at + len(tick):]


class Cost(unittest.TestCase):
    def refused(self, head, twin, why):
        found = "\n".join(cost.problems(head, twin))
        self.assertIn(why, found)

    def test_the_two_files_agree(self):
        self.assertEqual(list(cost.problems(HEAD, TWIN)), [])

    def test_a_missing_tick(self):
        self.refused(HEAD, without_tick(TWIN, "vchar_end", IN_A_LOOP), "this loop doesn't start")
        self.refused(HEAD, without_tick(TWIN, "ci_eq", IN_A_FUNCTION), "`ci_eq` calls itself")

    def test_another_text(self):
        self.refused(changed(HEAD, "&rest[4..]", "&rest[1..]"), TWIN, "differs")
        self.refused(HEAD, changed(TWIN, BODY, "    *t = Turns::new();\n" + BODY), "differs")

    def test_code_behind_a_clause(self):
        start = "    let mut rest = text.get(from..)?;"
        block = "    ghost { from native.List use length as other }; return None;\n"
        self.refused(HEAD, changed(TWIN, start, block + start), "differs")

    def test_a_loop_without_a_tick_in_both(self):
        for old, new in [
            (BODY, "    for _ in 0..9 {\n    }\n" + BODY),
            (BODY, "    if true { while false {\n    } }\n" + BODY),
            ("    while rest.len() >= 4 {", "    while rest.len() >= 4 { rest = &rest[0..];"),
        ]:
            self.refused(changed(HEAD, old, new), changed(TWIN, old, new), "this loop doesn't start")

    def test_a_call_in_another_shape(self):
        old = "    no_host(text, &fields[1..]"
        for new, why in [("    no_host (text, &fields[1..]", "`no_host` calls itself"),
                         ("    no_host /* again */ (text, &fields[1..]", "a block comment")]:
            twin = without_tick(changed(TWIN, old, new), "no_host", IN_A_FUNCTION)
            self.refused(changed(HEAD, old, new), twin, why)


    def test_a_function_in_another_shape(self):
        for new in ["pub(crate) fn no_host(", "  fn no_host("]:
            self.refused(changed(HEAD, "\nfn no_host(", "\n" + new), changed(TWIN, "\nfn no_host(", "\n" + new), "a function that")


if __name__ == "__main__":
    unittest.main()
