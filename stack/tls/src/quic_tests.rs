//! A client in memory, from the formats and the key schedule. It hashes the messages by itself, with the restart
//! of the transcript after a HelloRetryRequest.

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use crate::builder::{Hello, HYBRID, X25519};
    use crate::connection::harness::{self, Failing, Scripted};
    use crate::connection::{EcdsaP256, Limits, ServerConfig, SignError, Signer};
    use crate::extension::{self, types, Extension, KeyShareEntry};
    use crate::handshake::{self, MessageReader};
    use crate::plaintext::{self, ContentType};
    use crate::quic::{Direction, Event, Level, ServerHandshake};
    use crate::schedule::{EarlySecret, Suite, TrafficSecret};
    use crate::server::{self, ServerHello, ServerKeyShare};
    use crate::AlertDescription as A;
    use crypto::p256::{Signature, VerifyingKey};
    use crypto::{mlkem768, sha2::sha256, x25519};

    const CLIENT: &[u8] = &[0, 255, 7];
    const SERVER: &[u8] = &[5, 0, 4, 1];
    const SECRET: [u8; 32] = [0x55; 32];

    // Return the signed bytes so the client can check them directly.
    struct Echo;

    impl Signer for Echo {
        fn algorithm(&self) -> u16 {
            0x0804
        }

        fn sign(&self, message: &[u8]) -> std::result::Result<Vec<u8>, SignError> {
            Ok(message.to_vec())
        }
    }

    fn config() -> ServerConfig {
        ServerConfig {
            chain: harness::chain(),
            signer: Box::new(Echo),
            alpn: vec![b"h3".to_vec(), b"other".to_vec()],
            limits: Limits::default(),
        }
    }

    fn server_with(config: ServerConfig) -> ServerHandshake {
        ServerHandshake::new(Arc::new(config), Box::new(Scripted::new(40)), SERVER.to_vec())
    }

    fn server() -> ServerHandshake {
        server_with(config())
    }

    fn hello() -> Hello {
        let mut h = Hello::tls13();
        h.session_id.clear();
        h.set(types::SUPPORTED_VERSIONS, extension::write_supported_versions(&[0x0304]).unwrap());
        h.set(0x39, CLIENT.to_vec());
        h.set(types::ALPN, extension::write_alpn(&[b"other", b"h3"]).unwrap());
        let share = KeyShareEntry { group: X25519, key_exchange: &x25519::public_key(&SECRET) };
        h.set(types::KEY_SHARE, extension::write_key_share_client(&[share]).unwrap());
        h
    }

    fn without_share(h: &Hello) -> Hello {
        let mut first = h.clone();
        first.set(types::KEY_SHARE, vec![0, 0]);
        first
    }

    fn hybrid() -> (Hello, mlkem768::DecapsulationKey) {
        let (key, public) = mlkem768::key_pair(&[0x66; 64]);
        let value = [&public[..], &x25519::public_key(&SECRET)].concat();
        let share = KeyShareEntry { group: HYBRID, key_exchange: &value };
        let mut h = hello();
        h.set(types::SUPPORTED_GROUPS, extension::write_u16_list(&[X25519, HYBRID]).unwrap());
        h.set(types::KEY_SHARE, extension::write_key_share_client(&[share]).unwrap());
        (h, key)
    }

    fn secret(event: &Event, direction: Direction, level: Level, suite: Suite, expected: &TrafficSecret) {
        let Event::Secret { direction: d, level: l, suite: s, secret } = event else { panic!("expected a secret") };
        assert_eq!((*d, *l, *s), (direction, level, suite));
        assert_eq!(secret.bytes(), expected.bytes());
    }

    fn parameters(event: &Event, expected: &[u8]) {
        let Event::UnconfirmedParameters(bytes) = event else { panic!("expected parameters") };
        assert_eq!(bytes, expected);
    }

    fn sent(event: &Event, level: Level) -> &[u8] {
        let Event::Send { level: at, bytes } = event else { panic!("expected a send") };
        assert_eq!(*at, level);
        bytes
    }

    // What the server has to say about itself.
    struct Says<'a> {
        protocol: &'a [u8],
        parameters: &'a [u8],
        chain: Vec<Vec<u8>>,
    }

    fn says(protocol: &[u8]) -> Says<'_> {
        Says { protocol, parameters: SERVER, chain: harness::chain() }
    }

    // Return the client's Finished and its application secret.
    fn flight(
        events: &[Event],
        mut transcript: Vec<u8>,
        suite: Suite,
        kem: Option<&mlkem768::DecapsulationKey>,
        says: &Says<'_>,
    ) -> (Vec<u8>, TrafficSecret) {
        assert_eq!(events.len(), 5);
        let bytes = sent(&events[0], Level::Initial);
        let sh = ServerHello::parse_message(bytes).unwrap();
        assert!(!sh.is_hello_retry_request());
        assert_eq!(sh.random, (41u8..73).collect::<Vec<_>>());
        assert!(sh.legacy_session_id_echo.is_empty());
        assert_eq!((sh.cipher_suite, sh.selected_version, sh.pre_shared_key), (suite.code(), 0x0304, None));
        let Some(ServerKeyShare::Entry(entry)) = sh.key_share else { panic!("expected a share") };
        // The draws of Scripted are the server's random (on the wire, so nothing secret may come from it), the
        // X25519 key and the message of ML-KEM.
        let own = x25519::public_key(&std::array::from_fn(|i| 42 + i as u8));
        let shared = match kem {
            None => {
                assert_eq!((entry.group, entry.key_exchange), (X25519, &own[..]));
                x25519::shared_secret(&SECRET, entry.key_exchange.try_into().unwrap()).unwrap().to_vec()
            }
            Some(key) => {
                assert_eq!(entry.group, HYBRID);
                let (ciphertext, peer) = entry.key_exchange.split_first_chunk().unwrap();
                assert_eq!(peer, own);
                let message = std::array::from_fn(|i| 43 + i as u8);
                let (_, public) = mlkem768::key_pair(&[0x66; 64]);
                assert_eq!(*ciphertext, mlkem768::encapsulate(&public, &message).unwrap().0);
                let x = x25519::shared_secret(&SECRET, peer.try_into().unwrap()).unwrap();
                [mlkem768::decapsulate(key, ciphertext), x].concat()
            }
        };
        transcript.extend_from_slice(bytes);
        let handshake = EarlySecret::without_psk().into_handshake(&shared);
        let hash = sha256(&transcript);
        let client = handshake.client_traffic(&hash);
        let server = handshake.server_traffic(&hash);
        secret(&events[1], Direction::Write, Level::Handshake, suite, &server);
        secret(&events[2], Direction::Read, Level::Handshake, suite, &client);

        let mut reader = MessageReader::new(1 << 16);
        let mut pieces = sent(&events[3], Level::Handshake).chunks(1 << 14);
        for kind in [8, 11, 15, 20] {
            let m = loop {
                match reader.next_message().unwrap() {
                    Some(message) => break message,
                    None => reader.feed(pieces.next().unwrap()).unwrap(),
                }
            };
            assert_eq!(m.msg_type(), kind);
            match kind {
                8 => {
                    let ee = server::parse_encrypted_extensions(m.body()).unwrap();
                    assert_eq!(ee.iter().collect::<Vec<_>>(), [
                        Extension { kind: 16, data: &extension::write_alpn(&[says.protocol]).unwrap() },
                        Extension { kind: 0x39, data: says.parameters },
                    ]);
                }
                11 => {
                    let cert = server::Certificate::parse(m.body()).unwrap();
                    assert!(cert.request_context.is_empty());
                    assert_eq!(cert.entries().map(|e| e.cert_data.to_vec()).collect::<Vec<_>>(), says.chain);
                }
                15 => {
                    let (scheme, signature) = server::parse_certificate_verify(m.body()).unwrap();
                    let signed = server::certificate_verify_input(true, &sha256(&transcript));
                    if scheme == 0x0403 {
                        let key = VerifyingKey::from_bytes(&harness::key().public_key()).unwrap();
                        key.verify(&signed, &Signature::from_der(signature).unwrap()).unwrap();
                    } else {
                        assert_eq!((scheme, signature), (0x0804, &signed[..]));
                    }
                }
                _ => assert!(server.finished_key().verify(&sha256(&transcript), m.body())),
            }
            transcript.extend_from_slice(m.as_bytes());
        }
        assert!(reader.at_boundary() && pieces.next().is_none());
        let hash = sha256(&transcript);
        let main = handshake.into_main();
        secret(&events[4], Direction::Write, Level::OneRtt, suite, &main.server_traffic(&hash));
        let finished = server::write_finished(&client.finished_key().verify_data(&hash)).unwrap();
        (finished, main.client_traffic(&hash))
    }

    fn complete(events: &[Event], suite: Suite, application: &TrafficSecret, protocol: &[u8], name: Option<&str>) {
        assert_eq!(events.len(), 2);
        let Event::Complete { alpn, server_name } = &events[0] else { panic!("expected Complete") };
        assert_eq!(alpn, protocol);
        assert_eq!(server_name.as_deref(), name);
        secret(&events[1], Direction::Read, Level::OneRtt, suite, application);
    }

    // The transcript after a retry (RFC 9846 section 4.1).
    fn after_retry(first: &[u8], request: &[u8]) -> Vec<u8> {
        [&[254, 0, 0, 32], &sha256(first)[..], request].concat()
    }

    #[test]
    fn quic_flights_and_all_four_secrets_match_the_client_with_and_without_retry() {
        for suite in [Suite::ChaCha20Poly1305, Suite::Aes128Gcm] {
            for group in [X25519, HYBRID] {
                for retry in [false, true] {
                    let mut tls = server();
                    let (mut h, key) = if group == HYBRID {
                        let (h, key) = hybrid();
                        (h, Some(key))
                    } else {
                        (hello(), None)
                    };
                    let protocol: &[u8] = if suite == Suite::Aes128Gcm { b"other" } else { b"h3" };
                    if suite == Suite::Aes128Gcm {
                        h.set(types::ALPN, extension::write_alpn(&[b"h2", b"other"]).unwrap());
                        h.suites = vec![0x13, 1];
                        h.remove(types::SERVER_NAME);
                    }
                    let mut transcript = Vec::new();
                    if retry {
                        let first = without_share(&h).message();
                        let events = tls.receive(Level::Initial, &first).unwrap();
                        assert_eq!(events.len(), 2);
                        parameters(&events[0], CLIENT);
                        let request = sent(&events[1], Level::Initial);
                        assert_eq!(request, server::write_hello_retry_request(&[], suite.code(), Some(group), None).unwrap());
                        transcript = after_retry(&first, request);
                    } else {
                        h.set(types::EARLY_DATA, vec![]);
                        h.set(types::PSK_KEY_EXCHANGE_MODES, vec![1, 1]);
                        // One ticket, `t`, with its age, and one binder of 32 bytes.
                        h.set(types::PRE_SHARED_KEY, [&[0, 7, 0, 1, b't', 0, 0, 0, 0, 0, 33, 32][..], &[8; 32]].concat());
                    }
                    let message = h.message();
                    transcript.extend_from_slice(&message);
                    let mut events = tls.receive(Level::Initial, &message).unwrap();
                    if !retry {
                        parameters(&events.remove(0), CLIENT);
                    }
                    let (finished, application) = flight(&events, transcript, suite, key.as_ref(), &says(protocol));
                    let events = tls.receive(Level::Handshake, &finished).unwrap();
                    let name = if suite == Suite::Aes128Gcm { None } else { Some("example.com") };
                    complete(&events, suite, &application, protocol, name);
                }
            }
        }
    }

    fn cut(tls: &mut ServerHandshake, level: Level, bytes: &[u8], at: usize) -> Vec<Event> {
        if at == 0 {
            for byte in &bytes[..bytes.len() - 1] {
                assert!(tls.receive(level, &[*byte]).unwrap().is_empty());
            }
            return tls.receive(level, &bytes[bytes.len() - 1..]).unwrap();
        }
        let at = at.min(bytes.len());
        let events = tls.receive(level, &bytes[..at]).unwrap();
        if at == bytes.len() {
            return events;
        }
        assert!(events.is_empty());
        tls.receive(level, &bytes[at..]).unwrap()
    }

    #[test]
    fn quic_joins_every_cut_of_the_hello_and_finished() {
        let bytes = hello().message();
        for at in 0..=bytes.len() {
            let mut tls = server();
            let events = cut(&mut tls, Level::Initial, &bytes, at);
            parameters(&events[0], CLIENT);
            let suite = Suite::ChaCha20Poly1305;
            let (finished, application) = flight(&events[1..], bytes.clone(), suite, None, &says(b"h3"));
            let events = cut(&mut tls, Level::Handshake, &finished, at);
            complete(&events, suite, &application, b"h3", Some("example.com"));
        }
    }

    #[test]
    fn quic_joins_every_cut_of_a_second_hello_whose_padding_changed() {
        let suite = Suite::ChaCha20Poly1305;
        let mut h = hello();
        h.set(21, vec![0; 9]);
        let first = without_share(&h).message();
        h.set(21, vec![0; 2]);
        let second = h.message();
        for at in 0..=second.len() {
            let mut tls = server();
            let events = tls.receive(Level::Initial, &first).unwrap();
            let transcript = [after_retry(&first, sent(&events[1], Level::Initial)), second.clone()].concat();
            let events = cut(&mut tls, Level::Initial, &second, at);
            let (finished, application) = flight(&events, transcript, suite, None, &says(b"h3"));
            let events = tls.receive(Level::Handshake, &finished).unwrap();
            complete(&events, suite, &application, b"h3", Some("example.com"));
        }
    }

    #[test]
    fn quic_signs_with_the_p256_key_of_the_server() {
        let suite = Suite::ChaCha20Poly1305;
        let mut tls = server_with(ServerConfig { signer: Box::new(EcdsaP256(harness::key())), ..config() });
        let bytes = hello().message();
        let events = tls.receive(Level::Initial, &bytes).unwrap();
        let (finished, application) = flight(&events[1..], bytes, suite, None, &says(b"h3"));
        let events = tls.receive(Level::Handshake, &finished).unwrap();
        complete(&events, suite, &application, b"h3", Some("example.com"));
    }

    #[test]
    fn quic_passes_on_long_and_odd_values_unchanged() {
        let suite = Suite::ChaCha20Poly1305;
        // The longest name of a protocol, with upper case and a zero byte. Over 2^14 bytes of certificates.
        let protocol: Vec<u8> = (0..255).map(|i| [b'H', 0, b'z'][i % 3]).collect();
        let chain: Vec<Vec<u8>> = (1..=3).map(|i| vec![i; 6000]).collect();
        let peer = vec![7; 256];
        let cfg = ServerConfig { alpn: vec![protocol.clone()], chain: chain.clone(), ..config() };
        let mut tls = ServerHandshake::new(Arc::new(cfg), Box::new(Scripted::new(40)), vec![]);
        let mut h = hello();
        h.set(types::SERVER_NAME, extension::write_server_name("EXample.com").unwrap());
        h.set(types::ALPN, extension::write_alpn(&[&protocol]).unwrap());
        h.set(0x39, peer.clone());
        let bytes = h.message();
        let events = tls.receive(Level::Initial, &bytes).unwrap();
        parameters(&events[0], &peer);
        let says = Says { protocol: &protocol, parameters: &[], chain };
        let (finished, application) = flight(&events[1..], bytes, suite, None, &says);
        let events = tls.receive(Level::Handshake, &finished).unwrap();
        complete(&events, suite, &application, &protocol, Some("EXample.com"));
    }

    fn refused(tls: &mut ServerHandshake, level: Level, bytes: &[u8], alert: A) {
        let error = tls.receive(level, bytes).unwrap_err();
        assert_eq!(error.alert(), alert);
        assert!(!error.reason().is_empty());
        for next in [Level::Initial, Level::Handshake, Level::OneRtt] {
            assert_eq!(tls.receive(next, &[]).unwrap_err(), error);
            assert_eq!(tls.receive(next, &[1, 0, 0, 0]).unwrap_err(), error);
        }
    }

    #[test]
    fn quic_requires_an_empty_session_id_even_before_retry() {
        for mut h in [hello(), without_share(&hello())] {
            for n in [1, 32] {
                h.session_id = vec![0; n];
                refused(&mut server(), Level::Initial, &h.message(), A::IllegalParameter);
            }
        }
    }

    #[test]
    fn quic_requires_parameters_even_before_retry_and_passes_on_an_empty_body() {
        for mut h in [hello(), without_share(&hello())] {
            h.remove(0x39);
            refused(&mut server(), Level::Initial, &h.message(), A::MissingExtension);
            h.set(0x39, vec![]);
            let events = server().receive(Level::Initial, &h.message()).unwrap();
            parameters(&events[0], &[]);
        }
    }

    #[test]
    fn quic_requires_a_common_protocol_even_before_retry() {
        for mut h in [hello(), without_share(&hello())] {
            let mut cfg = config();
            cfg.alpn.clear();
            refused(&mut server_with(cfg), Level::Initial, &h.message(), A::NoApplicationProtocol);
            h.set(types::ALPN, extension::write_alpn(&[b"h2"]).unwrap());
            refused(&mut server(), Level::Initial, &h.message(), A::NoApplicationProtocol);
            h.remove(types::ALPN);
            refused(&mut server(), Level::Initial, &h.message(), A::NoApplicationProtocol);
        }
    }

    #[test]
    fn tls_negotiation_precedes_the_quic_checks() {
        let mut h = hello();
        h.set(types::SIGNATURE_ALGORITHMS, extension::write_u16_list(&[0x0403]).unwrap());
        h.remove(types::ALPN);
        h.remove(0x39);
        h.session_id = vec![1];
        refused(&mut server(), Level::Initial, &h.message(), A::HandshakeFailure);
        h.remove(types::SUPPORTED_VERSIONS);
        refused(&mut server(), Level::Initial, &h.message(), A::ProtocolVersion);
    }

    fn retrying() -> ServerHandshake {
        let mut tls = server();
        let events = tls.receive(Level::Initial, &without_share(&hello()).message()).unwrap();
        assert_eq!(events.len(), 2);
        tls
    }

    #[test]
    fn quic_retry_requires_the_same_parameters_and_a_share() {
        let mut h = hello();
        h.set(0x39, vec![0, 255, 8]);
        refused(&mut retrying(), Level::Initial, &h.message(), A::IllegalParameter);
        h.remove(0x39);
        refused(&mut retrying(), Level::Initial, &h.message(), A::MissingExtension);
        refused(&mut retrying(), Level::Initial, &without_share(&hello()).message(), A::IllegalParameter);
        let mut h = hello();
        h.session_id.push(1);
        refused(&mut retrying(), Level::Initial, &h.message(), A::IllegalParameter);
    }

    #[test]
    fn tcp_refuses_quic_parameters_in_either_hello() {
        let record = |h: &Hello| plaintext::write_record(ContentType::Handshake, 0x0303, &h.message()).unwrap();
        for retry in [false, true] {
            let mut tcp = harness::connection(config());
            let mut h = hello();
            if retry {
                let mut first = without_share(&h);
                first.remove(0x39);
                tcp.receive(&record(&first)).unwrap();
                assert!(!tcp.output().is_empty());
                h.set(0x39, vec![]);
            }
            let error = tcp.receive(&record(&h)).unwrap_err();
            assert_eq!(error.alert.description, A::UnsupportedExtension);
            assert_eq!(tcp.output(), [21, 3, 3, 0, 2, 2, 110]);
        }
    }

    fn waiting() -> ServerHandshake {
        let mut tls = server();
        tls.receive(Level::Initial, &hello().message()).unwrap();
        tls
    }

    fn finished() -> Vec<u8> {
        let bytes = hello().message();
        let events = server().receive(Level::Initial, &bytes).unwrap();
        flight(&events[1..], bytes, Suite::ChaCha20Poly1305, None, &says(b"h3")).0
    }

    fn connected(finished: &[u8]) -> ServerHandshake {
        let mut tls = waiting();
        tls.receive(Level::Handshake, finished).unwrap();
        tls
    }

    #[test]
    fn quic_checks_the_finished_and_its_length() {
        let good = finished();
        for n in [0, 1, 31, 33, 48] {
            let mut body = good[4..].to_vec();
            body.resize(n, 0);
            let bytes = handshake::write_message(20, &body).unwrap();
            refused(&mut waiting(), Level::Handshake, &bytes, A::DecodeError);
        }
        for at in 4..good.len() {
            let mut bad = good.clone();
            bad[at] ^= 1;
            refused(&mut waiting(), Level::Handshake, &bad, A::DecryptError);
        }
    }

    #[test]
    fn quic_refuses_every_other_message_in_each_state() {
        let good = finished();
        for kind in 0..=255u8 {
            let mut bytes = good.clone();
            bytes[0] = kind;
            if kind != 1 {
                refused(&mut server(), Level::Initial, &bytes, A::UnexpectedMessage);
                refused(&mut retrying(), Level::Initial, &bytes, A::UnexpectedMessage);
            }
            if kind != 20 {
                refused(&mut waiting(), Level::Handshake, &bytes, A::UnexpectedMessage);
            }
            refused(&mut connected(&good), Level::OneRtt, &bytes, A::UnexpectedMessage);
        }
        refused(&mut waiting(), Level::Handshake, &[5, 0, 0, 0], A::UnexpectedMessage);
    }

    #[test]
    fn quic_refuses_even_one_byte_after_completion() {
        let good = finished();
        for bytes in [&[24][..], &[24, 0, 0, 1, 0], &[24, 0, 0, 1, 1], &[0, 255, 255, 255]] {
            refused(&mut connected(&good), Level::OneRtt, bytes, A::UnexpectedMessage);
        }
    }

    #[test]
    fn quic_checks_levels_before_buffering_and_ignores_empty_input() {
        let good = finished();
        assert!(Level::Initial < Level::Handshake && Level::Handshake < Level::OneRtt);
        for level in [Level::Initial, Level::Handshake, Level::OneRtt] {
            for (mut tls, current) in [
                (server(), Level::Initial),
                (retrying(), Level::Initial),
                (waiting(), Level::Handshake),
                (connected(&good), Level::OneRtt),
            ] {
                assert!(tls.receive(level, &[]).unwrap().is_empty());
                if level != current {
                    if current != Level::OneRtt {
                        assert!(tls.receive(current, &[1]).unwrap().is_empty());
                    }
                    let alert = if level < current { A::UnexpectedMessage } else { A::InternalError };
                    refused(&mut tls, level, &[0], alert);
                }
            }
        }
        let mut tls = server();
        let h = hello().message();
        assert!(tls.receive(Level::Initial, &h[..7]).unwrap().is_empty());
        assert!(tls.receive(Level::Handshake, &[]).unwrap().is_empty());
        tls.receive(Level::Initial, &h[7..]).unwrap();
        tls.receive(Level::Handshake, &good).unwrap();
    }

    fn padded(len: usize) -> Vec<u8> {
        let mut h = hello();
        h.set(21, vec![]);
        h.set(21, vec![0; len - h.message().len()]);
        h.message()
    }

    #[test]
    fn quic_accepts_large_inputs_and_checks_the_body_limit_at_the_header() {
        for n in [16_384, 16_385, 49_153] {
            let bytes = padded(n);
            let mut cfg = config();
            cfg.limits.max_message = n - 4;
            cfg.limits.read_queue = 0;
            cfg.limits.write_queue = 0;
            let mut tls = server_with(cfg);
            let events = tls.receive(Level::Initial, &bytes).unwrap();
            let suite = Suite::ChaCha20Poly1305;
            let (good, application) = flight(&events[1..], bytes.clone(), suite, None, &says(b"h3"));
            complete(&tls.receive(Level::Handshake, &good).unwrap(), suite, &application, b"h3", Some("example.com"));
            let mut cfg = config();
            cfg.limits.max_message = n - 5;
            let mut tls = server_with(cfg);
            assert!(tls.receive(Level::Initial, &bytes[..3]).unwrap().is_empty());
            refused(&mut tls, Level::Initial, &bytes[3..4], A::DecodeError);
        }
        refused(&mut waiting(), Level::Handshake, &[20, 1, 0, 1], A::DecodeError);
    }

    #[test]
    fn quic_refuses_excess_bytes_before_acting_even_across_a_feed_boundary() {
        for mut bytes in [hello().message(), without_share(&hello()).message(), padded(16_384), padded(32_768)] {
            bytes.push(0);
            refused(&mut server(), Level::Initial, &bytes, A::UnexpectedMessage);
        }
        let mut second = hello().message();
        second.push(1);
        refused(&mut retrying(), Level::Initial, &second, A::UnexpectedMessage);
        let mut good = finished();
        good.push(0);
        refused(&mut waiting(), Level::Handshake, &good, A::UnexpectedMessage);
        good[4] ^= 1;
        refused(&mut waiting(), Level::Handshake, &good, A::UnexpectedMessage);
        // No negotiation, random draw or signing before the boundary check.
        let mut cfg = config();
        cfg.signer = Box::new(Failing);
        refused(&mut server_with(cfg), Level::Initial, &second, A::UnexpectedMessage);
        refused(&mut server(), Level::Initial, &[1, 0, 0, 0, 1], A::UnexpectedMessage);
    }

    #[test]
    fn quic_refuses_invalid_shares() {
        let mut h = hello();
        let zero = KeyShareEntry { group: X25519, key_exchange: &[0; 32] };
        h.set(types::KEY_SHARE, extension::write_key_share_client(&[zero]).unwrap());
        refused(&mut server(), Level::Initial, &h.message(), A::IllegalParameter);

        let (mut h, _) = hybrid();
        let (_, public) = mlkem768::key_pair(&[0x66; 64]);
        let bad = [&[0xff; 1184][..], &x25519::public_key(&SECRET)].concat();
        for value in [bad, [&public[..], &[0; 32]].concat()] {
            let share = KeyShareEntry { group: HYBRID, key_exchange: &value };
            h.set(types::KEY_SHARE, extension::write_key_share_client(&[share]).unwrap());
            refused(&mut server(), Level::Initial, &h.message(), A::IllegalParameter);
        }
    }

    #[test]
    fn quic_returns_no_flight_if_randomness_signing_or_encoding_fails() {
        let (h, _) = hybrid();
        for call in 1..=3 {
            let random = Scripted { seed: 40, calls: 0, fail_on: Some(call) };
            let mut tls = ServerHandshake::new(Arc::new(config()), Box::new(random), SERVER.to_vec());
            refused(&mut tls, Level::Initial, &h.message(), A::InternalError);
        }
        let mut cfg = config();
        cfg.signer = Box::new(Failing);
        refused(&mut server_with(cfg), Level::Initial, &hello().message(), A::InternalError);
        let mut tls = ServerHandshake::new(Arc::new(config()), Box::new(Scripted::new(40)), vec![0; 65535]);
        refused(&mut tls, Level::Initial, &hello().message(), A::InternalError);
    }
}
