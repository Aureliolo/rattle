#!/usr/bin/env python3
# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Runs `h2spec` against `stack/server/examples/h2spec_server.rs`.

    python3 -B stack/server/h2spec.py [--h2spec PATH] [--no-strict]

Builds `http`, `http2`, `runtime`, `datetime`, `server`, and
`examples/h2spec_server.rs` with `rustc --edition 2024 -D warnings` into a
temporary folder, then runs `h2spec` in two modes:

1. `--h2-only` (`Transport::speaks_http2() == true`): expects 0 skipped,
   0 failed, and the full expected count (147 strict, 146 with `--no-strict`).
2. `server::serve` (shared HTTP/1.1 + HTTP/2 prior-knowledge port): expects
   0 skipped, the full expected count, only `3.5 #2` (invalid connection
   preface) to fail, and verifies via a raw socket that the server replies
   `HTTP/1.1 400 Bad Request` rather than closing without an answer.

In both modes the server binds `127.0.0.1:0` and reports its port on `READY`,
and its `stderr` goes to a temporary file that is checked for panics.
Exits 0 on the expected outcomes and 77 (skipped) when `h2spec` is not found.
Not part of `stack/test.sh`.
"""
import argparse
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time


CRATES = [
    ("http", "http", []),
    ("http2", "http2", []),
    ("runtime", "runtime", []),
    ("datetime", "datetime", []),
    ("server", "server", ["http", "http2", "runtime", "datetime"]),
]
SUMMARY_RE = re.compile(r"(\d+) tests,\s*(\d+) passed,\s*(\d+) skipped,\s*(\d+) failed")
READY_RE = re.compile(r"^READY 127\.0\.0\.1:(\d+)\s*$")
PANIC_MARKERS = ("panicked at", "fatal runtime error")
STATUS_LINE_LIMIT = 4096


def lib_path(out_dir, name):
    return os.path.join(out_dir, f"lib{name}.rlib")


def build_server(stack_dir, out_dir):
    for folder, name, deps in CRATES:
        cmd = [
            "rustc",
            "--edition", "2024",
            "-D", "warnings",
            "-L", out_dir,
            "--crate-type", "rlib",
            "--crate-name", name,
        ]
        for dep in deps:
            cmd.extend(["--extern", f"{dep}={lib_path(out_dir, dep)}"])
        cmd.extend([os.path.join(stack_dir, folder, "src", "lib.rs"), "-o", lib_path(out_dir, name)])
        subprocess.run(cmd, check=True)

    exe_name = "h2spec_server.exe" if os.name == "nt" else "h2spec_server"
    exe = os.path.join(out_dir, exe_name)
    example = os.path.join(stack_dir, "server", "examples", "h2spec_server.rs")
    cmd = [
        "rustc",
        "--edition", "2024",
        "-D", "warnings",
        "-L", out_dir,
        "--extern", f"http={lib_path(out_dir, 'http')}",
        "--extern", f"server={lib_path(out_dir, 'server')}",
        example,
        "-o", exe,
    ]
    subprocess.run(cmd, check=True)
    return exe


def read_text_file(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def stop_server(proc):
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def start_server(exe, h2_only, stderr_path, timeout=10.0):
    args = [exe, "127.0.0.1:0"]
    if h2_only:
        args.append("--h2-only")
    with open(stderr_path, "w", encoding="utf-8", errors="replace") as stderr_file:
        proc = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=stderr_file,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    lines = queue.Queue()

    def pump_stdout():
        try:
            if proc.stdout:
                for line in proc.stdout:
                    lines.put(line)
        finally:
            lines.put(None)

    threading.Thread(target=pump_stdout, daemon=True).start()
    deadline = time.monotonic() + timeout
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stop_server(proc)
                err = read_text_file(stderr_path)
                raise RuntimeError(f"h2spec_server did not print READY in time\n{err}")
            try:
                line = lines.get(timeout=remaining)
            except queue.Empty:
                stop_server(proc)
                err = read_text_file(stderr_path)
                raise RuntimeError(f"h2spec_server did not print READY in time\n{err}")
            if line is None:
                stop_server(proc)
                err = read_text_file(stderr_path)
                raise RuntimeError(f"h2spec_server exited early ({proc.returncode})\n{err}")
            match = READY_RE.match(line)
            if match:
                return proc, int(match.group(1))
    except BaseException:
        stop_server(proc)
        raise


def run_h2spec(h2spec_bin, port, strict):
    cmd = [h2spec_bin, "-h", "127.0.0.1", "-p", str(port), "-o", "5"]
    if strict:
        cmd.append("-S")
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def last_summary(output):
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else "(no output)"


def parse_summary(summary):
    match = SUMMARY_RE.fullmatch(summary.strip())
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def probe_invalid_preface(port, timeout=5.0):
    deadline = time.monotonic() + timeout
    data = bytearray()
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(b"INVALID CONNECTION PREFACE\r\n\r\n")
        while b"\r\n" not in data and len(data) < STATUS_LINE_LIMIT:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            chunk = sock.recv(STATUS_LINE_LIMIT - len(data))
            if not chunk:
                break
            data.extend(chunk)
    return bytes(data)


def check_mode(h2spec_bin, exe, out_dir, h2_only, strict):
    label = "h2-only" if h2_only else "serve"
    stderr_path = os.path.join(out_dir, f"h2spec-{label}.stderr")
    expected_total = 147 if strict else 146
    proc, port = start_server(exe, h2_only, stderr_path)
    ok = False
    output = ""
    try:
        done = run_h2spec(h2spec_bin, port, strict)
        output = done.stdout + done.stderr
        summary = last_summary(output)
        counts = parse_summary(summary)
        alive = proc.poll() is None
        print(f"{label} (strict={strict}, port={port}): rc={done.returncode} alive={alive} | {summary}")
        if not alive:
            print(f"FAIL {label}: server exited during h2spec run")
        elif counts is None:
            print(f"FAIL {label}: could not parse h2spec summary: {summary!r}")
        else:
            total, passed, skipped, failed = counts
            if skipped != 0 or total != expected_total:
                print(
                    f"FAIL {label}: expected {expected_total} tests with 0 skipped, "
                    f"got {total} tests and {skipped} skipped"
                )
            elif h2_only:
                ok = done.returncode == 0 and passed == expected_total and failed == 0
            else:
                # Dual-protocol cleartext port: only 3.5 #2 should fail, because
                # invalid preface bytes fall through to HTTP/1.1 and get 400.
                failures = output.split("Failures:", 1)[1] if "Failures:" in output else ""
                only_352 = (
                    passed == expected_total - 1
                    and failed == 1
                    and "3.5. HTTP/2 Connection Preface" in failures
                    and "2: Sends invalid connection preface" in failures
                )
                reply = probe_invalid_preface(port)
                got_400 = reply.startswith(b"HTTP/1.1 400 Bad Request\r\n")
                print(f"serve raw invalid-preface probe: got_400={got_400} ({reply[:24]!r})")
                # h2spec v2.6.0 exits 1 when tests fail.
                ok = done.returncode == 1 and only_352 and got_400
    finally:
        stop_server(proc)
        if proc.stdout:
            proc.stdout.close()

    stderr_text = read_text_file(stderr_path)
    has_panic = any(marker in stderr_text for marker in PANIC_MARKERS)
    if has_panic:
        print(f"FAIL {label}: server stderr reported a panic")
        ok = False
    if not ok:
        if output:
            print(output)
        if stderr_text.strip():
            print(f"--- {label} server stderr ---\n{stderr_text}")
    return ok


def main():
    parser = argparse.ArgumentParser(description="Run h2spec against stack/server.")
    parser.add_argument("--h2spec", default="h2spec", help="Path to the h2spec binary (default: h2spec on PATH).")
    parser.add_argument("--no-strict", action="store_true", help="Omit -S (strict mode).")
    args = parser.parse_args()

    h2spec_bin = shutil.which(args.h2spec)
    if not h2spec_bin:
        print(f"h2spec.py: skipped, {args.h2spec} not found")
        return 77
    if not shutil.which("rustc"):
        print("h2spec.py: rustc not found", file=sys.stderr)
        return 2

    stack_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    strict = not args.no_strict
    with tempfile.TemporaryDirectory(prefix="rattle-h2spec-") as out_dir:
        exe = build_server(stack_dir, out_dir)
        ok_h2 = check_mode(h2spec_bin, exe, out_dir, h2_only=True, strict=strict)
        ok_serve = check_mode(h2spec_bin, exe, out_dir, h2_only=False, strict=strict)
    return 0 if (ok_h2 and ok_serve) else 1


if __name__ == "__main__":
    sys.exit(main())
