// Copyright 2026 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0
//! Minimal `server` target for `h2spec`.
//!
//! Usage: `h2spec_server [ADDRESS] [--h2-only]`
//!
//! Serves `GET /` with `"hello"` (5 bytes, enough for `h2spec` test `6.9.2 #2`
//! to shrink `SETTINGS_INITIAL_WINDOW_SIZE` below zero mid-response) and
//! `POST /` echoing the request body. With `--h2-only`, uses a transport that
//! returns `true` from `Transport::speaks_http2` so no HTTP/1.1 sniffing runs.

use http::response::Response;
use http::router::Router;
use server::{serve, Call, Handler, Plain, PlainStream, Server, Transport};
use std::io::{self, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::Arc;
use std::time::Instant;

struct H2Only;

impl Transport for H2Only {
    type Stream = PlainStream;
    const RAW: bool = false;

    fn accept(&self, socket: &Arc<TcpStream>, deadline: Instant) -> io::Result<PlainStream> {
        Plain.accept(socket, deadline)
    }

    fn is_secure(&self) -> bool {
        false
    }

    fn speaks_http2(&self, _stream: &PlainStream) -> bool {
        true
    }
}

fn main() -> io::Result<()> {
    let mut address = String::from("127.0.0.1:8080");
    let mut h2_only = false;
    for arg in std::env::args().skip(1) {
        if arg == "--h2-only" {
            h2_only = true;
        } else if !arg.starts_with('-') {
            address = arg;
        } else {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, format!("unknown argument: {arg}")));
        }
    }

    let router = Router::new()
        .route("GET", "/", Box::new(|_call: &Call| Response::text(200, "hello")) as Handler)
        .route("POST", "/", Box::new(|call: &Call| {
            let mut r = Response::new(200)
                .header("Content-Type", "application/octet-stream")
                .unwrap_or_else(|_| Response::new(500));
            r.body = call.body.to_vec();
            r
        }) as Handler);

    let listener = TcpListener::bind(&address)?;
    let bound = listener.local_addr()?;
    println!("READY {bound}");
    let _ = io::stdout().flush();

    if h2_only {
        Server::with_transport(listener, H2Only)?.serve(router)
    } else {
        serve(listener, router)
    }
}
