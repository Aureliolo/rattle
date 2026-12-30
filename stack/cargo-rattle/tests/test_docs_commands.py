# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""GUIDE.md ends with a table of what is not there yet. A command that has been added since has to leave it.
And where the README or the guide writes a command with an option, that command has the option.

Run: python3 -m unittest discover -s tests -v
"""

import re
import unittest

from test_cargo_rattle import SCRIPT, run_cargo_rattle

OPTION = re.compile(r"(?<![\w-])--?[a-zA-Z][\w-]*")
COMMAND = re.compile(r"(?:cargo rattle )?((?:fuzz |toolchain )?[a-z][a-z-]*) (.*)")


def missing_commands():
    """The names in the table's first column, of the rows that hold nothing but names."""
    text = (SCRIPT.parent / "GUIDE.md").read_text(encoding="utf-8")
    table = text.split("## What is not there yet\n", 1)[1].split("\n## ", 1)[0]
    cells = [line.split("|")[1].strip() for line in table.splitlines() if line.startswith("| ")]
    return [name for cell in cells if re.fullmatch(r"`[^`]+`(, `[^`]+`)*", cell) for name in re.findall(r"`([^`]+)`", cell)]


def written_options():
    """{command: {option: "FILE:LINE"}} of each `COMMAND ... --option` and `cargo rattle COMMAND ... --option` on one
    line. What follows ` -- ` belongs to another program, and what follows ` #` is a comment."""
    found = {}
    for file in ("README.md", "GUIDE.md"):
        for number, line in enumerate((SCRIPT.parent / file).read_text(encoding="utf-8").splitlines(), 1):
            for words in re.findall(r"`([^`]+)`", line) + re.findall(r"^ *\$? ?(cargo rattle [^`]+)$", line):
                command = COMMAND.fullmatch(words)
                for option in OPTION.findall(re.split(r"(?:^| )-- | #", command.group(2))[0]) if command else ():
                    found.setdefault(command.group(1), {}).setdefault(option, "%s:%d" % (file, number))
    return found


class DocsCommands(unittest.TestCase):
    def test_no_command_is_in_the_table_of_what_is_not_there_yet(self):
        names = missing_commands()
        self.assertIn("doc", names)  # the table was found and read
        for name in names:
            with self.subTest(name):
                code, _, err = run_cargo_rattle(name, "--help")
                self.assertNotEqual(code, 0, "`cargo rattle %s` exists" % name)
                self.assertIn("invalid choice", err)

    def test_a_command_has_the_options_that_the_pages_write_after_it(self):
        found = written_options()
        self.assertIn("--release", found["build"])  # a span in a sentence was read
        self.assertIn("--sample-size", found["bench"])  # and a line of a block
        for name, options in found.items():
            code, out, _ = run_cargo_rattle(*name.split(), "--help")
            has = OPTION.findall("\n".join(re.findall(r"^  (-.*?)(?:  |$)", out, re.MULTILINE)))  # not one that a sentence names
            for option, place in options.items() if code == 0 else ():  # `rustc` and `cp` are no commands of ours
                with self.subTest("%s %s" % (name, option)):
                    self.assertIn(option, has, place)


if __name__ == "__main__":
    unittest.main()
