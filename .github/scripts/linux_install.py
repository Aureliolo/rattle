#!/usr/bin/env python3
# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""The offline part of linux-install.yml. Run in a fresh container with only the release, Python and these two scripts."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tarfile
import tempfile

import prove_package as proof


def select_release():
    # A second publication may have overtaken a queued run. Test the event's
    # package, not the latest one, except when the workflow was run by hand.
    if os.environ["GITHUB_EVENT_NAME"] == "release":
        releases = [json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))["release"]]
    else:
        url = f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/releases?per_page=30"
        releases = json.loads(proof.get(url, os.environ.get("GH_TOKEN")))
    release = proof.newest_release(releases)
    asset, wanted = proof.archive_of(release)
    digest = wanted[0][1]
    if not re.fullmatch("[0-9a-f]{64}", digest) or any(value != digest for _, value in wanted):
        sys.exit("bad or conflicting release checksums")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print(f"tag={release['tag_name']}", file=out)
        print(f"url={asset['browser_download_url']}", file=out)
        print(f"sha256={digest}", file=out)


def unpack(archive, wanted, folder):
    with archive.open("rb") as stream:
        got = hashlib.file_digest(stream, "sha256").hexdigest()
    if got != wanted:
        sys.exit(f"{archive.name}: sha256 {got}, expected {wanted}")
    print("checksum: passed", flush=True)
    top = "rattle-x86_64-linux"
    with tarfile.open(archive) as tar:
        members = tar.getmembers()
        if {m.name.split("/")[0] for m in members} != {top} or proof.outside(members):
            sys.exit(f"expected only {top} in {archive.name}")
        tar.extractall(folder, filter="data")
    print("unpack: passed", flush=True)
    return folder / top


def check(package, home):
    env = proof.clean_env(home)
    for command in ("new", "build", "run", "check", "prove"):
        args = {"new": [proof.NAME], "prove": ["--no-cache", "--message-format", "json"]}.get(command, [])
        cwd = home if command == "new" else home / proof.NAME
        status, out, err, _ = proof.cargo(package, cwd, env, command, *args)
        problems = proof.judge("proved", status, out, err) if command == "prove" else []
        if command == "run" and out.strip() != "Hello, Rattle! Twice 21 is 42.":
            problems.append("the program did not print the expected greeting")
        if status != 0 or problems:
            print(f"{command}: failed", flush=True)
            sys.exit(f"{command}: exit {status}, {problems}\n{out[-1500:]}\n{err[-1500:]}")
        print(f"{command}: passed", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["select"]:
        select_release()
        sys.exit(0)
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        check(unpack(Path(sys.argv[1]), sys.argv[2], home), home)
