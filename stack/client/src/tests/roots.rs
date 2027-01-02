// Copyright 2027 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

//! `roots`: loading trusted root certificates from PEM text, a file, or the system bundle.

use crate::roots;
use crypto::p256::SigningKey;
use std::fs;
use std::time::{SystemTime, UNIX_EPOCH};
use x509::oid;

fn tlv(tag: u8, content: &[u8]) -> Vec<u8> {
    let mut out = vec![tag];
    let n = content.len();
    match n {
        0..=0x7f => out.push(n as u8),
        0x80..=0xff => out.extend([0x81, n as u8]),
        _ => out.extend([0x82, (n >> 8) as u8, n as u8]),
    }
    out.extend_from_slice(content);
    out
}

fn seq(items: &[&[u8]]) -> Vec<u8> {
    tlv(0x30, &items.concat())
}

fn id(content: &[u8]) -> Vec<u8> {
    tlv(0x06, content)
}

fn bits(unused: u8, bytes: &[u8]) -> Vec<u8> {
    tlv(0x03, &[&[unused][..], bytes].concat())
}

fn extension(oid: &[u8], value: &[u8]) -> Vec<u8> {
    seq(&[&id(oid), &tlv(0x01, &[0xFF]), &tlv(0x04, value)])
}

fn root_der(cn: &str, seed: u8) -> Vec<u8> {
    let key = SigningKey::from_bytes(&[seed; 32]).unwrap();
    let name = seq(&[&tlv(0x31, &seq(&[&id(oid::COMMON_NAME), &tlv(0x0C, cn.as_bytes())]))]);
    let spki = seq(&[&seq(&[&id(oid::EC_PUBLIC_KEY), &id(oid::SECP256R1)]), &bits(0, &key.public_key())]);
    let extensions = [
        extension(oid::BASIC_CONSTRAINTS, &seq(&[&tlv(0x01, &[0xFF])])),
        extension(oid::KEY_USAGE, &bits(2, &[0x04])),
    ];
    let list: Vec<&[u8]> = extensions.iter().map(Vec::as_slice).collect();
    let alg = seq(&[&id(oid::ECDSA_WITH_SHA256)]);
    let dates = seq(&[&tlv(0x17, b"250101000000Z"), &tlv(0x17, b"491231235959Z")]);
    let tbs = seq(&[
        &tlv(0xA0, &tlv(0x02, &[2])),
        &tlv(0x02, &[1]),
        &alg,
        &name,
        &dates,
        &name,
        &spki,
        &tlv(0xA3, &seq(&list)),
    ]);
    let signature = key.sign(&tbs).to_der();
    seq(&[&tbs, &alg, &bits(0, &signature)])
}

fn pem_of(der: &[u8]) -> String {
    const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut b64 = String::new();
    for chunk in der.chunks(3) {
        let n = chunk.iter().enumerate().fold(0u32, |n, (at, &b)| n | u32::from(b) << (16 - 8 * at));
        for at in 0..4 {
            b64.push(if at <= chunk.len() { ALPHABET[(n >> (18 - 6 * at) & 63) as usize] as char } else { '=' });
        }
    }
    let mut out = String::from("-----BEGIN CERTIFICATE-----\n");
    for line in b64.as_bytes().chunks(64) {
        out.push_str(std::str::from_utf8(line).unwrap());
        out.push('\n');
    }
    out.push_str("-----END CERTIFICATE-----\n");
    out
}

fn temp_dir(label: &str) -> std::path::PathBuf {
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
    let dir = std::env::temp_dir().join(format!("rattle-client-roots-{label}-{}-{nanos}", std::process::id()));
    fs::create_dir_all(&dir).unwrap();
    dir
}

#[test]
fn from_pem_loads_valid_certificates_and_skips_other_blocks() {
    let first = root_der("Test Root One", 1);
    let second = root_der("Test Root Two", 2);
    let text = format!(
        "# comment\n{}\n-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n{}",
        pem_of(&first),
        pem_of(&second)
    );
    let loaded = roots::from_pem(&text).unwrap();
    assert_eq!(loaded.len(), 2);
}

#[test]
fn from_pem_refuses_empty_missing_or_broken_certificates() {
    for text in ["", "not a certificate\n", "-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n"] {
        let err = roots::from_pem(text).unwrap_err();
        assert!(err.starts_with("no certificate could be read from it"), "{err}");
    }
    let err = roots::from_pem("-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n").unwrap_err();
    assert!(err.contains("no certificate could be read") || err.contains("cannot be used"), "{err}");
    let mut broken = root_der("Broken Root", 3);
    broken.truncate(broken.len() - 3);
    assert!(roots::from_pem(&pem_of(&broken)).is_err());

    let oversized = "a".repeat(roots::MAX_BUNDLE_BYTES + 1);
    let err = roots::from_pem(&oversized).unwrap_err();
    assert!(err.contains("exceeds"), "{err}");

    // Strict `from_pem` refuses a valid SEQUENCE that `x509` rejects as NotACertificate.
    let mixed = format!("{}\n{}", pem_of(&root_der("Good Root", 5)), pem_of(&[0x30, 0x00]));
    let err = roots::from_pem(&mixed).unwrap_err();
    assert!(err.contains("cannot be used"), "{err}");
}

#[test]
fn first_bundle_skips_unusable_certs_but_refuses_empty_result() {
    let dir = temp_dir("skip");
    let mixed = dir.join("mixed.crt");
    let only_bad = dir.join("only_bad.crt");
    fs::write(&mixed, format!("{}\n{}", pem_of(&root_der("Good Root", 6)), pem_of(&[0x30, 0x00]))).unwrap();
    fs::write(&only_bad, pem_of(&[0x30, 0x00])).unwrap();

    // One good + one refused by x509 (`NotACertificate`) gives one root.
    let loaded = roots::first_bundle(&[&mixed]).unwrap();
    assert_eq!(loaded.len(), 1);

    // Only refused certificates left: error (never an empty trust store).
    let err = roots::first_bundle(&[&only_bad]).unwrap_err();
    assert!(err.contains("no usable certificate"), "{err}");

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn first_bundle_returns_first_existing_and_never_skips_a_broken_one() {
    let dir = temp_dir("bundle");
    let missing = dir.join("missing.crt");
    let empty = dir.join("empty.crt");
    let good = dir.join("good.crt");
    fs::write(&empty, "").unwrap();
    fs::write(&good, pem_of(&root_der("Good Root", 4))).unwrap();

    // All missing: error.
    let err = roots::first_bundle(&[&missing]).unwrap_err();
    assert!(err.contains("no system root certificate bundle"), "{err}");

    // Skips missing, succeeds on good.
    let loaded = roots::first_bundle(&[&missing, &good]).unwrap();
    assert_eq!(loaded.len(), 1);

    // Stops at an empty existing file instead of falling through to a later valid bundle.
    let err = roots::first_bundle(&[&missing, &empty, &good]).unwrap_err();
    assert!(err.contains("invalid root bundle"), "{err}");

    // Unreadable / missing path via from_file fails cleanly.
    let err = roots::from_file(&missing).unwrap_err();
    assert!(err.contains("cannot read root bundle"), "{err}");

    // Oversized bundle is refused before UTF-8/PEM parsing.
    let huge = dir.join("huge.crt");
    fs::write(&huge, vec![b'a'; roots::MAX_BUNDLE_BYTES + 1]).unwrap();
    let err = roots::from_file(&huge).unwrap_err();
    assert!(err.contains("exceeds"), "{err}");

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn select_roots_applies_eku_disallowed_dates_and_x509_filters() {
    let all_ok = root_der("All Uses", 10);
    let server_auth = root_der("ServerAuth Only", 11);
    let code_sign = root_der("CodeSign Only", 12);
    let no_uses = root_der("No Uses", 13);
    let distrusted = root_der("Distrusted", 14);
    let expired = root_der("Expired", 15);
    let future = root_der("Future", 16);
    let at_start = root_der("At Start", 17);
    let at_end = root_der("At End", 18);
    let prop104_all = root_der("Prop104 No EKU", 20);
    let prop104_code_sign = root_der("Prop104 CodeSign", 21);
    let prop104_server_auth = root_der("Prop104 ServerAuth", 22);
    let prop104_any_eku = root_der("Prop104 AnyEKU", 23);
    let prop104_empty_seq = root_der("Prop104 EmptySeq", 24);
    let prop126_all = root_der("Prop126 No EKU", 25);
    let prop126_code_sign = root_der("Prop126 CodeSign", 26);
    let prop126_server_auth = root_der("Prop126 ServerAuth", 27);
    let prop126_any_eku = root_der("Prop126 AnyEKU", 28);

    let code_sign_oid: &[u8] = &[0x2B, 0x06, 0x01, 0x05, 0x05, 0x07, 0x03, 0x03];
    let eku_seq = |oids: &[&[u8]]| -> Vec<u8> {
        let encoded: Vec<Vec<u8>> = oids.iter().map(|o| id(o)).collect();
        let refs: Vec<&[u8]> = encoded.iter().map(Vec::as_slice).collect();
        seq(&refs)
    };

    let now = 1_750_000_000i64;
    let entry = |der: Vec<u8>, uses: roots::KeyUse, not_before: i64, not_after: i64| roots::CandidateRoot {
        der,
        uses,
        not_before,
        not_after,
        has_disallowed: false,
        disallowed_ekus: None,
        has_not_before_distrust: false,
        not_before_ekus: None,
    };
    let with_104 = |der: Vec<u8>, ekus: Option<Vec<u8>>| roots::CandidateRoot {
        has_disallowed: true,
        disallowed_ekus: ekus,
        ..entry(der, roots::KeyUse::All, now - 10, now + 10)
    };
    let with_126 = |der: Vec<u8>, ekus: Option<Vec<u8>>| roots::CandidateRoot {
        has_not_before_distrust: true,
        not_before_ekus: ekus,
        ..entry(der, roots::KeyUse::All, now - 10, now + 10)
    };

    let candidates = vec![
        entry(all_ok.clone(), roots::KeyUse::All, now - 10, now + 10),
        entry(
            server_auth.clone(),
            roots::KeyUse::Only(vec!["1.3.6.1.5.5.7.3.2".into(), roots::OID_SERVER_AUTH.into()]),
            now - 10,
            now + 10,
        ),
        entry(code_sign, roots::KeyUse::Only(vec!["1.3.6.1.5.5.7.3.3".into()]), now - 10, now + 10),
        entry(no_uses, roots::KeyUse::None, now - 10, now + 10),
        entry(distrusted.clone(), roots::KeyUse::All, now - 10, now + 10),
        entry(expired, roots::KeyUse::All, now - 100, now - 1),
        entry(future, roots::KeyUse::All, now + 1, now + 100),
        entry(at_start.clone(), roots::KeyUse::All, now, now + 10),
        entry(at_end.clone(), roots::KeyUse::All, now - 10, now),
        with_104(prop104_all, None),
        with_104(prop104_code_sign.clone(), Some(eku_seq(&[code_sign_oid]))),
        with_104(prop104_server_auth, Some(eku_seq(&[oid::SERVER_AUTH]))),
        with_104(prop104_any_eku, Some(eku_seq(&[oid::ANY_EXTENDED_KEY_USAGE]))),
        with_104(prop104_empty_seq, Some(vec![0x30, 0x00])),
        with_126(prop126_all, None),
        with_126(prop126_code_sign.clone(), Some(eku_seq(&[code_sign_oid]))),
        with_126(prop126_server_auth, Some(eku_seq(&[oid::SERVER_AUTH]))),
        with_126(prop126_any_eku, Some(eku_seq(&[oid::ANY_EXTENDED_KEY_USAGE]))),
        entry(vec![0x30, 0x00], roots::KeyUse::All, now - 10, now + 10),
    ];
    let loaded = roots::select_roots(&candidates, std::slice::from_ref(&distrusted), now).unwrap();
    let expected = x509::trust::Roots::from_der([
        all_ok.as_slice(),
        server_auth.as_slice(),
        at_start.as_slice(),
        at_end.as_slice(),
        prop104_code_sign.as_slice(),
        prop126_code_sign.as_slice(),
    ])
    .unwrap();
    assert_eq!(loaded, expected);

    // Everything filtered out is an error, never an empty trust store.
    let err = roots::select_roots(&candidates[2..7], &[distrusted], now).unwrap_err();
    assert!(err.contains("no usable system root"), "{err}");

    // Exceeding x509::trust::MAX_ROOTS fails instead of truncating.
    let one = root_der("Repeated", 19);
    let many = vec![entry(one, roots::KeyUse::All, now - 10, now + 10); x509::trust::MAX_ROOTS + 1];
    let err = roots::select_roots(&many, &[], now).unwrap_err();
    assert!(err.contains("cannot be used"), "{err}");
}

#[cfg(not(any(target_os = "linux", windows)))]
#[test]
fn system_refuses_unsupported_platforms() {
    let err = roots::system().unwrap_err();
    assert!(err.contains("Linux and Windows only"), "{err}");
}

#[cfg(windows)]
#[test]
fn system_loads_windows_roots() {
    let loaded = roots::system().expect("expected usable system roots from Windows ROOT store");
    assert!(!loaded.is_empty());
}

#[cfg(target_os = "linux")]
#[test]
#[ignore]
fn system_loads_linux_bundle() {
    let loaded = roots::system().expect("expected a usable system CA bundle on Linux");
    assert!(!loaded.is_empty());
}
