# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""Keep the release examples on the same crates as the default Bazel programs."""

import ast
import json
import unittest
from pathlib import Path


RATTLE = Path(__file__).resolve().parents[2] / "rattle"


def rule(folder, name):
    # These examples use literal names and dependency lists. Don't evaluate Starlark.
    for statement in ast.parse((folder / "BUILD.bazel").read_text(encoding="utf-8")).body:
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
            call = statement.value
            fields = {kw.arg: kw.value for kw in call.keywords}
            if "name" in fields and ast.literal_eval(fields["name"]) == name:
                return call.func.id, fields
    raise AssertionError(f"No target {name} in {folder}")


class ReleaseExamples(unittest.TestCase):
    def compare(self, project, programs, aliases=()):
        root = RATTLE / "examples" / project
        manifest = root / ("Rattle.json" if project == "exprc" else "Rattle.release.json")
        crates = json.loads(manifest.read_text(encoding="utf-8"))["crates"]
        labels = {"std": "//library/std"}
        folders = {}
        for name, crate in crates.items():
            folder = root / crate["path"]
            if name == "checksum":
                self.assertEqual(crate["path"], "checksum")
                folder = RATTLE / "third_party/adler2/checksum"
            folders[name] = folder
            label = "//" + folder.relative_to(RATTLE).as_posix()
            if folder.name != name:
                label += ":" + name
            if name in aliases:
                kind, fields = rule(root, name)
                self.assertEqual(kind, "alias")
                select = fields["actual"]
                self.assertEqual(select.func.id, "select")
                self.assertEqual(ast.literal_eval(select.args[0])["//conditions:default"], label)
                label = f"//examples/{project}:{name}"
            labels[name] = label
        self.assertTrue(programs.union(aliases).issubset(crates))
        for name, crate in crates.items():
            with self.subTest(project=project, crate=name):
                kind, fields = rule(folders[name], name)
                self.assertEqual(kind, "rattle_binary" if name in programs else "rattle_library")
                deps = ast.literal_eval(fields["deps"]) if "deps" in fields else []
                self.assertEqual([labels[dep] for dep in crate["deps"]], deps)
                self.assertEqual(crate.get("const_eval", False),
                                 ast.literal_eval(fields["const_eval"]) if "const_eval" in fields else False)

    def check_default(self, project, flag, expected):
        # choice.bzl takes the first value without --define. If another value
        # comes first, a config_setting may win over //conditions:default.
        kind, fields = rule(RATTLE / "examples" / project, flag)
        self.assertEqual(kind, "choice")
        self.assertEqual(ast.literal_eval(fields["values"])[0], expected, flag)

    def test_compressor_and_decompressor(self):
        self.check_default("zlib", "variant", "faster")
        self.compare("zlib", {"compress", "decompress"}, {"codec"})

    def test_compiler(self):
        self.compare("exprc", {"cli"})

    def test_renderer_and_claim(self):
        self.check_default("ray_tracer", "kernel", "avx2")
        self.compare("ray_tracer", {"demo", "claim"}, {"width", "machine"})
