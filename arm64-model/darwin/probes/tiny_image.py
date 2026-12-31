# SPDX-License-Identifier: Apache-2.0
"""Run from arm64-model with the two 2 + 1 fixtures, older first."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile


# Foundation stage-a builds 52394788325 and 52912950512, arm64-link --unproved.
IMAGES = (
    "da84d9be1a2baa51ec7475a5a0ea8184b49edf5fed58b1912b5924653bb02e34",
    "a4b5e9885efb7cb0e36c15e3098cead56d92f2f005aff560e224aae2d056c626",
)


def main(paths):
    if len(paths) != len(IMAGES):
        raise SystemExit("expected older and newer Darwin 2 + 1 images")
    with tempfile.TemporaryDirectory() as work:
        copies = []
        for i, (path, expected) in enumerate(zip(paths, IMAGES)):
            with open(path, "rb") as stream:
                data = stream.read(100561)
            if hashlib.sha256(data).hexdigest() != expected:
                raise SystemExit(f"unexpected image {i}")
            copy = Path(work) / str(i)
            copy.write_bytes(data)
            copies.append(copy)
        for copy in copies:
            subprocess.run(
                ["lake", "env", "lean", "-DwarningAsError=true", "--run",
                 "darwin/probes/tiny_image.lean", str(copy)],
                check=True,
            )


if __name__ == "__main__":
    main(sys.argv[1:])
