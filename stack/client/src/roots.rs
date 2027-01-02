// Copyright 2026 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

//! Loading root certificates from PEM text, a PEM file, or the system bundle.
//!
//! Owns: `SYSTEM_PATHS`, `from_pem`, `from_file`, and `system`.
//! Never absorbs: certificate verification (`x509::trust`) or TLS handshakes (`tls`).
//!
//! Nothing is read from disk unless the caller asks. An empty, missing, unreadable,
//! or invalid bundle is always an error and never falls back to trusting anything.

use std::fs::File;
use std::io::{self, Read};
use std::path::Path;
use x509::trust::Roots;

/// Maximum bytes read from a single PEM bundle file (4 MiB).
pub const MAX_BUNDLE_BYTES: usize = 4 * 1024 * 1024;

/// Standard PEM CA bundle locations checked in order on Linux.
pub const SYSTEM_PATHS: &[&str] = &[
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
    "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
    "/etc/ssl/cert.pem",
];

/// Every `CERTIFICATE` block of `text` becomes a root. Other blocks are skipped.
/// An empty text, a text with no certificate, a block that is not a valid
/// certificate, or more than `x509::trust::MAX_ROOTS` certificates is an error.
pub fn from_pem(text: &str) -> Result<Roots, String> {
    if text.len() > MAX_BUNDLE_BYTES {
        return Err(format!("root bundle exceeds {MAX_BUNDLE_BYTES} bytes"));
    }
    let blocks = tls::pem::certificates(text).map_err(|why| format!("no certificate could be read from it ({why})"))?;
    let mut roots = Roots::new();
    for der in &blocks {
        roots.add_der(der).map_err(|why| format!("a certificate in it cannot be used ({why})"))?;
    }
    Ok(roots)
}

/// Reads the PEM certificate bundle at `path` (bounded by [`MAX_BUNDLE_BYTES`])
/// and parses it with [`from_pem`].
pub fn from_file(path: &Path) -> Result<Roots, String> {
    let file = File::open(path).map_err(|why| format!("cannot read root bundle {}: {why}", path.display()))?;
    read_bundle(path, file)
}

fn read_bundle(path: &Path, file: File) -> Result<Roots, String> {
    let mut bytes = Vec::new();
    file.take(MAX_BUNDLE_BYTES as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(|why| format!("cannot read root bundle {}: {why}", path.display()))?;
    if bytes.len() > MAX_BUNDLE_BYTES {
        return Err(format!("root bundle {} exceeds {MAX_BUNDLE_BYTES} bytes", path.display()));
    }
    let text = String::from_utf8(bytes)
        .map_err(|_| format!("invalid root bundle {}: not valid UTF-8", path.display()))?;
    from_pem(&text).map_err(|why| format!("invalid root bundle {}: {why}", path.display()))
}

/// Loads the system's trusted root certificates.
///
/// Currently supported on Linux, checking [`SYSTEM_PATHS`] in order. On other
/// platforms (macOS, Windows) this returns an error until their native stores
/// are wired in. Never reads anything unless called, and never trusts anything
/// on failure.
///
/// Note: `x509` currently reads only a root's name, key, and name constraints,
/// so distrust dates are not applied.
pub fn system() -> Result<Roots, String> {
    if !cfg!(target_os = "linux") {
        return Err("system root certificates are currently supported on Linux only".to_string());
    }
    let paths: Vec<&Path> = SYSTEM_PATHS.iter().map(Path::new).collect();
    first_bundle(&paths)
}

/// Finds the first existing bundle in `paths` and loads it with [`from_file`].
/// Refuses when no path exists, or when the first existing bundle is unreadable,
/// empty, or invalid (it does not silently skip a broken bundle).
pub(crate) fn first_bundle(paths: &[&Path]) -> Result<Roots, String> {
    for path in paths {
        match File::open(path) {
            Ok(file) => return read_bundle(path, file),
            Err(why) if why.kind() == io::ErrorKind::NotFound => continue,
            Err(why) => return Err(format!("cannot read root bundle {}: {why}", path.display())),
        }
    }
    Err("no system root certificate bundle was found".to_string())
}
