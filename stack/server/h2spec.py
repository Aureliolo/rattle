#!/usr/bin/env python3
# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Runs `h2spec` against `stack/server/examples/h2spec_server.rs`.

    python3 -B stack/server/h2spec.py [--h2spec PATH] [--no-strict]

Builds `http`, `http2`, `runtime`, `datetime`, `server`, and
`examples/h2spec_server.rs` with `rustc --edition 2024 -D warnings` into a
temporary folder, then runs `h2spec` in two modes:

1. `--h2-only` (`Transport::speaks_http2() == true`): expects every test to pass.
2. `server::serve` (shared HTTP/1.1 + HTTP/2 prior-knowledge port): expects
   only `3.5 #2` (invalid connection preface) to fail, and verifies via a raw
   socket that the server replies `HTTP/1.1 400 Bad Request` rather than
   closing without an answer.

Exits 0 on the expected outcomes and 77 (skipped) when `h2spec` is not found.
Not part of `stack/test.sh`.
"""
import argparse
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time


CRATES = [
    ("http", "http", []),
    ("http2", "http2", []),
    ("runtime", "runtime", []),
    ("datetime", "datetime", []),
    ("server", "server", ["http", "http2", "runtime", "datetime"]),
]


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


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def start_server(exe, port, h2_only):
    args = [exe, f"127.0.0.1:{port}"]
    if h2_only:
        args.append("--h2-only")
    proc = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        line = proc.stdout.readline() if proc.stdout else ""
        if line.startswith("READY "):
            return proc
        if proc.poll() is not None:
            err = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"h2spec_server exited early ({proc.returncode}): {err}")
    proc.terminate()
    proc.wait(timeout=5)
    raise RuntimeError("h2spec_server did not print READY in time")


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


def probe_invalid_preface(port):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.settimeout(5)
        sock.sendall(b"INVALID CONNECTION PREFACE\r\n\r\n")
        return sock.recv(4096)


def check_mode(h2spec_bin, exe, h2_only, strict):
    label = "h2-only" if h2_only else "serve"
    port = free_port()
    proc = start_server(exe, port, h2_only)
    try:
        done = run_h2spec(h2spec_bin, port, strict)
        output = done.stdout + done.stderr
        summary = last_summary(output)
        alive = proc.poll() is None
        print(f"{label} (strict={strict}): rc={done.returncode} alive={alive} | {summary}")
        if not alive:
            print(f"FAIL {label}: server exited during h2spec run")
            return False
        if h2_only:
            ok = done.returncode == 0 and re.search(r"\b0 failed\b", summary) is not None
            if not ok:
                print(output)
            return ok

        # Dual-protocol cleartext port: only 3.5 #2 should fail, because
        # invalid preface bytes fall through to HTTP/1.1 and get 400.
        failures = output.split("Failures:", 1)[1] if "Failures:" in output else ""
        only_352 = (
            re.search(r"\b1 failed\b", summary) is not None
            and "3.5. HTTP/2 Connection Preface" in failures
            and "2: Sends invalid connection preface" in failures
        )
        reply = probe_invalid_preface(port)
        got_400 = reply.startswith(b"HTTP/1.1 400 Bad Request\r\n")
        print(f"serve raw invalid-preface probe: got_400={got_400} ({reply[:24]!r})")
        if not (only_352 and got_400):
            print(output)
            return False
        return True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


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
        ok_h2 = check_mode(h2spec_bin, exe, h2_only=True, strict=strict)
        ok_serve = check_mode(h2spec_bin, exe, h2_only=False, strict=strict)
    return 0 if (ok_h2 and ok_serve) else 1


if __name__ == "__main__":
    sys.exit(main())
