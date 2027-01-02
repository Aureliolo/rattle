// Copyright 2027 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

//! Loading root certificates from PEM text, a PEM file, or the system bundle.
//!
//! Owns: `SYSTEM_PATHS`, `from_pem`, `from_file`, and `system`.
//! Never absorbs: certificate verification (`x509::trust`) or TLS handshakes (`tls`).
//!
//! Nothing is read from disk unless the caller asks. An empty, missing, unreadable,
//! or invalid bundle is always an error and never falls back to trusting anything.

#[cfg(any(windows, test))]
use std::collections::HashSet;
use std::fs::File;
#[cfg(any(target_os = "linux", test))]
use std::io;
use std::io::Read;
use std::path::Path;
#[cfg(windows)]
use std::time::{SystemTime, UNIX_EPOCH};
use x509::trust::{Roots, RootsError};

/// Maximum bytes read from a single PEM bundle file (4 MiB).
pub const MAX_BUNDLE_BYTES: usize = 4 * 1024 * 1024;
#[cfg(windows)]
const MAX_CERT_BYTES: usize = 64 * 1024;
#[cfg(windows)]
const MAX_STORE_CERTS: usize = 4096;
/// OID for TLS Web Server Authentication (`id-kp-serverAuth`).
#[cfg(any(windows, test))]
pub(crate) const OID_SERVER_AUTH: &str = "1.3.6.1.5.5.7.3.1";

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
    parse_pem(text, false)
}

/// Parses PEM certificates up to [`MAX_BUNDLE_BYTES`]. When `skip_unusable` is
/// true, certificates refused with `RootsError::NotACertificate` are omitted
/// (never weakening trust); `TooMany`, malformed PEM, and an empty result are
/// always errors.
fn parse_pem(text: &str, skip_unusable: bool) -> Result<Roots, String> {
    if text.len() > MAX_BUNDLE_BYTES {
        return Err(format!("root bundle exceeds {MAX_BUNDLE_BYTES} bytes"));
    }
    let blocks = tls::pem::certificates(text).map_err(|why| format!("no certificate could be read from it ({why})"))?;
    let mut roots = Roots::new();
    for der in &blocks {
        match roots.add_der(der) {
            Ok(()) => {}
            Err(RootsError::NotACertificate(_)) if skip_unusable => continue,
            Err(why) => return Err(format!("a certificate in it cannot be used ({why})")),
        }
    }
    if roots.is_empty() {
        return Err("no usable certificate was found in it".to_string());
    }
    Ok(roots)
}

/// Reads the PEM certificate bundle at `path` (bounded by [`MAX_BUNDLE_BYTES`])
/// and parses it with [`from_pem`].
pub fn from_file(path: &Path) -> Result<Roots, String> {
    let file = File::open(path).map_err(|why| format!("cannot read root bundle {}: {why}", path.display()))?;
    read_bundle(path, file, false)
}

fn read_bundle(path: &Path, file: File, skip_unusable: bool) -> Result<Roots, String> {
    let mut bytes = Vec::new();
    file.take(MAX_BUNDLE_BYTES as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(|why| format!("cannot read root bundle {}: {why}", path.display()))?;
    if bytes.len() > MAX_BUNDLE_BYTES {
        return Err(format!("root bundle {} exceeds {MAX_BUNDLE_BYTES} bytes", path.display()));
    }
    let text = String::from_utf8(bytes)
        .map_err(|_| format!("invalid root bundle {}: not valid UTF-8", path.display()))?;
    parse_pem(&text, skip_unusable).map_err(|why| format!("invalid root bundle {}: {why}", path.display()))
}

/// How a certificate's store metadata restricts its usage.
#[cfg(any(windows, test))]
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum KeyUse {
    All,
    Only(Vec<String>),
    None,
}

/// Plain certificate entry evaluated by [`select_roots`] so policy tests run on every OS.
#[cfg(any(windows, test))]
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct CandidateRoot {
    pub der: Vec<u8>,
    pub uses: KeyUse,
    pub not_before: i64,
    pub not_after: i64,
    pub has_disallowed: bool,
    pub disallowed_ekus: Option<Vec<u8>>,
    pub has_not_before_distrust: bool,
    pub not_before_ekus: Option<Vec<u8>>,
}

/// Returns `true` when a distrusted/not-before property's paired DER `SEQUENCE OF OID`
/// is missing, empty, invalid, or names `id-kp-serverAuth` or `anyExtendedKeyUsage` (`2.5.29.37.0`).
#[cfg(any(windows, test))]
fn blocks_server_auth_eku(der: Option<&[u8]>) -> bool {
    let Some(bytes) = der else { return true };
    let mut outer = x509::der::Reader::new(bytes);
    let Ok(seq) = outer.expect(x509::der::tag::SEQUENCE) else { return true };
    if outer.finish().is_err() || seq.content.is_empty() {
        return true;
    }
    let mut items = x509::der::Reader::new(seq.content);
    while !items.is_empty() {
        let Ok(oid) = items.expect(x509::der::tag::OID) else { return true };
        if x509::der::oid(oid.content).is_err() {
            return true;
        }
        if oid.content == x509::oid::SERVER_AUTH || oid.content == x509::oid::ANY_EXTENDED_KEY_USAGE {
            return true;
        }
    }
    false
}

/// Selects usable server-auth root certificates at Unix time `now`:
/// - drops entries whose `uses` neither allows all uses nor lists `OID_SERVER_AUTH`,
/// - drops entries whose exact DER bytes appear in `disallowed`,
/// - drops entries carrying `CERT_DISALLOWED_FILETIME_PROP_ID` (104) or
///   `CERT_NOT_BEFORE_FILETIME_PROP_ID` (126) unless the paired EKU list (122 or 127)
///   parses cleanly and names neither `ServerAuth` nor `anyExtendedKeyUsage`,
/// - drops entries not yet valid (`now < not_before`) or expired (`now > not_after`),
/// - drops entries rejected by `x509` with `RootsError::NotACertificate`.
/// `RootsError::TooMany` and an empty resulting store remain errors.
#[cfg(any(windows, test))]
pub(crate) fn select_roots(
    candidates: &[CandidateRoot],
    disallowed: &[Vec<u8>],
    now: i64,
) -> Result<Roots, String> {
    let blocked: HashSet<&[u8]> = disallowed.iter().map(Vec::as_slice).collect();
    let mut roots = Roots::new();
    for cert in candidates {
        let allowed_use = match &cert.uses {
            KeyUse::All => true,
            KeyUse::Only(oids) => oids.iter().any(|oid| oid == OID_SERVER_AUTH),
            KeyUse::None => false,
        };
        if !allowed_use {
            continue;
        }
        if blocked.contains(cert.der.as_slice()) {
            continue;
        }
        if cert.has_disallowed && blocks_server_auth_eku(cert.disallowed_ekus.as_deref()) {
            continue;
        }
        if cert.has_not_before_distrust && blocks_server_auth_eku(cert.not_before_ekus.as_deref()) {
            continue;
        }
        if now < cert.not_before {
            continue;
        }
        if now > cert.not_after {
            continue;
        }
        match roots.add_der(&cert.der) {
            Ok(()) => {}
            Err(RootsError::NotACertificate(_)) => continue,
            Err(why) => return Err(format!("a certificate in it cannot be used ({why})")),
        }
    }
    if roots.is_empty() {
        return Err("no usable system root certificate was found".to_string());
    }
    Ok(roots)
}

/// Loads the system's trusted root certificates.
///
/// Supported on Linux (checking [`SYSTEM_PATHS`] in order) and Windows (reading
/// current-user `ROOT`, which includes machine roots, minus `Disallowed`, entries
/// without `ServerAuth`/all-uses EKU, and expired or not-yet-valid certificates).
/// On other platforms (macOS) this returns an error until their native store is
/// wired in. Never reads anything unless called, and never trusts anything on failure.
///
/// Certificates that `x509` refuses with `RootsError::NotACertificate` are left
/// out (so a server chaining only to one of them is refused). `TooMany`, malformed
/// PEM, an unreadable `Disallowed` store on Windows, and a store with no usable
/// certificate left remain errors.
///
/// Note: on Linux, `x509` reads only a root's name, key, and name constraints, so
/// distrust dates are not applied. On Windows, many roots are fetched lazily only
/// when Windows' own verifier needs them, so a fresh machine's store can be
/// incomplete; servers chaining to unfetched roots are refused.
pub fn system() -> Result<Roots, String> {
    #[cfg(target_os = "linux")]
    {
        let paths: Vec<&Path> = SYSTEM_PATHS.iter().map(Path::new).collect();
        return first_bundle(&paths);
    }
    #[cfg(windows)]
    {
        let stores = foreign::certs::system_stores(foreign::certs::Limits {
            max_certs: MAX_STORE_CERTS,
            max_cert_bytes: MAX_CERT_BYTES,
            max_total_bytes: MAX_BUNDLE_BYTES,
        })?;
        let secs = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|_| "system clock is before the Unix epoch".to_string())?
            .as_secs();
        let now = i64::try_from(secs).map_err(|_| "system clock overflows i64".to_string())?;
        let candidates: Vec<CandidateRoot> = stores
            .roots
            .into_iter()
            .map(|cert| CandidateRoot {
                der: cert.der,
                uses: match cert.uses {
                    foreign::certs::KeyUsage::All => KeyUse::All,
                    foreign::certs::KeyUsage::Only(oids) => KeyUse::Only(oids),
                    foreign::certs::KeyUsage::None => KeyUse::None,
                },
                not_before: cert.not_before,
                not_after: cert.not_after,
                has_disallowed: cert.has_disallowed,
                disallowed_ekus: cert.disallowed_ekus,
                has_not_before_distrust: cert.has_not_before_distrust,
                not_before_ekus: cert.not_before_ekus,
            })
            .collect();
        return select_roots(&candidates, &stores.disallowed, now);
    }
    #[cfg(not(any(target_os = "linux", windows)))]
    {
        Err("system root certificates are currently supported on Linux and Windows only".to_string())
    }
}

/// Finds the first existing bundle in `paths` and loads it with `skip_unusable = true`.
/// Continues only on `io::ErrorKind::NotFound`; permission errors, unreadable
/// files, broken PEM, or a bundle with no usable certificate left are errors.
#[cfg(any(target_os = "linux", test))]
pub(crate) fn first_bundle(paths: &[&Path]) -> Result<Roots, String> {
    for path in paths {
        match File::open(path) {
            Ok(file) => return read_bundle(path, file, true),
            Err(why) if why.kind() == io::ErrorKind::NotFound => continue,
            Err(why) => return Err(format!("cannot read root bundle {}: {why}", path.display())),
        }
    }
    Err("no system root certificate bundle was found".to_string())
}
