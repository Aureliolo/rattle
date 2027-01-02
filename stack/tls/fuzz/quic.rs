// SPDX-License-Identifier: Apache-2.0

//! A QUIC handshake in pieces. The first byte chooses a built-in ClientHello,
//! a correct Finished and a cut size. Then come (level, two-byte length, bytes).

#![no_main]

use std::sync::Arc;
use tls::connection::{Limits, Random, RandomError, ServerConfig, SignError, Signer};
use tls::extension::{self, Extension, KeyShareEntry, types};
use tls::handshake::write_message;
use tls::quic::{Direction, Event, Level, ServerHandshake};
use tls::reader::Writer;
use tls::schedule::Suite;
use tls::server::{ServerHello, write_finished};
use tls::{Error, Result};

// Deterministic for the comparison. No signature is checked here.
struct Fixed;

impl Random for Fixed {
    fn fill(&mut self, buf: &mut [u8]) -> std::result::Result<(), RandomError> {
        buf.fill(7);
        Ok(())
    }
}

impl Signer for Fixed {
    fn algorithm(&self) -> u16 {
        0x0403
    }

    fn sign(&self, _: &[u8]) -> std::result::Result<Vec<u8>, SignError> {
        Ok(vec![1])
    }
}

fn server() -> ServerHandshake {
    let config = ServerConfig {
        chain: vec![vec![1]],
        alpn: vec![b"h3".to_vec()],
        signer: Box::new(Fixed),
        limits: Limits::default(),
    };
    ServerHandshake::new(Arc::new(config), Box::new(Fixed), vec![3, 0])
}

fn hello() -> Vec<u8> {
    let mut w = Writer::new();
    w.u16(0x0303);
    w.bytes(&[9; 32]);
    w.bytes(&[0, 0, 2, 0x13, 3, 1, 0]);
    let share = KeyShareEntry { group: 29, key_exchange: &[17; 32] };
    let extensions = [
        Extension { kind: types::SUPPORTED_VERSIONS, data: &[2, 3, 4] },
        Extension { kind: types::SUPPORTED_GROUPS, data: &[0, 2, 0, 29] },
        Extension { kind: types::SIGNATURE_ALGORITHMS, data: &[0, 2, 4, 3] },
        Extension { kind: types::KEY_SHARE, data: &extension::write_key_share_client(&[share]).unwrap() },
        Extension { kind: types::ALPN, data: &extension::write_alpn(&[b"h3"]).unwrap() },
        Extension { kind: types::QUIC_TRANSPORT_PARAMETERS, data: &[] },
    ];
    extension::write_extensions(&mut w, &extensions).unwrap();
    write_message(1, &w.finish()).unwrap()
}

#[derive(Debug, PartialEq)]
enum Seen {
    Parameters(Vec<u8>),
    Send(Level, Vec<u8>),
    Secret(Direction, Level, Suite, [u8; 32]),
    Complete(Vec<u8>, Option<String>),
}

#[derive(Default)]
struct Client {
    input: Vec<u8>,
    transcript: Vec<u8>,
    finished: Option<Vec<u8>>,
    complete: bool,
    seen: Vec<Seen>,
}

impl Client {
    fn receive(&mut self, tls: &mut ServerHandshake, level: Level, bytes: &[u8], cut: usize) -> Result<()> {
        let start = self.input.len();
        self.input.extend_from_slice(bytes);
        // Keep any excess in the same call as the last byte of the message.
        // A cut after that byte would let TLS send a flight before seeing the excess.
        let mut end = bytes.len();
        if self.input.len() >= 4 {
            let n = u32::from_be_bytes([0, self.input[1], self.input[2], self.input[3]]) as usize;
            end = end.min((4 + n).saturating_sub(start));
        }
        let mut rest = bytes;
        while end > cut {
            assert!(tls.receive(level, &rest[..cut])?.is_empty());
            rest = &rest[cut..];
            end -= cut;
        }
        let events = tls.receive(level, rest)?;
        if events.is_empty() {
            return Ok(());
        }
        if level == Level::Initial {
            self.transcript.extend_from_slice(&self.input);
        }
        let mut key = None;
        for event in events {
            self.seen.push(match event {
                Event::UnconfirmedParameters(bytes) => Seen::Parameters(bytes),
                Event::Send { level, bytes } => {
                    if level == Level::Initial && ServerHello::parse_message(&bytes).unwrap().is_hello_retry_request() {
                        self.transcript = write_message(254, &crypto::sha2::sha256(&self.transcript)).unwrap();
                    }
                    self.transcript.extend_from_slice(&bytes);
                    Seen::Send(level, bytes)
                }
                Event::Secret { direction, level, suite, secret } => {
                    if direction == Direction::Read {
                        match level {
                            Level::Initial => panic!("TLS issued Initial keys"),
                            Level::Handshake => key = Some(secret.finished_key()),
                            Level::OneRtt => assert!(self.complete),
                        }
                    }
                    Seen::Secret(direction, level, suite, secret.bytes())
                }
                Event::Complete { alpn, server_name } => {
                    assert!(!self.complete);
                    assert_eq!(level, Level::Handshake);
                    assert_eq!(Some(&self.input), self.finished.as_ref());
                    self.complete = true;
                    Seen::Complete(alpn, server_name)
                }
            });
        }
        if let Some(key) = key {
            let verify = key.verify_data(&crypto::sha2::sha256(&self.transcript));
            self.finished = Some(write_finished(&verify).unwrap());
        }
        self.input.clear();
        Ok(())
    }

    fn run(&mut self, tls: &mut ServerHandshake, flags: u8, mut input: &[u8], cut: usize) -> Result<()> {
        if flags & 1 != 0 {
            self.receive(tls, Level::Initial, &hello(), cut).unwrap();
            let finished = self.finished.clone().unwrap();
            if flags & 2 != 0 {
                self.receive(tls, Level::Handshake, &finished, cut).unwrap();
                assert!(self.complete);
            }
        }
        while let [tag, hi, lo, rest @ ..] = input {
            let level = [Level::Initial, Level::Handshake, Level::OneRtt][usize::from(*tag) % 3];
            let n = usize::from(u16::from_be_bytes([*hi, *lo])).min(rest.len());
            self.receive(tls, level, &rest[..n], cut)?;
            input = &rest[n..];
        }
        Ok(())
    }
}

fn exercise(flags: u8, input: &[u8], cut: usize) -> (Vec<Seen>, Option<Error>) {
    let mut tls = server();
    let mut client = Client::default();
    let failed = client.run(&mut tls, flags, input, cut).err();
    if failed.is_some() {
        for level in [Level::Initial, Level::Handshake, Level::OneRtt] {
            assert_eq!(tls.receive(level, &[]).err(), failed);
            assert_eq!(tls.receive(level, &[1]).err(), failed);
        }
    }
    (client.seen, failed)
}

#[unsafe(no_mangle)]
pub extern "C" fn LLVMFuzzerTestOneInput(data: *const u8, size: usize) -> i32 {
    // SAFETY: libFuzzer gives size readable bytes at data for nonempty input.
    if size != 0 {
        let input = unsafe { std::slice::from_raw_parts(data, size) };
        let flags = input[0];
        let cut = usize::from(flags >> 2) + 1;
        assert_eq!(exercise(flags, &input[1..], usize::MAX), exercise(flags, &input[1..], cut));
    }
    0
}
