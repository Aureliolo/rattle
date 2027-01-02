# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""A second spelling of the same folder: a Mac and Windows find `vendor` by `Vendor` too. `fmt`, `pack`, `add --path` and
`toolchain uninstall` ask the system which folder a name leads to. Where the disk keeps the case, `Vendor` is another folder.

Run: python3 -m unittest discover -s tests -v
"""

import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import test_fmt
import test_toolchain
from test_build import Base, _cwd, write
from test_cargo_rattle import cargo_rattle


def one_folder_for_two_cases():
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "a").mkdir()
        return (Path(folder) / "A").exists()


ONE = one_folder_for_two_cases()


class Fmt(test_fmt.FmtBase):
    link = test_fmt.Links.link

    def formatted(self, path, *argv):
        folder = self.package()
        write(folder / path, test_fmt.MESSY)
        self.assertEqual(self.fmt(folder, *argv or (".",))[0], 0)
        self.assertEqual(self.read(folder / "src/main.rt"), test_fmt.NEAT.encode())
        return self.read(folder / path) == test_fmt.NEAT.encode()

    def test_vendored_packages_and_build_outputs_in_another_case_are_left_alone(self):
        for path in ("Vendor/http/src/lib.rt", "TARGET/debug/gen.rt"):
            with self.subTest(path):
                self.assertEqual(self.formatted(path), not ONE)
                shutil.rmtree(self.work / "hello")

    def test_the_system_says_whether_a_folder_called_Vendor_is_vendor(self):
        """On every system: what a Mac answers for `vendor` if the folder is called `Vendor`, and what Linux does."""
        folder, real = self.package(), os.stat
        vendor, asked = write(folder / "Vendor/lib.rt", test_fmt.MESSY).parent, str(folder / "vendor")
        for answer, text in ((vendor, test_fmt.MESSY), (folder / "not there", test_fmt.NEAT)):
            with self.subTest(answer=answer), mock.patch.object(os, "stat", lambda path, *a, **kw: real(
                    answer if not isinstance(path, int) and os.path.abspath(path) == asked else path, *a, **kw)):
                self.assertEqual(self.fmt(folder, ".")[0], 0)
                self.assertEqual(self.read(vendor / "lib.rt"), text.encode())

    def test_sources_that_are_in_vendor_are_formatted_through_a_link_with_another_name(self):
        """As before, on every system: somebody who keeps sources of their own in `vendor` gives them a name with a link."""
        folder = self.package()
        write(folder / "vendor/lib.rt", test_fmt.MESSY)
        self.link(folder / "own", "vendor", True)
        self.assertEqual(self.fmt(folder, ".")[0], 0)
        self.assertEqual(self.read(folder / "vendor/lib.rt"), test_fmt.NEAT.encode())

    def test_a_folder_that_a_link_called_vendor_leads_to_is_formatted(self):
        folder = self.package()
        write(folder / "own/lib.rt", test_fmt.MESSY)
        self.link(folder / "vendor", "own", True)
        self.assertEqual(self.fmt(folder, ".")[0], 0)
        self.assertEqual(self.read(folder / "own/lib.rt"), test_fmt.NEAT.encode())

    @unittest.skipIf(ONE, "this disk finds `Vendor` by `vendor`")
    def test_a_folder_called_Vendor_that_a_link_called_vendor_leads_to_is_formatted(self):
        folder = self.package()
        write(folder / "Vendor/lib.rt", test_fmt.MESSY)
        self.link(folder / "vendor", "Vendor", True)
        self.assertEqual(self.fmt(folder, ".")[0], 0)
        self.assertEqual(self.read(folder / "Vendor/lib.rt"), test_fmt.NEAT.encode())

    def test_a_link_called_vendor_is_not_followed(self):
        folder = self.package()
        write(folder / "target/packages/lib.rt", test_fmt.MESSY)
        self.link(folder / "vendor", "target/packages", True)
        self.assertEqual(self.fmt(folder, ".")[0], 0)
        self.assertEqual(self.read(folder / "target/packages/lib.rt"), test_fmt.MESSY.encode())


class PackAndAdd(Base):
    link = test_fmt.Links.link

    def hard_link(self, target, link):
        try:
            os.link(target, link)
        except OSError:
            self.skipTest("this disk has no hard links")

    def pack(self, here, folder):
        """What the archive holds that `pack FOLDER` writes into HERE."""
        code, _, err = self.run_in(here, "pack", folder)
        self.assertEqual(code, 0, err)
        with zipfile.ZipFile(here / "hello-0.1.0.zip") as archive:
            return {name.partition("/")[2] for name in archive.namelist()}

    def test_an_archive_does_not_hold_the_one_before_it(self):
        dist = self.project() / "dist"
        dist.mkdir()
        for folder in ("../../hello", "../../HELLO") if ONE else ("../../hello",):
            with self.subTest(folder):
                (dist / "hello-0.1.0.zip").unlink(missing_ok=True)
                first = self.pack(dist, folder)
                self.assertIn("src/main.rt", first)
                self.assertEqual(self.pack(dist, folder), first)

    def test_an_archive_that_the_package_has_by_another_path_is_not_in_the_next(self):
        """On every system: a hard link stands for the folder that is found by two paths, as a mounted one is."""
        folder = self.project()
        first = self.pack(self.work, str(folder))
        (folder / "dist").mkdir()
        self.hard_link(self.work / "hello-0.1.0.zip", folder / "dist/hello-0.1.0.zip")
        write(folder / "hello-0.0.9.zip", "an earlier version, beside the manifest")
        self.assertEqual(self.pack(self.work, str(folder)), first)
        (self.work / "hello-0.1.0.zip").unlink()  # the other name of it stays, in dist
        self.link(folder / "newest.zip", "dist/hello-0.1.0.zip")
        self.assertEqual(self.pack(folder / "dist", str(folder)), first)

    def test_a_version_with_capitals_is_no_other_archive(self):
        """`publish` packs such a version before it says what the index refuses."""
        folder, name = self.project(), "hello-0.1.0-RC1.zip"
        manifest = folder / "Rattle.json"
        write(manifest, manifest.read_text(encoding="utf-8").replace('"0.1.0"', '"0.1.0-RC1"'))
        (folder / "dist").mkdir()
        held = []
        for _ in range(2):
            with _cwd(self.work):
                cargo_rattle.pack_folder(folder)
            with zipfile.ZipFile(self.work / name) as archive:
                held.append(sorted(archive.namelist()))
            if len(held) == 1:
                self.hard_link(self.work / name, folder / "dist" / name)
        self.assertIn("hello-0.1.0-RC1/src/main.rt", held[0])
        self.assertEqual(held[1], held[0])

    def test_other_archives_stay_in_the_package(self):
        folder = self.project()
        write(folder / "data/hello-0.1.0.zip", "not the one that is written")
        write(folder / "data/kept.zip", "kept")
        self.pack(self.work, str(folder))
        self.hard_link(self.work / "hello-0.1.0.zip", folder / "data/copy.zip")
        self.assertLessEqual({"data/hello-0.1.0.zip", "data/kept.zip", "data/copy.zip"}, self.pack(self.work, str(folder)))

    def packages(self, folder):
        return json.loads((folder / "Rattle.json").read_text(encoding="utf-8")).get("packages", {})

    def test_a_program_is_not_added_to_itself(self):
        folder = self.project()
        if not ONE:
            shutil.copytree(folder, self.work / "HELLO")  # another folder there: a package of its own
            write(self.work / "HELLO/Rattle.json", (folder / "Rattle.json").read_text(encoding="utf-8").replace("hello", "other"))
        code, _, err = self.run_in(folder, "add", "--path", "../HELLO")
        self.assertEqual(code, int(ONE), err)
        self.assertEqual("is the folder of the program itself" in err, ONE)
        self.assertEqual(list(self.packages(folder)), [] if ONE else ["other"])

    def test_a_program_is_not_added_to_itself_by_any_second_name(self):
        """On every system: what a Mac answers for `HELLO`, here for a folder that no disk takes for `hello`."""
        folder, real = self.project(), os.stat
        second = self.work / "second"
        shutil.copytree(folder, second)
        with mock.patch.object(os, "stat", lambda path, *a, **kw: real(
                folder if not isinstance(path, int) and os.fspath(path) == str(second) else path, *a, **kw)):
            code, _, err = self.run_in(folder, "add", "--path", "../second")
        self.assertEqual(code, 1)
        self.assertIn("is the folder of the program itself", err)
        self.assertEqual(self.packages(folder), {})
        write(second / "Rattle.json", (folder / "Rattle.json").read_text(encoding="utf-8").replace("hello", "other"))
        code, _, err = self.run_in(folder, "add", "--path", "../second")
        self.assertEqual(code, 0, err)
        self.assertEqual(list(self.packages(folder)), ["other"])


class DiskWithoutNumbers(test_fmt.FmtBase):
    """Some network disks answer 0 for the number of each file: then all would look like one."""

    def setUp(self):
        super().setUp()
        real = os.stat

        def stat(path, *a, **kw):
            info = real(path, *a, **kw)
            return info if a or "dir_fd" in kw or isinstance(path, int) else os.stat_result((info[0], 0, *info[2:10]))
        self.numbers = mock.patch.object(os, "stat", stat)

    def test_only_the_same_name_is_the_same_folder(self):
        folder = self.package()
        for path in ("own/lib.rt", "vendor/http/lib.rt"):
            write(folder / path, test_fmt.MESSY)
        with self.numbers:
            self.assertEqual(self.fmt(folder, ".")[0], 0)
        self.assertEqual(self.read(folder / "own/lib.rt"), test_fmt.NEAT.encode())
        self.assertEqual(self.read(folder / "vendor/http/lib.rt"), test_fmt.MESSY.encode())
        other = self.project("other")
        with self.numbers:
            self.assertEqual(self.run_in(folder, "add", "--path", "../other")[0], 0)
            self.assertIn("is the folder of the program itself", self.run_in(other, "add", "--path", ".")[2])


class Uninstall(test_toolchain.Case):
    def test_the_default_goes_with_its_toolchain_in_another_case(self):
        self.install("dev")
        self.tc("uninstall", "Dev", code=0 if ONE else 1)
        self.assertEqual(self.left_over(), [] if ONE else ["dev"])
        self.assertEqual("no default toolchain" in self.tc("default", code=int(ONE)), ONE)

    def test_the_default_goes_with_its_toolchain_where_the_system_finds_it_by_another_name(self):
        """On every system: what a Mac finds for `Dev`."""
        self.install("dev")
        real = cargo_rattle.toolchain_folder
        with mock.patch.object(cargo_rattle, "toolchain_folder", lambda name: real(name.lower())):
            self.tc("uninstall", "Dev", "DEV")
        self.assertEqual(self.left_over(), [])
        self.assertIn("no default toolchain", self.tc("default", code=1))

    def test_two_spellings_of_one_toolchain_remove_it_once(self):
        self.install("dev")
        self.install("two")
        self.tc("uninstall", "dev", "DEV", code=0 if ONE else 1)
        self.assertEqual(self.left_over(), ["two"] if ONE else ["dev", "two"])

    def test_a_default_that_is_not_there_now_stays_when_another_toolchain_goes(self):
        """Else a command would take some other compiler, where it says now that the default isn't installed."""
        self.install("dev")
        self.install("two")
        shutil.rmtree(self.folder("dev"))
        self.tc("uninstall", "two")
        self.assertEqual(self.tc("default").strip(), "dev")

    def test_a_default_in_another_case_goes_with_its_toolchain(self):
        self.install("dev")
        self.tc("default", "DEV", code=0 if ONE else 1)
        self.tc("uninstall", "dev")
        self.assertIn("no default toolchain", self.tc("default", code=1))

    def test_a_default_that_another_command_chose_during_the_removal_stays(self):
        self.install("two")
        real = os.rename
        for chosen in ("two", "gone"):  # `gone` has no folder: it isn't for this command to clear
            with self.subTest(chosen):
                self.install("dev")
                self.tc("default", "dev")

                def rename(*paths):
                    real(*paths)
                    cargo_rattle.write_default_toolchain(chosen)
                with mock.patch.object(os, "rename", rename):
                    self.tc("uninstall", "dev")
                self.assertEqual(self.left_over(), ["two"])
                self.assertEqual(self.tc("default").strip(), chosen)

    def test_a_default_that_another_command_sets_to_the_toolchain_that_goes_is_cleared(self):
        self.install("dev")
        self.install("two")
        self.tc("default", "two")
        real = os.rename

        def rename(*paths):
            cargo_rattle.write_default_toolchain("dev")
            real(*paths)
        with mock.patch.object(os, "rename", rename):
            self.tc("uninstall", "dev")
        self.assertEqual(self.left_over(), ["two"])
        self.assertIn("no default toolchain", self.tc("default", code=1))

    def test_the_default_stays_when_another_toolchain_goes(self):
        self.need_links()
        built = self.built()
        for name in ("dev", "two", "three"):  # links to one folder are two toolchains
            self.tc("link", name, str(built))
        self.tc("default", "dev")
        self.tc("uninstall", "two")
        self.assertEqual(self.tc("default").strip(), "dev")
        self.tc("uninstall", "dev")
        self.tc("uninstall", "three")  # with no default set
        self.assertEqual(self.left_over(), [])


if __name__ == "__main__":
    unittest.main()
