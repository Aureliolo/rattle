# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path
import shutil
import tempfile
import unittest

from find_lemma import declarations, matches, parts, search


class Conclusion(unittest.TestCase):
    def test_only_the_conclusion_counts(self):
        ty = "{A : Type 0} → (f : A → A) → length (x ++ y) ≡ length x + length y"
        found, missed = search([("std.List", "length-append", ty)], ["length (_ ++ _) ≡ _", "Type _"])
        self.assertEqual([row[1:] for row in found], [("std.List", "length-append", ty)])
        self.assertFalse(missed)

    def test_wildcard_takes_whole_groups_and_respects_token_boundaries(self):
        def fits(shape, text):
            return matches(parts(shape), parts(text))
        self.assertTrue(fits("_ ≡ _", "(a → b) ≡ (f (x + y))"))
        self.assertTrue(fits("length (_) ≡ _", "length (a ++ b) ≡ z"))
        self.assertFalse(fits("_ ≡ _", "(a ≡ b) → c"))
        self.assertFalse(fits("length _ ≡ _", "length ≡ x"))
        self.assertFalse(fits("length _ ≡ _", "take_length a ≡ b"))
        self.assertFalse(fits("_ _", "(x)"))

    def test_the_order_does_not_depend_on_the_cache(self):
        rows = [("b", "long", "x ≡ one + one"), ("c", "q", "a ≡ b"), ("a", "p", "a ≡ b")]
        self.assertEqual([r[2] for r in search(rows, ["_ ≡ _"])[0]], ["p", "q", "long"])
        for bad in ("", "( _ ]", "a ( b"):
            with self.assertRaises(ValueError):
                parts(bad)

    @unittest.skipUnless(shutil.which("antt"), "requires antt on PATH")
    def test_a_private_module_only_contributes_the_names_reexported_by_the_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "src").mkdir()
            (folder / "antt-project.json").write_text('{"name":"tiny"}', encoding="utf-8")
            (folder / "src/Lib.antt").write_text("mod Private\npub from tiny.Private use one as chosen\n", encoding="utf-8")
            (folder / "src/Private.antt").write_text(
                "pub data Bit : Type 0 where\n  off : Bit\n  on : Bit\n"
                "pub one : Bit → Bit\none b = b\npub hidden : Bit → Bit\nhidden b = b\n", encoding="utf-8")
            self.assertEqual(list(declarations(folder.absolute(), "antt")), [("tiny", "chosen", "Bit → Bit")])

    @unittest.skipUnless(shutil.which("antt"), "requires antt on PATH")
    def test_export_identity_not_the_last_declaration_with_this_spelling(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            dep = folder / "other"
            dep.mkdir()
            (dep / "antt-project.json").write_text('{"name":"dep","src":"."}', encoding="utf-8")
            (dep / "Lib.antt").write_text(
                "pub data Bit : Type 0 where\n  low : Bit\npub one : Bit → Bit\none x = x\n"
                "pub extra : Bit → Bit\nextra x = x\n", encoding="utf-8")
            (folder / "src").mkdir()
            (folder / "antt-project.json").write_text(
                '{"name":"tiny","mounts":{"dep":"other"}}', encoding="utf-8")
            (folder / "src/Lib.antt").write_text(
                "pub from dep use one as chosen\nfrom dep use Bit\npub keep : Bit → Bit\nkeep x = x\n"
                "pub «elim» : Bit → Bit\n«elim» x = x\nmod Inner where\n  keep : Type 0 → Type 0\n  keep t = t\n",
                encoding="utf-8")
            self.assertCountEqual(declarations(folder, "antt"), [
                ("tiny", "keep", "Bit → Bit"), ("tiny", "chosen", "Bit → Bit"), ("tiny", "«elim»", "Bit → Bit"),
            ])
