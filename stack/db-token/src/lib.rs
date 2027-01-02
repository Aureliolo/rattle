// Copyright 2026 Open Rattle contributors
// SPDX-License-Identifier: Apache-2.0

//! `db_token`: the short-lived tokens that sign in to a database of AWS in place of a password.
//!
//! Owns: `Signer`, which makes the token of Aurora DSQL and of RDS for PostgreSQL from AWS keys, and gives
//! `postgres::Connection::connect_with_token` or `Pool::with_token` the function that makes a new one each time.
//!
//! A token is a presigned request (`object_store::sigv4`) without its `https://`: the host, `/?` and the query that
//! holds the user, the time and the signature. It is made on this machine, with nothing sent to AWS. What it keeps, each
//! with a test:
//! - the tokens are those of the published examples;
//! - the token is for the host, the port and the user of the `Config` it is made for;
//! - a host, a region, a user or a time that can't be right is refused, not signed;
//! - no key and no token in `Debug`.
//!
//! Finding the keys is the caller's part.

#[cfg(test)]
mod tests;

pub use object_store::sigv4::{Credentials, Date};

use datetime::zone::Offset;
use datetime::DateTime;
use object_store::encode::{encode_query, Param};
use object_store::sigv4::{self, EMPTY_PAYLOAD};
use postgres::Config;
use std::panic::{RefUnwindSafe, UnwindSafe};
use std::time::{SystemTime, UNIX_EPOCH};

/// How long a token can be used to sign in, in seconds: 15 minutes, all that RDS takes. A connection that is signed in
/// goes on after that.
pub const LIFETIME: u32 = 900;

/// The user of Aurora DSQL that needs the permission `dsql:DbConnectAdmin`. All others need `dsql:DbConnect`.
const ADMIN: &str = "admin";

/// The AWS keys and the region that tokens are made with.
#[derive(Clone, Debug)]
pub struct Signer {
    region: String,
    credentials: Credentials,
}

impl Signer {
    /// `region` is the database's, such as `"us-east-1"`.
    pub fn new(region: &str, credentials: Credentials) -> Result<Signer, &'static str> {
        if region.is_empty() || region.len() > 32 || !region.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-') {
            return Err("a region is lowercase letters, digits and hyphens");
        }
        Ok(Signer { region: region.to_string(), credentials })
    }

    /// A function that makes a new Aurora DSQL token for `config`'s host and user each time it is asked, for
    /// `Connection::connect_with_token` or `Pool::with_token`.
    pub fn for_dsql(
        self,
        config: &Config,
    ) -> impl Fn() -> Result<String, &'static str> + Send + Sync + UnwindSafe + RefUnwindSafe + 'static {
        let (host, user) = (config.host.clone(), config.user.clone());
        move || self.dsql(&host, &user, &now()?)
    }

    /// A function that makes a new RDS token for `config`'s host, port and user each time it is asked, for
    /// `Connection::connect_with_token` or `Pool::with_token`.
    pub fn for_rds(
        self,
        config: &Config,
    ) -> impl Fn() -> Result<String, &'static str> + Send + Sync + UnwindSafe + RefUnwindSafe + 'static {
        let (host, port, user) = (config.host.clone(), config.port, config.user.clone());
        move || self.rds(&host, port, &user, &now()?)
    }

    /// The token for one user of an Aurora DSQL cluster.
    pub fn dsql(&self, host: &str, user: &str, date: &Date) -> Result<String, &'static str> {
        check(host, user, date)?;
        let action = if user == ADMIN { "DbConnectAdmin" } else { "DbConnect" };
        Ok(self.token("dsql", host, vec![("Action".into(), action.into())], date))
    }

    /// The token for one user of an RDS or Aurora PostgreSQL database. `host` is the name AWS gave it, not another name
    /// that leads there: the token would be refused.
    pub fn rds(&self, host: &str, port: u16, user: &str, date: &Date) -> Result<String, &'static str> {
        check(host, user, date)?;
        let query = vec![("Action".into(), "connect".into()), ("DBUser".into(), user.into())];
        Ok(self.token("rds-db", &format!("{host}:{port}"), query, date))
    }

    fn token(&self, service: &str, authority: &str, query: Vec<(String, String)>, date: &Date) -> String {
        let signed = sigv4::presign_payload(
            &self.credentials,
            "GET",
            "/",
            &query,
            date,
            &self.region,
            service,
            authority,
            LIFETIME,
            EMPTY_PAYLOAD,
        );
        // `signed` has every `X-Amz-` parameter, the session token of the keys among them.
        let mut all: Vec<Param> =
            query.into_iter().map(|(key, value)| Param { key, value }).collect();
        all.extend(signed);
        format!("{authority}/?{}", encode_query(&all))
    }
}

/// The host and the time are signed as they are, so what can't be right is refused here with a reason. The server would
/// only say that the sign-in failed.
fn check(host: &str, user: &str, date: &Date) -> Result<(), &'static str> {
    let label = |l: &str| !l.is_empty() && l.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-');
    if host.len() > 253 || !host.contains('.') || !host.split('.').all(label) {
        return Err("the host is not the full name of a database, in lowercase");
    }
    if user.is_empty() || user.chars().any(char::is_control) {
        return Err("the user is empty or has a control character");
    }
    if !date.is_valid() {
        return Err("there is no such date or time");
    }
    Ok(())
}

/// The time of the system's clock, in UTC. AWS refuses a token whose time is more than a few minutes off.
pub fn now() -> Result<Date, &'static str> {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).map_err(|_| "the clock is before 1970")?;
    let now = DateTime::from_unix(now.as_secs() as i64, 0, Offset::UTC).ok_or("the clock is out of range")?;
    let (hour, minute, second) = now.time();
    Ok(Date { year: now.date().year(), month: now.date().month(), day: now.date().day(), hour, minute, second })
}
