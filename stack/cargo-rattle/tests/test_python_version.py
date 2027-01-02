# Copyright 2026 Open Rattle contributors
# SPDX-License-Identifier: Apache-2.0

"""An old Python (Ubuntu 22.04 has 3.10) is told what is needed, in one sentence, and not left with a traceback
at `import tomllib`. The words agree with those of cargo-rattle.cmd and windows/launcher.rs.

Run: python3 -m unittest discover -s tests -v
"""

import ast
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "cargo-rattle"


class OldPython(unittest.TestCase):
    def source(self):
        return SCRIPT.read_text(encoding="utf-8")

    def test_the_file_is_read_by_python_3_8_up_to_the_check(self):
        ast.parse(self.source(), feature_version=(3, 8))
        head = self.source().split("\nimport argparse\n")[0]
        imports = re.findall(r"^(?:import|from) .*$", head, re.M)
        self.assertEqual(imports, ["import sys"])  # nothing else is loaded before the version is known

    def only(self, path_dir):
        """An environment with PATH holding only PATH_DIR. Windows starts no `.cmd` without SystemRoot."""
        return {"PATH": str(path_dir), **{k: os.environ[k] for k in ("SystemRoot",) if k in os.environ}}

    def old_python(self, path_dir):
        """Run the check as Python 3.10 with PATH holding only PATH_DIR."""
        return subprocess.run(
            [sys.executable, "-I", "-c",
             "import sys\nsys.version_info = (3, 10, 12, 'final', 0)\nsrc = open(sys.argv[1], encoding='utf-8').read()\n"
             "exec(compile(src[:src.index('\\nimport argparse\\n')], sys.argv[1], 'exec'), {'__name__': '__main__'})\n"
             "print('went on')", str(SCRIPT)],
            capture_output=True, text=True, timeout=60,
            env=self.only(path_dir))

    def check_sentence(self, run):
        self.assertNotEqual(run.returncode, 0)
        self.assertNotIn("went on", run.stdout)
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(len(run.stderr.strip().splitlines()), 1, run.stderr)
        for word in ("needs Python 3.11 or later", "Python 3.10.12", "any Python from 3.11 on works"):
            self.assertIn(word, run.stderr)
        self.assertNotIn("`python3.12", run.stderr)  # 3.12 is not needed, and may not be installed

    def test_python_3_10_with_no_newer_python_on_the_path_is_told_to_install_one(self):
        with tempfile.TemporaryDirectory() as empty:
            run = self.old_python(empty)
        self.check_sentence(run)
        self.assertIn("`python3.11 " if sys.platform != "win32" else "`py -3.11 ", run.stderr)
        self.assertIn("after installing one", run.stderr)

    def fake_python(self, folder, minor, status):
        """A python3.MINOR in FOLDER that does nothing and ends with STATUS (127 is what an inactive pyenv starter gives)."""
        if sys.platform == "win32":  # a command is only found with an ending, and a starter must really run
            fake = Path(folder) / ("python3.%d.cmd" % minor)
            fake.write_text("@exit /b %d\r\n" % status, encoding="utf-8")
        else:
            fake = Path(folder) / ("python3.%d" % minor)
            fake.write_text("#!/bin/sh\nexit %d\n" % status, encoding="utf-8")
            fake.chmod(0o755)

    def test_python_3_10_with_a_newer_python_on_the_path_gets_its_command(self):
        with tempfile.TemporaryDirectory() as folder:
            self.fake_python(folder, 13, 0)
            run = self.old_python(folder)
        self.check_sentence(run)
        self.assertIn("`python3.13 ", run.stderr)
        self.assertNotIn("after installing one", run.stderr)

    def test_a_newer_python_that_does_not_start_is_skipped_for_one_that_does(self):
        with tempfile.TemporaryDirectory() as folder:
            self.fake_python(folder, 13, 127)
            self.fake_python(folder, 11, 0)
            run = self.old_python(folder)
        self.check_sentence(run)
        self.assertIn("`python3.11 ", run.stderr)
        self.assertNotIn("after installing one", run.stderr)  # those words name python3.11 too
        self.assertNotIn("`python3.13", run.stderr)

    def test_with_only_a_python_that_does_not_start_the_message_is_the_one_for_none_found(self):
        with tempfile.TemporaryDirectory() as folder:
            self.fake_python(folder, 13, 127)
            run = self.old_python(folder)
        self.check_sentence(run)
        self.assertIn("after installing one", run.stderr)
        self.assertNotIn("`python3.13", run.stderr)

    def test_the_command_works_from_another_folder_and_with_a_space_in_the_path(self):
        # `python3.11 cargo-rattle` looks for that file in the folder one is in, not on PATH
        for name in ("cargo-rattle", "starter.py"):
            with self.subTest(name), tempfile.TemporaryDirectory() as base:
                base = Path(base).resolve()
                (base / "a package").mkdir()
                (base / "elsewhere").mkdir()
                script = base / "a package" / "cargo-rattle"
                shutil.copyfile(SCRIPT.parent / name, script)
                self.fake_python(base / "elsewhere", 13, 0)
                run = subprocess.run(
                    [sys.executable, "-I", "-c",
                     "import sys\nsys.version_info = (3, 10, 12, 'final', 0)\nsys.argv = sys.argv[1:]\n"
                     "src = open(sys.argv[0], encoding='utf-8').read()\n"
                     "exec(compile(src, sys.argv[0], 'exec'), {'__name__': '__main__'})",
                     str(Path("..") / "a package" / "cargo-rattle")],
                    capture_output=True, text=True, timeout=60, cwd=base / "elsewhere",
                    env={"PATH": str(base / "elsewhere"),
                         **{k: os.environ[k] for k in ("SystemRoot",) if k in os.environ}})
                here = '"%s"' % script if sys.platform == "win32" else shlex.quote(str(script))
                self.assertIn("`python3.13 %s ...`" % here, run.stderr)

    def test_the_check_asks_nothing_of_subprocess_that_python_3_6_lacks_here_and_in_the_starter_of_the_packages(self):
        for file, end in ((SCRIPT, "\nimport argparse\n"), (SCRIPT.parent / "starter.py", "\ndef _program(")):
            with self.subTest(file.name), tempfile.TemporaryDirectory() as folder:
                self.fake_python(folder, 13, 0)
                run = subprocess.run(
                    [sys.executable, "-I", "-c",
                     "import subprocess, sys\nsys.version_info = (3, 6, 8, 'final', 0)\nreal = subprocess.run\n"
                     "def run(*command, **options):\n"
                     "    if {'capture_output', 'text'} & set(options): raise TypeError('Python 3.7 has this, 3.6 has not')\n"
                     "    return real(*command, **options)\n"
                     "subprocess.run = run\nsrc = open(sys.argv[1], encoding='utf-8').read()\n"
                     "exec(compile(src[:src.index(sys.argv[2])], sys.argv[1], 'exec'), {'__name__': '__main__'})", str(file), end],
                    capture_output=True, text=True, timeout=60, env=self.only(folder))
                self.assertIn("this is Python 3.6.8", run.stderr)
                self.assertIn("`python3.13 ", run.stderr)
                self.assertNotIn("after installing one", run.stderr)
                self.assertNotIn("Traceback", run.stderr)

    def test_a_python_that_cannot_look_for_another_one_says_what_is_needed_all_the_same(self):
        for file, end in ((SCRIPT, "\nimport argparse\n"), (SCRIPT.parent / "starter.py", "\ndef _program(")):
            for version, words in (("2, 7, 18", "after installing one"), ("3, 4, 10", "after installing one"),
                                   ("3, 5, 2", "`python3.13 ")):
                with self.subTest(file.name, version=version), tempfile.TemporaryDirectory() as folder:
                    self.fake_python(folder, 13, 0)
                    run = subprocess.run(
                        [sys.executable, "-I", "-c",
                         "import shutil, subprocess, sys\nsys.version_info = (%s, 'final', 0)\n"
                         "if sys.version_info < (3, 5): del subprocess.run\n"
                         "if sys.version_info < (3, 3):\n    import shlex\n    del shutil.which, shlex.quote\n"
                         "src = open(sys.argv[1], encoding='utf-8').read()\n"
                         "exec(compile(src[:src.index(sys.argv[2])], sys.argv[1], 'exec'), {'__name__': '__main__'})" % version,
                         str(file), end],
                        capture_output=True, text=True, timeout=60, env=self.only(folder))
                    self.assertIn("this is Python " + version.replace(", ", "."), run.stderr)
                    self.assertIn(words, run.stderr)
                    self.assertNotIn("Traceback", run.stderr)

    @unittest.skipIf(sys.platform == "win32", "cmd has other quotes")
    def test_the_command_for_an_old_python_is_one_that_a_shell_reads_back_as_the_same_file(self):
        with tempfile.TemporaryDirectory() as folder:
            odd = Path(folder).resolve() / "it's $HOME `x`"
            odd.mkdir()
            for file, end in ((SCRIPT, "\nimport argparse\n"), (SCRIPT.parent / "starter.py", "\ndef _program(")):
                for version in ((2, 7, 18), (3, 4, 10)):
                    with self.subTest(file.name, version=version):
                        head = file.read_text(encoding="utf-8").split(end)[0]
                        run = subprocess.run(
                            [sys.executable, "-I", "-c",
                             "import shlex, sys\nsys.version_info = %r + ('final', 0)\nsys.argv[0] = 'cargo-rattle'\n"
                             "if sys.version_info < (3, 3): del shlex.quote\n"
                             "exec(compile(sys.stdin.read(), 'head', 'exec'), {'__name__': '__main__'})" % (version,)],
                            input=head, capture_output=True, encoding="utf-8", timeout=60, cwd=odd, env=self.only(folder))
                        command = run.stderr.split("as `", 1)[1].split(" ...`", 1)[0]
                        self.assertEqual(shlex.split(command), ["python3.11", str(odd / "cargo-rattle")])
                        said = subprocess.run(["/bin/sh", "-c", "printf %s " + command.split(" ", 1)[1]],
                                              capture_output=True, encoding="utf-8")
                        self.assertEqual(said.stdout, str(odd / "cargo-rattle"))

    def test_the_words_begin_as_those_of_the_windows_starters(self):
        start = "cargo-rattle: this needs Python 3.11 or later"
        root = SCRIPT.parent
        self.assertIn(start, (root / "windows" / "launcher.rs").read_text(encoding="utf-8"))
        self.assertIn(start, (root / "cargo-rattle.cmd").read_text(encoding="utf-8"))
        self.assertIn(start, self.source())

    def test_python_3_11_goes_on(self):
        if sys.version_info < (3, 11):
            self.skipTest("this Python is older")
        run = subprocess.run([sys.executable, "-I", str(SCRIPT), "rattle", "--help"],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)


if __name__ == "__main__":
    unittest.main()
