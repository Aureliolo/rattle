// Copyright 2027 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

//! Reading Windows system certificate stores (`ROOT` and `Disallowed`) via `crypt32.dll`.
//!
//! Owns: raw Win32 store enumeration, bounded DER copying, `CertGetEnhancedKeyUsage`,
//! and `FILETIME`-to-Unix conversion. Every opened `HCERTSTORE` and `PCCERT_CONTEXT`
//! is freed on every exit path.
//! Never absorbs: trust policy (which EKUs, dates, or distrust rules apply); callers
//! decide what to accept or reject.
//!
//! Uses `kind = "raw-dylib"` so `rustc` emits imports without a build script or SDK
//! import library, matching `prng.rs`.

use std::ffi::{CStr, c_char, c_int, c_void};
use std::io;
use std::ptr;

const X509_ASN_ENCODING: u32 = 0x0000_0001;
const CRYPT_E_NOT_FOUND: i32 = 0x8009_2004_u32 as i32;
const CERT_DISALLOWED_FILETIME_PROP_ID: u32 = 104;
const CERT_DISALLOWED_ENHKEY_USAGE_PROP_ID: u32 = 122;
const CERT_NOT_BEFORE_FILETIME_PROP_ID: u32 = 126;
const CERT_NOT_BEFORE_ENHKEY_USAGE_PROP_ID: u32 = 127;
/// `11_644_473_600` seconds between `1601-01-01T00:00:00Z` and `1970-01-01T00:00:00Z`,
/// expressed in 100-nanosecond `FILETIME` ticks.
const WINDOWS_TO_UNIX_EPOCH_TICKS: i128 = 116_444_736_000_000_000;
const TICKS_PER_SECOND: i128 = 10_000_000;
const MAX_EKU_BUFFER_BYTES: u32 = 64 * 1024;
const MAX_PROP_BYTES: u32 = 64 * 1024;
const MAX_EKU_OIDS: usize = 256;
const MAX_OID_LEN: usize = 128;

/// Enhanced Key Usage property/extension state reported by Windows.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum KeyUsage {
    /// No EKU extension or property (`cUsageIdentifier == 0` with `CRYPT_E_NOT_FOUND`).
    All,
    /// Restricted to the listed OID strings.
    Only(Vec<String>),
    /// Explicitly empty usage list (`cUsageIdentifier == 0` with error 0): no valid uses.
    None,
}

/// One certificate copied out of a Windows store with its raw validity, EKU, and distrust properties.
#[non_exhaustive]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct StoreCert {
    pub der: Vec<u8>,
    pub uses: KeyUsage,
    /// Validity start in Unix seconds (rounded up from 100 ns `FILETIME` ticks).
    pub not_before: i64,
    /// Validity end in Unix seconds (rounded down from 100 ns `FILETIME` ticks).
    pub not_after: i64,
    /// Whether `CERT_DISALLOWED_FILETIME_PROP_ID` (104) is present on the store entry (even if 0 bytes).
    pub has_disallowed: bool,
    /// Raw DER bytes of `CERT_DISALLOWED_ENHKEY_USAGE_PROP_ID` (122), if readable and non-empty.
    pub disallowed_ekus: Option<Vec<u8>>,
    /// Whether `CERT_NOT_BEFORE_FILETIME_PROP_ID` (126) is present on the store entry (even if 0 bytes).
    pub has_not_before_distrust: bool,
    /// Raw DER bytes of `CERT_NOT_BEFORE_ENHKEY_USAGE_PROP_ID` (127), if readable and non-empty.
    pub not_before_ekus: Option<Vec<u8>>,
}

/// Raw contents of Windows' current-user `ROOT` (includes machine roots) and `Disallowed` stores.
#[non_exhaustive]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SystemStores {
    pub roots: Vec<StoreCert>,
    pub disallowed: Vec<Vec<u8>>,
}

/// Caller-supplied bounds on certificate count and copied byte sizes per store.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Limits {
    pub max_certs: usize,
    pub max_cert_bytes: usize,
    pub max_total_bytes: usize,
}

#[repr(C)]
struct FileTime {
    dw_low_date_time: u32,
    dw_high_date_time: u32,
}

#[repr(C)]
struct CryptoApiBlob {
    cb_data: u32,
    pb_data: *mut u8,
}

#[repr(C)]
struct CryptBitBlob {
    cb_data: u32,
    pb_data: *mut u8,
    c_unused_bits: u32,
}

#[repr(C)]
struct CryptAlgorithmIdentifier {
    psz_obj_id: *mut c_char,
    parameters: CryptoApiBlob,
}

#[repr(C)]
struct CertPublicKeyInfo {
    algorithm: CryptAlgorithmIdentifier,
    public_key: CryptBitBlob,
}

#[repr(C)]
struct CertInfo {
    dw_version: u32,
    serial_number: CryptoApiBlob,
    signature_algorithm: CryptAlgorithmIdentifier,
    issuer: CryptoApiBlob,
    not_before: FileTime,
    not_after: FileTime,
    subject: CryptoApiBlob,
    subject_public_key_info: CertPublicKeyInfo,
    issuer_unique_id: CryptBitBlob,
    subject_unique_id: CryptBitBlob,
    c_extension: u32,
    rg_extension: *mut c_void,
}

#[repr(C)]
struct CertContext {
    dw_cert_encoding_type: u32,
    pb_cert_encoded: *const u8,
    cb_cert_encoded: u32,
    p_cert_info: *const CertInfo,
    h_cert_store: *mut c_void,
}

#[repr(C)]
struct CertEnhKeyUsage {
    c_usage_identifier: u32,
    rgpsz_usage_identifier: *mut *mut c_char,
}

#[link(name = "kernel32", kind = "raw-dylib")]
unsafe extern "system" {
    fn SetLastError(dw_err_code: u32);
}

#[link(name = "crypt32", kind = "raw-dylib")]
unsafe extern "system" {
    fn CertOpenSystemStoreW(h_prov: usize, sz_subsystem_protocol: *const u16) -> *mut c_void;
    fn CertCloseStore(h_cert_store: *mut c_void, dw_flags: u32) -> c_int;
    fn CertEnumCertificatesInStore(
        h_cert_store: *mut c_void,
        p_prev_cert_context: *const CertContext,
    ) -> *const CertContext;
    fn CertFreeCertificateContext(p_cert_context: *const CertContext) -> c_int;
    fn CertGetEnhancedKeyUsage(
        p_cert_context: *const CertContext,
        dw_flags: u32,
        p_usage: *mut CertEnhKeyUsage,
        pcb_usage: *mut u32,
    ) -> c_int;
    fn CertGetCertificateContextProperty(
        p_cert_context: *const CertContext,
        dw_prop_id: u32,
        pv_data: *mut u8,
        pcb_data: *mut u32,
    ) -> c_int;
}

struct StoreGuard(*mut c_void);

impl Drop for StoreGuard {
    fn drop(&mut self) {
        if !self.0.is_null() {
            // SAFETY: `self.0` was returned by `CertOpenSystemStoreW` and has not been closed yet.
            unsafe {
                let _ = CertCloseStore(self.0, 0);
            }
        }
    }
}

struct ContextGuard(*const CertContext);

impl Drop for ContextGuard {
    fn drop(&mut self) {
        if !self.0.is_null() {
            // SAFETY: `self.0` is an active context returned by `CertEnumCertificatesInStore`
            // that was not handed back to `CertEnumCertificatesInStore`.
            unsafe {
                let _ = CertFreeCertificateContext(self.0);
            }
        }
    }
}

fn last_error() -> i32 {
    io::Error::last_os_error().raw_os_error().unwrap_or(0)
}

fn open_store(name: &str) -> Result<StoreGuard, String> {
    let wide: Vec<u16> = name.encode_utf16().chain(std::iter::once(0)).collect();
    // SAFETY: `wide` is a valid NUL-terminated UTF-16 string and `h_prov = 0` selects the default provider.
    let handle = unsafe { CertOpenSystemStoreW(0, wide.as_ptr()) };
    if handle.is_null() {
        let err = last_error();
        return Err(format!("cannot open Windows certificate store {name} (error 0x{err:08x})"));
    }
    Ok(StoreGuard(handle))
}

fn filetime_to_unix_secs(ft: &FileTime, round_up: bool) -> i64 {
    let ticks = u64::from(ft.dw_low_date_time) | (u64::from(ft.dw_high_date_time) << 32);
    let diff = i128::from(ticks) - WINDOWS_TO_UNIX_EPOCH_TICKS;
    let secs = if round_up {
        (diff + TICKS_PER_SECOND - 1).div_euclid(TICKS_PER_SECOND)
    } else {
        diff.div_euclid(TICKS_PER_SECOND)
    };
    secs.clamp(i128::from(i64::MIN), i128::from(i64::MAX)) as i64
}

/// Reads the encoded DER bytes from `ctx`, checking bounds against `limits` and `total`.
///
/// SAFETY: `ctx` must be a valid pointer to a live `CertContext` from `CertEnumCertificatesInStore`.
unsafe fn copy_der(
    name: &str,
    ctx: &CertContext,
    limits: Limits,
    total: &mut usize,
) -> Result<Vec<u8>, String> {
    let len = usize::try_from(ctx.cb_cert_encoded)
        .map_err(|_| format!("certificate in Windows store {name} exceeds platform size"))?;
    if len == 0 || ctx.pb_cert_encoded.is_null() {
        return Err(format!("certificate in Windows store {name} has no encoded bytes"));
    }
    if len > limits.max_cert_bytes {
        return Err(format!(
            "certificate in Windows store {name} exceeds {} bytes",
            limits.max_cert_bytes
        ));
    }
    let next_total = total
        .checked_add(len)
        .filter(|&sum| sum <= limits.max_total_bytes)
        .ok_or_else(|| format!("Windows store {name} exceeds {} bytes", limits.max_total_bytes))?;
    // SAFETY: `pb_cert_encoded` is valid for `cb_cert_encoded` bytes while `ctx` is live.
    let bytes = unsafe { std::slice::from_raw_parts(ctx.pb_cert_encoded, len) }.to_vec();
    *total = next_total;
    Ok(bytes)
}

/// Reads `CertGetEnhancedKeyUsage` with flags 0 (extension and extended property).
///
/// SAFETY: `ctx` must be a valid pointer to a live `CertContext`.
unsafe fn read_key_usage(ctx: *const CertContext) -> Result<KeyUsage, String> {
    let mut size: u32 = 0;
    // SAFETY: Resetting last error ensures `CRYPT_E_NOT_FOUND` vs `0` reflects this call alone.
    let ok = unsafe {
        SetLastError(0);
        CertGetEnhancedKeyUsage(ctx, 0, ptr::null_mut(), &mut size)
    };
    let err = last_error();
    if ok == 0 {
        if err == CRYPT_E_NOT_FOUND {
            return Ok(KeyUsage::All);
        }
        return Err(format!("cannot read certificate key usage size (error 0x{err:08x})"));
    }
    if size < std::mem::size_of::<CertEnhKeyUsage>() as u32 || size > MAX_EKU_BUFFER_BYTES {
        return Err(format!("certificate key usage buffer has invalid size {size}"));
    }
    // `Vec<u64>` guarantees 8-byte alignment for `CertEnhKeyUsage` and its pointer array.
    let words = (size as usize).div_ceil(std::mem::size_of::<u64>());
    let mut buf = vec![0u64; words];
    let buf_start = buf.as_ptr() as usize;
    let buf_end = buf_start + size as usize;
    // SAFETY: `buf` is suitably aligned and writable for `size` bytes.
    let ok = unsafe {
        SetLastError(0);
        CertGetEnhancedKeyUsage(ctx, 0, buf.as_mut_ptr().cast::<CertEnhKeyUsage>(), &mut size)
    };
    let err = last_error();
    if ok == 0 {
        if err == CRYPT_E_NOT_FOUND {
            return Ok(KeyUsage::All);
        }
        return Err(format!("cannot read certificate key usage (error 0x{err:08x})"));
    }
    // SAFETY: `CertGetEnhancedKeyUsage` succeeded and wrote a `CertEnhKeyUsage` at `buf[0]`.
    let usage = unsafe { &*(buf.as_ptr().cast::<CertEnhKeyUsage>()) };
    let count = usage.c_usage_identifier as usize;
    if count == 0 {
        return match err {
            CRYPT_E_NOT_FOUND => Ok(KeyUsage::All),
            0 => Ok(KeyUsage::None),
            _ => Err(format!("certificate key usage returned unexpected error 0x{err:08x}")),
        };
    }
    if count > MAX_EKU_OIDS || usage.rgpsz_usage_identifier.is_null() {
        return Err(format!("certificate key usage contains invalid OID count {count}"));
    }
    let arr_start = usage.rgpsz_usage_identifier as usize;
    let arr_bytes = count
        .checked_mul(std::mem::size_of::<*mut c_char>())
        .ok_or_else(|| "certificate key usage array size overflow".to_string())?;
    let arr_end = arr_start
        .checked_add(arr_bytes)
        .ok_or_else(|| "certificate key usage array end overflow".to_string())?;
    if arr_start < buf_start || arr_end > buf_end {
        return Err("certificate key usage pointer array falls outside its buffer".to_string());
    }
    // SAFETY: `rgpsz_usage_identifier` points to `count` pointers inside `buf`.
    let ptrs = unsafe { std::slice::from_raw_parts(usage.rgpsz_usage_identifier, count) };
    let mut oids = Vec::with_capacity(count);
    for &p in ptrs {
        if p.is_null() {
            return Err("certificate key usage contains a null OID pointer".to_string());
        }
        let p_addr = p as usize;
        if p_addr < buf_start || p_addr >= buf_end {
            return Err("certificate key usage OID pointer falls outside its buffer".to_string());
        }
        let max_len = (buf_end - p_addr).min(MAX_OID_LEN);
        // SAFETY: `max_len` bytes starting at `p` lie inside `buf`.
        let slice = unsafe { std::slice::from_raw_parts(p.cast::<u8>(), max_len) };
        let nul = slice
            .iter()
            .position(|&b| b == 0)
            .ok_or_else(|| "certificate key usage OID is missing a terminator or too long".to_string())?;
        // SAFETY: `slice[..=nul]` ends with a single NUL byte and contains no earlier NULs.
        let cstr = unsafe { CStr::from_bytes_with_nul_unchecked(&slice[..=nul]) };
        let oid = cstr
            .to_str()
            .map_err(|_| "certificate key usage OID is not valid UTF-8".to_string())?;
        oids.push(oid.to_string());
    }
    Ok(KeyUsage::Only(oids))
}

/// Reports whether `prop_id` is attached to `ctx`, including when its value is 0 bytes.
/// Returns `Err` if querying fails for any reason other than `CRYPT_E_NOT_FOUND`.
///
/// SAFETY: `ctx` must be a valid pointer to a live `CertContext`.
unsafe fn read_property_present(ctx: *const CertContext, prop_id: u32) -> Result<bool, String> {
    let mut size: u32 = 0;
    // SAFETY: `pv_data = null` queries presence and required byte size only.
    let ok = unsafe {
        SetLastError(0);
        CertGetCertificateContextProperty(ctx, prop_id, ptr::null_mut(), &mut size)
    };
    let err = last_error();
    if ok != 0 {
        return Ok(true);
    }
    if err == CRYPT_E_NOT_FOUND {
        return Ok(false);
    }
    Err(format!("cannot read certificate property {prop_id} (error 0x{err:08x})"))
}

/// Reads the raw bytes of `prop_id` if present, non-empty, and within `MAX_PROP_BYTES`.
/// Returns `None` on missing, empty, oversized, or unreadable values so callers fail closed.
///
/// SAFETY: `ctx` must be a valid pointer to a live `CertContext`.
unsafe fn read_property_bytes(ctx: *const CertContext, prop_id: u32) -> Option<Vec<u8>> {
    let mut size: u32 = 0;
    // SAFETY: `pv_data = null` queries required byte size only.
    let ok = unsafe {
        SetLastError(0);
        CertGetCertificateContextProperty(ctx, prop_id, ptr::null_mut(), &mut size)
    };
    if ok == 0 || size == 0 || size > MAX_PROP_BYTES {
        return None;
    }
    let mut buf = vec![0u8; size as usize];
    // SAFETY: `buf` is writable for `size` bytes.
    let ok = unsafe {
        SetLastError(0);
        CertGetCertificateContextProperty(ctx, prop_id, buf.as_mut_ptr(), &mut size)
    };
    if ok == 0 || size == 0 || size as usize > buf.len() {
        return None;
    }
    buf.truncate(size as usize);
    Some(buf)
}

fn read_store_certs(name: &str, limits: Limits, with_metadata: bool) -> Result<Vec<StoreCert>, String> {
    let store = open_store(name)?;
    let mut guard = ContextGuard(ptr::null());
    let mut certs = Vec::new();
    let mut total_bytes = 0usize;

    loop {
        let prev = guard.0;
        guard.0 = ptr::null();
        // SAFETY: `store.0` is an open store handle; `prev` is either null or the immediately
        // preceding context returned by this loop (which Windows frees even when returning null).
        let next = unsafe {
            SetLastError(0);
            CertEnumCertificatesInStore(store.0, prev)
        };
        if next.is_null() {
            let err = last_error();
            if err == 0 || err == CRYPT_E_NOT_FOUND {
                break;
            }
            return Err(format!("cannot enumerate Windows store {name} (error 0x{err:08x})"));
        }
        guard.0 = next;

        // SAFETY: `next` is a non-null context kept live by `guard`.
        let ctx = unsafe { &*next };
        if ctx.dw_cert_encoding_type & X509_ASN_ENCODING == 0 {
            continue;
        }
        if certs.len() >= limits.max_certs {
            return Err(format!("Windows store {name} has more than {} certificates", limits.max_certs));
        }
        if with_metadata {
            if ctx.p_cert_info.is_null() {
                continue;
            }
            // One odd entry in ROOT should be left out rather than failing every request.
            let Ok(uses) = (unsafe { read_key_usage(next) }) else {
                continue;
            };
            let Ok(has_disallowed) = (unsafe { read_property_present(next, CERT_DISALLOWED_FILETIME_PROP_ID) }) else {
                continue;
            };
            let disallowed_ekus = if has_disallowed {
                unsafe { read_property_bytes(next, CERT_DISALLOWED_ENHKEY_USAGE_PROP_ID) }
            } else {
                None
            };
            let Ok(has_not_before_distrust) =
                (unsafe { read_property_present(next, CERT_NOT_BEFORE_FILETIME_PROP_ID) })
            else {
                continue;
            };
            let not_before_ekus = if has_not_before_distrust {
                unsafe { read_property_bytes(next, CERT_NOT_BEFORE_ENHKEY_USAGE_PROP_ID) }
            } else {
                None
            };
            // SAFETY: `p_cert_info` is valid for the lifetime of `ctx` (`guard`).
            let info = unsafe { &*ctx.p_cert_info };
            let der = unsafe { copy_der(name, ctx, limits, &mut total_bytes) }?;
            certs.push(StoreCert {
                der,
                uses,
                not_before: filetime_to_unix_secs(&info.not_before, true),
                not_after: filetime_to_unix_secs(&info.not_after, false),
                has_disallowed,
                disallowed_ekus,
                has_not_before_distrust,
                not_before_ekus,
            });
        } else {
            let der = unsafe { copy_der(name, ctx, limits, &mut total_bytes) }?;
            certs.push(StoreCert {
                der,
                uses: KeyUsage::All,
                not_before: 0,
                not_after: 0,
                has_disallowed: false,
                disallowed_ekus: None,
                has_not_before_distrust: false,
                not_before_ekus: None,
            });
        }
    }
    Ok(certs)
}

/// Reads the current user's `ROOT` store (which includes machine roots) and `Disallowed` store.
/// Fails if either store cannot be opened or enumerated, or if any bound in `limits` is exceeded.
pub fn system_stores(limits: Limits) -> Result<SystemStores, String> {
    let roots = read_store_certs("ROOT", limits, true)?;
    let disallowed = read_store_certs("Disallowed", limits, false)?
        .into_iter()
        .map(|cert| cert.der)
        .collect();
    Ok(SystemStores { roots, disallowed })
}
