// Copyright 2026 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0
//! `AUTH XOAUTH2` against a fake server, in plain text on loopback and inside TLS.
//!
//! What is kept: the form that Google and Microsoft describe; the token goes only inside TLS or to loopback, and only
//! to a server that lists the mechanism; the `334` of a refusal is answered with one empty line; no error of
//! signing in holds the token, whatever the server repeats in its refusal.

use super::secure::{begin_as_remote, line, nothing_more, options, say, step, tls, Fake, Pki, Secure, EHLO, GO, MODES};
use crate::smtp::{xoauth2_response, Client, Error, Options};
use crate::Tls;
use std::io::{self, Read};
use std::net::{TcpListener, TcpStream};

const TOKEN: &str = "s3cret-t0ken";
/// base64 of `user=user^Aauth=Bearer s3cret-t0ken^A^A`, where `^A` is the byte 0x01.
const SIGN_IN: &str = "AUTH XOAUTH2 dXNlcj11c2VyAWF1dGg9QmVhcmVyIHMzY3JldC10MGtlbgEB";
const LISTED: &str = "250-mail.example.test\r\n250-AUTH LOGIN PLAIN XOAUTH2\r\n250 SIZE 1000";
const REFUSED: &str = "the server refused AUTH XOAUTH2";

/// Signs in with `user` and `token` to a server on loopback that answers `EHLO` with `listed` and then follows `script`. The
/// client has to leave after that without another byte.
fn sign_in(
    user: &str,
    token: &str,
    listed: &'static str,
    script: impl FnOnce(&mut TcpStream) + Send + 'static,
) -> Result<(), Error> {
    let fake = Fake::raw(move |mut tcp| {
        say(&mut tcp, "220 mail.example.test ESMTP");
        step(&mut tcp, EHLO, listed);
        script(&mut tcp);
        nothing_more(&mut tcp);
    });
    let result = fake.connect_with_token(user, token, Options::default()).map(drop);
    // (then nothing has connected, and the server would wait for ever)
    assert!(!matches!(result, Err(Error::BadRequest(_))), "{result:?}");
    fake.finish();
    if let Err(error) = &result {
        let text = format!("{error} {error:?}");
        assert!(!text.contains(TOKEN) && !text.contains(&SIGN_IN[13..]), "{text}");
    }
    result
}

#[test]
fn a_token_signs_in_and_a_message_follows() {
    let fake = Fake::raw(|mut tcp| {
        say(&mut tcp, "220 ready");
        step(&mut tcp, EHLO, LISTED);
        step(&mut tcp, SIGN_IN, "235 2.7.0 Accepted");
        step(&mut tcp, "MAIL FROM:<a@b.c>", "250 ok");
        step(&mut tcp, "RCPT TO:<d@e.f>", "250 ok");
        step(&mut tcp, "DATA", "354 go ahead");
        assert_eq!(line(&mut tcp), "x");
        step(&mut tcp, ".", "250 taken");
        step(&mut tcp, "QUIT", "221 bye");
    });
    let mut client = fake.connect_with_token("user", TOKEN, Options::default()).unwrap();
    client.send("a@b.c", &["d@e.f".to_string()], b"x").unwrap();
    client.quit().unwrap();
    fake.finish();
}

#[test]
fn what_is_sent_is_the_example_of_googles_page() {
    let token = "ya29.vF9dft4qmTc2Nvb3RlckBhdHRhdmlzdGEuY29tCg";
    let wanted = "AUTH XOAUTH2 dXNlcj1zb21ldXNlckBleGFtcGxlLmNvbQFhdXRoPUJlYXJlciB5YTI5LnZGOWRmdDRxbVRjMk52YjNSbGNrQmhk\
                  SFJoZG1semRHRXVZMjl0Q2cBAQ==";
    sign_in("someuser@example.com", token, LISTED, move |tcp| step(tcp, wanted, "235 2.7.0 Accepted")).unwrap();
}

#[test]
fn a_refused_token_is_an_error_with_the_servers_code_and_our_words() {
    // At once, and after the `334` with the reason, which waits for an empty line.
    let at_once = sign_in("user", TOKEN, LISTED, |tcp| {
        step(tcp, SIGN_IN, &format!("535-5.7.3 refused: {SIGN_IN}\r\n535 5.7.3 token {TOKEN}"));
    });
    assert_eq!(at_once, Err(Error::Server(535, REFUSED.to_string())));
    let after_334 = sign_in("user", TOKEN, LISTED, |tcp| {
        // {"status":"401","schemes":"bearer"}
        step(tcp, SIGN_IN, "334 eyJzdGF0dXMiOiI0MDEiLCJzY2hlbWVzIjoiYmVhcmVyIn0=");
        step(tcp, "", &format!("454 4.7.0 later: {TOKEN}"));
    });
    assert_eq!(after_334, Err(Error::Server(454, REFUSED.to_string())));
}

#[test]
fn a_long_reason_in_the_334_is_read_and_answered_up_to_a_limit() {
    // The last one is a line of 12288 bytes with its CR.
    for length in [508, 12283] {
        let result = sign_in("user", TOKEN, LISTED, move |tcp| {
            step(tcp, SIGN_IN, &format!("334 {}", "A".repeat(length)));
            step(tcp, "", "535 5.7.1 no");
        });
        assert_eq!(result.map_err(|e| e.code()), Err(Some(535)), "{length}");
    }
    let fake = Fake::raw(|mut tcp| {
        say(&mut tcp, "220 ready");
        step(&mut tcp, EHLO, LISTED);
        // (the client stops at the CR and leaves the LF, so the end of the connection can be a reset)
        step(&mut tcp, SIGN_IN, &format!("334 {}", "A".repeat(12284)));
        nothing_more(&mut tcp);
    });
    assert!(matches!(fake.connect_with_token("user", TOKEN, Options::default()).err(), Some(Error::Protocol(_))));
    fake.finish();
}

#[test]
fn only_the_answer_to_the_token_can_have_a_long_line() {
    // 513 bytes with the CR, in the answer to `EHLO`, to the command without the token and to the empty line.
    let long = |code: &str| format!("{code} {}", "A".repeat(508));
    for place in 0..3 {
        let fake = Fake::raw(move |mut tcp| {
            say(&mut tcp, "220 ready");
            if place == 0 {
                step(&mut tcp, EHLO, &format!("250-mail.example.test\r\n250-AUTH XOAUTH2\r\n{}", long("250")));
            } else {
                step(&mut tcp, EHLO, LISTED);
                step(&mut tcp, "AUTH XOAUTH2", &if place == 1 { long("334") } else { "334 ".to_string() });
            }
            if place == 2 {
                assert_eq!(line(&mut tcp).len(), 2700);
                say(&mut tcp, "334 eA==");
                step(&mut tcp, "", &long("535"));
            }
            nothing_more(&mut tcp);
        });
        let error = fake.connect_with_token("user", &"t".repeat(2000), Options::default()).err();
        assert!(matches!(error, Some(Error::Protocol(_))), "{place}: {error:?}");
        fake.finish();
    }
}

#[test]
fn nothing_but_a_refusal_follows_the_334_and_the_client_answers_it_once() {
    for reply in ["334 again", "334", "235 2.7.0 Accepted", "250 fine", "199 wait"] {
        let result = sign_in("user", TOKEN, LISTED, move |tcp| {
            step(tcp, SIGN_IN, &format!("334 {TOKEN}"));
            step(tcp, "", reply);
        });
        assert!(matches!(result, Err(Error::Protocol(_))), "{reply}: {result:?}");
    }
}

#[test]
fn only_a_235_is_a_sign_in() {
    for reply in ["199 wait", "250 fine", "300 more", "354 go ahead"] {
        let result = sign_in("user", TOKEN, LISTED, move |tcp| step(tcp, SIGN_IN, reply));
        assert!(matches!(result, Err(Error::Protocol(_))), "{reply}: {result:?}");
    }
}

#[test]
fn a_connection_cut_during_the_sign_in_is_an_io_error() {
    for answers in 0..2 {
        let fake = Fake::raw(move |mut tcp| {
            say(&mut tcp, "220 ready");
            step(&mut tcp, EHLO, LISTED);
            assert_eq!(line(&mut tcp), SIGN_IN);
            if answers == 1 {
                say(&mut tcp, "334 bm8=");
                assert_eq!(line(&mut tcp), "");
            }
        });
        let error = fake.connect_with_token("user", TOKEN, Options::default()).err();
        assert_eq!(error, Some(Error::Io(io::ErrorKind::UnexpectedEof)), "{answers}");
        fake.finish();
    }
}

#[test]
fn a_server_that_does_not_list_xoauth2_never_gets_the_token() {
    for listed in [
        "250 mail.example.test",
        "250-mail.example.test\r\n250 AUTH LOGIN PLAIN",
        "250-mail.example.test\r\n250 AUTH XOAUTH XOAUTH2-PLUS",
        "250-mail.example.test\r\n250 XOAUTH2",
        "250-mail.example.test\r\n250 SIZE XOAUTH2",
        // The first line is the server's greeting, and no extension.
        "250-AUTH XOAUTH2\r\n250 SIZE 1000",
    ] {
        let error = sign_in("user", TOKEN, listed, |_| {}).unwrap_err();
        assert!(matches!(error, Error::Protocol(_)) && error.to_string().contains("does not list XOAUTH2"), "{listed}: {error}");
    }
}

#[test]
fn xoauth2_is_found_in_any_letter_case_and_place() {
    for listed in [
        "250-mail.example.test\r\n250 AUTH XOAUTH2",
        "250-mail.example.test\r\n250-auth xoauth2 login\r\n250 SIZE 1000",
        "250-mail.example.test\r\n250-AUTH XOAuth2\r\n250 AUTH PLAIN",
    ] {
        sign_in("user", TOKEN, listed, |tcp| step(tcp, SIGN_IN, "235 ok")).unwrap();
    }
}

#[test]
fn a_command_of_more_than_512_bytes_leaves_the_token_for_the_next_line() {
    // `user=user^Aauth=Bearer ` and `^A^A` are 24 bytes: 348 more make a command of 511 bytes with its CRLF, and 349
    // would make one of 515.
    sign_in("user", &"t".repeat(348), LISTED, |tcp| {
        let command = line(tcp);
        assert!(command.starts_with("AUTH XOAUTH2 dXNlcj11c2VyAWF1dGg9QmVhcmVyIHR0"), "{command}");
        assert_eq!(command.len() + 2, 511);
        say(tcp, "235 ok");
    })
    .unwrap();
    sign_in("user", &"t".repeat(349), LISTED, |tcp| {
        // Microsoft's page shows a `334` without the space.
        step(tcp, "AUTH XOAUTH2", "334");
        let response = line(tcp);
        assert!(response.starts_with("dXNlcj11c2VyAWF1dGg9QmVhcmVyIHR0"), "{response}");
        assert_eq!(response.len(), 500);
        say(tcp, "235 ok");
    })
    .unwrap();
}

#[test]
fn a_long_token_is_sent_after_a_334_only_and_can_be_refused_before_and_after() {
    let long = "t".repeat(2000);
    for reply in ["235 ok", "250 fine", "354 go ahead"] {
        let result = sign_in("user", &long, LISTED, move |tcp| step(tcp, "AUTH XOAUTH2", reply));
        assert!(matches!(result, Err(Error::Protocol(_))), "{reply}: {result:?}");
    }
    let before = sign_in("user", &long, LISTED, |tcp| step(tcp, "AUTH XOAUTH2", "504 not here"));
    assert_eq!(before, Err(Error::Server(504, REFUSED.to_string())));
    let after = sign_in("user", &long, LISTED, |tcp| {
        step(tcp, "AUTH XOAUTH2", "334 ");
        let response = line(tcp);
        say(tcp, &format!("334 {}", &response[..300]));
        step(tcp, "", &format!("535 {}", &response[..300]));
    });
    assert_eq!(after, Err(Error::Server(535, REFUSED.to_string())));
}

#[test]
fn what_cannot_be_sent_as_it_is_is_refused_before_connecting() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    listener.set_nonblocking(true).unwrap();
    let port = listener.local_addr().unwrap().port();
    let refused = |user: &str, token: &str, options: Options| {
        let error = Client::connect_with_token("127.0.0.1", port, user, token, options).err();
        assert!(matches!(error, Some(Error::BadRequest(_))), "{error:?}");
        assert!(!format!("{error:?}").contains(TOKEN), "{error:?}");
        assert_eq!(listener.accept().map(drop).map_err(|e| e.kind()), Err(io::ErrorKind::WouldBlock));
    };
    for bad in ["\r", "\n", "\0", "\x01"] {
        refused("user", &format!("{TOKEN}{bad}"), Options::default());
        refused(&format!("us{bad}er"), TOKEN, Options::default());
    }
    // Two ways to sign in at once.
    refused("user", TOKEN, Options { auth: Some(("user".to_string(), "pass".to_string())), ..Options::default() });
    for mode in MODES {
        // (these have a password, and leave to send it in clear text)
        refused("user", TOKEN, options(tls(mode, Pki::new().roots())));
    }
    // 9190 bytes and the 24 around them make a line of 12290 with its CRLF, and one byte less one of 12286.
    refused("user", &"t".repeat(9190), Options::default());
    sign_in("user", &"t".repeat(9189), LISTED, |tcp| {
        step(tcp, "AUTH XOAUTH2", "334 ");
        assert_eq!(line(tcp).len() + 2, 12286);
        say(tcp, "235 ok");
    })
    .unwrap();
}

#[test]
fn a_token_goes_over_the_network_inside_tls_only() {
    let response = xoauth2_response("user", TOKEN).unwrap();
    for mode in MODES {
        let pki = Pki::new();
        let roots = pki.roots();
        // (before TLS, this server lists no `AUTH`)
        let fake = Fake::secured(mode, pki, |p| {
            step(p, EHLO, LISTED);
            step(p, SIGN_IN, "235 signed in");
        });
        let inside = Options { tls: Some(tls(mode, roots)), ..Options::default() };
        begin_as_remote(&fake, inside, Some(&response)).unwrap();
        fake.finish();
    }
    // In plain text never, also with the opt-in for a password.
    for allowed in [false, true] {
        let fake = Fake::raw(|mut tcp| {
            say(&mut tcp, "220 mail.example.test ESMTP");
            step(&mut tcp, EHLO, LISTED);
            nothing_more(&mut tcp);
        });
        let plain = Options { allow_cleartext_auth: allowed, ..Options::default() };
        assert_eq!(begin_as_remote(&fake, plain, Some(&response)).err(), Some(Error::AuthNotAllowed), "{allowed}");
        fake.finish();
    }
}

#[test]
fn what_was_listed_before_starttls_does_not_count_for_the_token() {
    let pki = Pki::new();
    let roots = pki.roots();
    let before = "250-mail.example.test\r\n250-AUTH XOAUTH2\r\n250 STARTTLS";
    let fake = Fake::upgrading(before, GO, move |tcp| {
        let mut secure = Secure::new(tcp, &pki);
        secure.handshake().unwrap();
        step(&mut secure, EHLO, "250-mail.example.test\r\n250 AUTH PLAIN");
        assert_eq!(secure.read(&mut [0u8; 1]).unwrap(), 0);
    });
    let options = Options { auth: None, ..options(Tls::starttls(roots)) };
    let error = fake.connect_with_token("user", TOKEN, options).err();
    assert!(matches!(error, Some(Error::Protocol(_))), "{error:?}");
    fake.finish();
}
