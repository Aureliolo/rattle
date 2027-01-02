#!/usr/bin/env python3
# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""mend.py FROM TO: copies the Lean that Aeneas wrote, with three mends without which Lean refuses it.

Each mend changes how a name or a type is written, and none what a function does:

1. `code.NAME` and `tag.NAME` become `antt_proved_kernel.code.NAME` and so on. Some functions have a parameter or a
   field with the name of the module, which then hides it.
2. `given`, a name in the Rust code, is a word of Lean's own, and becomes `«given»`.
3. One comparison that gives a `bool` is left as a proposition. It gets its `decide`.

It also writes a file that imports all, and renames the two templates: what they declare stays an axiom.
"""
import re
import sys
from pathlib import Path

HIDDEN = re.compile(r"(?<![\w.«])(code|tag)\.(?=[A-Za-z_])")
GIVEN = re.compile(r"(?<![\w.«])given(?![\w»])")
# Declarations, attributes and comments already have full names.
LEAVE = re.compile(r"(def|/--|@\[|theorem|axiom|open|end|namespace)|\s+(Source|Name pattern|Visibility):")
COMPARISON = re.compile(r"(then ok true\n\s+else ok )(\(\w+ <= 1#u64\))")


def main():
    source, target = map(Path, sys.argv[1:])
    target.mkdir(parents=True)
    counts = [0, 0, 0]
    for file in sorted(source.glob("*.lean")):
        lines = file.read_text(encoding="utf8").split("\n")
        for at, line in enumerate(lines):
            if not LEAVE.match(line):
                line, hidden = HIDDEN.subn(r"antt_proved_kernel.\1.", line)
                lines[at], given = GIVEN.subn("«given»", line)
                counts[0] += hidden
                counts[1] += given
        text, decided = COMPARISON.subn(r"\1(decide \2)", "\n".join(lines))
        counts[2] += decided
        (target / file.name.replace("_Template", "")).write_text(text, encoding="utf8", newline="\n")
    (target.parent / "Kernel.lean").write_text("import Kernel.Funs\n", encoding="utf8", newline="\n")
    print("mended: {} names of modules, {} of `given`, {} comparison".format(*counts))


main()
