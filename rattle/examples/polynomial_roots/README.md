# Proved Pure-Rattle Complex Polynomial Root Solver

A standalone pure-Rattle (`#![dialect(Rattle)]`) exact root isolator and
independent certificate verifier for nonzero polynomials over the Gaussian
rationals Q(i), with no dependencies outside `std`.

## What is in this example

- `specs/Lib.antt`: zero-axiom AnTT specifications for sign and 2x2 determinant
  algebra, half-open positive-ray crossings, slice winding counts, convex
  rectangle zero-exclusion, and rectangle disjointness.
- `proofs/Lib.antt` and `proofs/Invariants.antt`: zero-axiom AnTT theorems
  (including sign-negation involution, segment-reversal crossing antisymmetry,
  shared interior-edge cancellation across box splits, concatenation additivity)
  and loop invariants with termination measures for the slice checkers.
- `src/proved_core.rt`: 16 `#[total]` kernels covering radix-2^64 limb
  arithmetic (`add_carry`, `sub_borrow`, `mul_add`, `div_limb`, `shr1_limb`),
  arbitrary-precision sign/determinant algebra (`sign_neg`, `product_sign`,
  `diff_sign_ordered`, `det_sign_from_cross`), integrated winding counts
  (`ray_crossing_code`, `net_winding`, `winding_counts_slice`), and certificate
  guards (`box_excludes_zero_signs`, `all_segments_exclude_zero`,
  `rect_disjoint_flags`, `cert_degree_step`). All 16 report `fixed` under
  `cargo-rattle strength`.
- `src/bigint.rt`, `src/poly.rt`, `src/solver.rt`, `src/json.rt`, `src/main.rt`:
  pure-Rattle arbitrary-precision `Nat`/`Int`/`Rat`/`Gaussian`, polynomial
  Euclidean GCD and Yun/Musser square-free decomposition, strict Cauchy L1 root
  bound, exact complex interval Horner and shifted Taylor-Horner enclosures,
  contour subdivision and root isolation, an independent certificate verifier,
  a strict JSON codec, and a thin `#[unconfined]` stdio CLI (`solve`, `verify`,
  `ray`, `self-test`).

## Build, prove, and test

```sh
cargo-rattle prove --offline --no-cache
cargo-rattle strength
cargo-rattle test --offline
./target/prove/bin/poly_roots self-test
echo '{"coefficients":[1,0,0,0,1],"bits":12}' | ./target/prove/bin/poly_roots solve - > cert.json
./target/prove/bin/poly_roots verify cert.json
```

## Proof scope

- All 16 `#[total]` kernels in `src/proved_core.rt` have functional contracts
  proved by `cargo-rattle prove` and checked `fixed` by `cargo-rattle strength`.
- The dynamic solver, verifier, polynomial, rational, and JSON modules have no
  `unsafe`, no foreign functions, no axioms, and no `#[unconfined]` items;
  `cargo-rattle prove` checks them for memory safety, overflow freedom, slice
  bounds, and callee preconditions.
- Only `read_input_bytes`, `write_all_fd`, and `main` in `src/main.rt` are
  marked `#[unconfined]` for file/stdio system calls.
- Whole-program verdict coverage and its trusted base are as documented in
  `rattle/docs/WHAT-IS-PROVED.md` and `rattle/docs/THREAT_MODEL.md`.
