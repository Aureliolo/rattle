# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""stack_fuzz_night.py and its workflow, nightly-stack-fuzz.yml. No network, no clang: each `run.sh` here is a stand-in."""
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stack_fuzz_night as S  # noqa: E402
import workflow_rules as W  # noqa: E402
from test_free_night import NightShape  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TARGET = '#[unsafe(no_mangle)]\npub extern "C" fn LLVMFuzzerTestOneInput(data: *const u8, size: usize) -> i32 { 0 }\n'
INPUT = "the-input-of-a-find"
# What a run.sh does around the part that differs: `here` is the folder of the target.
START = 'here=$FUZZ_OUT/$1; mkdir -p "$here/corpus"; echo "INFO: Seed: 12"\n'
GOOD = START + 'echo new > "$here/corpus/new"; echo "#7 DONE cov: 3"; echo "Done 7 runs in $2 second(s)"\n'


class Fuzz(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="stack-fuzz-")
        self.addCleanup(folder.cleanup)
        self.stack, self.out = Path(folder.name) / "stack", Path(folder.name) / "out"

    def add(self, crate, script, *names):
        folder = self.stack / crate / "fuzz"
        folder.mkdir(parents=True)
        for name in names:
            (folder / f"{name}.rs").write_text(TARGET, encoding="utf-8")
        if script is not None:
            (folder / "run.sh").write_text("set -eu\n" + script, encoding="utf-8")
        return folder

    def night(self, *more):
        """-> (exit status, what it and all that it started printed on both streams)."""
        call = "import pathlib, sys, stack_fuzz_night as S; sys.exit(S.main(sys.argv[2:], pathlib.Path(sys.argv[1])))"
        done = subprocess.run([sys.executable, "-B", "-c", call, str(self.stack), "--out", str(self.out), "--minutes", "0.1", "--jobs", "2", *more],
                              cwd=Path(S.__file__).parent, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
        return done.returncode, done.stdout

    def fails(self, script, why):
        """One target with that script fails for that reason, and nothing that it was given is shown or kept in its corpus."""
        self.add("a", script, "one")
        kept = self.out / "a/one/corpus/old"
        kept.parent.mkdir(parents=True)
        kept.write_text("old", encoding="utf-8")
        status, said = self.night()
        self.assertEqual(status, 1)
        self.assertIn(f"| **{why}** |", said)
        self.assertEqual("    sh stack/a/fuzz/run.sh one 3600" in said, why != S.NO_START)
        self.assertEqual("The input is not shown" in said, why != S.NO_START)
        self.assertNotIn(INPUT, said)
        self.assertEqual(os.listdir(kept.parent), ["old"])
        return said


class Targets(Fuzz):
    def test_each_fuzz_folder_of_the_stack_is_read(self):
        """Against git's own list, so that a folder that the search misses is named."""
        listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "stack/*/fuzz/*.rs"], capture_output=True, text=True).stdout.split()
        if not listed:
            self.skipTest("no git here to ask which files there are")
        self.assertEqual(sorted(f"stack/{crate}/fuzz/{name}.rs" for crate, name in S.targets(ROOT / "stack")), sorted(listed))

    def test_a_new_target_needs_no_list(self):
        self.add("b", GOOD, "two", "one")
        self.add("deep/a", GOOD, "one")
        self.assertEqual(S.targets(self.stack), [("b", "one"), ("b", "two"), ("deep/a", "one")])
        self.assertEqual(self.night("--list"), (0, "b one\nb two\ndeep/a one\n"))
        self.assertFalse(self.out.exists())

    def test_a_file_that_targets_share_is_no_target(self):
        (self.add("a", GOOD, "one") / "shared.rs").write_text("pub fn help() {}\n", encoding="utf-8")
        self.assertEqual(S.targets(self.stack), [("a", "one")])

    def test_a_folder_that_cannot_run_is_an_error_and_not_left_out(self):
        self.add("a", GOOD, "one")
        for crate, script, names in (("b", None, ["one"]), ("c", GOOD, [])):
            folder = self.add(crate, script, *names)
            with self.assertRaisesRegex(SystemExit, f"{crate}/fuzz needs a run.sh and a file"):
                S.targets(self.stack)
            folder.rename(folder.with_name("other"))

    def test_an_empty_stack_is_an_error(self):
        self.stack.mkdir()
        with self.assertRaisesRegex(SystemExit, "no fuzz folder"):
            S.targets(self.stack)


class Night(Fuzz):
    def test_each_target_runs_for_its_share_and_keeps_its_corpus(self):
        self.add("a", 'echo "$1 $2" >> "$FUZZ_OUT/args"\n' + GOOD, "one", "two")
        self.add("deep/b", GOOD, "one")
        self.add("deep-b", GOOD, "one")
        status, said = self.night("--minutes", "2")
        self.assertEqual(status, 0, said)
        # Four targets, two at once, are two rounds: a minute each.
        self.assertEqual(sorted((self.out / "a/args").read_text(encoding="utf-8").split("\n")), ["", "one 60", "two 60"])
        self.assertIn("4 fuzz targets of `stack/`, 60 seconds each, 0 failed.", said)
        for row in ("| a one | 7 | 1 | ok |", "| a two | 7 | 1 | ok |", "| deep/b one | 7 | 1 | ok |", "| deep-b one | 7 | 1 | ok |"):
            self.assertIn(row, said)
        # The workflow keeps what `*/*/corpus` finds.
        self.assertEqual(sorted(p.relative_to(self.out).as_posix() for p in self.out.glob("*/*/corpus/*")),
                         ["a/one/corpus/new", "a/two/corpus/new", "deep+b/one/corpus/new", "deep-b/one/corpus/new"])

    def test_one_failure_does_not_stop_the_others_and_makes_the_night_red(self):
        self.add("a", START + "exit 77\n", "one")
        self.add("b", GOOD, "one")
        status, said = self.night()
        self.assertEqual(status, 1)
        self.assertIn("2 fuzz targets of `stack/`, 6 seconds each, 1 failed.", said)
        self.assertIn("| b one | 7 | 1 | ok |", said)

    def test_each_kind_of_find_is_named_and_its_input_is_not_shown(self):
        # The names that libFuzzer gives to the files with the inputs.
        for kind, why in (("crash", "crashed"), ("timeout", "hung"), ("oom", "used too much memory"), ("leak", "leaked memory")):
            with self.subTest(kind):
                self.setUp()
                said = self.fails(START + f'echo "panicked: {INPUT}" >&2; echo near > "$here/corpus/{INPUT}"\n'
                                  f'echo {INPUT} > "$here/{kind}-{INPUT}"; echo "Done 7 runs in 1 second(s)"; exit 77\n', why)
                self.assertNotIn("panicked", said)
                self.assertTrue((self.out / "a/one" / f"{kind}-{INPUT}").is_file())

    def test_an_input_of_an_earlier_night_that_fails_now_is_not_kept(self):
        self.add("a", START + 'cp "$here/corpus/bad" "$here/crash-1"; exit 77\n', "one")
        corpus = self.out / "a/one/corpus"
        corpus.mkdir(parents=True)
        for name in ("old", "bad"):
            (corpus / name).write_text(name, encoding="utf-8")
        self.assertEqual(self.night()[0], 1)
        self.assertEqual(os.listdir(corpus), ["old"])

    def test_two_finds_of_one_target_are_both_named(self):
        self.fails(START + 'echo x > "$here/crash-1"; echo x > "$here/oom-1"; exit 77\n', "crashed and used too much memory")

    def test_a_find_is_red_even_if_the_run_says_that_all_is_well(self):
        self.fails(START + 'echo x > "$here/crash-1"; echo "Done 7 runs in 1 second(s)"\n', "crashed")

    def test_a_find_of_an_earlier_run_is_not_this_ones(self):
        self.add("a", GOOD, "one")
        (self.out / "a/one").mkdir(parents=True)
        (self.out / "a/one/crash-old").write_text("x", encoding="utf-8")
        self.assertEqual(self.night()[0], 0)

    def test_a_slow_input_is_no_failure(self):
        self.add("a", 'mkdir -p "$FUZZ_OUT/$1"; echo x > "$FUZZ_OUT/$1/slow-unit-1"\n' + GOOD, "one")
        self.assertEqual(self.night()[0], 0)

    def test_a_status_without_an_input_is_red_and_shows_nothing(self):
        self.fails(START + f"echo {INPUT}; exit 3\n", "failed with status 3")

    def test_a_run_without_an_input_is_not_green(self):
        self.fails(START, "ran no input")

    def test_no_runs_at_all_are_not_green(self):
        self.fails(START + 'echo "Done 0 runs in 1 second(s)"\n', "ran no input")

    def test_a_target_that_does_not_build_shows_why(self):
        said = self.fails("echo 'error[E0425]: cannot find value'\nexit 1\n", "did not start")
        self.assertIn("error[E0425]: cannot find value", said)
        self.assertIn("The log says why a target did not start", said)

    def test_a_target_that_never_ends_is_stopped_with_what_it_started(self):
        self.add("a", START + f'echo {INPUT}; sleep 60 & echo $! > "$here/pid"; wait\n', "one")
        begun = time.monotonic()
        got = S.run_target(self.stack, self.out, "a", "one", 1, slack=1)
        self.assertEqual(got, (0, 0, "did not end in time", ""))
        self.assertLess(time.monotonic() - begun, 30)
        pid = int((self.out / "a/one/pid").read_text(encoding="utf-8"))
        for _ in range(100):    # whoever takes over the process may need a moment to clear it away
            state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
            if not state or state.startswith("Z"):
                return
            time.sleep(0.05)
        self.fail("what the target started still runs")

    def test_more_targets_get_less_time_and_not_a_longer_night(self):
        for count, jobs, want in ((24, 4, 500), (25, 4, 428), (1, 4, 3000), (4, 4, 3000), (5, 4, 1500), (9999, 1, 1)):
            self.assertEqual(S.seconds_each(50, count, jobs), want, (count, jobs))


class Workflow(NightShape, unittest.TestCase):
    FILE, QUEUE_JOB, CRON = "nightly-stack-fuzz.yml", "gate", r"^\d+ \d+ \* \* \*$"

    def test_it_holds_no_secret_and_no_cache(self):
        """It has one cache, and that one holds the corpora alone."""
        self.assertNotIn("secrets.", self.text)
        self.assertEqual(re.findall(r"^ +path: (.*)$", self.text, re.M), ["${{ runner.temp }}/fuzz/*/*/corpus"] * 2)
        self.assertEqual(len(re.findall("actions/cache", self.text)), 2)

    def test_the_queue_may_be_asked(self):
        self.assertIn("      actions: read", W.jobs(self.text)["gate"])

    def test_a_hand_start_does_not_cancel_the_night(self):
        self.assertRegex(self.text, r"(?m)^concurrency:\n  group: nightly-stack-fuzz-\$\{\{ github\.event_name \}\}-\$\{\{ github\.ref \}\}\n"
                                    r"  cancel-in-progress: \$\{\{ github\.event_name == 'pull_request' \}\}$")

    def test_no_input_leaves_the_runner(self):
        self.assertNotIn("upload-artifact", self.text)
        body = "\n".join(W.jobs(self.text)["fuzz"])
        self.assertEqual(re.findall(r"\$RUNNER_TEMP\S*", body), ['$RUNNER_TEMP/fuzz"'])

    def test_the_corpus_goes_from_one_night_to_the_next_also_after_a_red_one(self):
        keys = re.findall(r"^ +(?:restore-)?keys?: (.*)$", self.text, re.M)
        self.assertEqual(len(keys), 3)
        self.assertEqual(keys[0], keys[2])
        self.assertTrue(keys[0].startswith(keys[1]) and "github.run_id" in keys[0], keys)
        last = self.text[self.text.index("name: Keep the corpus"):]
        self.assertIn("if: ${{ !cancelled() }}", last)

    def test_what_the_script_answers_is_not_hidden_by_tee(self):
        for step in re.split(r"\n      - ", self.text):
            if "| tee" in step:
                self.assertIn("shell: bash", step)

    def test_the_night_ends_well_before_its_job_is_cut_off(self):
        body = "\n".join(W.jobs(self.text)["fuzz"])
        minutes, limit = int(re.search(r"--minutes (\d+)", body)[1]), int(re.search(r"timeout-minutes: (\d+)", body)[1])
        self.assertLessEqual(minutes + 30, limit)


if __name__ == "__main__":
    unittest.main()
