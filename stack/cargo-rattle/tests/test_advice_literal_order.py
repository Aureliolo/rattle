# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""A goal that knows only that `min`, `max` or `clamp` gave one of its values, over a literal with no suffix,
gets one line: write the suffix.

Run: python3 -m unittest discover -s tests -v
"""

import os
import unittest
from pathlib import Path
from unittest import mock

from test_build import write
from test_cargo_rattle import cargo_rattle
from test_prove import ProveBase

SHAPE = "#![dialect(Rust)]\nfn f(a: u64) -> u64\n    ensures { result %s }\n{\n    %s\n}\n"
MAIN = "#[unconfined]\nfn main() { println!(\"{}\", f(7)); }\n"
SAYS = ("error: `f` has goals that its tactic doesn't prove\n --> src/main.rt:5:1\n      min : { result : \u2115; ensures : "
        "{ value : \u27e6(result \u2261 self) \u228e (result \u2261 other)\u27e7 where self = 6 }; }\n\nfound 1 error\n")
HELP = "has a number with no suffix"
OWN = """#![dialect(Rust)]
struct S { a: u64 }
impl S {
    fn min(self, other: u64) -> u64
        ensures { (result \u2261 self.a) \u228e (result \u2261 other) }
    { if self.a < other { self.a } else { other } }
}
fn f(a: u64) -> u64
    ensures { result \u2264 6 }
{
    // not 6.min(a)
    let s = S { a: 6 };
    s.min(a)
}
"""


class Advice(ProveBase):
    def prove(self, source, says=SAYS):
        code, _, err = self.run_in(self.work, "new", "hello")
        self.assertEqual(code, 0, err)
        write(self.work / "hello" / "src" / "main.rt", source)

        def proof(cmd, cwd, env, what):
            return (1, "", says) if cmd[1] == "verdict" else self.exec(cmd, cwd, env, what)
        with mock.patch.object(cargo_rattle, "_prove_exec", proof):
            return self.run_in(self.work / "hello", "prove", "--compiler", str(self.compiler))[2]

    def test_the_line_names_the_call(self):
        err = self.prove(SHAPE % ("\u2264 6", "6.min(a)") + MAIN)
        self.assertIn("src/main.rt:5: `6.min(\u2026)` " + HELP, err)
        self.assertIn("`6u64.min(a)`", err)

    def test_max_clamp_and_the_free_functions(self):
        for number, body in enumerate(("6.max(a)", "6.clamp(a, 9)", "core::cmp::min(6, a)", "core::cmp::max(a, 6)",
                                       "std::cmp::min(6, a)", "cmp::min(6, a)", "min(6, a)",
                                       "(0..6.min(a)).end", "(0..min(6, a)).end")):
            with self.subTest(body):
                source = SHAPE % ("\u2264 6", body) + MAIN
                found = cargo_rattle.literal_order_help(self.folder_with(number, source), SAYS)
                self.assertEqual(len(found), 1, found)

    def folder_with(self, number, source):
        folder = self.work / str(number)
        folder.mkdir()
        write(folder / "main.rt", source)
        return folder

    def test_a_suffix_a_name_or_a_users_own_min_gets_no_line(self):
        for number, body in enumerate(("6u64.min(a)", "a.min(6)", "pair.0.min(a)", "min(a, b)", "\"6.min(a)\"",
                                       "helpers::min(6, a)", "crate::cmp::min(6, a)")):
            with self.subTest(body):
                source = SHAPE % ("\u2264 6", body) + MAIN
                self.assertEqual(cargo_rattle.literal_order_help(self.folder_with(number, source), SAYS), [])
        self.assertNotIn(HELP, self.prove(OWN + MAIN))

    def test_a_call_in_a_nested_block_comment_gets_no_line(self):
        source = SHAPE % ("\u2264 6", "/* a /* b */ 6.min(a) */ a") + MAIN
        self.assertEqual(cargo_rattle.literal_order_help(self.folder_with(0, source), SAYS), [])

    def test_three_lines_at_most(self):
        source = SHAPE % ("\u2264 6", "6.min(a) + 7.min(a) + 8.min(a) + 9.min(a)") + MAIN
        found = cargo_rattle.literal_order_help(self.folder_with(0, source), SAYS)
        self.assertEqual([line.split("`")[1] for line in found], ["6.min(\u2026)", "7.min(\u2026)", "8.min(\u2026)"])

    def test_another_open_goal_gets_no_line(self):
        err = self.prove(SHAPE % ("\u2264 6", "6.min(a)") + MAIN, SAYS.replace("\u228e", "\u00d7"))
        self.assertNotIn(HELP, err)


REAL = os.environ.get("RATTLE_COMPILER", "")


@unittest.skipUnless(REAL and (Path(REAL) / "prove" / "KIT.json").is_file(), "needs a compiler package")
class Pasted(unittest.TestCase):
    def pasted(self, ensures, body, repair):
        import subprocess
        import sys
        import tempfile
        tool = str(Path(__file__).resolve().parents[1] / "cargo-rattle")

        def run(cwd, *arguments):
            return subprocess.run([sys.executable, "-B", tool, *arguments], cwd=cwd, capture_output=True,
                                  text=True, encoding="utf-8", timeout=600)
        with tempfile.TemporaryDirectory() as work:
            self.assertEqual(run(work, "new", "hello").returncode, 0)
            folder = Path(work, "hello")
            write(folder / "src" / "main.rt", SHAPE % (ensures, body) + MAIN)
            first = run(folder, "prove", "--compiler", REAL)
            self.assertNotEqual(first.returncode, 0)
            self.assertIn(HELP, first.stderr)
            write(folder / "src" / "main.rt", SHAPE % (ensures, repair) + MAIN)
            then = run(folder, "prove", "--compiler", REAL)
            self.assertEqual(then.returncode, 0, then.stderr)

    def test_min(self):
        self.pasted("\u2264 6", "6.min(a)", "6u64.min(a)")

    def test_max(self):
        self.pasted("\u2265 6", "6.max(a)", "6u64.max(a)")

    def test_clamp(self):
        self.pasted("\u2264 9", "6.clamp(a, 9)", "6u64.clamp(a, 9)")

    def test_the_free_function(self):
        self.pasted("\u2264 6", "core::cmp::min(6, a)", "6u64.min(a)")
