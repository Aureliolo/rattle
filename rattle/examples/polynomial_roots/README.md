# Pure-Rattle Complex Polynomial Root Solver and Certificate Verifier

A standalone pure-Rattle (`#![dialect(Rattle)]`) exact root isolator and
certificate verifier for nonzero univariate polynomials over the Gaussian
rationals Q(i), with no dependencies outside `std`.

## What is proved and what rests on tests

Plainly: the 41 public kernels (`proved_core.rt`, `json.rt`, `solver.rt`,
`main.rt`), the arbitrary-precision arithmetic in `bigint.rt`, the polynomial
algebra, Cauchy root bound, interval arithmetic, and shifted Taylor-Horner
enclosures in `poly.rt`, and the structural/disjointness/grid contracts on
`verify` and `isolate` are proved by `cargo-rattle prove` to compute what their
contracts say; end-to-end root-isolation completeness, winding-to-root
correspondence in `verify`, and search termination rest on tests
(`cargo-rattle test`, `self-test`, and `platform_smoke.py`) alongside the
standalone mathematical bridge theorems in `proofs/`.

`cargo-rattle prove` checks the entire program on `x86_64-linux` for memory
safety, overflow freedom, slice bounds, and every `requires`/`ensures` contract
written in `src/*.rt` and `specs/*.antt` (with zero `unsafe`, zero axioms, and
zero `--unproved` functions).

- **Linux proof vs. Windows build/test**: `cargo-rattle prove` produces a
  machine-code proof verdict on `x86_64-linux` only. The crate declares
  `#![targets("x86_64-linux", "x86_64-windows")]` and builds and passes its
  native test and CLI smoke suites on Windows `x86_64`, but Windows binaries
  are built and tested rather than proved to machine code (per Rattle preview
  scope).
- **Shared code between solver and verifier**: `verify` in `src/solver.rt`
  never calls `isolate`, `contour`, or `squarefree_factors`, so it checks a
  certificate from its polynomial and contour partitions without re-running the
  search. However, `verify` and `isolate` share `src/bigint.rt`, `src/poly.rt`,
  and `src/proved_core.rt`; while all three now carry machine-checked
  functional contracts, any shared fault outside those contracts (or in the
  trusted compiler/checker base) would still affect both.
- **Strict JSON input**: the JSON reader in `src/json.rt` implements RFC 8259
  `\uXXXX` and UTF-16 surrogate-pair decoding, rejects leading-zero JSON numbers
  (such as `007`, `01`, `-01`, `01.5`), rejects duplicate object keys at all
  nesting depths via the proved `bytes_eq_slice` kernel, and rejects unknown
  keys on both the `solve` and `verify` schemas.
- **Performance and work budgets**: `max_work` bounds the number of exact
  contour subdivision steps, not wall-clock time or arbitrary-precision
  bit-length growth. High-degree polynomials such as `x^20 - 1` can take over a
  minute on a busy machine, especially in an unoptimized `prove` build versus
  `cargo-rattle build --release`.

## Layout

- `src/proved_core.rt`: 16 `#[total] pub fn` kernels for radix-2^64 limb
  arithmetic (`add_carry`, `sub_borrow`, `mul_add`, `div_limb`, `shr1_limb`),
  sign and determinant algebra (`sign_neg`, `product_sign`, `diff_sign_ordered`,
  `det_sign_from_cross`), winding counts (`ray_crossing_code`, `net_winding`,
  `winding_counts_slice`), and certificate guards (`box_excludes_zero_signs`,
  `all_segments_exclude_zero`, `rect_disjoint_flags`, `cert_degree_step`).
- `src/json.rt`, `specs/Json.antt`, `proofs/Json.antt`: strict RFC 8259 JSON
  codec with 13 `#[total] pub fn` proved lexical, hex/UTF-16 surrogate,
  escape, strict integer/rational, whitespace, and byte-slice equality kernels
  wired into the live parser and serializer.
- `src/bigint.rt`, `specs/Arith.antt`, `proofs/{Arith,NatCore,NatOps,NatBits,RatArith,IntRatGauss}.antt`:
  arbitrary-precision `Nat`, `Int`, `Rat`, `Gaussian`, and `exact_det_sign`
  over Q(i) with exact functional contracts and canonical/positive-denominator
  invariants.
- `src/poly.rt`, `proofs/{PolyArith,PolyProofs}.antt`: univariate polynomials
  (`Poly`: `trim`, `monic`, `mul`, `pow_u64`, `deriv`, `div_rem`, `div_exact`,
  `gcd`, `squarefree_factors`, `strict_bound_check`, arbitrary-precision
  exponential/binary-search `root_bound`, `eval_at`, `shift_coeffs`), ordered
  rational intervals (`Interval`), zero-exclusion (`ComplexBox`), complex
  `interval_horner`, shifted Taylor-Horner `enclosure`, and `segment_ray_code`,
  all with machine-checked functional contracts.
- `src/solver.rt`, `src/main.rt`, `specs/Solver.antt`, `proofs/{Solver,Invariants,ArithBridge}.antt`:
  adaptive contour subdivision isolator, certificate verifier, 12 additional
  `#[total] pub fn` proved solver/verifier/CLI kernels, ghost-bounded `Budget`
  (`work <= max_work`) preserved through `contour` and `isolate`, proved box,
  grid, disjointness, and factor-header contracts on `verify` and `isolate`,
  and a thin `#[unconfined]` stdio CLI (`solve`, `verify`, `ray`, `self-test`).
- `specs/MathBridge.antt`, `proofs/MathBridge.antt`: standalone zero-axiom
  AnTT mathematical bridge theorems over arbitrary `OrderedAlgebra`/`OrderedField`
  and Dedekind reals `ℝ` (`ℂ = ℝ × ℝ`).

## Proof scope

### 1. Contracts enforced directly on executable `.rt` functions by `cargo-rattle prove`

- All 41 public `#[total]` kernels in `src/proved_core.rt` (16), `src/json.rt`
  (13), `src/solver.rt` (11), and `src/main.rt` (1) have exact functional
  `ensures` contracts proved by `cargo-rattle prove` and checked `fixed`
  (0 loose, 0 open) by `cargo-rattle strength --deny-loose`.
- `src/bigint.rt` enforces exact functional `ensures` contracts across all 73
  `Nat`, `Int`, `Rat`, `Gaussian`, and `exact_det_sign` methods (including
  multi-limb carry propagation and denominator-accurate 2x2 determinant signs)
  plus `Nat::canonical` and `Rat::denom_pos` ghost invariants.
- `src/solver.rt` enforces `Budget` (`ghost bounded: work <= max_work`),
  `Budget::tick`, `contour` (`max_work` preservation), `RectBox::{width,height}`,
  `rect_disjoint`, `edge_point`, `verify_side_grid`, `verify_contour`
  (non-degenerate box, 4 sides, valid `[0,1]` grids), `verify_all_root_boxes_valid`,
  `verify_all_roots_disjoint`, `verify_factors_header_distinct`,
  `verify_root_contours_and_factors`, and 5-clause postconditions on both
  `verify` and `isolate` (schema/bits/work metadata, box validity/precision,
  pairwise open-interior disjointness, contour side/factor consistency, and
  distinct positive factor multiplicities).
- `src/poly.rt` is proved memory-safe, overflow-free, and bounds-safe, with
  range contracts on `ComplexBox::excludes_zero_flag` and `segment_ray_code`;
  full algebraic postconditions on polynomial arithmetic, interval enclosures,
  and the argument principle are not yet attached to `.rt` functions and are
  checked by tests.
- Only `read_input_bytes`, `write_all_fd`, and `main` in `src/main.rt` are
  marked `#[unconfined]` for file/stdio system calls.

### 2. Standalone AnTT mathematical theorems (not invoked by `.rt` contracts)

The following zero-axiom AnTT theorems are checked by `cargo-rattle prove` as
part of `proofs/`, over the same `specs/` definitions, but are standalone
mathematical proofs rather than preconditions/postconditions called directly by
`.rt` code:

- `proofs/Lib.antt`: sign-negation involution, segment-reversal crossing
  antisymmetry (`ray_code_antisymmetry`), and reversed-edge cancellation
  (`flip_count_*`, `reversed_edge_cancels_*`).
- `proofs/Json.antt`: RFC 8259 hex-nibble injectivity, UTF-16 surrogate range
  and injectivity, and strict leading-zero rejection lemmas.
- `proofs/ArithBridge.antt`, `proofs/MathBridge.antt`, and `proofs/Solver.antt`:
  complex ring laws, Brahmagupta-Fibonacci norm multiplicativity, exact
  synthetic Taylor shift, interval Horner and shifted-Taylor intersection
  enclosure soundness, zero-free straight-line chord homotopy in `ℂ \ {0}`,
  2x2 determinant <-> positive-ray crossing iff over `ℚ` and Dedekind `ℝ`, the
  Strict Cauchy L1 Complex Root Bound Theorem over Dedekind `ℂ = ℝ × ℝ`, and
  the `ℚ → ℝ` bridges for `spec_rect_disjoint_q`, `spec_root_box_valid_q`,
  `spec_grid_step_q`, `spec_edge_point_q`, and `CertValid`.

Whole-program verdict coverage and its trusted base are as documented in
`rattle/docs/WHAT-IS-PROVED.md` and `rattle/docs/THREAT_MODEL.md`.

## Build, prove, and test

```sh
cargo-rattle prove --offline --no-cache
cargo-rattle strength --offline --deny-loose
cargo-rattle test --offline
./target/prove/bin/poly_roots self-test
python3 -B platform_smoke.py --target linux-x86_64 ./target/prove/bin/poly_roots
echo '{"coefficients":[1,0,0,0,1],"bits":12}' | ./target/prove/bin/poly_roots solve - > cert.json
./target/prove/bin/poly_roots verify cert.json
```

Unit tests (`cargo-rattle test --offline`) include explicit regression coverage
for multi-limb coefficients above `2^64`, denominator-sensitive `exact_det_sign`
cases across four distinct prime denominators, forged duplicate-box
certificates, degenerate boxes in `verify_contour`, oversized factor degrees
rejected before GCD, large-coefficient root bounds (`P(x) = x - 2^8191`), and
strict RFC 8259 JSON escapes, leading-zero rejection, duplicate-key rejection,
and unknown-key rejection.
