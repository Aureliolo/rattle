# Building with Nix

The flake builds the Rattle compiler on x86-64 Linux and provides a development shell. Run these commands from the repository root with Nix flakes enabled.

```sh
nix build .
./result/bin/rattle --help
nix develop
```

The build uses the repository's pinned Rust nightly and musl target, vendors the dependencies in `antt/Cargo.lock`, and runs `rattle/bootstrap.sh` in the Nix sandbox. The bootstrap builds AnTT, builds the first Rattle compiler with AnTT, then rebuilds the compiler through stage 5 and checks that stages 4 and 5 match byte for byte. It takes hours on a cold build. Nix fetches the pinned dependencies before the sandboxed build, which runs offline. The compiler records version `0-unstable` and the flake's Git revision, including a dirty marker for an edited checkout.

The compiler is installed at `result/bin/rattle`. Its repository, Cargo dependency, and Rust runtime license notices are under `result/share/doc/rattle/`. This package contains the compiler; the source tree supplies the standard library, contracts, and examples used when developing Rattle projects.

## Starting from a release compiler

```sh
nix build .#rattle-from-release --cores 20
```

This package pins the Linux x86-64 compiler from `v0.1.0-preview.4` by the SHA-256 of its release archive and passes it to `bootstrap.sh` to build stage 1. AnTT is still built for source generation, using the bootstrap's existing lighter profile for a supplied compiler. Stages 2 through 5 and the final byte-for-byte comparison remain unchanged. The release compiler and its license notices are available as `rattle-from-release.bootstrapCompiler`.

Choosing this package means trusting the downloaded release compiler as well as the source build's normal inputs; the default package continues to build stage 1 with AnTT. The pinned release must still understand the current compiler sources. If it no longer does, this package fails and needs a compatible release; it does not silently choose a different seed or switch the default bootstrap.

## Parallelism

```sh
nix build . --cores 20
nix build .#rattle-parallel --cores 20 --out-link result-parallel
```

Cargo uses Nix's allocated core count. The default package keeps the bootstrap's memory-based limit for AnTT workers. The optional `rattle-parallel` package sets `JOBS` to Nix's allocated core count instead, which is useful on machines with enough RAM or dynamically assigned memory. AnTT initially budgets 4 GiB per worker and retries failed jobs with fewer workers and larger memory limits. Twenty workers can therefore need around 80 GiB. This override applies to AnTT's bootstrap workers; the fork's later stages retain their own scheduling. `--cores` does not impose a global process limit. Use `--max-jobs` to limit how many Nix derivations run at once.

## Development shell

The shell includes the pinned Rust toolchain with the musl target, Clippy, rustfmt, rust-src, rust-analyzer, the repository's exact Bazel version, GCC, Make, pkg-config, Python, Git, ripgrep, GDB, strace, time, ShellCheck, and nixfmt. It adds the Rust toolchain's linker to `PATH`, as required by the bootstrap wrapper. The compiler itself is built separately with `nix build .`; to use that compiler inside the shell, run `export PATH="$PWD/result/bin:$PATH"`.

```sh
nix develop --command python3 tools/check.py --quick
nix fmt
```

The shell supplies tools for repository development, but does not prefetch Cargo or Bazel downloads for manual builds. The Nix package's offline Cargo setup is confined to the package build. Changes to Rust or Bazel pins may also require updating the flake's toolchain or Bazel source hash. New files must be added to Git before Nix includes them in a local Git flake.

`flake.nix` and `flake.lock` live at the repository root so `nix build .` and `nix develop` work without a path fragment. The lockfile pins nixpkgs and rust-overlay independently of the repository's language toolchain pins.
