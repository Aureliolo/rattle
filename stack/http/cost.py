#!/usr/bin/env python3
# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Checks that cost/src/cost.rt counts the turns of src/head.rt, and of nothing else.

1. Without its marks (`t.tick();` and the parameter `t`), and both without clauses and comments, the text is that of
   src/head.rt.
2. Each loop starts with `t.tick();`, and so does each function that can come back to itself through calls.

    python3 stack/http/cost.py    # exit 1 if either is false
"""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TICK = "t.tick();"
START = "/// A field line: its name is"
CLAUSE = re.compile(r"\s*(requires|ensures|panics_only_if|total_if|spec|ghost)\b")
FUNCTION = re.compile(r"^(?:pub )?fn (\w+)\(", re.M)
LOOP = re.compile(r"\s*(?:'\w+: )?(?:while|loop|for)\b")


def code(text):
    """The lines that are neither blank, a comment nor a clause. Each clause of these files is one line."""
    return [line for line in text.splitlines()
            if line.strip() and not line.strip().startswith("//") and not CLAUSE.match(line)]


def unmarked(lines):
    bare = [line for line in lines if line.strip() != TICK]
    return [line.replace(", t: &mut Turns)", ")").replace(", t)", ")") for line in bare]


def functions(lines):
    """Each function's name and the lines of its body."""
    found, name = {}, None
    for line in lines:
        head = FUNCTION.match(line)
        if head:
            name = head[1]
            found[name] = []
        elif line == "}":
            name = None
        elif name and line != "{":
            found[name].append(line)
    return found


def reaches_itself(name, calls):
    seen, left = set(), list(calls[name])
    while left:
        other = left.pop()
        if other == name:
            return True
        if other not in seen:
            seen.add(other)
            left += calls[other]
    return False


def problems(original, twin):
    before, _, original = original.partition(START)
    _, _, twin = twin.partition(START)
    if [line for line in code(before) if not line.startswith("#![")] or not original or not twin:
        yield f"head.rt has code before {START!r}, or one of the two has no such line"
    wanted, lines = code(original), code(twin)
    for number, (one, other) in enumerate(zip(wanted + [""], unmarked(lines) + [""])):
        if one != other:
            yield f"line {number} of the code differs:\n  head.rt: {one}\n  cost.rt: {other}"
            break
    if len(wanted) != len(unmarked(lines)):
        yield "the two don't have the same number of lines of code"
    bodies = functions(lines)
    calls = {name: [other for other in bodies if re.search(rf"\b{other}\(", "\n".join(body))]
             for name, body in bodies.items()}
    for name, body in bodies.items():
        if reaches_itself(name, calls) and body[0].strip() != TICK:
            yield f"`{name}` calls itself, and doesn't start with {TICK}"
    for line, after in zip(lines, lines[1:] + [""]):
        if LOOP.match(line) and (not line.endswith("{") or after.strip() != TICK):
            yield f"this loop doesn't start with {TICK} {line.strip()}"


def main():
    found = list(problems((HERE / "src/head.rt").read_text(encoding="utf8"),
                          (HERE / "cost/src/cost.rt").read_text(encoding="utf8")))
    for problem in found:
        print(f"stack/http/cost.py: {problem}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
