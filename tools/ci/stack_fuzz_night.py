#!/usr/bin/env python3
# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Runs the fuzz targets of stack/ for a night (nightly-stack-fuzz.yml), or at home.

    python3 tools/ci/stack_fuzz_night.py --list
    python3 tools/ci/stack_fuzz_night.py --out DIR [--minutes 50] [--jobs 4]

A target is a file in a `fuzz` folder of stack/ with the function that libFuzzer calls, and the `run.sh` beside it builds and
runs it. So a new one needs no list here. The minutes are shared: each target gets the same time, and JOBS run at once. Building
comes on top. The corpus of a target is DIR/CRATE/TARGET/corpus; what is there already is used.

A crash, a hang, too much memory or a target that ran no input makes the exit status 1. What libFuzzer and the target print can
show the input, so it stays in DIR/CRATE/TARGET/log, and so does the input. The report has names and numbers only
(SECURITY.md). A target that fails also loses what its corpus gained in this run, since that may lie close to the input, and the
input itself if an earlier run had put it there and libFuzzer names it.

Only the standard library, and what each `run.sh` names: rustc, and clang with its libFuzzer.
"""
import argparse
import concurrent.futures
import math
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENTRY = "fn LLVMFuzzerTestOneInput("
SLACK = 900         # seconds to build a target and to stop it, on top of its time
STARTED = b"INFO: Seed: "       # libFuzzer says it before the first input
DONE = re.compile(rb"^Done (\d+) runs in \d+ second", re.M)
NO_START = "did not start"
FOUND = {"crash": "crashed", "timeout": "hung", "oom": "used too much memory", "leak": "leaked memory"}


def targets(stack):
    """[(the crate's folder under `stack`, the target's name)]."""
    found = []
    for folder in sorted(p for p in stack.rglob("fuzz") if p.is_dir()):
        names = sorted(p.stem for p in folder.glob("*.rs") if ENTRY in p.read_text(encoding="utf-8"))
        if not names or not (folder / "run.sh").is_file():
            raise SystemExit(f"stack-fuzz: {folder} needs a run.sh and a file with {ENTRY}..)")
        found += [(folder.parent.relative_to(stack).as_posix(), name) for name in names]
    if not found:
        raise SystemExit(f"stack-fuzz: no fuzz folder in {stack}")
    return found


def seconds_each(minutes, count, jobs):
    return max(1, int(minutes * 60 / math.ceil(count / jobs)))


def run_target(stack, out, crate, target, seconds, slack=SLACK):
    """-> (inputs, size of the corpus, what went wrong or "", what may be shown of a target that never started)."""
    home = out / crate.replace("/", "+")     # one level, as the workflow keeps `*/*/corpus`; `deep/a` isn't `deep-a`
    here = home / target
    corpus = here / "corpus"
    corpus.mkdir(parents=True, exist_ok=True)
    for old in [p for kind in FOUND for p in here.glob(kind + "-*")]:
        old.unlink()
    before = set(os.listdir(corpus))
    with open(here / "log", "wb") as log:
        child = subprocess.Popen(["sh", str(stack / crate / "fuzz/run.sh"), target, str(seconds)], stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                                 env={**os.environ, "FUZZ_OUT": str(home)})
        try:
            code = child.wait(timeout=seconds + slack)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            code = None
    said = (here / "log").read_bytes()
    done = DONE.findall(said)
    inputs = int(done[-1]) if done else 0
    kinds = [what for kind, what in FOUND.items() if any(here.glob(kind + "-*"))]
    wrong, shown = "", ""
    if kinds:
        wrong = " and ".join(kinds)
    elif code is None:
        wrong = "did not end in time"
    elif STARTED not in said:
        wrong, shown = NO_START, said[-4000:].decode("utf-8", "replace")
    elif code != 0:
        wrong = f"failed with status {code}"
    elif not inputs:
        wrong = "ran no input"
    if wrong:
        failed = {p.read_bytes() for kind in FOUND for p in here.glob(kind + "-*")}
        for file in list(corpus.iterdir()):     # an input of an earlier night may be the one that fails now
            if file.name not in before or file.read_bytes() in failed:
                file.unlink()
    return inputs, len(os.listdir(corpus)), wrong, shown


def report(rows, seconds):
    """The night's summary, in Markdown."""
    red = [(crate, target, wrong) for crate, target, (_, _, wrong, _) in rows if wrong]
    lines = [f"{len(rows)} fuzz targets of `stack/`, {seconds} seconds each, {len(red)} failed.", "",
             "| Target | Inputs | Corpus | Result |", "|---|---:|---:|---|"]
    for crate, target, (inputs, corpus, wrong, _) in rows:
        lines.append(f"| {crate} {target} | {inputs} | {corpus} | {f'**{wrong}**' if wrong else 'ok'} |")
    if any(wrong == NO_START for _, _, wrong in red):
        lines += ["", "The log says why a target did not start: no input was read by then."]
    ran = [f"    sh stack/{crate}/fuzz/run.sh {target} 3600" for crate, target, wrong in red if wrong != NO_START]
    if ran:
        lines += ["", "The input is not shown, since it may be a security hole. Look for it at home, and report it in private (`SECURITY.md`):", "", *ran]
    return "\n".join(lines) + "\n"


def main(argv=None, stack=ROOT / "stack"):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--minutes", type=float, default=50)
    ap.add_argument("--jobs", type=int, default=os.cpu_count())
    a = ap.parse_args(argv)
    found = targets(stack)
    if a.list:
        print("\n".join(" ".join(it) for it in found))
        return 0
    if not a.out:
        ap.error("--out is needed")
    seconds, out = seconds_each(a.minutes, len(found), a.jobs), a.out.resolve()
    with concurrent.futures.ThreadPoolExecutor(a.jobs) as pool:
        results = list(pool.map(lambda it: run_target(stack, out, *it, seconds), found))
    rows = [(*it, result) for it, result in zip(found, results)]
    for crate, target, (_, _, _, shown) in rows:
        if shown:
            print(f"---- {crate} {target} did not start:\n{shown}", file=sys.stderr)
    sys.stdout.write(report(rows, seconds))
    return 1 if any(result[2] for _, _, result in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
