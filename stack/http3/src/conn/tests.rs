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
    let mut frames = open(packet, number, LOCAL, PEER);
    assert_eq!(frames.len(), 1);
    frames.remove(0)
}

fn open(packet: &[u8], number: u64, local: &[u8], peer: &[u8]) -> Vec<Frame> {
    let (Packet::Protected(h), len) = header::read(packet, 0).unwrap() else { panic!() };
    assert_eq!(len, packet.len());
    assert_eq!(h.kind, Kind::Initial);
    assert_eq!(h.scid, local);
    assert_eq!(h.dcid, peer);
    assert!(h.token.is_empty());
    let (_, server) = protect::initial_keys(ORIGINAL);
    let unmasked = server.unmask(packet, h.number_at).unwrap();
    let opened = server.open(packet, &unmasked, None).unwrap();
    assert_eq!(opened.number, number);
    frame::decode_all(&opened.payload, Kind::Initial, Side::Server).unwrap()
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
    assert_eq!(c.send(c.ack(), 0), Ok(None));
    assert_eq!((c.credit, c.sent), (n - 1, 1));
    c.credit += 1;
    assert_eq!(c.send(c.ack(), 0).unwrap().unwrap().len() as u64, n);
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
    assert_eq!(reply(&c.receive(&initial(0, Frame::Ping), 0), 0), ack(&[(0, 0)]));
    assert!(c.receive(&initial(1, Frame::Ping), 1).datagram.is_none());
    assert_eq!(c.end(), Some(End::Local(error(ErrorCode::AEAD_LIMIT_REACHED, 0))));
    assert_eq!(c.sent, 1 << 23);
}

#[test]
fn a_number_past_16_bits_goes_out_whole() {
    let mut c = connection();
    for _ in 0..1 << 16 {
        c.recovery.on_sent(Space::Initial, 40, Content::Free, 0);
    }
    assert_eq!(reply(&c.receive(&initial(0, Frame::Ping), 0), 1 << 16), ack(&[(0, 0)]));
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

#[test]
fn a_short_number_is_restored_from_the_largest_opened() {
    let (client, _) = protect::initial_keys(ORIGINAL);
    let header = Header::Initial { dcid: ORIGINAL.to_vec(), scid: PEER.to_vec(), token: Vec::new() };
    let mut c = connection();
    c.receive(&initial(0, Frame::Ping), 0);
    c.receive(&initial(255, Frame::Ping), 1);
    // One byte of the number 256: alone it reads as 0.
    let next = client.seal(&header, 256, 1, &[1; 1200]).unwrap();
    assert_eq!(reply(&c.receive(&next, 2), 2), ack(&[(255, 256), (0, 0)]));
}

#[test]
fn a_dropped_packet_does_not_hide_the_next_one() {
    let mut c = connection();
    let first = packet(0, ORIGINAL, PEER, Frame::Ping, 600);
    let mut forged = packet(1, ORIGINAL, PEER, Frame::Ping, 600);
    forged[599] ^= 1;
    let bytes = [first.clone(), forged, first, packet(2, ORIGINAL, PEER, Frame::Ping, 600)].concat();
    assert_eq!(reply(&c.receive(&bytes, 0), 0), ack(&[(2, 2), (0, 0)]));
    assert_eq!((c.failed, c.end()), (1, None));
}

#[test]
fn reserved_bits_close_only_behind_a_good_tag() {
    let (client, _) = protect::initial_keys(ORIGINAL);
    let header = Header::Initial { dcid: ORIGINAL.to_vec(), scid: PEER.to_vec(), token: Vec::new() };
    let mut plain = header.write(0, 4, 1200 + TAG_LEN).unwrap();
    plain[0] |= 0x04;
    let good = client.seal_after(plain, 0, 4, &[1; 1200]).unwrap();
    let mut bad = good.clone();
    *bad.last_mut().unwrap() ^= 1;
    let mut c = connection();
    assert!(c.receive(&bad, 0).datagram.is_none());
    assert_eq!(c.end(), None);
    let close = Frame::Close { code: ErrorCode::PROTOCOL_VIOLATION, frame_type: 0, reason: Vec::new() };
    assert_eq!(reply(&c.receive(&good, 1), 0), close);
}

#[test]
fn every_range_of_an_ack_and_the_peers_code_are_read() {
    let mut c = connection();
    c.receive(&initial(0, Frame::Ping), 0);
    closed(&mut c, 1, ack(&[(2, 2), (0, 0)]), ErrorCode::PROTOCOL_VIOLATION, 2);
    let mut c = connection();
    let close = Frame::Close { code: ErrorCode::from_alert(40), frame_type: 0, reason: Vec::new() };
    assert!(c.receive(&initial(0, close), 1).datagram.is_none());
    assert_eq!(c.end(), Some(End::Peer(ErrorCode::from_alert(40))));
}

#[test]
fn overlapping_crypto_must_agree_before_delivery_too() {
    let bytes = hello();
    let mut c = connection();
    c.receive(&initial(0, crypto(50, &bytes[50..])), 0);
    // The byte at 60 waits behind a gap. Neither the old nor the new value may win.
    let mut other = bytes[..61].to_vec();
    other[60] ^= 1;
    closed(&mut c, 1, crypto(0, &other), ErrorCode::PROTOCOL_VIOLATION, 6);
}

#[test]
fn a_hello_may_fill_all_16_kib() {
    // An unknown extension at the end makes up the length.
    let long = |total: usize| {
        let mut bytes = hello();
        let fill = total - bytes.len() - 4;
        bytes.extend([0x7a, 0x7a, (fill >> 8) as u8, fill as u8]);
        bytes.resize(total, 0);
        for (at, len) in [(2, total - 4), (47, total - 49)] {
            bytes[at..at + 2].copy_from_slice(&(len as u16).to_be_bytes());
        }
        bytes
    };
    let bytes = long(16_384);
    let mut c = connection();
    let mut last = None;
    for (i, part) in bytes.chunks(1100).enumerate() {
        assert!(last.is_none());
        last = c.receive(&initial(i as u64, crypto(1100 * i, part)), i as u64).hello;
    }
    assert_eq!(last.unwrap().message.as_bytes(), bytes);
    // One byte more is refused as soon as the header is there.
    closed(&mut connection(), 0, crypto(0, &long(16_385)[..4]), ErrorCode::from_alert(50), 0);
}

#[test]
fn a_client_sends_its_own_parameters_only() {
    let bytes = hello();
    let id = bytes.windows(PEER.len()).position(|w| w == PEER).unwrap();
    let idle = bytes.windows(3).position(|w| w == [1, 4, 0x80]).unwrap();
    // Its source ID under an unknown name, then max_idle_timeout as retry_source_connection_id.
    for (at, name) in [(id - 2, 0x21), (idle, 0x10)] {
        let mut bytes = bytes.clone();
        bytes[at] = name;
        closed(&mut connection(), 0, crypto(0, &bytes), ErrorCode::TRANSPORT_PARAMETER_ERROR, 0);
    }
}

const DEADLINE: u64 = 20_000_000;

fn flight(bytes: &[u8]) -> ServerConnection {
    let mut c = ServerConnection::new(ORIGINAL, LOCAL, DEADLINE).unwrap();
    c.receive(&packet(0, ORIGINAL, PEER, Frame::Padding(1), 12_000), 0);
    c.send_crypto(bytes);
    c
}

fn next(c: &mut ServerConnection, now: u64, number: u64) -> Frame {
    let bytes = c.transmit(now).unwrap();
    assert_eq!(bytes.len(), 1200);
    let mut frames = open(&bytes, number, &c.local, c.peer.as_ref().unwrap());
    assert!(matches!(frames.as_slice(), [_, Frame::Padding(_)]));
    frames.remove(0)
}

#[test]
fn pieces_fit_with_the_longest_ids_and_offsets() {
    let mut c = ServerConnection::new(ORIGINAL, &[1; 20], DEADLINE).unwrap();
    let data: Vec<u8> = (0..2213).map(|i| i as u8).collect();
    c.offset = 1 << 30;
    c.send_crypto(&data);
    assert!(c.transmit(0).is_none());
    let mut bad = packet(0, ORIGINAL, &[2; 20], Frame::Ping, 1200);
    bad[1199] ^= 1;
    c.receive(&bad, 1);
    assert!(c.transmit(1).is_none());
    assert_eq!(c.end(), None);
    c.receive(&packet(0, ORIGINAL, &[3; 20], Frame::Ping, 1200), 2);
    for (i, piece) in data.chunks(1100).enumerate() {
        assert_eq!(next(&mut c, 2, i as u64 + 1), crypto((1 << 30) + i * 1100, piece));
    }
    assert!(c.transmit(2).is_none());
    c.receive(&packet(1, &[1; 20], &[3; 20], ack(&[(0, 3)]), 1200), 3);
    assert!(c.kept.is_empty());
    c.send_crypto(&[]);
    c.send_crypto(b"more");
    assert_eq!(next(&mut c, 4, 4), crypto((1 << 30) + data.len(), b"more"));
    assert!(c.transmit(4).is_none());
    assert_eq!(c.timer(), Some(1005));
}

#[test]
fn each_loss_repeats_only_its_piece() {
    for missing in 0..5 {
        let mut c = flight(&[7; 5500]);
        for i in 0..5 {
            assert_eq!(next(&mut c, 0, i), crypto(i as usize * 1100, &[7; 1100]));
        }
        assert!(c.transmit(0).is_none());
        let mut ranges = Vec::new();
        if missing < 4 {
            ranges.push((missing + 1, 4));
        }
        if missing > 0 {
            ranges.push((0, missing - 1));
        }
        let bytes = initial(1, ack(&ranges));
        assert!(c.receive(&bytes, 100_000).datagram.is_none());
        c.receive(&bytes, 100_001);
        c.receive(&initial(2, ack(&ranges)), 100_002);
        // Packet threshold, time threshold (9/8 RTT), or a tail probe (3 RTT).
        let at = match missing {
            0 | 1 => 100_002,
            2 | 3 => 112_500,
            _ => 300_000,
        };
        if missing >= 2 {
            assert_eq!(c.timer(), Some(at));
            assert!(c.transmit(at - 1).is_none());
            c.on_timeout(at);
        }
        assert_eq!(next(&mut c, at, 5), crypto(missing as usize * 1100, &[7; 1100]));
        assert!(c.transmit(at).is_none());
        c.receive(&initial(3, ack(&[(5, 5)])), at + 100_000);
        assert!(c.kept.is_empty() && c.due.is_empty());
        assert_eq!(c.recovery.congestion.in_flight(), 0);
        assert!(c.transmit(at + 100_000).is_none());
        assert_eq!(c.timer(), Some(DEADLINE));
    }
}

#[test]
fn a_late_ack_still_settles_a_lost_piece() {
    for repeat in [false, true] {
        let mut c = flight(&[9; 4400]);
        for i in 0..4 {
            next(&mut c, 0, i);
        }
        c.receive(&initial(2, ack(&[(1, 3)])), 100_000);
        assert!(c.due.contains(&0));
        if repeat {
            assert_eq!(next(&mut c, 100_000, 4), crypto(0, &[9; 1100]));
        }
        let at = if repeat { 400_000 } else { 100_001 };
        c.on_timeout(at);
        c.receive(&initial(1, ack(&[(0, 0)])), at);
        assert!(c.kept.is_empty() && c.due.is_empty());
        if repeat {
            // The second copy is still in flight. The probe for it has no data left to send.
            assert_eq!(next(&mut c, at, 5), Frame::Ping);
            assert_eq!(c.timer(), Some(1_000_000));
            // A new ACK for just the PING cancels the next probe.
            c.on_timeout(1_000_000);
            c.receive(&initial(3, ack(&[(5, 5)])), 1_000_000);
        }
        assert!(c.transmit(1_000_000).is_none());
        assert_eq!(c.timer(), Some(DEADLINE));
    }
}

#[test]
fn a_late_ack_leaves_a_due_probe_to_the_next_piece() {
    let mut c = flight(&[7; 5500]);
    for i in 0..5 {
        next(&mut c, 0, i);
    }
    c.receive(&initial(1, ack(&[(1, 3)])), 100_000);
    assert_eq!(next(&mut c, 100_000, 5), crypto(0, &[7; 1100]));
    assert_eq!(c.timer(), Some(400_000));
    // The ACK for the first copy of piece 0 comes when the last piece needs a probe.
    c.receive(&initial(2, ack(&[(0, 0)])), 400_000);
    assert_eq!(next(&mut c, 400_000, 6), crypto(4400, &[7; 1100]));
    assert!(c.transmit(400_000).is_none());
    assert_eq!(c.timer(), Some(1_000_000));
}

#[test]
fn probes_double_until_the_deadline() {
    let mut c = flight(&[4; 3300]);
    for i in 0..3 {
        next(&mut c, 0, i);
    }
    // Starting at 333 + 4 * 166.5 ms. Each wait starts at the last send. The
    // second wakeup is late by more than two such waits and doubles once too.
    for (at, woken, number) in [(999_000, 999_000, 3), (2_997_000, 9_000_000, 5), (12_996_000, 12_996_000, 7)] {
        assert_eq!(c.timer(), Some(at));
        c.on_timeout(at - 1);
        assert!(c.transmit(at - 1).is_none());
        c.on_timeout(woken);
        assert_eq!(next(&mut c, woken, number), crypto(0, &[4; 1100]));
        assert_eq!(next(&mut c, woken, number + 1), crypto(1100, &[4; 1100]));
        assert!(c.transmit(woken).is_none());
    }
    assert_eq!(c.recovery.congestion.in_flight(), 9 * 1200);
    assert_eq!(c.timer(), Some(DEADLINE));
    c.on_timeout(DEADLINE);
    assert_eq!(c.end(), Some(End::Timeout));
    assert!(c.transmit(DEADLINE).is_none());
}

#[test]
fn only_a_new_ack_cancels_pending_probes() {
    let mut c = flight(&[3; 3300]);
    for i in 0..3 {
        next(&mut c, 0, i);
    }
    // The timer and an ACK arrive together. The other pieces still wait.
    c.receive(&initial(1, ack(&[(0, 0)])), 999_000);
    assert!(c.transmit(999_000).is_none());
    assert_eq!(c.timer(), Some(2_997_000));
    c.receive(&initial(2, ack(&[(0, 0)])), 2_997_000);
    assert_eq!(next(&mut c, 2_997_000, 3), crypto(1100, &[3; 1100]));
    c.receive(&initial(3, ack(&[(1, 1)])), 2_997_001);
    assert!(c.transmit(2_997_001).is_none());
    assert_eq!(c.kept.len(), 1);
}

#[test]
fn credit_counts_the_ack_and_stops_the_probe_timer() {
    let mut c = ServerConnection::new(ORIGINAL, LOCAL, DEADLINE).unwrap();
    let bytes = initial(0, Frame::Ping);
    let reply = c.receive(&bytes, 0).datagram.unwrap();
    let mut sent = reply.len();
    c.send_crypto(&[1; 5500]);
    for i in 0..2 {
        assert_eq!(next(&mut c, 0, i + 1), crypto(i as usize * 1100, &[1; 1100]));
        sent += 1200;
        assert_eq!(sent + c.credit as usize, 3600);
    }
    assert!(c.transmit(0).is_none());
    assert_eq!((c.sent, c.timer()), (3, Some(DEADLINE)));
    // A repeat brings credit but earns no second ACK. The old timer is overdue.
    assert!(c.receive(&bytes, 3_000_000).datagram.is_none());
    assert_eq!(c.timer(), Some(999_000));
    c.on_timeout(3_000_000);
    assert!(c.timer().unwrap() > 3_000_000);
    for (i, offset) in [0, 1100, 2200].into_iter().enumerate() {
        assert_eq!(next(&mut c, 3_000_000, 3 + i as u64), crypto(offset, &[1; 1100]));
        sent += 1200;
        assert_eq!(sent + c.credit as usize, 7200);
    }
    assert!(c.transmit(3_000_000).is_none());
    assert_eq!(c.timer(), Some(DEADLINE));
    c.receive(&initial(1, ack(&[(0, 5)])), 3_100_000);
    assert_eq!(c.recovery.congestion.window(), 12_000);
    assert_eq!(next(&mut c, 3_100_000, 6), crypto(3300, &[1; 1100]));
}

#[test]
fn a_datagram_that_does_not_open_still_restarts_the_timer() {
    let mut c = ServerConnection::new(ORIGINAL, LOCAL, DEADLINE).unwrap();
    c.receive(&initial(0, Frame::Ping), 0);
    c.send_crypto(&[1; 2200]);
    while c.transmit(0).is_some() {}
    assert_eq!(c.timer(), Some(DEADLINE));
    let mut bad = initial(1, Frame::Ping);
    bad[1199] ^= 1;
    // It brings credit all the same, and the probe is overdue.
    assert!(c.receive(&bad, 3_000_000).datagram.is_none());
    assert_eq!(c.timer(), Some(999_000));
    assert!(c.transmit(3_000_000).is_some());
}

#[test]
fn credit_must_cover_the_whole_padded_packet() {
    for credit in [1199, 1200, 1201, 2399, 2400] {
        let mut c = flight(b"one");
        c.credit = credit;
        if credit < 1200 {
            assert!(c.transmit(0).is_none());
            assert_eq!((c.sent, c.credit, c.recovery.congestion.in_flight()), (0, 1199, 0));
            c.credit += 1;
        }
        assert_eq!(next(&mut c, 1, 0), crypto(0, b"one"));
        assert_eq!(c.credit, credit.max(1200) - 1200);
        assert_eq!(c.timer(), Some(if credit == 2400 { 999_001 } else { DEADLINE }));
    }
}

#[test]
fn the_window_limits_data_but_not_probes() {
    let mut c = flight(&[5; 12100]);
    for number in 0..10 {
        next(&mut c, 0, number);
    }
    assert!(c.transmit(0).is_none());
    assert_eq!(c.recovery.congestion.in_flight(), 12_000);
    c.on_timeout(999_000);
    assert_eq!(next(&mut c, 999_000, 10), crypto(0, &[5; 1100]));
    assert_eq!(next(&mut c, 999_000, 11), crypto(1100, &[5; 1100]));
    assert!(c.transmit(999_000).is_none());
    assert_eq!(c.recovery.congestion.in_flight(), 14_400);
    c.receive(&initial(1, ack(&[(0, 1)])), 1_000_000);
    assert_eq!(c.recovery.congestion.window(), 14_400);
    assert_eq!(next(&mut c, 1_000_000, 12), crypto(11000, &[5; 1100]));
    assert!(c.transmit(1_000_000).is_none());
    c.receive(&initial(2, ack(&[(2, 12)])), 1_100_000);
    assert_eq!(c.recovery.congestion.window(), 14_400);
    assert!(c.kept.is_empty());
}

#[test]
fn every_end_stops_pending_data() {
    let mut c = flight(b"pending");
    assert!(c.transmit(DEADLINE).is_none());
    assert_eq!(c.end(), Some(End::Timeout));
    let mut c = flight(b"pending");
    c.sent = 1 << 23;
    assert!(c.transmit(0).is_none());
    assert_eq!(c.end(), Some(End::Local(error(ErrorCode::AEAD_LIMIT_REACHED, 0))));
    let close = Frame::Close { code: ErrorCode::NO_ERROR, frame_type: 0, reason: Vec::new() };
    let counts = frame::EcnCounts { ect0: 0, ect1: 0, ce: 1 };
    let invalid = Frame::Ack { ranges: vec![(0, 0)], delay: 0, ecn: Some(counts) };
    for frame in [close, invalid] {
        let mut c = flight(b"pending");
        let out = c.receive(&initial(1, frame), 1);
        if c.end() == Some(End::Peer(ErrorCode::NO_ERROR)) {
            assert!(out.datagram.is_none());
        } else {
            let code = ErrorCode::PROTOCOL_VIOLATION;
            assert_eq!(reply(&out, 0), Frame::Close { code, frame_type: 3, reason: Vec::new() });
            assert_eq!(c.end(), Some(End::Local(error(code, 3))));
        }
        c.send_crypto(b"later");
        assert_eq!(c.kept.len(), 1);
        assert!(c.transmit(2).is_none());
        assert_eq!(c.timer(), None);
    }
}

// Both directions lose, delay, reorder and duplicate datagrams. Each arrival
// at the client earns an ACK, which has to travel the same path back.
#[test]
fn the_whole_flight_arrives_on_a_bad_path() {
    let mut random = crate::tests::Numbers(0x9e37_79b9_7f4a_7c15);
    let data: Vec<u8> = (0..2401).map(|i| i as u8).collect();
    let first = initial(0, Frame::Padding(1));
    for round in 0..200 {
        let drop = [0, 5, 30, 70][round % 4];
        let mut path = BTreeSet::new();
        let mut c = ServerConnection::new(ORIGINAL, LOCAL, 1 << 60).unwrap();
        c.receive(&first, 0);
        c.send_crypto(&data);
        let mut got = vec![0; data.len()];
        let (mut now, mut sent, mut received, mut client) = (0, 0, 1200, 0);
        for _ in 0..1000 {
            let mut queue = |path: &mut BTreeSet<_>, now, to_server, number, bytes: Vec<u8>| {
                if random.below(100) >= drop {
                    for _ in 0..=random.below(2) {
                        path.insert((now + 10_000 + random.below(30_000) as u64, to_server, number, bytes.clone()));
                    }
                }
            };
            while let Some(bytes) = c.transmit(now) {
                assert_eq!(bytes.len(), 1200);
                assert_eq!(c.sent, sent + 1);
                queue(&mut path, now, false, sent, bytes);
                sent += 1;
                assert!(sent * 1200 <= 3 * received);
            }
            assert_eq!(c.credit, 3 * received - sent * 1200);
            if now == 0 {
                // The first datagram earned exactly three full packets.
                assert_eq!(sent, 3);
            }
            if c.kept.is_empty() {
                break;
            }
            // Until the server validates the address the client must keep
            // sending even if nothing arrives (RFC 9002 section 6.2.2.1).
            if path.is_empty() && c.timer() == Some(c.deadline) {
                queue(&mut path, now, true, 0, first.clone());
                if path.is_empty() {
                    continue;
                }
            }
            let timer = c.timer().unwrap();
            if path.first().is_none_or(|it| it.0 > timer) {
                now = timer;
                c.on_timeout(now);
                continue;
            }
            let (at, to_server, number, bytes) = path.pop_first().unwrap();
            if to_server {
                received += bytes.len() as u64;
                assert!(c.receive(&bytes, at).datagram.is_none());
            } else {
                let frames = open(&bytes, number, LOCAL, PEER);
                match &frames[..] {
                    [Frame::Crypto { offset, data }, Frame::Padding(_)] => {
                        let start = *offset as usize;
                        got[start..start + data.len()].copy_from_slice(data);
                    }
                    [Frame::Ping, Frame::Padding(_)] => {}
                    _ => panic!(),
                }
                client += 1;
                queue(&mut path, at, true, client, initial(client, ack(&[(number, number)])));
            }
            now = at;
        }
        assert!(c.kept.is_empty(), "round {round}");
        assert_eq!(got, data);
    }
}

#[test]
fn the_history_for_late_acks_is_bounded() {
    let mut c = flight(b"one");
    c.deadline = 40_000_000;
    for i in 0..65 {
        let now = i * 400_000;
        assert_eq!(next(&mut c, now, 2 * i), crypto(0, b"one"));
        // ACK just the later ACK-only packet. No RTT sample, so the loss
        // threshold stays at 9/8 of 333 ms.
        let number = 2 * i + 1;
        c.receive(&initial(number, Frame::Ping), now);
        c.receive(&initial(number + 1, ack(&[(number, number)])), now + 400_000);
    }
    assert_eq!((c.lost.len(), c.carried.len()), (64, 64));
    assert_eq!(c.carried.keys().next(), Some(&2));
    c.receive(&initial(131, ack(&[(2, 2)])), 26_000_000);
    assert!(c.transmit(26_000_000).is_none());
    assert!(c.kept.is_empty());
}

#[test]
fn initial_acks_ignore_delay_and_ecn() {
    let mut c = flight(b"first");
    next(&mut c, 0, 0);
    c.receive(&initial(1, ack(&[(0, 0)])), 100_000);
    c.send_crypto(b"second");
    next(&mut c, 100_000, 1);
    assert!(c.transmit(100_000).is_none());
    let counts = frame::EcnCounts { ect0: 0, ect1: 0, ce: 1 };
    let frame = Frame::Ack { ranges: vec![(1, 1)], delay: 5000, ecn: Some(counts) };
    c.receive(&initial(2, frame), 280_000);
    assert_eq!(c.recovery.rtt().smoothed, 110_000);
    assert_eq!(c.recovery.congestion.window(), 12_000);
}
