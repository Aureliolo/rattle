# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""`prove` reads the .antt files of specs/, lemmas/ and proofs/. One in another folder of the crate, such as `spec/`, is
in no step, and the verdict can still be yes. One line names each such folder (#1627).

Run: python3 -m unittest test_prove_unread -v
"""

import json
import os
import unittest
from pathlib import Path
from unittest import mock

import test_prove
from test_build import write
from test_cargo_rattle import cargo_rattle


def warnings(err):
    return [line for line in err.splitlines() if line.startswith("warning: unchecked .antt files at ")]


class Unread(test_prove.ProveBase):
    def lib(self, files):
        return self.package(self.work / "p", {"sift": ("lib", ["std"], files)})

    def at_root(self, files, **crates):
        """A package with the crate `sift` in its own folder, as `new` makes it, and CRATES below."""
        pkg = self.work / "p"
        entries = {"sift": {"path": ".", "deps": ["std"]}, **{name: {"path": path, "deps": ["std"]} for name, path in crates.items()}}
        for folder in (".", *crates.values()):
            write(pkg / folder / "src/lib.rt", "fn f() {}\n")
        for rel, text in files.items():
            write(pkg / rel, text)
        write(pkg / "Rattle.json", json.dumps({"name": "sift", "version": "0.1.0", "crates": entries}))
        return pkg

    def told(self, pkg, *extra):
        """The names in the warning of a proof that says yes, in order, each with its hint, or [] without a warning."""
        status, _, err = self.prove(pkg, *extra)
        self.assertEqual(status, 0, err)
        self.assertRegex(err, "Proved .*`sift`")
        lines = warnings(err)
        self.assertLessEqual(len(lines), 1, err)
        return lines[0].removeprefix("warning: unchecked .antt files at ").split(": `prove` reads ")[0].split(", ") if lines else []

    def test_a_misspelled_folder_is_named_with_the_right_name_and_the_verdict_stays(self):
        pkg = self.lib({"spec/Lib.antt": "-- s\n", "proofs/Lib.antt": "-- p\n"})
        self.assertEqual(self.told(pkg), ['"crates/sift/spec/" (did you mean specs/?)'])
        for command, _ in self.exec.calls:  # it is true: no step was given the file
            self.assertFalse([word for word in command if "spec/" in word], command)

    def test_each_name_that_is_close_has_a_hint_and_another_has_none(self):
        for name, meant in (("spec", "specs"), ("Specs", "specs"), ("lemma", "lemmas"), ("proof", "proofs"), ("Proof", "proofs"), ("prooofs", "proofs")):
            self.assertEqual(cargo_rattle.unread_hint(name + "/"), " (did you mean %s/?)" % meant)
        for name in ("tests/", "docs/", "examples/", "theory/", "spec.antt"):
            self.assertEqual(cargo_rattle.unread_hint(name), "")

    def test_any_folder_is_named_once_however_deep_its_files_are_and_a_file_by_itself(self):
        pkg = self.at_root({"docs/a/b/One.antt": "x", "docs/a/Two.antt": "x", "docs/Three.antt": "x", "Lib.antt": "x", "proof/Lib.antt": "x"})
        self.assertEqual(self.told(pkg), ['"Lib.antt"', '"docs/"', '"proof/" (did you mean proofs/?)'])

    def test_a_correct_package_has_no_warning(self):
        pkg = self.at_root({"specs/Lib.antt": "x", "specs/Deep/Er.antt": "x", "lemmas/Small.antt": "x", "proofs/Lib.antt": "x", "src/text.antt": "x",
                            "README.md": "x", "docs/guide.md": "x", "spec/README.md": "x", "tests/data.txt": "x"})
        self.assertEqual(self.told(pkg), [])

    def test_what_belongs_to_others_is_passed_by(self):
        pkg = self.at_root({"crates/low/specs/Lib.antt": "x", "vendor/dep-1.0.0/Rattle.json": "{}", "vendor/dep-1.0.0/specs/Lib.antt": "x",
                            ".git/Lib.antt": "x", ".venv/a/Lib.antt": "x", "node_modules/a/Lib.antt": "x", "target/other/Lib.antt": "x"}, low="crates/low")
        self.assertEqual(self.told(pkg), [])
        write(pkg / "crates/low/spec/Lib.antt", "x")  # the control: the crate below is looked at as itself
        self.assertEqual(self.told(pkg), ['"crates/low/spec/" (did you mean specs/?)'])

    def test_a_loose_file_beside_a_crate_does_not_hide_its_proofs(self):
        pkg = self.at_root({"crates/Loose.antt": "x", "crates/low/proofs/Lib.antt": "-- proof"}, low="crates/low")
        status, _, err = self.prove(pkg)
        self.assertEqual(status, 0, err)
        self.assertTrue(any(word.replace(os.sep, "/").endswith("/low/proofs/Lib.antt")
                            for i in range(len(self.exec.calls)) for word in self.exec.words(i, "--antt")))
        self.assertIn('warning: unchecked .antt files at "crates/": `prove` reads', err)

    def test_a_file_beside_the_manifest_is_named_on_its_own(self):
        self.assertEqual(self.told(self.at_root({"Loose.antt": "x"})), ['"Loose.antt"'])

    def test_a_folder_named_specs_further_in_is_not_read_either(self):
        self.assertEqual(self.told(self.at_root({"docs/specs/Lib.antt": "x"})), ['"docs/"'])

    def test_a_folder_that_can_not_be_read_is_passed_by(self):
        pkg = self.at_root({"shut/Lib.antt": "x", "spec/Lib.antt": "x"})
        real = os.scandir

        def scandir(path="."):
            if Path(path) == pkg / "shut":
                raise PermissionError(13, "shut")
            return real(path)
        with mock.patch.object(os, "scandir", scandir):
            self.assertEqual(cargo_rattle.unread_proofs(pkg, {pkg}), ["spec/"])

    def test_a_path_of_80_characters_is_whole(self):
        self.assertEqual(self.told(self.at_root({"y" * 79 + "/Lib.antt": "x"})), ['"%s/"' % ("y" * 79)])

    def test_long_paths_keep_the_folder_names(self):
        low = "crates/" + "x" * 90
        pkg = self.at_root({low + "/spec/Lib.antt": "x", low + "/proof/Lib.antt": "x"}, low=low)
        self.assertEqual(self.told(pkg), ['..."%s/proof/" (did you mean proofs/?)' % ("x" * 73),
                                          '..."%s/spec/" (did you mean specs/?)' % ("x" * 74)])

    def test_a_deep_tree_does_not_need_a_call_per_folder(self):
        pkg = self.at_root({})
        here = pkg / "vendor"
        here.mkdir()
        try:
            for _ in range(1010):  # past the recursion limit of Python 3.11
                try:
                    (here / "a").mkdir()
                except OSError as error:
                    self.skipTest(str(error))
                here = here / "a"
            write(here / "Lib.antt", "x")
            self.assertEqual(self.told(pkg), ['"vendor/"'])
        finally:
            if os.path.isfile(here / "Lib.antt"):  # `Path.is_file` raises for a path that is too long, up to Python 3.13
                (here / "Lib.antt").unlink()
            while here != pkg:
                here.rmdir()
                here = here.parent

    def test_the_copies_in_a_target_folder_of_another_name_are_no_files_of_the_crate(self):
        pkg = self.at_root({"specs/Lib.antt": "x", "target/copies/Lib.antt": "x"})
        self.assertEqual(self.told(pkg, "--target-dir", str(pkg / "out")), [])
        self.assertTrue(list((pkg / "out").rglob("Lib.antt")))
        self.assertEqual(self.told(pkg, "--target-dir", str(pkg / "out")), [])
        self.assertEqual(self.told(pkg), [])

    def test_a_library_and_a_program_in_one_folder_give_it_once(self):
        pkg = self.at_root({"spec/Lib.antt": "x", "src/main.rt": "fn main() {}\n"})
        self.assertEqual(self.told(pkg), ['"spec/" (did you mean specs/?)'])

    def test_the_folders_of_another_package_are_named_only_if_you_name_the_package(self):
        self.package(self.work / "dep", {"dep": ("lib", ["std"], {"spec/Lib.antt": "x"})}, name="dep")
        pkg = self.package(self.work / "p", {"sift": ("lib", ["std", "dep"], {})})
        manifest = json.loads((pkg / "Rattle.json").read_text(encoding="utf-8"))
        write(pkg / "Rattle.json", json.dumps({**manifest, "packages": {"dep": {"version": "0.1.0", "path": "../dep"}}}))
        self.assertEqual(self.told(pkg), [])
        told = self.told(pkg, "-p", "dep")
        self.assertEqual(len(told), 1)
        # Windows has `\\`, which the quoted name shows twice.
        self.assertRegex(told[0].replace("\\\\", "/"), r'dep/crates/dep/spec/" \(did you mean specs/\?\)$')

    def test_at_most_five_names_then_and_n_more(self):
        told = self.told(self.at_root({"f%d/Lib.antt" % i: "x" for i in range(8)}))
        self.assertEqual(told, ['"f%d/"' % i for i in range(5)] + ["and 3 more"])

    def test_a_name_with_control_characters_is_shown_as_text(self):
        pkg = self.at_root({})
        try:
            write(pkg / "x\x1b[2J\u202ey/Lib.antt", "x")
        except (OSError, ValueError):
            self.skipTest("this disk takes no such name")
        status, _, err = self.prove(pkg)
        self.assertEqual((status, len(warnings(err))), (0, 1), err)
        self.assertNotIn("\x1b", err)
        self.assertNotIn("\u202e", err)

    def test_a_link_is_not_followed(self):
        pkg = self.at_root({})
        write(self.work / "elsewhere/Lib.antt", "x")
        try:
            os.symlink(self.work / "elsewhere", pkg / "spec", target_is_directory=True)
            os.symlink(pkg, pkg / "round", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("no symbolic links here")
        self.assertEqual(self.told(pkg), [])

    def test_json_has_them_in_the_left_out_line_with_the_other_files(self):
        pkg = self.lib({"spec/Lib.antt": "x", "Old.antt": "x", "proofs/notes.md": "x"})
        status, out, err = self.prove(pkg, "--message-format", "json")
        self.assertEqual(status, 0, err)
        self.assertEqual(len(warnings(err)), 1, err)  # the line for a person stays
        lines = [json.loads(line) for line in out.splitlines()]
        left = [line for line in lines if line["reason"] == "left-out"]
        self.assertEqual(len(left), 1, lines)
        self.assertEqual(left[0]["count"], 3)
        self.assertEqual(left[0]["files"], [
            {"file": "crates/sift/Old.antt", "kind": "file", "hint": "not read: not in specs/, lemmas/ or proofs/"},
            {"file": "crates/sift/spec", "kind": "folder", "hint": "not read: not in specs/, lemmas/ or proofs/ (did you mean specs/?)"},
            {"file": "crates/sift/proofs/notes.md", "kind": "file", "hint": None}])
        self.assertEqual(lines[-1]["left_out"], 3)


if __name__ == "__main__":
    unittest.main()
