//! The server side of a TLS 1.3 handshake for QUIC (RFC 9001): handshake bytes in, events out, no records.
//!
//! QUIC carries the handshake messages in CRYPTO frames, at one encryption level after another. It puts the bytes
//! in order, sends lost ones again, protects the packets, judges the transport parameters and checks the client's
//! address. [`ServerHandshake::receive`] takes the bytes of one level in order, each byte once, and returns what
//! QUIC has to do, in order.
//!
//! # The events
//!
//! | The client's message | Events, in this order |
//! |---|---|
//! | a ClientHello at `Initial` | `UnconfirmedParameters`; `Send` at `Initial` (ServerHello); the `Handshake` secrets, write then read; one `Send` at `Handshake` (EncryptedExtensions to Finished); the `OneRtt` write secret |
//! | a ClientHello without a share that we can use | `UnconfirmedParameters`; `Send` at `Initial` (HelloRetryRequest) |
//! | the second ClientHello | as for the first, without `UnconfirmedParameters` |
//! | the Finished at `Handshake` | `Complete`; the `OneRtt` read secret |
//!
//! * The parameters come first, so that QUIC can refuse them before it sends anything (section 8.2). A second
//!   hello has to repeat them byte for byte (RFC 9846 section 4.2.2), so they are told once.
//! * A server may send at 1-RTT before the client's Finished (figure 5); whether it does is for QUIC to decide. It
//!   may not open a 1-RTT packet before that (section 5.7), so the read secret comes last.
//!
//! # What QUIC changes in TLS
//!
//! * ALPN and the transport parameters (extension 0x39, possibly empty) are required (sections 8.1 and 8.2), also in
//!   a hello that gets a retry. Over TCP that extension is refused: see [`connection`](crate::connection).
//! * No compatibility mode (section 8.4): the session ID must be empty and there is no change_cipher_spec.
//! * No 0-RTT: `early_data` and `pre_shared_key` are ignored, and EncryptedExtensions without `early_data` rejects it
//!   (section 4.6.2). There is no EndOfEarlyData (section 8.3).
//! * No KeyUpdate (section 6), and a client has nothing else to say after its Finished: any byte at `OneRtt` is
//!   refused.
//! * A HelloRetryRequest asks for another group (section 4.7) and has no cookie: QUIC has its own Retry packet to
//!   check an address.
//!
//! # Errors
//!
//! An error is final and comes without events. Its alert goes into CONNECTION_CLOSE (section 4.8). The flight is made
//! whole first, so a [`Random`] or a signer that fails leaves nothing of it.
//!
//! * The client has to wait after a hello, and its keys change after its Finished. So each of these messages must
//!   end its input. This is checked before the message is read: no byte is kept for the next keys (section 4.1.3).
//! * New bytes at an older level are `unexpected_message`. Bytes at a later level are `internal_error`: QUIC has to
//!   keep them until it has the keys.
//! * **QUIC has to check three things itself before it calls**, because RFC 9001 has the error PROTOCOL_VIOLATION for
//!   them, and only alerts come from here (`unexpected_message`, `illegal_parameter`). Bytes left over when the keys
//!   change and new bytes at an older level MUST end the connection with that error (section 4.1.3); a session ID
//!   SHOULD (section 8.4).

use std::sync::Arc;

use crate::client_hello::ClientHello;
use crate::connection::{Flight, Pending, Random, ServerConfig, ServerConnection};
use crate::error::{AlertDescription, Error, Result};
use crate::extension::{types, Extension};
use crate::handshake::{types as handshake_types, Message, MessageReader};
use crate::negotiate::{self, Outcome, Policy};
use crate::schedule::{Suite, TrafficSecret, Transcript};

/// The encryption levels that carry CRYPTO frames, in order.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Level {
    Initial,
    Handshake,
    OneRtt,
}

/// Which way the packets of a secret go, as the server sees it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Direction {
    Read,
    Write,
}

/// What QUIC has to do next.
#[derive(Debug)]
pub enum Event {
    /// The client's transport parameters, as it sent them. **Not confirmed until `Complete`**: until its Finished
    /// is checked, anybody on the way could have changed them (section 8.2).
    UnconfirmedParameters(Vec<u8>),
    /// Handshake messages with their headers, ready for CRYPTO frames.
    Send { level: Level, bytes: Vec<u8> },
    /// QUIC derives the keys of its packets from this (section 5.1).
    Secret { direction: Direction, level: Level, suite: Suite, secret: TrafficSecret },
    /// The client's Finished is right. This confirms the parameters and the whole handshake.
    Complete { alpn: Vec<u8>, server_name: Option<String> },
}

enum State {
    Start,
    /// The first hello, and the transcript up to the HelloRetryRequest.
    RetryWait(Message, Transcript),
    WaitFinished(Suite, Pending),
    Complete,
    Failed(Error),
}

/// One handshake. Of `config.limits` only `max_message` applies, to the body of each message: the others belong to
/// records. At most one message is stored, and after a HelloRetryRequest the first hello too.
pub struct ServerHandshake {
    config: Arc<ServerConfig>,
    random: Box<dyn Random>,
    parameters: Vec<u8>,
    reader: MessageReader,
    state: State,
}

fn unexpected(reason: &'static str) -> Error {
    Error::new(AlertDescription::UnexpectedMessage, reason)
}

impl ServerHandshake {
    /// `parameters` is the encoded body of the server's transport parameters extension.
    pub fn new(config: Arc<ServerConfig>, random: Box<dyn Random>, parameters: Vec<u8>) -> ServerHandshake {
        let reader = MessageReader::new(config.limits.max_message);
        ServerHandshake { config, random, parameters, reader, state: State::Start }
    }

    /// Take the next contiguous bytes at one level. Empty input does nothing.
    /// After an error every call returns that same error, even with empty input.
    pub fn receive(&mut self, level: Level, bytes: &[u8]) -> Result<Vec<Event>> {
        if let State::Failed(error) = self.state {
            return Err(error);
        }
        let result = self.receive_bytes(level, bytes);
        if let Err(error) = result {
            self.state = State::Failed(error);
        }
        result
    }

    fn receive_bytes(&mut self, level: Level, mut bytes: &[u8]) -> Result<Vec<Event>> {
        if bytes.is_empty() {
            return Ok(Vec::new());
        }
        let current = match self.state {
            State::Start | State::RetryWait(..) => Level::Initial,
            State::WaitFinished(..) => Level::Handshake,
            State::Complete | State::Failed(_) => Level::OneRtt,
        };
        if level < current {
            return Err(unexpected("new handshake bytes at an old level"));
        }
        if level > current {
            return Err(Error::internal("handshake bytes at a future level"));
        }
        if level == Level::OneRtt {
            return Err(unexpected("handshake bytes after the client's Finished"));
        }
        while !bytes.is_empty() {
            // MessageReader takes at most 2^14 bytes per feed, even without records.
            let (piece, rest) = bytes.split_at(bytes.len().min(1 << 14));
            self.reader.feed(piece)?;
            if let Some(message) = self.reader.next_message()? {
                if !self.reader.at_boundary() || !rest.is_empty() {
                    return Err(unexpected("bytes after a handshake message"));
                }
                return self.on_message(message);
            }
            bytes = rest;
        }
        Ok(Vec::new())
    }

    fn on_message(&mut self, message: Message) -> Result<Vec<Event>> {
        // An error below makes this `Failed` (`receive`); a hello that is accepted sets the state that it leads to.
        let state = std::mem::replace(&mut self.state, State::Complete);
        if let State::WaitFinished(suite, pending) = state {
            if message.msg_type() != handshake_types::FINISHED {
                return Err(unexpected("expected the client's Finished"));
            }
            pending.check_finished(&message)?;
            let alpn = pending.alpn.ok_or_else(|| Error::internal("a QUIC handshake without ALPN"))?;
            return Ok(vec![
                Event::Complete { alpn, server_name: pending.server_name },
                Event::Secret { direction: Direction::Read, level: Level::OneRtt, suite, secret: pending.application },
            ]);
        }

        let hello = ClientHello::parse_message(message.as_bytes())?;
        let policy = Policy { alpn: &self.config.alpn, signature_algorithm: self.config.signer.algorithm() };
        let parameters = || {
            hello.extensions.and_then(|e| e.get(types::QUIC_TRANSPORT_PARAMETERS))
                .ok_or_else(|| Error::new(AlertDescription::MissingExtension, "no QUIC transport parameters"))
        };
        let mut events = Vec::new();
        let (choice, mut transcript) = match state {
            State::Start => {
                let outcome = negotiate::first_hello(&hello, &policy)?;
                if !hello.legacy_session_id.is_empty() {
                    return Err(Error::illegal("a session id in a QUIC ClientHello"));
                }
                let parameters = parameters()?;
                if hello.alpn.is_none() || policy.alpn.is_empty() {
                    return Err(Error::new(AlertDescription::NoApplicationProtocol, "QUIC requires ALPN"));
                }
                events.push(Event::UnconfirmedParameters(parameters.to_vec()));
                match outcome {
                    Outcome::Retry(group) => {
                        let (bytes, transcript) = ServerConnection::make_retry(&message, &hello, group)?;
                        self.state = State::RetryWait(message, transcript);
                        events.push(Event::Send { level: Level::Initial, bytes });
                        return Ok(events);
                    }
                    Outcome::Proceed(choice) => (choice, Transcript::new()),
                }
            }
            State::RetryWait(first, transcript) => {
                // Without this, `second_hello` would call missing parameters a changed hello.
                parameters()?;
                let first = ClientHello::parse_message(first.as_bytes())?;
                (negotiate::second_hello(&first, &hello, &policy)?, transcript)
            }
            _ => return Err(unexpected("a ClientHello outside the negotiation")),
        };
        transcript.add(message.as_bytes()).map_err(|_| Error::internal("the transcript refused a ClientHello"))?;
        let extra = Extension { kind: types::QUIC_TRANSPORT_PARAMETERS, data: &self.parameters };
        let Flight { suite, server_hello, flight, client_secret, server_secret, application_server, pending } =
            ServerConnection::make_flight(
                &self.config, &hello, &choice, &mut *self.random, &mut transcript, Some(extra),
            )?;
        self.state = State::WaitFinished(suite, pending);
        events.extend([
            Event::Send { level: Level::Initial, bytes: server_hello },
            Event::Secret { direction: Direction::Write, level: Level::Handshake, suite, secret: server_secret },
            Event::Secret { direction: Direction::Read, level: Level::Handshake, suite, secret: client_secret },
            Event::Send { level: Level::Handshake, bytes: flight.concat() },
            Event::Secret { direction: Direction::Write, level: Level::OneRtt, suite, secret: application_server },
        ]);
        Ok(events)
    }
}
