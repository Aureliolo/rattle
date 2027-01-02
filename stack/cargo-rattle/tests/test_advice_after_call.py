# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""A goal about what a call left in a `&mut` argument gets one line: say it in the callee's `ensures`.

Run: python3 -m unittest discover -s tests -v
"""

import os
import unittest
from pathlib import Path
from unittest import mock

from test_build import write
from test_cargo_rattle import cargo_rattle
from test_prove import ProveBase

SOURCE = """#![dialect(Rust)]
#[never_panics]
fn keep(v: &mut u8) {}
#[never_panics]
fn f() -> u8 { let mut m = 3u8; keep(&mut m); m + 8 }
#[unconfined]
fn main() { println!("{}", f()); }
"""
SAYS = ("error: `f` has goals that its tactic doesn't prove\n --> src/main.rt:5:1\n"
        "    goal add-allowed, line 5 : ((2 ^ 8) \u2264 (borrow-keep.new + 8)) \u2192 (f-panics_only_if this-call)\n"
        "\nfound 1 error\n")
HELP = "help: `borrow-keep.new` in a goal is what a call of `keep` left in a `&mut` argument."
PASTE = "`ensures { v.new \u2261 \u2026 }`"


class Advice(ProveBase):
    def prove(self, source, says, other=None):
        code, _, err = self.run_in(self.work, "new", "hello")
        self.assertEqual(code, 0, err)
        write(self.work / "hello" / "src" / "main.rt", source)
        if other:  # read before main.rt
            write(self.work / "hello" / "src" / "a.rt", "#![dialect(Rust)]\n" + other + "\n")

        def proof(cmd, cwd, env, what):
            return (1, "", says) if cmd[1] == "verdict" else self.exec(cmd, cwd, env, what)
        with mock.patch.object(cargo_rattle, "_prove_exec", proof):
            return self.run_in(self.work / "hello", "prove", "--compiler", str(self.compiler))[2]

    def test_the_line_names_the_callee_and_its_argument(self):
        err = self.prove(SOURCE, SAYS)
        self.assertIn(HELP, err)
        self.assertIn(PASTE, err)

    def assert_names_v(self, err):
        self.assertIn(PASTE, err)
        self.assertNotIn("wrong", err)

    def test_a_signature_in_a_line_comment_is_not_read(self):
        self.assert_names_v(self.prove("// fn keep(wrong: &mut u8) {}\n" + SOURCE, SAYS))

    def test_a_signature_in_a_nested_block_comment_is_not_read(self):
        self.assert_names_v(self.prove("/* a /* b */ fn keep(wrong: &mut u8) {} */\n" + SOURCE, SAYS))

    def test_a_signature_in_a_string_is_not_read(self):
        self.assert_names_v(self.prove('const S: &str = "fn keep(wrong: &mut u8) {}";\n' + SOURCE, SAYS))

    def test_two_functions_that_name_the_argument_differently_give_no_name(self):
        err = self.prove(SOURCE, SAYS, other="fn keep(w: &mut u8) {}")
        self.assertIn(HELP, err)
        self.assertIn("`ensures { ARG.new \u2261 \u2026 }`", err)
        self.assertNotIn(PASTE, err)
        self.assertNotIn("w.new", err)

    def test_two_functions_that_agree_give_the_name(self):
        err = self.prove(SOURCE, SAYS, other="fn keep(v: &mut u16) {}")
        self.assertIn(PASTE, err)
        self.assertNotIn("ARG", err)

    def test_an_argument_after_a_type_in_brackets_is_found(self):
        source = SOURCE.replace("fn keep(v: &mut u8) {}", "fn keep(t: (u8, u8), v: &mut u8) {}")
        self.assertIn(PASTE, self.prove(source, SAYS))

    def test_a_method_is_told_about_self(self):
        source = SOURCE.replace("fn keep(v: &mut u8) {}", "fn keep(&mut self) {}")
        self.assertIn("`ensures { self.new \u2261 \u2026 }`", self.prove(source, SAYS))

    def test_a_callee_with_no_mut_argument_gets_no_line(self):
        self.assertNotIn("left in a `&mut`", self.prove(SOURCE.replace("v: &mut u8", "v: u8"), SAYS))


METHOD = """#![dialect(Rust)]
struct C { a: u8 }
impl C {
    #[never_panics]
    fn keep(&mut self) {}
}
#[never_panics]
fn f() -> u8 { let mut c = C { a: 3 }; c.keep(); c.a + 8 }
#[unconfined]
fn main() { println!("{}", f()); }
"""

REAL = os.environ.get("RATTLE_COMPILER", "")


@unittest.skipUnless(REAL and (Path(REAL) / "prove" / "KIT.json").is_file(), "needs a compiler package")
class Pasted(unittest.TestCase):
    def pasted(self, source, signature, name):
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
            write(folder / "src" / "main.rt", source)
            first = run(folder, "prove", "--compiler", REAL)
            self.assertNotEqual(first.returncode, 0)
            paste = "ensures { %s.new \u2261 \u2026 }" % name
            self.assertIn("`%s`" % paste, first.stderr)
            contract = paste.replace("\u2026", name + ".old")
            write(folder / "src" / "main.rt", source.replace(signature + " {}", "%s %s {}" % (signature, contract)))
            then = run(folder, "prove", "--compiler", REAL)
            self.assertEqual(then.returncode, 0, then.stderr)

    def test_the_pasted_advice_is_proved(self):
        self.pasted(SOURCE, "fn keep(v: &mut u8)", "v")

    def test_the_pasted_advice_of_a_method_is_proved(self):
        self.pasted(METHOD, "fn keep(&mut self)", "self")
