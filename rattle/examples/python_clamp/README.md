# Calling a Rattle slice function from Python

A minimal library built into a single-file CPython 3.11+ `abi3` extension with `cargo rattle pyext`:

- `clamp_f32(values: &mut [f32], lo: f32, hi: f32) -> usize` clamps an `f32` buffer in place and returns how many elements changed.
- `sum_u64(values: &[u64]) -> u64` returns the wrapping sum of a `u64` buffer.

## Build and run (Linux, with `gcc`/`clang` and `python3-dev`)

```console
$ cargo rattle pyext
$ PYTHONPATH=target/debug/pyext python3 -c '
import array, python_clamp
xs = array.array("f", [-2.0, 0.5, 4.0])
changed = python_clamp.clamp_f32(xs, 0.0, 1.0)
assert changed == 2 and list(xs) == [0.0, 0.5, 1.0]
assert python_clamp.sum_u64(array.array("Q", [10, 20, 30])) == 60
'
```

No verdict covers this extension yet: `cargo rattle pyext` links with `--unproved`, and run-time checks of indexes and arithmetic run unless `--unchecked` is passed. Proof integration for Python extensions is a later step of #43.
