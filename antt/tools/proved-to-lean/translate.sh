#!/usr/bin/env bash
# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
#
# translate.sh AENEAS WORK: translates the crate kernels/proved/kernel to Lean with the released Charon and Aeneas,
# builds the result, and checks Level.lean over it. README.md says which versions, and what this shows.
#
# AENEAS is the unpacked release of Aeneas, which Lake builds its library in. WORK is a folder for everything else: a
# new or empty one, or that of an earlier run, whose results are deleted. The first run gets Lean and Mathlib, some 8 GB.
# The checkout isn't changed.
set -euo pipefail
if [[ $# -ne 2 ]]; then
  echo "usage: translate.sh AENEAS WORK" >&2
  exit 2
fi
HERE=$(cd "$(dirname "$0")" && pwd) ANTT=$(cd "$(dirname "$0")/../.." && pwd)
AENEAS=$(cd "$1" && pwd)
mkdir -p "$2"
WORK=$(cd "$2" && pwd -P)
# What is deleted below is only ever what this script wrote.
if [[ ! -e "$WORK/.proved-to-lean" && -n $(ls -A "$WORK") ]]; then
  echo "translate.sh: $WORK holds other files: name a new folder, an empty one, or that of an earlier run" >&2
  exit 2
fi
if [[ "$WORK/" == "$(cd "$ANTT" && pwd -P)"/* ]]; then
  echo "translate.sh: $WORK is inside of what gets copied: name a folder outside of $ANTT" >&2
  exit 2
fi
touch "$WORK/.proved-to-lean"
TOOLCHAIN=$(sed -n 's/^channel = "\(.*\)"$/\1/p' "$AENEAS/rust-toolchain")
export RUSTUP_TOOLCHAIN=$TOOLCHAIN PATH="$AENEAS:$PATH"

echo "== charon: $(charon version), rustc of $TOOLCHAIN"
rm -rf "$WORK/antt" "$WORK/lean" "$WORK/project/Kernel"
mkdir -p "$WORK/antt" "$WORK/lean" "$WORK/project"
# Cargo wants every member of the workspace, so all of it is copied but for what was built.
(cd "$ANTT" && tar -cf - --exclude=./target --exclude=.antt-cache Cargo.toml Cargo.lock crates kernels tools) | tar -xf - -C "$WORK/antt"
# The original proof too takes advice/ as functions of which nothing is known (docs/kernel/proved.md).
(cd "$WORK/antt/kernels/proved/kernel" &&
  CARGO_TARGET_DIR="$WORK/target" charon cargo --preset=aeneas --opaque antt_proved_kernel::advice --dest-file "$WORK/kernel.llbc" -- --locked)

echo "== $(aeneas -version)"
aeneas -backend lean -split-files -loops-to-rec -no-progress-bar -subdir Kernel "$WORK/kernel.llbc" -dest "$WORK/lean"
python3 -B "$HERE/mend.py" "$WORK/lean/Kernel" "$WORK/project/Kernel"

echo "== lean"
cp "$HERE/Level.lean" "$AENEAS/backends/lean/lean-toolchain" "$WORK/project/"
sed "s|AENEAS|$AENEAS|" "$HERE/lakefile.toml" > "$WORK/project/lakefile.toml"
cd "$WORK/project"
if [[ ! -e "$WORK/.mathlib-is-here" ]]; then
  lake update
  lake exe cache get
  touch "$WORK/.mathlib-is-here"
fi
lake build Kernel
lake env lean Level.lean | tee "$WORK/level.log"
if [[ $(cat "$WORK/level.log") != "'antt_proved_kernel.add_param_spec' depends on axioms: [propext, Classical.choice, Quot.sound]" ]]; then
  echo "translate.sh: Level.lean isn't proved, or rests on more" >&2
  exit 1
fi
echo "translated, built and checked"
