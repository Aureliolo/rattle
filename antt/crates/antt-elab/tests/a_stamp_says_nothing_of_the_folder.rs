// Copyright 2026 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

//! The source stamp (`build.rs`) is the same for the same sources and options in two folders, also where
//! `--remap-path-prefix` names the folder. Each of the two has a copy of what the stamp is made from, and its own build
//! script, compiled there.

use std::path::{Path, PathBuf};
use std::process::Command;

/// A folder that is deleted at the end.
struct Folder(PathBuf);

impl Drop for Folder {
    fn drop(&mut self) {
        _ = std::fs::remove_dir_all(&self.0);
    }
}

fn copy(from: &Path, to: &Path) {
    if from.is_dir() {
        std::fs::create_dir_all(to).unwrap();
        for entry in std::fs::read_dir(from).unwrap() {
            let name = entry.unwrap().file_name();
            copy(&from.join(&name), &to.join(&name));
        }
    } else if from.is_file() {
        std::fs::copy(from, to).unwrap();
    }
}

impl Folder {
    /// A workspace with the sources of this one.
    fn new(name: &str) -> Folder {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let to = std::env::temp_dir().join(format!("antt-stamp-{}-{name}", std::process::id()));
        let it = Folder(to);
        for group in ["crates", "kernels"] {
            for entry in std::fs::read_dir(root.join(group)).unwrap() {
                let (from, to) = (entry.as_ref().unwrap().path(), it.0.join(group));
                let to = to.join(entry.unwrap().file_name());
                std::fs::create_dir_all(&to).unwrap();
                for part in ["src", "prelude", "build.rs", "Cargo.toml"] {
                    copy(&from.join(part), &to.join(part));
                }
            }
        }
        for part in ["Cargo.toml", "Cargo.lock"] {
            copy(&root.join(part), &it.0.join(part));
        }
        let built = Command::new(rustc())
            .args(["--edition", "2024", "-O", "-o"])
            .arg(it.script())
            .arg(it.0.join("crates/antt-elab/build.rs"))
            .status();
        assert!(built.unwrap().success());
        it
    }

    fn script(&self) -> PathBuf {
        (self.0.join("script")).with_extension(std::env::consts::EXE_EXTENSION)
    }

    /// The stamp of a build here with these flags, in which `HERE` is this folder.
    fn stamp(&self, flags: &[&str]) -> String {
        let here = self.0.to_str().unwrap();
        let done = Command::new(self.script())
            .env("CARGO_MANIFEST_DIR", self.0.join("crates/antt-elab"))
            .env(
                "CARGO_ENCODED_RUSTFLAGS",
                flags.join("\x1f").replace("HERE", here),
            )
            .env("RUSTC", rustc())
            .output()
            .unwrap();
        let said = String::from_utf8(done.stdout).unwrap();
        let stamp =
            (said.lines()).find_map(|it| it.strip_prefix("cargo:rustc-env=ANTT_SOURCE_STAMP="));
        stamp
            .unwrap_or_else(|| panic!("{}", String::from_utf8_lossy(&done.stderr)))
            .to_string()
    }
}

fn rustc() -> String {
    std::env::var("RUSTC").unwrap_or_else(|_| "rustc".to_string())
}

#[test]
fn two_folders_with_the_same_sources_have_the_same_stamp() {
    let (a, b) = (Folder::new("a"), Folder::new("b=c"));
    let plain = a.stamp(&[]);
    assert_eq!(plain, b.stamp(&[]));
    let flags = [
        "--remap-path-prefix=HERE=/src",
        "-Copt-level=3",
        "--remap-path-prefix=HERE/home=/cargo",
    ];
    let mapped = a.stamp(&flags);
    assert_eq!(mapped, b.stamp(&flags));
    let apart = ["--remap-path-prefix", "HERE=/src", "-Copt-level=3"];
    assert_eq!(a.stamp(&apart), b.stamp(&apart));
    for other in [
        ["--remap-path-prefix", "HERE=/other", "-Copt-level=3"],
        ["--remap-path-prefix", "HERE=/src", "-Cdebuginfo=3"],
    ] {
        assert_ne!(a.stamp(&other), a.stamp(&apart), "{other:?}");
    }

    // What the program has in place of the folder counts, and so do the other flags, also one with a folder in it.
    for other in [
        [
            "--remap-path-prefix=HERE=/other",
            "-Copt-level=3",
            "--remap-path-prefix=HERE/home=/cargo",
        ],
        [
            "--remap-path-prefix=HERE=/src",
            "-Copt-level=2",
            "--remap-path-prefix=HERE/home=/cargo",
        ],
        [
            "--remap-path-prefix=HERE=/src",
            "-Copt-level=3",
            "--remap-path-prefix=HERE/home=/home",
        ],
        [
            "--remap-path-prefix=HERE=/src",
            "-Copt-level=3",
            "--cfg=a=\"b\"",
        ],
    ] {
        assert_ne!(a.stamp(&other), mapped, "{other:?}");
    }
    assert_ne!(mapped, plain);
    assert_ne!(a.stamp(&["--cfg=a=\"b\""]), a.stamp(&["--cfg=c=\"b\""]));
    assert_ne!(a.stamp(&["-Lnative=HERE"]), b.stamp(&["-Lnative=HERE"]));
    // One flag is not two, and the name of the flag counts.
    assert_ne!(a.stamp(&["-Ca", "b"]), a.stamp(&["-Cab"]));
    assert_ne!(a.stamp(&flags[..1]), a.stamp(&["=/src"]));
}
