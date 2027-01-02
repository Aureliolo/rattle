//! `foreign`: the calls into other languages that the stack needs and plain Rust cannot make, each in
//! its own module, so that the crates that use them stay free of `unsafe`.
//!
//! Owns: `prng` (on Windows, `ProcessPrng` of `bcryptprimitives.dll`, the system's random bytes),
//! `certs` (on Windows, reading the `ROOT` and `Disallowed` stores from `crypt32.dll`),
//! `webview` (on macOS, one window with the system's web view) and `platform` (on macOS, the permission
//! for the camera and the microphone, and the Dock icon's label).
//! Never absorbs: any logic. A module here is thin declarations, `unsafe` blocks with `SAFETY`
//! comments, and safe functions that say what they do and do not promise; what to do with the
//! answer belongs to the caller (`crypto::random` decides what a failure means; `client::roots`
//! decides which certificates to trust). No crates.
//!
//! `webview` needs more than one call, since AppKit calls back into it; it still asks its caller
//! what to answer.
//!
//! On any other system the crate is empty: it compiles and has nothing to call.

#[cfg(windows)]
pub mod certs;
#[cfg(windows)]
pub mod prng;
#[cfg(target_os = "macos")]
pub mod platform;
#[cfg(target_os = "macos")]
pub mod webview;

#[cfg(test)]
mod tests;
