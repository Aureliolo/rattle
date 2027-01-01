# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""The optional Nix check builds the release package and reports a failed build as failed."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import workflow_rules as W


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/nix.yml"


class NixWorkflow(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def test_it_keeps_the_repository_workflow_rules(self):
        self.assertEqual(W.problems(WORKFLOW.name, self.text), [])

    def test_automatic_runs_cover_packaging_inputs_without_every_compiler_edit(self):
        for event in ("pull_request", "push"):
            block = re.search(rf"^  {event}:\n((?:    .*\n)+)", self.text, re.M).group(1)
            for path in ("flake.nix", "flake.lock", "antt/Cargo.toml", "antt/**/Cargo.toml", "antt/Cargo.lock", "antt/rust-toolchain.toml",
                         "antt/**/.cargo/**", "rattle/.bazelversion", "rattle/bootstrap.sh", "rattle/bootstrap/**", "rattle/bazel/rust.bzl",
                         "rattle/third_party/llvm-libc/bootstrap/image/memory.rs", "rattle/third_party/llvm-libc/LICENSE.TXT",
                         "LICENSE", "NOTICE", ".github/workflows/nix.yml"):
                self.assertIn(f"      - {path}\n", block)
            for broad in ("antt/**", "rattle/**", "x86-model/**"):
                self.assertNotIn(f"      - {broad}\n", block)
        self.assertIn("    branches: [main]", self.text)
        self.assertIn("  workflow_dispatch:", self.text)
        self.assertIn("  schedule:", self.text)

    def test_shared_store_cache_is_only_read_and_written_on_main(self):
        step = next(block for block in self.text.split("\n      - ") if "uses: nix-community/cache-nix-action@" in block)
        self.assertIn("if: ${{ github.event_name != 'pull_request' && github.ref == 'refs/heads/main' }}", step)
        self.assertIn("save: true", step)
        self.assertIn("hashFiles('flake.lock')", step)
        self.assertIn("hashFiles('flake.nix')", step)
        self.assertIn("${{ steps.bootstrap.outputs.antt }}", step)
        self.assertNotIn("github.sha", step)
        bootstrap = next(block for block in self.text.split("\n      - ") if "id: bootstrap" in block)
        self.assertIn("if: ${{ github.event_name != 'pull_request' && github.ref == 'refs/heads/main' }}", bootstrap)
        self.assertIn("nix eval --raw .#rattle-from-release.RATTLE_BOOTSTRAP_ANTT --no-update-lock-file", bootstrap)
        self.assertIn("keep-outputs = true", self.text)
        self.assertIn("keep-derivations = true", self.text)

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "needs Bash")
    def test_cache_identity_tracks_antt_instead_of_the_compiler_commit(self):
        script = next(body for _, body in W.run_blocks(self.text) if "nix eval --raw .#rattle-from-release.RATTLE_BOOTSTRAP_ANTT" in body)
        with tempfile.TemporaryDirectory(prefix="nix-cache-key-") as directory:
            root = Path(directory)
            nix = root / "nix"
            nix.write_text('#!/bin/sh\nprintf "%s\\n" "$PREPARED_ANTT"\n')
            nix.chmod(0o755)
            identities = []
            for index, (antt, commit) in enumerate((("first-antt", "commit-a"), ("first-antt", "commit-b"), ("second-antt", "commit-b"))):
                output = root / f"output-{index}"
                env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", PREPARED_ANTT=f"/nix/store/{antt}/bin/antt",
                           GITHUB_SHA=commit, GITHUB_OUTPUT=str(output))
                done = subprocess.run(["bash", "-euo", "pipefail", "-c", script], env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(done.returncode, 0, done.stderr)
                identities.append(output.read_text())
            self.assertEqual(identities[0], identities[1])
            self.assertNotEqual(identities[1], identities[2])

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "needs Bash and POSIX processes")
    def test_build_failure_survives_resource_reporting_and_success_runs_the_binary(self):
        script = next(body for _, body in W.run_blocks(self.text) if "nix build .#rattle-from-release" in body)
        for build_status, trace in ((19, True), (0, False), (0, True)):
            status = build_status or (0 if trace else 1)
            with self.subTest(build_status=build_status, trace=trace), tempfile.TemporaryDirectory(prefix="nix-ci-") as directory:
                root = Path(directory)
                tools = root / "tools"
                tools.mkdir()
                # No Nix build or dependency on the host's memory tools in this scheduling test.
                commands = {
                    "nix": f'#!/bin/sh\nprintf "%s\\n" "$*" > "$ARGS"\nexit {build_status}\n',
                    "free": "#!/bin/sh\necho memory-sample\n",
                    "df": "#!/bin/sh\necho disk-sample\n",
                    "sleep": "#!/bin/sh\nexec /bin/sleep 0.05\n",
                }
                for name, content in commands.items():
                    path = tools / name
                    path.write_text(content)
                    path.chmod(0o755)
                binary = root / "result/bin/rattle"
                binary.parent.mkdir(parents=True)
                binary.write_text("#!/bin/sh\necho smoke-check-ran\n")
                binary.chmod(0o755)
                if trace:
                    binary.with_name("rattle.given-antt").touch()
                summary = root / "summary"
                args = root / "args"
                env = dict(os.environ, PATH=f"{tools}:{os.environ['PATH']}", RUNNER_TEMP=directory,
                           GITHUB_STEP_SUMMARY=str(summary), ARGS=str(args))
                done = subprocess.run(["bash", "-euo", "pipefail", "-c", script], cwd=root, env=env,
                                      capture_output=True, text=True, timeout=10)
                self.assertEqual(done.returncode, status, done.stderr)
                self.assertEqual(args.read_text().strip().split(), ["build", ".#rattle-from-release", "--cores", "4", "--max-jobs", "1", "--no-update-lock-file", "--print-build-logs"])
                self.assertIn(f"exit {status},", summary.read_text())
                self.assertEqual("smoke-check-ran" in summary.read_text(), status == 0)
                self.assertGreaterEqual(done.stdout.count("memory-sample"), 2)
                self.assertGreaterEqual(done.stdout.count("disk-sample"), 2)


if __name__ == "__main__":
    unittest.main()
