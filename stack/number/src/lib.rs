// Copyright 2026 Open Rattle contributors
// SPDX-License-Identifier: Apache-2.0

//! Arbitrary-width signed integers and exact, scaled decimal arithmetic.
//! Decimal division and rounding take a scale and a rounding strategy;
//! neither uses binary floating point.

pub mod integer;
pub mod decimal;

pub use integer::{BigInt, MAX_DIGITS};
pub use decimal::{Decimal, Rounding, MAX_SCALE};

/// Errors in number parsing or arithmetic.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[non_exhaustive]
pub enum Error {
    InvalidNumber,
    DivisionByZero,
    ScaleTooLarge,
    /// Text with more than `MAX_DIGITS` digits.
    TooManyDigits,
}

#[cfg(test)]
mod tests;
