# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Run the bootstrap schedule with small stand-ins for its expensive steps.

A supplied AnTT must replace only its Cargo build, and the last two stages
must still agree before the compiler is installed.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


BOOTSTRAP = Path(__file__).resolve().parents[2] / "rattle/bootstrap.sh"
STEPS = r'''
export PATH=$PWD/build/cargo/release:$PATH
image=build/cargo/image
build_antt() {
  echo "cargo $*" >> "$EVENTS"
  install -Dm755 "$DEFAULT_ANTT" build/cargo/release/antt
}
generate_sources() { antt --version >> "$EVENTS"; }
compile_with_antt() { echo compile_with_antt >> "$EVENTS"; }
compile() { echo compile >> "$EVENTS"; }
compile_with_prover() { echo compile_with_prover >> "$EVENTS"; }
build_image() { echo image >> "$EVENTS"; }
optimize() {
  echo "optimize $2" >> "$EVENTS"
  if [ "${DIFFER:-}" = 1 ] && [ "$2" = build/stage5 ]; then
    echo different > "$2/difference"
  fi
}
link() { echo compiler > "$2/$3"; }
'''


@unittest.skipUnless(sys.platform == "linux" and shutil.which("bash"), "needs Linux, Bash and GNU tools")
class BootstrapAnTT(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="bootstrap-antt-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.rattle = self.root / "rattle"
        (self.rattle / "bootstrap/mounts").mkdir(parents=True)
        shutil.copyfile(BOOTSTRAP, self.rattle / "bootstrap.sh")
        (self.rattle / "bootstrap/steps.sh").write_text(STEPS)
        mounts = self.rattle / "bootstrap/mounts/generate.sh"
        mounts.write_text("#!/bin/sh\nexit 0\n")
        mounts.chmod(0o755)
        self.default = self.executable("default-antt", "built")
        self.supplied = self.executable("supplied antt", "supplied")
        self.events = self.root / "events"

    def executable(self, name, message):
        path = self.root / name
        path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{message}'\n")
        path.chmod(0o755)
        return path

    def run_bootstrap(self, supplied=None, differ=False, compiler=None):
        env = dict(os.environ)
        env.pop("RATTLE_BOOTSTRAP_ANTT", None)
        env.pop("RATTLE_IMAGE_CACHE", None)
        env.pop("DIFFER", None)
        env.update(EVENTS=str(self.events), DEFAULT_ANTT=str(self.default))
        if supplied is not None:
            env["RATTLE_BOOTSTRAP_ANTT"] = str(supplied)
        if differ:
            env["DIFFER"] = "1"
        command = ["bash", str(self.rattle / "bootstrap.sh")]
        if compiler is not None:
            command.append(str(compiler))
        return subprocess.run(command, cwd=self.root,
                              env=env, capture_output=True, text=True)

    def read_events(self):
        return self.events.read_text().splitlines() if self.events.exists() else []

    def test_default_builds_antt_and_runs_the_whole_schedule(self):
        done = self.run_bootstrap()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("cargo antt", self.read_events())
        self.assertIn("built", self.read_events())
        self.assertIn("Stages 4 and 5 are equal", done.stdout)
        self.assertTrue((self.rattle / "build/rattle").exists())

    def test_supplied_antt_is_used_instead_of_cargo(self):
        done = self.run_bootstrap(self.supplied)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("supplied", self.read_events())
        self.assertFalse(any(event.startswith("cargo ") for event in self.read_events()))
        self.assertIn("compile_with_antt", self.read_events())
        self.assertIn("optimize build/stage5", self.read_events())
        self.assertIn("Stages 4 and 5 are equal", done.stdout)
        self.assertTrue((self.rattle / "build/rattle.given-antt").exists())

    def test_a_failed_supplied_antt_leaves_a_trace_before_stage_zero(self):
        self.supplied.write_text("#!/bin/sh\nexit 1\n")
        done = self.run_bootstrap(self.supplied)
        self.assertNotEqual(done.returncode, 0)
        self.assertTrue((self.rattle / "build/rattle.given-antt").exists())

    def test_a_failed_fresh_build_keeps_the_trace_for_the_old_compiler(self):
        self.assertEqual(self.run_bootstrap(self.supplied).returncode, 0)
        old = self.rattle / "build/rattle"
        old.write_text("old compiler")
        self.default.write_text("#!/bin/sh\nexit 1\n")
        done = self.run_bootstrap(compiler=old)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(old.read_text(), "old compiler")
        self.assertTrue((self.rattle / "build/rattle.given-antt").exists())

    def test_a_fresh_build_removes_the_trace_only_after_installing_the_compiler(self):
        self.assertEqual(self.run_bootstrap(self.supplied).returncode, 0)
        old = self.rattle / "build/rattle"
        old.write_text("old compiler")
        done = self.run_bootstrap(differ=True, compiler=old)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(old.read_text(), "old compiler")
        self.assertTrue((self.rattle / "build/rattle.given-antt").exists())
        done = self.run_bootstrap(compiler=old)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(old.read_text(), "compiler\n")
        self.assertFalse((self.rattle / "build/rattle.given-antt").exists())

    def test_a_relative_path_is_resolved_from_the_callers_folder(self):
        done = self.run_bootstrap(self.supplied.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("supplied", self.read_events())

    def test_a_relative_filename_can_start_with_a_dash(self):
        supplied = self.executable("-antt", "supplied")
        done = self.run_bootstrap(supplied.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("supplied", self.read_events())

    def test_antt_can_already_be_at_the_install_path(self):
        installed = self.rattle / "build/cargo/release/antt"
        installed.parent.mkdir(parents=True)
        shutil.copyfile(self.supplied, installed)
        installed.chmod(0o755)
        done = self.run_bootstrap(installed)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("supplied", self.read_events())

    def test_a_supplied_antt_can_be_used_with_a_supplied_compiler(self):
        done = self.run_bootstrap(self.supplied, compiler=self.default)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("supplied", self.read_events())
        self.assertIn("compile", self.read_events())
        self.assertNotIn("compile_with_antt", self.read_events())
        self.assertFalse(any(event.startswith("cargo ") for event in self.read_events()))
        self.assertIn("Stages 4 and 5 are equal", done.stdout)

    def test_bad_inputs_fail_before_removing_an_existing_compiler(self):
        old = self.rattle / "build/rattle"
        old.parent.mkdir()
        old.write_text("old compiler")
        plain = self.root / "not executable"
        plain.write_text("plain file")
        for path in (self.root / "missing", plain, self.root):
            with self.subTest(path=path):
                old.write_text("old compiler")
                done = self.run_bootstrap(path)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("RATTLE_BOOTSTRAP_ANTT must name an executable file", done.stderr)
                self.assertEqual(old.read_text(), "old compiler")
                self.assertEqual(self.read_events(), [])

    def test_the_log_says_which_antt_was_taken(self):
        done = self.run_bootstrap(self.supplied)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"Using AnTT from {self.supplied.resolve()}", done.stdout)
        done = self.run_bootstrap()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("Using AnTT", done.stdout)

    def test_an_empty_variable_builds_antt(self):
        done = self.run_bootstrap("")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("cargo antt", self.read_events())
        self.assertFalse((self.rattle / "build/rattle.given-antt").exists())

    def test_only_a_supplied_compiler_gets_the_lighter_profile(self):
        done = self.run_bootstrap(compiler=self.default)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("cargo antt --config profile.release.lto=false --config profile.release.codegen-units=16", self.read_events())

    def test_a_supplied_antt_does_not_bypass_the_final_comparison(self):
        done = self.run_bootstrap(self.supplied, differ=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse((self.rattle / "build/rattle").exists())
        self.assertIn("optimize build/stage5", self.read_events())


if __name__ == "__main__":
    unittest.main()
