# AnTT @VERSION@ for ARM64 Linux

This folder contains `antt` and `antt-core` from commit `@COMMIT@`. It does not contain a Rattle compiler. The highest glibc symbol version required by the two executables is **@GLIBC@**. Check `getconf GNU_LIBC_VERSION` on your machine. This is a requirement of the linked binaries, not a promise about other system libraries or the oldest distribution that runs them.

Check the archive against its published checksum before unpacking. From the folder containing the archive and its `.sha256` file:

```sh
sha256sum -c antt-aarch64-linux.tar.gz.sha256
tar xzf antt-aarch64-linux.tar.gz
cd antt-aarch64-linux
sha256sum --quiet -c SHA256SUMS
./antt --version
./antt check lib
./antt check examples/first-proof
```

`./antt check examples/wrong-proof` should refuse the altered proof with `TypeMismatch`. `BUILD-INFO.md` records the toolchain, commit and checksums; `licenses/` contains third-party notices. Matching a checksum confirms that the bytes match the stated digest, not who published it.
