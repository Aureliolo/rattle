// Copyright 2026 Open Rattle contributors
// SPDX-License-Identifier: Apache-2.0

//! A blocking MySQL client for the Rattle stack.

use std::fmt;
use std::io;
use std::time::Duration;

mod command;
mod login;
mod response;
mod wire;

#[cfg(test)]
mod tests;

/// How a connection is carried. There is no default: a caller names one of the two.
#[non_exhaustive]
pub enum Transport {
    /// TLS 1.3. The server's certificate must chain to one of these roots (DER) and match
    /// `Config::host`.
    Tls { roots: Vec<Vec<u8>> },
    /// No encryption: anyone on the path reads the queries and the results, and can change them.
    /// The password itself is still never sent. The `caching_sha2_password` answer to the server's
    /// challenge is, and who reads it can try guesses of the password against it.
    Unencrypted,
}

/// Connection settings. A failed TLS handshake never falls back to a plain connection.
#[non_exhaustive]
pub struct Config {
    pub host: String,
    pub port: u16,
    pub user: String,
    pub password: String,
    pub database: Option<String>,
    pub transport: Transport,
    pub timeout: Duration,
}

impl Config {
    /// Settings for a server on port 3306, with no database chosen and ten seconds for the login
    /// and for each later read or write. The fields can be set afterwards. There is no default
    /// transport: the caller names one.
    pub fn new(host: &str, user: &str, password: &str, transport: Transport) -> Self {
        Self {
            host: host.to_owned(),
            port: 3306,
            user: user.to_owned(),
            password: password.to_owned(),
            database: None,
            transport,
            timeout: Duration::from_secs(10),
        }
    }
}

/// A single blocking MySQL session. Commands on a connection run one at a time.
pub struct Connection {
    wire: wire::Wire<login::Stream>,
    status: u16,
    usable: bool,
}

impl Connection {
    /// Connect and sign in using the requested transport.
    pub fn connect(config: &Config) -> Result<Self, Error> {
        let (wire, status) = login::connect(config)?;
        Ok(Self { wire, status, usable: true })
    }
}

/// An input parameter or a value from a row.
#[derive(Clone, Debug, PartialEq)]
#[non_exhaustive]
pub enum Value {
    Null,
    Int(i64),
    UInt(u64),
    Float(f64),
    Text(String),
    Bytes(Vec<u8>),
}

/// A complete result set, or the counters from a statement with no rows.
#[derive(Debug, PartialEq)]
#[non_exhaustive]
pub struct QueryResult {
    /// Names in the same order as the values in each row.
    pub columns: Vec<String>,
    pub rows: Vec<Vec<Value>>,
    pub affected_rows: u64,
    pub last_insert_id: u64,
}

/// Why login or a command failed. Only a synchronized session can accept more commands.
#[derive(Debug, PartialEq, Eq)]
#[non_exhaustive]
pub enum Error {
    Io(io::ErrorKind),
    Tls(tls::stream::Error),
    /// A complete error reply. A failed statement leaves the protocol in sync.
    #[non_exhaustive]
    Server { code: u16, state: Option<String>, message: String },
    /// Invalid input. A parameter count mismatch is detected after PREPARE, before EXECUTE.
    Invalid(&'static str),
    Authentication(&'static str),
    Protocol(&'static str),
    TooLarge(&'static str),
    /// An earlier failure left the stream out of sync.
    Unusable,
}

impl From<io::Error> for Error {
    fn from(error: io::Error) -> Self {
        Error::Io(error.kind())
    }
}

impl fmt::Display for Error {
    fn fmt(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Io(kind) => write!(out, "MySQL I/O error: {kind:?}"),
            Error::Tls(error) => write!(out, "MySQL TLS error: {error:?}"),
            Error::Server { code, message, .. } => write!(out, "MySQL error {code}: {message}"),
            Error::Invalid(why) | Error::Authentication(why) | Error::Protocol(why) | Error::TooLarge(why) => {
                write!(out, "MySQL: {why}")
            }
            Error::Unusable => write!(out, "the MySQL connection can no longer be used"),
        }
    }
}
