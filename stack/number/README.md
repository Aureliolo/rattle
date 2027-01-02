# number

Arbitrary-width signed integers and exact decimal numbers, with no stack
dependencies and no I/O.

Written by Fabian (Apache License 2.0). The repository's NOTICE says where it comes from.

```rust
use number::{BigInt, Decimal, Rounding};

let a = BigInt::parse("99999999999999999999")?;
assert_eq!(a.add(&BigInt::one()).format(), "100000000000000000000");

let price = Decimal::parse("19.99")?;
let total = price.mul(&Decimal::parse("3")?)?;
assert_eq!(total.format(), "59.97");
let individual = Decimal::parse("10.00")?.div(
    &Decimal::parse("3")?, 2, Rounding::MidpointNearestEven)?;
assert_eq!(individual.format(), "3.33");
```

| Type | What it does |
|---|---|
| `BigInt` | Parses ASCII signed base-ten integers and writes canonical text; exact addition, subtraction, multiplication and comparison; division with a quotient truncated toward zero and a remainder with the dividend's sign |
| `Decimal` | A `BigInt` coefficient and a fractional scale; parses and prints without floating point, keeps trailing fractional zeroes in text, compares numerical values across scales, adds/subtracts exactly at the greater input scale, multiplies at the sum of input scales |
| `Rounding` | Toward zero, nearest with ties away from zero, or nearest with ties going to the even last digit; decimal rounding and division both require an explicit result scale and strategy |

Parsing accepts an optional sign followed by one or more ASCII digits;
a decimal point must have digits on both sides. Exponents, separators,
whitespace, bare signs and non-ASCII digits are errors. Negative zero
is represented as zero. Decimal formatting retains the scale (for
example, `0.000`); numeric comparison does not distinguish trailing
fractional zeroes. A call to `round` with more places pads by zeroes;
a call with fewer rounds. Division rounds once, using the full remainder.
A zero divisor gives `Error::DivisionByZero`, including a decimal zero
with a nonzero scale.

A coefficient or integer is not bounded by a machine integer width. Text
with more than `MAX_DIGITS = 10_000` digits, leading zeroes not counted,
is refused with `Error::TooManyDigits`, so the slowest operation on two numbers
read from text, a multiplication, stays under 0.2 s: measured at the limit, on one core of an x86-64
server, 132 ms in a release build with Rattle 0.1.0 and 185 ms with `rustc -O`. A `div` at a scale of
10,000 took at most 56 ms. Results of
arithmetic are not held to the limit: a caller that multiplies again and
again has to bound that itself. The decimal
fractional scale is explicitly bounded by `MAX_SCALE = 10_000`. Parsing,
construction and operations that exceed it return `Error::ScaleTooLarge`;
multiplication does not silently discard digits to fit it. Integers use
a canonical sign and a base-ten digit vector. Addition and subtraction
use carry and borrow, multiplication uses digit products, and division
takes four digits at a time. This implementation favors simple behavior
over high-throughput bignum algorithms.

The arithmetic is tested, not proved. It does not claim constant-time
operation.

Run `stack/test.sh number` for direct known-answer and edge-case tests,
including machine-integer comparison and both signs of rounded results.
Run `python3 -B stack/controls.py number` for its negative controls
(with the same compiler package as the stack tests).

`Error` and `Rounding` are `#[non_exhaustive]`: a later 0.1 version may add a case.
