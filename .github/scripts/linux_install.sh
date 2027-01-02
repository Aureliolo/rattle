#!/usr/bin/env bash
# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
# On the runner. No network, repository, credentials or Docker socket in the check itself.
set -euo pipefail
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp .github/scripts/{linux_install,prove_package}.py "$work/"
{
    echo "### $TAG on $SYSTEM"
    echo
    echo "Base: $IMAGE"
    echo
} >> "$GITHUB_STEP_SUMMARY"
case $PYTHON in
    nix)
        echo 'Prerequisite: nix-env -iA nixpkgs.python312' >> "$GITHUB_STEP_SUMMARY"
        printf 'FROM %s\nRUN nix-env -iA nixpkgs.python312\n' "$IMAGE" | docker build --iidfile "$work/image" -
        IMAGE=$(cat "$work/image")
        interpreter=python3
        ;;
    gnu|musl)
        # A single supplied interpreter per libc, even on distributions whose default Python is too old.
        echo "Prerequisite: standalone CPython 3.12.16 ($PYTHON, 20261215)" >> "$GITHUB_STEP_SUMMARY"
        sum=482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad
        if [[ $PYTHON == musl ]]; then
            sum=0bc65be3823c51ce2d078b2c78dde841df212459401ce25a693ae7a61e1256ce
        fi
        base=https://github.com/astral-sh/python-build-standalone/releases/download/20261215
        curl -fsSL "$base/cpython-3.12.16%2B20261215-x86_64-unknown-linux-$PYTHON-install_only_stripped.tar.gz" -o "$work/python.tar.gz"
        echo "$sum  $work/python.tar.gz" | sha256sum -c -
        tar -C "$work" -xzf "$work/python.tar.gz"
        interpreter=/check/python/bin/python3
        ;;
    *) exit 2 ;;
esac
curl -fsSL "$URL" -o "$work/rattle.tar.xz"
chmod 755 "$work"
echo >> "$GITHUB_STEP_SUMMARY"
docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs /tmp:rw,exec,size=5g -v "$work:/check:ro" --entrypoint "$interpreter" "$IMAGE" \
    -B /check/linux_install.py /check/rattle.tar.xz "$SHA256" | tee -a "$GITHUB_STEP_SUMMARY"
