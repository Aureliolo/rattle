#!/usr/bin/env python3
# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""Look up a conclusion in a checked AnTT source library. No kernel or editor changes."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


BRACKETS = dict(zip("([{⦃", ")]}⦄"))
WORDS = re.compile(r"[^\s()\[\]{}⦃⦄]+|[()\[\]{}⦃⦄]")


def parts(text, conclusion=False):
    """Tokens with their nesting depths. Skip only arrows outside all binders."""
    stack, result = [], []
    for word in WORDS.findall(text):
        if word in BRACKETS.values():
            if not stack or stack.pop() != word:
                raise ValueError("unbalanced delimiters")
        if conclusion and not stack and word == "→":
            result.clear()
            continue
        result.append((word, len(stack)))
        if word in BRACKETS:
            stack.append(BRACKETS[word])
    if stack or not result:
        raise ValueError("unbalanced delimiters or empty conclusion")
    return result


def matches(pattern, actual):
    """An underscore matches a nonempty run of whole terms at its own depth.

    Keep the possible pattern positions rather than backtracking at every underscore.
    A wildcard may span a balanced group but cannot eat a closing delimiter from outside it.
    """
    positions = {0}
    for word, depth in actual:
        following = set()
        for i in positions:
            if i == len(pattern):
                continue
            want, level = pattern[i]
            if want == "_":
                if depth >= level:
                    following.add(i)
                    if depth == level and word not in BRACKETS:
                        following.add(i + 1)
            elif (want, level) == (word, depth):
                following.add(i + 1)
        if not following:
            return False
        positions = following
    return len(pattern) in positions


def declarations(folder, antt):
    """Use a private cache so the exported names and the hovers belong to this check only."""
    project = json.loads((folder / "antt-project.json").read_text(encoding="utf-8"))
    root = project["name"]
    with tempfile.TemporaryDirectory(prefix="antt-find-") as cache:
        def run(*args):
            return subprocess.check_output([antt, *args], env=dict(os.environ, ANTT_CACHE_DIR=cache))

        run("check", "-j", "2", folder)
        modules = {}
        for line in run("print", "--json", cache).splitlines():
            record = json.loads(line)
            if record.get("refused"):
                raise ValueError(record["refused"])
            name = record.get("module", "")
            if record.get("kind") == "module" and (name == root or name.startswith(root + ".")):
                modules[name] = record["names"]
        if root not in modules:
            raise ValueError("no checked root module")

        # A private submodule may still supply the type of a public re-export.
        visible, types, exports = {root}, {}, {}
        for module in sorted(modules, key=lambda s: (s.count("."), s)):
            relative = module.split(".")[1:] or ["Lib"]
            source = folder.joinpath("src", *relative).with_suffix(".antt")
            answer = json.loads(run("tokens", source))
            if answer.get("refused") or answer.get("caught"):
                raise ValueError(f"could not read all declarations of {source}")
            previous = []
            for row in answer["tokens"]:
                token = row["token"]
                if token["kind"] == "comment":
                    continue
                word = token["text"]
                if previous == ["pub", "mod"] and module in visible:
                    visible.add(module + "." + word)
                previous = previous[-1:] + [word]
                hover = row.get("hover")
                if not hover or token["kind"] != "definition" or not hover.get("declared"):
                    continue
                if not any(d.get("file") == str(source) and d["line"] == row["line"] and d["column"] == row["column"]
                           for d in row["definitions"]):
                    continue
                _, colon, ty = hover["declared"].partition(" : ")
                if colon:
                    types[module + "." + word] = ty
            if module in visible:
                for item in modules[module]:
                    if item["pub"] and not item["module"]:
                        exports.setdefault(item["name"], (module, item["spelling"]))
        for name, (module, spelling) in exports.items():
            if name in types:
                yield module, spelling, types[name]


def search(items, queries):
    patterns = [parts(q) for q in queries]
    results = [[] for _ in patterns]
    for module, name, ty in items:
        try:
            words = parts(ty.partition(" -- under ")[0], conclusion=True)
        except ValueError:
            continue  # e.g. delimiters inside a string literal are not a supported pattern
        for pattern, hits in zip(patterns, results):
            if matches(pattern, words):
                hits.append((len(words), module, name, ty))
    return [sorted(rows) for rows in results]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="folder with antt-project.json")
    parser.add_argument("pattern", nargs="+", help="quoted conclusion with _ for an unknown part")
    parser.add_argument("--antt", default="antt", help="path to the antt executable")
    args = parser.parse_args()
    try:
        hits = search(declarations(args.folder.absolute(), args.antt), args.pattern)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"find_lemma: {error}")
    for query, rows in zip(args.pattern, hits):
        if len(hits) > 1:
            print(f"-- {query}")
        for _, module, name, ty in rows:
            print(f"from {module} use {name}\n  {name} : {ty}")
    return 0 if any(hits) else 1


if __name__ == "__main__":
    sys.exit(main())
