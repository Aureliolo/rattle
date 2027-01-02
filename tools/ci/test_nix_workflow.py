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
                         ".github/workflows/nix.yml"):
                self.assertIn(f"      - {path}\n", block)
            for broad in ("antt/**", "rattle/**", "x86-model/**", "LICENSE", "NOTICE"):
                self.assertNotIn(f"      - {broad}\n", block)
        self.assertIn("    branches: [main]", self.text)
        self.assertIn("  workflow_dispatch:", self.text)
        self.assertIn("  schedule:", self.text)

    def test_it_uses_ubuntu_nix_without_extra_actions_or_a_shared_cache(self):
        actions = re.findall(r"(?m)^\s+- uses: (\S+)", self.text)
        self.assertEqual(len(actions), 1)
        self.assertTrue(actions[0].startswith("actions/checkout@"))
        install = next(body for _, body in W.run_blocks(self.text) if "apt-get install" in body)
        self.assertIn("sudo apt-get install --yes nix-bin nix-setup-systemd", install)
        self.assertIn('sudo usermod -aG nix-users "$USER"', install)
        self.assertIn("experimental-features = nix-command flakes", install)
        self.assertIn("sandbox = true", install)
        self.assertIn("sudo systemctl restart nix-daemon.service", install)
        self.assertNotIn("primary-key:", self.text)
        self.assertNotIn("keep-outputs", self.text)
        evaluate = next(body for _, body in W.run_blocks(self.text) if "nix flake check" in body)
        self.assertEqual(evaluate.strip(), "sg nix-users -c 'nix flake check --no-build --no-update-lock-file'")

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "needs Bash and POSIX processes")
    def test_build_failure_survives_reporting_and_success_runs_stub_smoke_commands(self):
        bash = shutil.which("bash")
        script = next(body for _, body in W.run_blocks(self.text) if "nix build .#rattle-from-release" in body)
        for build_status, trace, final_df_fails in ((19, True, False), (43, True, True), (0, False, False), (0, True, True), (0, True, False)):
            status = build_status or (0 if trace else 1)
            with self.subTest(build_status=build_status, trace=trace, final_df_fails=final_df_fails), tempfile.TemporaryDirectory(prefix="nix-ci-") as directory:
                root = Path(directory)
                tools = root / "tools"
                tools.mkdir()
                # Stub every external command; this tests shell scheduling, not a compiler build.
                commands = {
                    "sg": '#!/bin/sh\nprintf "%s\\n" "$@" > "$SG_ARGS"\n[ "$1" = nix-users ] && [ "$2" = -c ] || exit 2\nexec /bin/sh -c "$3"\n',
                    "nix": f'#!/bin/sh\nprintf "%s\\n" "$*" > "$ARGS"\nexit {build_status}\n',
                    "date": "#!/bin/sh\necho time-sample\n",
                    "free": "#!/bin/sh\necho memory-sample\n",
                    "df": "#!/bin/sh\necho disk-sample\n",
                    "sleep": "#!/bin/sh\nexec /bin/sleep 0.05\n",
                    "sha256sum": '#!/bin/sh\nprintf "fixture-sha256 %s\\n" "$1"\n',
                    "tee": '''#!/bin/sh
[ "$1" = -a ] || exit 2
while IFS= read -r line; do
  printf '%s\\n' "$line"
  printf '%s\\n' "$line" >> "$2"
done
''',
                }
                if final_df_fails:
                    commands["df"] = '''#!/bin/sh
if [ -f "$DF_CALLED" ]; then
  echo disk-sample-failed >&2
  exit 1
fi
: > "$DF_CALLED"
echo disk-sample
'''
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
                sg_args = root / "sg-args"
                env = dict(os.environ, PATH=str(tools), RUNNER_TEMP=directory,
                           GITHUB_STEP_SUMMARY=str(summary), ARGS=str(args), SG_ARGS=str(sg_args), DF_CALLED=str(root / "df-called"))
                done = subprocess.run([bash, "-euo", "pipefail", "-c", script], cwd=root, env=env,
                                      capture_output=True, text=True, timeout=10)
                self.assertEqual(done.returncode, status, done.stderr)
                self.assertTrue(sg_args.is_file(), "the build must explicitly activate the Nix socket group")
                self.assertEqual(sg_args.read_text().splitlines(), ["nix-users", "-c", "nix " + args.read_text().strip()])
                self.assertEqual(args.read_text().strip().split(), ["build", ".#rattle-from-release", "--cores", "4", "--max-jobs", "1", "--no-update-lock-file", "--print-build-logs"])
                self.assertIn(f"exit {status},", summary.read_text())
                self.assertEqual("smoke-check-ran" in summary.read_text(), status == 0)
                self.assertEqual("fixture-sha256 result/bin/rattle" in summary.read_text(), status == 0)
                self.assertGreaterEqual(done.stdout.count("memory-sample"), 2)
                self.assertGreaterEqual(done.stdout.count("disk-sample"), 1 if final_df_fails else 2)
                self.assertEqual("disk-sample-failed" in done.stderr, final_df_fails)


if __name__ == "__main__":
    unittest.main()
