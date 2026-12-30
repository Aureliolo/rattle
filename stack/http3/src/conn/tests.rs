//! A scripted peer on one path. All times and packet numbers come from the test.

use super::*;
use crate::rfc9001_vectors::CLIENT_FRAMES;
use crate::tests::unhex;

const ORIGINAL: &[u8] = b"original";
const LOCAL: &[u8] = b"server";
const PEER: &[u8] = &[0x83, 0x94, 0xc8, 0xf0, 0x3e, 0x51, 0x57, 0x08];

fn connection() -> ServerConnection {
    ServerConnection::new(ORIGINAL, LOCAL, 1000).unwrap()
}

// Reuse the ClientHello of RFC 9001 Appendix A.2. The scripted client's source
// ID above is the initial_source_connection_id in that hello.
fn hello() -> Vec<u8> {
    let (Frame::Crypto { data, .. }, _) = frame::decode(&unhex(CLIENT_FRAMES)).unwrap() else { panic!() };
    data
}

fn crypto(offset: usize, bytes: &[u8]) -> Frame {
    Frame::Crypto { offset: offset as u64, data: bytes.to_vec() }
}

fn packet(number: u64, dest: &[u8], source: &[u8], frame: Frame, size: usize) -> Vec<u8> {
    let (client, _) = protect::initial_keys(ORIGINAL);
    let header = Header::Initial { dcid: dest.to_vec(), scid: source.to_vec(), token: Vec::new() };
    let mut payload = Vec::new();
    frame.encode(&mut payload).unwrap();
    // The test sizes all need a two-byte Length field.
    let overhead = header.write(number, 4, size).unwrap().len() + TAG_LEN;
    assert!(payload.len() + overhead <= size);
    payload.resize(size - overhead, 0);
    let bytes = client.seal(&header, number, 4, &payload).unwrap();
    assert_eq!(bytes.len(), size);
    bytes
}

fn initial(number: u64, frame: Frame) -> Vec<u8> {
    packet(number, ORIGINAL, PEER, frame, 1200)
}

fn reply(output: &Output, number: u64) -> Frame {
    let packet = output.datagram.as_ref().unwrap();
    let (Packet::Protected(h), len) = header::read(packet, 0).unwrap() else { panic!() };
    assert_eq!(len, packet.len());
    assert_eq!(h.kind, Kind::Initial);
    assert_eq!(h.scid, LOCAL);
    assert_eq!(h.dcid, PEER);
    assert!(h.token.is_empty());
    let (_, server) = protect::initial_keys(ORIGINAL);
    let unmasked = server.unmask(packet, h.number_at).unwrap();
    let opened = server.open(packet, &unmasked, None).unwrap();
    assert_eq!(opened.number, number);
    let mut frames = frame::decode_all(&opened.payload, Kind::Initial, Side::Server).unwrap();
    assert_eq!(frames.len(), 1);
    frames.remove(0)
}

fn ack(ranges: &[(u64, u64)]) -> Frame {
    Frame::Ack { ranges: ranges.to_vec(), delay: 0, ecn: None }
}

#[test]
fn the_hello_crosses_a_gap_once_after_loss_and_reordering() {
    let mut c = connection();
    let bytes = hello();
    // 0 is lost. 2 arrives before 1, then 3 fills the gap with an overlap.
    let tail = initial(2, crypto(50, &bytes[50..]));
    let first = c.receive(&tail, 10);
    assert_eq!(reply(&first, 0), ack(&[(2, 2)]));
    assert!(first.hello.is_none());
    assert!(c.receive(&tail, 11).datagram.is_none());
    let second = c.receive(&initial(1, crypto(0, &bytes[..2])), 20);
    assert_eq!(reply(&second, 1), ack(&[(1, 2)]));
    assert!(second.hello.is_none());
    let third = c.receive(&packet(3, LOCAL, PEER, crypto(1, &bytes[1..55]), 1200), 30);
    assert_eq!(reply(&third, 2), ack(&[(1, 3)]));
    let event = third.hello.unwrap();
    assert_eq!(event.message.as_bytes(), bytes);
    assert_eq!(event.unconfirmed_params.initial_source_connection_id.as_deref(), Some(PEER));
    assert_eq!(event.unconfirmed_params.max_idle_timeout, 30_000);
    let repeated = c.receive(&initial(4, crypto(0, &bytes)), 40);
    assert_eq!(reply(&repeated, 3), ack(&[(1, 4)]));
    assert!(repeated.hello.is_none());
    assert_eq!(c.timer(), Some(1000));
}

#[test]
fn the_datagram_counts_once_even_with_two_packets() {
    let mut c = connection();
    let mut bytes = packet(0, ORIGINAL, PEER, Frame::Ping, 600);
    bytes.extend(packet(2, ORIGINAL, PEER, Frame::Ping, 600));
    assert!(c.receive(&bytes[..1199], 0).datagram.is_none());
    assert_eq!(c.credit, 0);
    let output = c.receive(&bytes, 1);
    assert_eq!(reply(&output, 0), ack(&[(2, 2), (0, 0)]));
    assert_eq!(c.credit + output.datagram.unwrap().len() as u64, 3600);
    assert!(c.receive(&initial(1, ack(&[(0, 0)])), 2).datagram.is_none());
    assert!(c.receive(&initial(3, Frame::Padding(1)), 3).datagram.is_none());
    assert_eq!(c.end(), None);
}

#[test]
fn only_initial_packets_in_a_bounded_datagram_reach_the_keys() {
    let mut c = connection();
    let (client, _) = protect::initial_keys(ORIGINAL);
    // Even a packet that would open with the Initial keys belongs to its own space.
    let header = Header::Handshake { dcid: ORIGINAL.to_vec(), scid: PEER.to_vec() };
    let other = client.seal(&header, 0, 4, &[1; 1200]).unwrap();
    assert!(c.receive(&other, 0).datagram.is_none());
    let mut bytes = initial(0, Frame::Ping);
    bytes.resize(65_528, 0);
    assert!(c.receive(&bytes, 1).datagram.is_none());
    assert_eq!((c.credit, c.failed), (0, 0));
    assert_eq!(reply(&c.receive(&bytes[..65_527], 2), 0), ack(&[(0, 0)]));
}

#[test]
fn the_last_byte_of_credit_can_pay_for_the_tag() {
    let mut c = connection();
    let n = c.receive(&initial(0, Frame::Ping), 0).datagram.unwrap().len() as u64;
    c.credit = n - 1;
    assert_eq!(c.send(c.ack()), Ok(None));
    assert_eq!((c.credit, c.sent), (n - 1, 1));
    c.credit += 1;
    assert_eq!(c.send(c.ack()).unwrap().unwrap().len() as u64, n);
    assert_eq!((c.credit, c.sent), (0, 2));
}

#[test]
fn only_an_opened_initial_sets_the_peer_id() {
    assert!(ServerConnection::new(&[1; 7], LOCAL, 1000).is_none());
    assert!(ServerConnection::new(&[1; 20], &[0; 20], 1000).is_some());
    assert!(ServerConnection::new(&[1; 21], LOCAL, 1000).is_none());
    assert!(ServerConnection::new(ORIGINAL, &[0; 21], 1000).is_none());
    let mut c = connection();
    for dest in [LOCAL, b"elsewhere"] {
        assert!(c.receive(&packet(0, dest, PEER, Frame::Ping, 1200), 0).datagram.is_none());
    }
    assert_eq!(c.credit, 0);
    let mut bad = packet(0, ORIGINAL, b"other", Frame::Ping, 1200);
    bad[1199] ^= 1;
    assert!(c.receive(&bad, 1).datagram.is_none());
    assert_eq!(reply(&c.receive(&initial(0, Frame::Ping), 2), 0), ack(&[(0, 0)]));
    let changed = packet(1, LOCAL, b"changed!", Frame::Ping, 1200);
    assert!(c.receive(&changed, 3).datagram.is_none());
    assert_eq!(c.sent, 1);
    assert_eq!(c.end(), None);
}

#[test]
fn a_forgotten_packet_is_not_new_again() {
    let mut c = connection();
    for i in 0..65 {
        assert!(c.receive(&initial(2 * i, Frame::Ping), i).datagram.is_some());
    }
    assert_eq!(c.received.len(), 64);
    assert!(c.receive(&initial(0, Frame::Ping), 100).datagram.is_none());
    assert!(c.receive(&initial(1, Frame::Ping), 101).datagram.is_none());
    assert_eq!(c.sent, 65);
}

#[test]
fn the_initial_key_stops_at_the_seal_limit() {
    let mut c = connection();
    c.sent = (1 << 23) - 1;
    assert_eq!(reply(&c.receive(&initial(0, Frame::Ping), 0), (1 << 23) - 1), ack(&[(0, 0)]));
    assert!(c.receive(&initial(1, Frame::Ping), 1).datagram.is_none());
    assert_eq!(c.end(), Some(End::Local(error(ErrorCode::AEAD_LIMIT_REACHED, 0))));
    assert_eq!(c.sent, 1 << 23);
}

#[test]
fn the_failure_limit_counts_bad_tags_and_stops_the_datagram() {
    let mut c = connection();
    c.failed = (1 << 52) - 1;
    let mut bad = initial(0, Frame::Ping);
    bad[1199] ^= 1;
    assert!(c.receive(&bad[..1200 - 1], 0).datagram.is_none());
    assert!(c.receive(&bad, 1).datagram.is_none());
    assert_eq!(c.failed, 1 << 52);
    assert_eq!(c.end(), None);
    assert!(c.receive(&initial(0, Frame::Ping), 2).datagram.is_some());
    bad.extend(initial(1, Frame::Ping));
    assert!(c.receive(&bad, 3).datagram.is_none());
    assert_eq!(c.end(), Some(End::Local(error(ErrorCode::AEAD_LIMIT_REACHED, 0))));
    assert_eq!(c.sent, 1);
}

fn closed(c: &mut ServerConnection, number: u64, frame: Frame, code: ErrorCode, kind: u64) {
    let out = c.receive(&initial(number, frame), 100);
    assert!(out.hello.is_none());
    assert_eq!(reply(&out, c.sent - 1), Frame::Close { code, frame_type: kind, reason: Vec::new() });
    assert_eq!(c.end(), Some(End::Local(error(code, kind))));
    assert_eq!(c.timer(), None);
    assert!(c.receive(&initial(number + 1, Frame::Ping), 101).datagram.is_none());
}

#[test]
fn acknowledging_an_unsent_packet_closes_the_connection() {
    let mut c = connection();
    c.receive(&initial(0, Frame::Ping), 0);
    closed(&mut c, 1, ack(&[(0, 1)]), ErrorCode::PROTOCOL_VIOLATION, 2);
}

#[test]
fn an_error_in_the_same_datagram_prevents_delivery() {
    let mut c = connection();
    let mut bytes = packet(0, ORIGINAL, PEER, crypto(0, &hello()), 600);
    let frame = Frame::MaxData { limit: 1 };
    bytes.extend(packet(1, ORIGINAL, PEER, frame.clone(), 600));
    let out = c.receive(&bytes, 1);
    assert!(out.hello.is_none());
    assert_eq!(
        reply(&out, 0),
        Frame::Close { code: ErrorCode::PROTOCOL_VIOLATION, frame_type: frame.kind(), reason: Vec::new() }
    );
    assert!(c.receive(&initial(2, Frame::Ping), 2).datagram.is_none());
}

#[test]
fn the_peer_and_the_deadline_can_end_the_exchange_silently() {
    let mut c = connection();
    c.on_timeout(999);
    assert_eq!(c.timer(), Some(1000));
    assert!(c.receive(&initial(0, Frame::Ping), 1000).datagram.is_none());
    assert_eq!(c.end(), Some(End::Timeout));
    assert_eq!(c.timer(), None);
    let mut c = connection();
    let close = Frame::Close { code: ErrorCode::NO_ERROR, frame_type: 0, reason: Vec::new() };
    assert!(c.receive(&initial(0, close), 1).datagram.is_none());
    assert!(c.receive(&initial(1, Frame::Ping), 2).datagram.is_none());
    c.on_timeout(1000);
    assert_eq!(c.end(), Some(End::Peer(ErrorCode::NO_ERROR)));
}

#[test]
fn crypto_checks_the_end_before_allocating() {
    let mut c = connection();
    let empty = Frame::Crypto { offset: (1 << 62) - 1, data: Vec::new() };
    assert_eq!(reply(&c.receive(&initial(2, empty), 0), 0), ack(&[(2, 2)]));
    assert!(c.crypto.bytes.is_empty());
    c.receive(&initial(0, crypto(16_383, &[1])), 0);
    assert_eq!(c.crypto.bytes.len(), 16_384);
    closed(&mut c, 1, crypto(16_384, &[2]), ErrorCode::CRYPTO_BUFFER_EXCEEDED, 6);
    let far = Frame::Crypto { offset: (1 << 62) - 2, data: vec![1] };
    closed(&mut connection(), 0, far, ErrorCode::CRYPTO_BUFFER_EXCEEDED, 6);
}

#[test]
fn overlapping_crypto_must_agree_even_after_delivery() {
    let mut c = connection();
    let bytes = hello();
    assert!(c.receive(&initial(0, crypto(0, &bytes)), 10).hello.is_some());
    closed(&mut c, 1, crypto(0, &[bytes[0] ^ 1]), ErrorCode::PROTOCOL_VIOLATION, 6);
}

#[test]
fn no_initial_bytes_are_left_for_the_next_level() {
    let bytes = hello();
    for gap in [0, 10] {
        let mut c = connection();
        c.receive(&initial(0, crypto(bytes.len() + gap, &[1])), 1);
        closed(&mut c, 1, crypto(0, &bytes), ErrorCode::PROTOCOL_VIOLATION, 6);
    }
    let mut c = connection();
    assert!(c.receive(&initial(0, crypto(0, &bytes)), 1).hello.is_some());
    closed(&mut c, 1, crypto(bytes.len(), &[1]), ErrorCode::PROTOCOL_VIOLATION, 6);
}

#[test]
fn the_client_must_supply_parameters_for_its_source_id() {
    let mut bytes = hello();
    let id = bytes.windows(PEER.len()).position(|w| w == PEER).unwrap();
    bytes[id] ^= 1;
    closed(&mut connection(), 0, crypto(0, &bytes), ErrorCode::TRANSPORT_PARAMETER_ERROR, 0);
    let extension = bytes.windows(4).position(|w| w == [0, 0x39, 0, 50]).unwrap();
    bytes[extension + 1] = 0x40;
    closed(&mut connection(), 0, crypto(0, &bytes), ErrorCode::from_alert(109), 0);
}

#[test]
fn a_tls_alert_becomes_a_transport_close() {
    // A Finished before any ClientHello.
    closed(&mut connection(), 0, crypto(0, &[20, 0, 0, 0]), ErrorCode::from_alert(10), 0);
}

#[test]
fn the_tls_reader_gets_only_contiguous_bytes_at_every_cut() {
    let bytes = hello();
    for cut in 1..bytes.len() {
        let mut incoming = Crypto::new();
        incoming.insert(0, &bytes[..cut]).unwrap();
        assert!(incoming.read(PEER).unwrap().is_none());
        incoming.insert(cut as u64, &bytes[cut..]).unwrap();
        let event = incoming.read(PEER).unwrap().unwrap();
        assert_eq!(event.message.as_bytes(), bytes);
        assert!(incoming.read(PEER).unwrap().is_none());
    }
}

#[test]
fn a_tls_hello_offering_only_an_older_version_is_refused() {
    let mut bytes = hello();
    let version = bytes.windows(7).position(|w| w == [0, 43, 0, 3, 2, 3, 4]).unwrap();
    bytes[version + 6] = 3;
    closed(&mut connection(), 0, crypto(0, &bytes), ErrorCode::from_alert(70), 0);
}

#[test]
fn a_hello_with_a_legacy_session_id_is_refused() {
    let mut bytes = hello();
    // Its length follows the 4-byte header, the version and 32 random bytes.
    assert_eq!(bytes[38], 0);
    bytes[38] = 1;
    bytes.insert(39, 0);
    bytes[3] += 1;
    closed(&mut connection(), 0, crypto(0, &bytes), ErrorCode::PROTOCOL_VIOLATION, 6);
}
