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


def source_roots(folder):
    """The checked projects, not every directory under the source tree."""
    roots = {}
    todo = [folder]
    while todo:
        here = todo.pop()
        project = json.loads((here / "antt-project.json").read_text(encoding="utf-8"))
        name = project["name"]
        if name not in roots:
            roots[name] = here / project.get("src", "src")
            todo.extend(here / path for path in project.get("mounts", {}).values())
    return roots


def declarations(folder, antt):
    """Use a private cache so the exported names and the hovers belong to this check only."""
    project = json.loads((folder / "antt-project.json").read_text(encoding="utf-8"))
    root = project["name"]
    with tempfile.TemporaryDirectory(prefix="antt-find-") as cache:
        def run(*args):
            return subprocess.check_output([antt, *args], env=dict(os.environ, ANTT_CACHE_DIR=cache))

        run("check", "-j", "2", folder)
        modules, identities = {}, {}
        for line in run("print", "--json", cache).splitlines():
            record = json.loads(line)
            if record.get("refused"):
                raise ValueError(record["refused"])
            if record.get("kind") != "module":
                continue
            module = record["module"]
            if record["library"] == root:
                modules[module] = record["names"]
            # In one file two inline scopes may declare the very same spelling.
            # The checked interface carries the stable name and the exact token span.
            identities[module] = (record["library"], {
                tuple(item["span"]): module + "." + item["name"]
                for item in record["interface"]["globals"] if item.get("span")
            })
        if root not in modules:
            raise ValueError("no checked root module")

        visible, types, exports = {root}, {}, {}

        def read_types(module, src):
            library, by_span = identities[module]
            relative = module.removeprefix(library).lstrip(".") or "Lib"
            source = src.joinpath(*relative.split(".")).with_suffix(".antt")
            if not source.is_file():
                source = source.with_suffix("") / "Lib.antt"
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
                    visible.add(module + "." + word.strip("«»"))
                previous = previous[-1:] + [word]
                name = by_span.get(tuple(token["span"]))
                hover = row.get("hover")
                if not name or token["kind"] != "definition" or not hover or not hover.get("declared"):
                    continue
                _, colon, ty = hover["declared"].partition(" : ")
                if colon:
                    types[name] = (word, ty)

        for module in sorted(modules, key=lambda s: (s.count("."), s)):
            read_types(module, folder / project.get("src", "src"))
            if module in visible:
                for item in modules[module]:
                    if item["pub"] and not item["module"]:
                        exports.setdefault(item["name"], (module, item["spelling"]))

        # Resolve types through dependencies, without listing their unrelated exports.
        missing = exports.keys() - types.keys()
        needed = [(module, lib) for module, (lib, spans) in identities.items()
                  if lib != root and any(name in missing for name in spans.values())]
        if needed:
            roots = source_roots(folder)
            for module, lib in needed:
                read_types(module, roots[lib])
        for name, (module, spelling) in exports.items():
            if name in types:
                written, ty = types[name]
                yield module, written if spelling == written.strip("«»") else spelling, ty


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
