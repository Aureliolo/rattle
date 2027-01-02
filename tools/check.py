#!/usr/bin/env python3
# Copyright 2026 Open Rattle contributors
# SPDX-License-Identifier: Apache-2.0
"""Run here what CI's first stage runs on your pull request, before you open it.

    python3 tools/check.py                # everything your change needs
    python3 tools/check.py --quick        # only the repo checks: no build, a few minutes
    python3 tools/check.py --list         # name the steps, run nothing
    python3 tools/check.py --only naming  # one step, by the id that a CI failure names
    python3 tools/check.py --plan         # what your change selects (crates, packages, models)

It compares your last commit with main, works out which crates and packages the
change can affect (tools/ci/plan.py), and runs the checks that the first stage of
CI runs for those, all of them in one go. Commit first: CI sees commits, not your
working tree. A step that cannot run on this machine (a tool is not installed) is
printed as NOT RUN with the reason; CI runs it. Exit status: 0 passed, 1 failed,
2 could not start.

CI uses the same file: each first-stage job runs one group with
`tools/check.py --ci --group NAME --base SHA --plan-file plan.json`.

Standard library only; Python 3.10 or newer on Linux, macOS or Windows (on 3.9 the tests of the scripts fail). Windows has no `python3`: write `py -3`.
Use a full clone: in a `--depth 1` clone the history that the fork-changes step compares with is missing.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "ci"))
import plan as planner  # noqa: E402
import steps as S  # noqa: E402

OURS = "https://github.com/rattle-foundation/rattle.git"


def git(*args, check=True):
    return subprocess.run(["git", *args], cwd=ROOT, check=check, capture_output=True, text=True)


def fetch(url, ref):
    """Fetch main of url as ref, and return ref; None when there is no network."""
    done = git("fetch", "--quiet", "--no-tags", url, f"+refs/heads/main:{ref}", check=False)
    return ref if done.returncode == 0 else None


def run(step):
    start = time.time()
    try:
        done = subprocess.run(step.cmd, cwd=ROOT / step.cwd, env=S.env_for(step), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        code, out = done.returncode, done.stdout.decode("utf-8", "replace")
    except OSError as e:
        code, out = 1, str(e)
    return code, out, time.time() - start


ANSI = re.compile(r"\x1b\[[0-9;]*m")
RUST_FAILED = re.compile(r"^test .+ \.\.\. FAILED$")
UNITTEST = re.compile(r"^(FAIL|ERROR): ")
ERROR = re.compile(r"^(error(\[\w+\])?: |Caused by:$)")
RULE = re.compile(r"^(={20,}|-{20,})$")
BLOCK = 16    # the most lines of one failure


def failed_lines(rows):
    """Where the output says what failed: a list of (rank, line numbers). Rank 0 is a panic or a traceback, 1 the name of a
    failed test, 2 an error of a tool. Colors are not looked at."""
    plain = [ANSI.sub("", r).rstrip() for r in rows]
    found, i = [], 0
    while i < len(plain):
        row, end = plain[i], i + 1
        if row.startswith("---- ") and row.endswith(" ----"):    # the part of one Rust test: its own prints, then the panic
            while end < len(plain) and not plain[end].startswith(("---- ", "failures:", "test result:")):
                end += 1
            panic = next((n for n in range(i + 1, end) if "panicked at" in plain[n]), None)
            first = panic if panic is not None else max(i + 1, end - BLOCK + 1)
            found.append((0, [i, *range(first, min(end, first + BLOCK - 1))]))
        elif "panicked at" in row:    # a panic that no test part holds: the program died
            found.append((0, list(range(i, min(len(plain), i + 4)))))
            end = i + 4
        elif row == "failures:" and end < len(plain) and plain[end].startswith("    "):    # the names, at the end
            while end < len(plain) and plain[end].startswith("    "):
                end += 1
            found.append((1, list(range(i, end))))
        elif RUST_FAILED.match(row):
            found.append((1, [i]))
        elif UNITTEST.match(row) and any(RULE.match(r) for r in plain[i + 1:i + 3]):
            # the header, the first line of a docstring if there is one, a rule, the traceback, then the next rule
            end = i + 2 if RULE.match(plain[i + 1]) else i + 3
            while end < len(plain) and not RULE.match(plain[end]) and not UNITTEST.match(plain[end]):
                end += 1
            body = list(range(i + 1, end))
            found.append((0, [i, *body[-(BLOCK - 1):]]))    # the exception stands at the end
        elif ERROR.match(row):
            while end < len(plain) and plain[end] and end - i < BLOCK and not ERROR.match(plain[end]):
                end += 1
            found.append((2, list(range(i, end))))
        i = end
    return found


def what_failed(rows, room):
    """The line numbers to show of failed_lines(rows), at most `room`: panics and tracebacks first, then names, then errors."""
    picked = set()
    for _, numbers in sorted(failed_lines(rows), key=lambda it: it[0]):
        more = [n for n in numbers if n not in picked]
        picked.update(more[:room - len(picked)])
        if len(picked) >= room:
            break
    return sorted(picked)


def tail(out, lines=60, width=400):
    """What to show of a failed step's output: the lines that say what failed, if the end does not hold them, then the last
    lines, `lines` in all, each cut to a width, with a note when anything was left out.
    GitHub takes 1,024 KB of summary and drops all of it past that, so a step that prints one huge line must not."""
    rows = out.rstrip().splitlines()
    cut_line = lambda r: r if len(r) <= width else r[:width] + f" ... ({len(r) - width} more characters)"    # noqa: E731
    # two thirds for what failed, at most, so that the end is always there
    picked = what_failed(rows[:-lines // 3], lines * 2 // 3) if len(rows) > lines else []
    while True:
        start = max(0, len(rows) - (lines - len(picked)))
        before = [n for n in picked if n < start]
        if len(before) == len(picked):
            break
        picked = before    # the rest is in the end, which grows by as much
    kept = [cut_line(r) for r in rows[start:]]
    left_out = start - len(picked)
    if left_out > 0:
        kept.insert(0, f"... ({left_out} earlier lines left out)")
    if picked:
        shown = []
        for before_n, n in zip([None, *picked], picked):
            if before_n is not None and n != before_n + 1:
                shown.append("...")
            shown.append(cut_line(rows[n]))
        kept = ["... (what failed, from the lines before the end)", *shown, *kept]
    return kept or [""]


def report(steps, runner=None, say=None, strict=False):
    """Run each step. Returns (failed, not_run, results); a missing tool is a failure when strict (CI).
    The steps that build nothing run side by side, one for each processor, the slowest started first (S.start_order);
    the report keeps the order of the list."""
    runner, say = runner or run, say or print
    failed, skipped, results = [], [], []
    with ThreadPoolExecutor(os.cpu_count()) as pool:
        quick = [step for step in steps if S.quick(step) and not step.missing]
        early = {step: pool.submit(runner, step) for step in sorted(quick, key=S.start_order)}
        try:
            for step in steps:
                if step.missing:
                    say(f"NOT RUN  {step.id}: {step.missing}")
                    (failed if strict else skipped).append(step)
                    results.append((step, "not-run", step.missing, 0))
                    continue
                code, out, took = early[step].result() if S.quick(step) else runner(step)
                say(f"{'ok     ' if code == 0 else 'FAILED '}  {step.id} ({took:.0f} s)")
                results.append((step, "ok" if code == 0 else "failed", out, took))
                if code:
                    failed.append(step)
                    say("    " + "\n    ".join(tail(out)))
                    say(f"    run it alone: python3 tools/check.py --only {step.id}")
        except BaseException:   # Ctrl-C above all: the end of the `with` would first start every step that still waits
            pool.shutdown(wait=False, cancel_futures=True)
            raise           # the `with` still waits for the steps that run, so none is left behind as a process
    return failed, skipped, results


def summary(results, head, group=None):
    """Markdown for the job summary: a line for each step, and for each failure the command that shows it."""
    lines = [f"## First stage{' - ' + group if group else ''}", "", "| step | result | seconds |", "|---|---|---|"]
    for step, state, _, took in results:
        lines.append(f"| {step.name} | {state} | {took:.0f} |")
    bad = [(s, o) for s, state, o, _ in results if state != "ok"]
    if bad:
        lines += ["", "### What to run on your machine", ""]
        for s, out in bad:
            lines += [f"**{s.name}**: `python3 tools/check.py --only {s.id}`", "",
                      "```", *tail(out), "```", ""]
        lines.append(f"The whole first stage: `python3 tools/check.py` (commit {head}).")
    return "\n".join(lines) + "\n"


def local_plan(main_ref):
    tree = git("merge-tree", "--write-tree", "--no-messages", main_ref, "HEAD", check=False)
    if tree.returncode:
        return None, None
    files = [f for f in git("diff", "--name-only", "--no-renames", main_ref, tree.stdout.split()[0]).stdout.splitlines() if f]
    return files, planner.build(files, "pull_request", planner.load_graph(ROOT / "antt"))


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--quick", action="store_true", help="only the repo checks")
    ap.add_argument("--list", action="store_true", help="name the steps, run nothing")
    ap.add_argument("--only", metavar="ID", help="run one step")
    ap.add_argument("--plan", action="store_true", help="print what the change selects, run nothing")
    ap.add_argument("--ci", action="store_true", help="on CI: no fetching, a missing tool is a failure")
    ap.add_argument("--group", help="CI: run the steps of one group")
    ap.add_argument("--base", help="CI: the commit the change is judged against")
    ap.add_argument("--plan-file", help="CI: the plan that the plan job wrote")
    ap.add_argument("--summary", help="append a Markdown report to this file")
    args = ap.parse_args(argv)
    if args.ci:
        base, upstream = args.base or "HEAD^1", None
        plan = json.loads(Path(args.plan_file).read_text(encoding="utf-8")) if args.plan_file else \
            planner.build(["<ci>"], "pull_request", planner.load_graph(ROOT / "antt"))
        if args.group in ("repo",) and not os.environ.get("NO_UPSTREAM"):
            fetch(S.UPSTREAM, "refs/check/upstream")
            upstream = "refs/check/upstream" if git("rev-parse", "-q", "--verify", "refs/check/upstream", check=False).returncode == 0 else None
    else:
        if git("status", "--porcelain", "--untracked-files=no").stdout.strip():
            print("check: commit your changes first; CI sees commits, not your working tree", file=sys.stderr)
            return 2
        main_ref = fetch(OURS, "refs/check/main")
        if main_ref is None:
            print("check: could not fetch main from GitHub, so what your change is compared with is unknown", file=sys.stderr)
            return 2
        base = git("merge-base", main_ref, "HEAD", check=False).stdout.strip()
        files, plan = local_plan(main_ref)
        if not base or plan is None:
            print("check: your branch does not merge cleanly into main; merge main into it first", file=sys.stderr)
            return 1
        upstream = fetch(S.UPSTREAM, "refs/check/upstream")
        if args.plan:
            print(json.dumps({k: v for k, v in plan.items() if k != "areas"}, indent=2))
            return 0
    steps = S.all_steps(plan, base, upstream)
    if args.only:
        steps = [s for s in steps if s.id == args.only]
        if not steps:
            print(f"check: no step has the id {args.only}; `--list` names them", file=sys.stderr)
            return 2
    elif args.group:
        steps = [s for s in steps if s.group == args.group]
    elif args.quick:
        steps = [s for s in steps if S.quick(s)]
    if args.list:
        for s in steps:
            print(f"{s.id:18} {s.group:12} {s.missing or s.shell()}")
        return 0
    head = git("rev-parse", "--short=12", "HEAD").stdout.strip()
    failed, skipped, results = report(steps, strict=args.ci)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as fh:
            fh.write(summary(results, head, args.group))
    if failed:
        print(f"check: FAILED at {head}: {', '.join(s.id for s in failed)}")
        return 1
    if args.quick or args.only or args.group:
        print(f"check: passed at {head}" + ("; run it without --quick before you open the pull request" if args.quick else ""))
        return 0
    print(f"check: passed at {head}\n\nPut this line under Checklist in the pull request's description:\n")
    print(f"- [x] My checks are green: `tools/check.py` passed at `{head}`")
    if skipped:
        print(f"\nand this under What I could not check:\n\nNot run here: {', '.join(s.id for s in skipped)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
