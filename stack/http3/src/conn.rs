//! Server side of the Initial packet number space. Read one ClientHello and
//! send the caller's CRYPTO bytes until acknowledged.
//! The caller supplies datagrams from one address and monotone times in microseconds.
//! There is no address validation, key change or application data yet.

use crate::quic::error::{Discard, ErrorCode, TransportError};
use crate::quic::frame::{self, Frame};
use crate::quic::header::{self, Header, Kind, Packet, TAG_LEN};
use crate::quic::params::{self, Params};
use crate::quic::protect::{self, Keys, OpenError};
use crate::quic::recovery::{Content, INITIAL_RTT, Recovery, Sent, Space, Timeout};
use crate::quic::{MAX_CONNECTION_ID, Side};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use tls::AlertDescription;
use tls::handshake::{HEADER_LEN, Message, MessageReader};

#[cfg(test)]
mod tests;

// One ClientHello, including its header. At most one fragment of this size goes to TLS.
const MAX_CRYPTO: usize = 16 * 1024;
// Even two 20-byte IDs, an 8-byte offset and the tag leave this much room.
const PIECE: usize = 1100;
const DATAGRAM: u64 = 1200;
const QUIC_TRANSPORT_PARAMETERS: u16 = 0x39;
// Initial packets use AES-128-GCM. RFC 9001 section 6.6 counts seals per key and
// failed authentications over the whole connection, even across a key change.
const MAX_SEALED: u64 = 1 << 23;
const MAX_FAILED: u64 = 1 << 52;

/// Input for TLS, handed on once, without a TLS record header.
#[derive(Debug)]
pub struct Hello {
    pub message: Message,
    /// Only the client's Finished can confirm these. No code here installs them.
    pub unconfirmed_params: Params,
}

#[derive(Debug, Default)]
pub struct Output {
    /// An Initial containing an ACK or a transport close, if one is due.
    pub datagram: Option<Vec<u8>>,
    pub hello: Option<Hello>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum End {
    Timeout,
    Peer(ErrorCode),
    Local(TransportError),
}

/// A single QUIC v1 Initial exchange on an unvalidated path. The caller routes
/// one peer address here and keeps the returned ClientHello for the TLS handshake.
pub struct ServerConnection {
    original: Vec<u8>,
    local: Vec<u8>,
    peer: Option<Vec<u8>>,
    client: Keys,
    server: Keys,
    received: BTreeSet<u64>,
    // Seals with the Initial key (RFC 9001 section 6.6). Recovery numbers the packets.
    sent: u64,
    failed: u64,
    credit: u64,
    crypto: Crypto,
    recovery: Recovery,
    offset: u64,
    kept: BTreeMap<u64, Vec<u8>>,
    due: BTreeSet<u64>,
    // Packet number to offset, including the last 64 losses for late ACKs.
    carried: BTreeMap<u64, u64>,
    lost: VecDeque<u64>,
    // Kept apart from due so a new ACK can cancel just the probes. None means PING.
    probes: VecDeque<Option<u64>>,
    deadline: u64,
    end: Option<End>,
}

fn error(code: ErrorCode, frame_type: u64) -> TransportError {
    TransportError { code, frame_type }
}

impl ServerConnection {
    /// No Retry. The client chose the original destination ID. The caller supplies
    /// the server's source ID and an absolute deadline for the Initial exchange.
    pub fn new(original: &[u8], local: &[u8], deadline: u64) -> Option<Self> {
        if !(8..=MAX_CONNECTION_ID).contains(&original.len()) || local.len() > MAX_CONNECTION_ID {
            return None;
        }
        let (client, server) = protect::initial_keys(original);
        Some(Self {
            original: original.to_vec(),
            local: local.to_vec(),
            peer: None,
            client,
            server,
            received: BTreeSet::new(),
            sent: 0,
            failed: 0,
            credit: 0,
            crypto: Crypto::new(),
            recovery: Recovery::new(Side::Server, DATAGRAM, INITIAL_RTT),
            offset: 0,
            kept: BTreeMap::new(),
            due: BTreeSet::new(),
            carried: BTreeMap::new(),
            lost: VecDeque::new(),
            probes: VecDeque::new(),
            deadline,
            end: None,
        })
    }

    /// The next time to call on_timeout. None once this connection has ended.
    pub fn timer(&self) -> Option<u64> {
        // A probe is already due. Sending it will restart the recovery timer.
        if !self.probes.is_empty() {
            return self.end.is_none().then_some(self.deadline);
        }
        self.end.is_none().then_some(self.recovery.timer().unwrap_or(self.deadline).min(self.deadline))
    }

    pub fn end(&self) -> Option<End> {
        self.end
    }

    pub fn on_timeout(&mut self, now: u64) {
        if self.end.is_some() {
            return;
        }
        if now >= self.deadline {
            self.end = Some(End::Timeout);
            return;
        }
        // A late wakeup can find both a loss and a probe due. Back off only
        // once until transmit sends the probe and starts its next timer.
        while self.probes.is_empty() {
            match self.recovery.on_timeout(now) {
                Timeout::Nothing => break,
                Timeout::Lost(_, lost) => self.on_lost(lost),
                Timeout::Probe(_) => self.probe(),
            }
        }
    }

    /// Probe with the one or two oldest pieces, or with a PING if none is left.
    fn probe(&mut self) {
        self.probes = self.kept.keys().take(2).copied().map(Some).collect();
        if self.probes.is_empty() {
            self.probes.push_back(None);
        }
    }

    fn on_lost(&mut self, lost: Vec<Sent>) {
        for packet in lost {
            if let Some(&offset) = self.carried.get(&packet.number) {
                if self.kept.contains_key(&offset) {
                    self.due.insert(offset);
                }
                // RFC 9000 section 13.3 allows a memory limit on this history.
                self.lost.push_back(packet.number);
                if self.lost.len() > 64 {
                    self.carried.remove(&self.lost.pop_front().unwrap());
                }
            }
        }
    }

    /// Queue handshake bytes at the Initial level, after those of earlier calls.
    /// Keep each piece until the peer acknowledges a packet carrying it. There is
    /// no limit here: the caller decides how much is kept.
    pub fn send_crypto(&mut self, bytes: &[u8]) {
        if self.end.is_some() {
            return;
        }
        for piece in bytes.chunks(PIECE) {
            self.kept.insert(self.offset, piece.to_vec());
            self.due.insert(self.offset);
            self.offset += piece.len() as u64;
        }
    }

    /// The next datagram with CRYPTO or a probe. Call until None after
    /// send_crypto, receive and on_timeout.
    pub fn transmit(&mut self, now: u64) -> Option<Vec<u8>> {
        self.on_timeout(now);
        if self.end.is_some() || self.peer.is_none() {
            return None;
        }
        let packet = self.transmit_one(now);
        let limited = self.due.is_empty() || self.credit < DATAGRAM;
        self.recovery.congestion.set_app_limited(limited);
        packet
    }

    fn transmit_one(&mut self, now: u64) -> Option<Vec<u8>> {
        let offset = match self.probes.pop_front() {
            Some(offset) => offset,
            None if self.recovery.congestion.may_send(DATAGRAM) => Some(*self.due.first()?),
            None => return None,
        };
        let frame = match offset {
            Some(offset) => Frame::Crypto { offset, data: self.kept[&offset].clone() },
            None => Frame::Ping,
        };
        self.send(frame, now).unwrap_or_else(|e| {
            self.end = Some(End::Local(e));
            None
        })
    }

    /// Process one UDP payload, including any coalesced Initial packets. Hand a
    /// ClientHello to the caller only if the entire datagram leaves us open.
    pub fn receive(&mut self, datagram: &[u8], now: u64) -> Output {
        self.on_timeout(now);
        // RFC 9000 section 14.1: the minimum is on the datagram, not each packet.
        if self.end.is_some() || !(1200..=65_527).contains(&datagram.len()) {
            return Output::default();
        }
        let (frame, hello) = match self.process(datagram, now) {
            Ok((false, _)) => return Output::default(),
            Ok((true, hello)) => (self.ack(), hello),
            Err(e) => {
                self.end = Some(End::Local(e));
                if e.code == ErrorCode::AEAD_LIMIT_REACHED {
                    return Output::default();
                }
                (Frame::Close { code: e.code, frame_type: e.frame_type, reason: Vec::new() }, None)
            }
        };
        match self.send(frame, now) {
            Ok(datagram) => Output { datagram, hello },
            Err(e) => {
                self.end = Some(End::Local(e));
                Output::default()
            }
        }
    }

    fn process(&mut self, datagram: &[u8], now: u64) -> Result<(bool, Option<Hello>), TransportError> {
        let mut counted = false;
        let mut ack = false;
        for (packet, range) in header::split(datagram, self.local.len()) {
            let Packet::Protected(h) = packet else { continue };
            if h.kind != Kind::Initial
                || (h.dcid != self.original && (self.sent == 0 || h.dcid != self.local))
                || self.peer.as_ref().is_some_and(|peer| *peer != h.scid)
            {
                continue;
            }
            // Count an attributed datagram once, including any coalesced packets (section 8.1).
            if !counted {
                self.credit = self.credit.saturating_add(3 * datagram.len() as u64);
                self.recovery.set_blocked(false, now);
                counted = true;
            }
            let bytes = &datagram[range];
            let Ok(unmasked) = self.client.unmask(bytes, h.number_at) else { continue };
            let opened = match self.client.open(bytes, &unmasked, self.received.last().copied()) {
                Err(OpenError::Discard(why)) => {
                    if why == Discard::Forged {
                        self.failed += 1;
                        if self.failed > MAX_FAILED {
                            return Err(error(ErrorCode::AEAD_LIMIT_REACHED, 0));
                        }
                    }
                    continue;
                }
                Err(OpenError::Close(e)) => Err(e),
                Ok(opened) => Ok(opened),
            };
            // Only a packet that opened can choose the destination of a reply.
            self.peer.get_or_insert(h.scid);
            let opened = opened?;
            // Forget the lowest numbers first and never accept one again below the window.
            if !self.received.insert(opened.number) {
                continue;
            }
            if self.received.len() > 64 && self.received.pop_first() == Some(opened.number) {
                continue;
            }
            for frame in frame::decode_all(&opened.payload, Kind::Initial, Side::Client)? {
                ack |= frame.is_ack_eliciting();
                match frame {
                    Frame::Crypto { offset, data } => self.crypto.insert(offset, &data)?,
                    Frame::Ack { ref ranges, .. } => {
                        // Ignore the delay at this level (RFC 9002 section 5.3).
                        let outcome = self.recovery.on_ack(Space::Initial, ranges, 0, None, now)
                            .map_err(|e| error(e.code, frame.kind()))?;
                        if !outcome.acked.is_empty() {
                            self.probes.clear();
                        }
                        // A late ACK can settle a piece even after recovery declared it lost.
                        for &(low, high) in ranges {
                            while let Some((&number, &offset)) = self.carried.range(low..=high).next() {
                                self.carried.remove(&number);
                                self.kept.remove(&offset);
                                self.due.remove(&offset);
                            }
                        }
                        // A probe that is still due can't carry a piece settled just now.
                        if !self.probes.is_empty() {
                            self.probe();
                        }
                        self.on_lost(outcome.lost);
                    }
                    Frame::Close { code, .. } => {
                        self.end = Some(End::Peer(code));
                        return Ok((false, None));
                    }
                    _ => {}
                }
            }
        }
        if !ack {
            return Ok((false, None));
        }
        let peer = self.peer.as_deref().ok_or(error(ErrorCode::INTERNAL_ERROR, 0))?;
        Ok((true, self.crypto.read(peer)?))
    }

    fn ack(&self) -> Frame {
        // At most 64 ranges fit easily in one packet. Initial ACKs go out immediately.
        let mut ranges: Vec<(u64, u64)> = Vec::new();
        for &number in self.received.iter().rev() {
            if let Some((low, _)) = ranges.last_mut() {
                if number + 1 == *low {
                    *low = number;
                    continue;
                }
            }
            ranges.push((number, number));
        }
        Frame::Ack { ranges, delay: 0, ecn: None }
    }

    fn send(&mut self, frame: Frame, now: u64) -> Result<Option<Vec<u8>>, TransportError> {
        if self.sent >= MAX_SEALED {
            return Err(error(ErrorCode::AEAD_LIMIT_REACHED, 0));
        }
        let internal = error(ErrorCode::INTERNAL_ERROR, 0);
        let mut payload = Vec::new();
        frame.encode(&mut payload).map_err(|_| internal)?;
        let header =
            Header::Initial { dcid: self.peer.clone().ok_or(internal)?, scid: self.local.clone(), token: Vec::new() };
        let number = self.recovery.next_number(Space::Initial);
        let content = Content::of(std::slice::from_ref(&frame));
        if content == Content::AckEliciting {
            // RFC 9000 section 14.1. The padded Length always takes two bytes.
            let overhead = header.write(number, 4, DATAGRAM as usize).map_err(|_| internal)?.len() + TAG_LEN;
            payload.resize(DATAGRAM as usize - overhead, 0);
        }
        // Include the header and tag in the budget. Do not seal until the packet can go.
        let sealed_len = payload.len() + TAG_LEN;
        let plain = header.write(number, 4, sealed_len).map_err(|_| internal)?;
        let size = (plain.len() + sealed_len) as u64;
        if size > self.credit {
            return Ok(None);
        }
        let packet = self.server.seal_after(plain, number, 4, &payload).map_err(|_| internal)?;
        self.credit -= size;
        self.sent += 1;
        self.recovery.on_sent(Space::Initial, size, content, now);
        self.recovery.set_blocked(self.credit < DATAGRAM, now);
        if let Frame::Crypto { offset, .. } = frame {
            self.due.remove(&offset);
            self.carried.insert(number, offset);
        }
        Ok(Some(packet))
    }
}

/// Initial CRYPTO offsets start at zero. Retain the bytes even after delivery so
/// overlapping retransmissions can be checked without feeding them to TLS twice.
struct Crypto {
    bytes: Vec<Option<u8>>,
    read: usize,
    reader: MessageReader,
    delivered: bool,
}

impl Crypto {
    fn new() -> Self {
        Self { bytes: Vec::new(), read: 0, reader: MessageReader::new(MAX_CRYPTO - HEADER_LEN), delivered: false }
    }

    fn insert(&mut self, offset: u64, data: &[u8]) -> Result<(), TransportError> {
        if data.is_empty() {
            return Ok(());
        }
        // The frame reader bounds the offset to 62 bits and data to one datagram.
        let end = offset + data.len() as u64;
        if end > MAX_CRYPTO as u64 {
            return Err(error(ErrorCode::CRYPTO_BUFFER_EXCEEDED, 6));
        }
        if self.delivered && end > self.read as u64 {
            return Err(error(ErrorCode::PROTOCOL_VIOLATION, 6));
        }
        if self.bytes.len() < end as usize {
            self.bytes.resize(end as usize, None);
        }
        for (slot, &byte) in self.bytes[offset as usize..].iter_mut().zip(data) {
            if slot.is_some_and(|old| old != byte) {
                return Err(error(ErrorCode::PROTOCOL_VIOLATION, 6));
            }
            *slot = Some(byte);
        }
        Ok(())
    }

    fn read(&mut self, peer: &[u8]) -> Result<Option<Hello>, TransportError> {
        let mut ready = Vec::new();
        while let Some(&Some(byte)) = self.bytes.get(self.read) {
            ready.push(byte);
            self.read += 1;
        }
        if ready.is_empty() {
            return Ok(None);
        }
        let alert = |why: AlertDescription| error(ErrorCode::from_alert(why.to_u8()), 0);
        let tls_error = |e: tls::Error| alert(e.alert());
        self.reader.feed(&ready).map_err(tls_error)?;
        let Some(message) = self.reader.next_message().map_err(tls_error)? else { return Ok(None) };
        // No HelloRetryRequest yet. Neither a partial next message nor bytes beyond
        // a gap may be carried into the next encryption level (RFC 9001 section 4.1.3).
        if !self.reader.at_boundary() || self.read != self.bytes.len() {
            return Err(error(ErrorCode::PROTOCOL_VIOLATION, 6));
        }
        let hello = tls::client_hello::ClientHello::parse_message(message.as_bytes()).map_err(tls_error)?;
        if !hello.offers_tls13() {
            return Err(alert(AlertDescription::ProtocolVersion));
        }
        // QUIC has no middlebox compatibility mode (RFC 9001 section 8.4).
        if !hello.legacy_session_id.is_empty() {
            return Err(error(ErrorCode::PROTOCOL_VIOLATION, 6));
        }
        let raw = hello
            .extensions
            .and_then(|ext| ext.get(QUIC_TRANSPORT_PARAMETERS))
            .ok_or_else(|| alert(AlertDescription::MissingExtension))?;
        let params = params::decode(raw, Side::Client)?;
        if params.initial_source_connection_id.as_deref() != Some(peer) {
            return Err(error(ErrorCode::TRANSPORT_PARAMETER_ERROR, 0));
        }
        self.delivered = true;
        Ok(Some(Hello { message, unconfirmed_params: params }))
    }
}
