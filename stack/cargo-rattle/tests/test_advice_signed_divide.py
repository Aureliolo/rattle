# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""`/ℤ` in a contract whose file does not bring it: one line with the `ghost` that does.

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
fn f(a: i32) -> i32
    ensures { result \u2261 a /\u2124 pos 2 }
{
    a / 2
}
#[unconfined]
fn main() { println!("{}", f(9)); }
"""
SAYS = ("error: `/\u2124` is not in scope: it was read as one name; if the `/` in it belongs to the operator in "
        "scope, write `/ \u2124`\n --> src/main.rt:3:26\n  |\n\nfound 1 error\n")
GHOST = "ghost { from RattleIntegers.Integer use \u25cc/\u2124\u25cc };"
HELP = "help: `/\u2124` divides signed numbers"


class Advice(ProveBase):
    def prove(self, source, says):
        code, _, err = self.run_in(self.work, "new", "hello")
        self.assertEqual(code, 0, err)
        write(self.work / "hello" / "src" / "main.rt", source)

        def proof(cmd, cwd, env, what):
            return (1, "", says) if cmd[1] == "verdict" else self.exec(cmd, cwd, env, what)
        with mock.patch.object(cargo_rattle, "_prove_exec", proof):
            return self.run_in(self.work / "hello", "prove", "--compiler", str(self.compiler))[2]

    def test_the_line_names_the_ghost_import(self):
        err = self.prove(SOURCE, SAYS)
        self.assertIn(HELP, err)
        self.assertIn(GHOST, err)

    def test_an_antt_file_gets_no_line(self):
        self.assertNotIn(HELP, self.prove(SOURCE, SAYS.replace("src/main.rt", "proofs/Lib.antt")))


REAL = os.environ.get("RATTLE_COMPILER", "")


@unittest.skipUnless(REAL and (Path(REAL) / "prove" / "KIT.json").is_file(), "needs a compiler package")
class Pasted(unittest.TestCase):
    def test_the_pasted_advice_is_proved(self):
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
            write(folder / "src" / "main.rt", SOURCE)
            first = run(folder, "prove", "--compiler", REAL)
            self.assertNotEqual(first.returncode, 0)
            self.assertIn(GHOST, first.stderr)
            write(folder / "src" / "main.rt", SOURCE.replace("\nfn f(", "\n%s\nfn f(" % GHOST))
            then = run(folder, "prove", "--compiler", REAL)
            self.assertEqual(then.returncode, 0, then.stderr)
