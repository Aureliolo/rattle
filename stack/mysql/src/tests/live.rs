// Copyright 2026 Open Rattle contributors
// SPDX-License-Identifier: Apache-2.0

//! Run only against a disposable loopback server. The fixture directory
//! contains the port and password (no trailing newlines), the server's
//! CA in ca.der and an unrelated CA in other.der. The rattle_test user
//! needs only CREATE TEMPORARY TABLES on the rattle_test database.

use crate::{Config, Connection, Error, Value};
use crate::Transport;
use std::fs;
use std::path::PathBuf;
use std::time::Duration;

#[test]
#[ignore = "requires an isolated MySQL 8 instance and RATTLE_MYSQL_TEST_DIR"]
fn real_mysql_over_verified_tls() {
    let dir = PathBuf::from(std::env::var("RATTLE_MYSQL_TEST_DIR").unwrap());
    let mut config = Config {
        host: "127.0.0.1".into(),
        port: fs::read_to_string(dir.join("port")).unwrap().parse().unwrap(),
        user: "rattle_test".into(),
        password: fs::read_to_string(dir.join("password")).unwrap(),
        database: Some("rattle_test".into()),
        transport: Transport::Tls { roots: vec![fs::read(dir.join("ca.der")).unwrap()] },
        timeout: Duration::from_secs(10),
    };
    let mut db = Connection::connect(&config).unwrap();
    let tls = db.query("SHOW SESSION STATUS LIKE 'Ssl_cipher'").unwrap();
    assert!(matches!(&tls.rows[0][1], Value::Text(cipher) if !cipher.is_empty()));

    db.query("CREATE TEMPORARY TABLE rattle_rows (
        id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
        n BIGINT, u BIGINT UNSIGNED, f DOUBLE, s VARCHAR(80), b VARBINARY(80), z INT
    ) ENGINE=InnoDB").unwrap();
    let values = vec![
        Value::Int(-17), Value::UInt(u64::MAX), Value::Float(1.25),
        Value::Text("雪'?\0".into()), Value::Bytes(vec![0, 255, 42]), Value::Null,
    ];
    let insert = "INSERT INTO rattle_rows (n,u,f,s,b,z) VALUES (?,?,?,?,?,?)";
    db.begin().unwrap();
    let result = db.execute(insert, &values).unwrap();
    assert_eq!(result.affected_rows, 1);
    assert_eq!(result.last_insert_id, 1);
    db.commit().unwrap();
    assert!(!db.in_transaction());

    db.begin().unwrap();
    db.execute(insert, &values).unwrap();
    db.rollback().unwrap();
    assert!(!db.in_transaction());
    assert!(matches!(db.query("SELECT missing"), Err(Error::Server { code: 1054, .. })));
    let text = db.query("SELECT n,u,f,s,b,z FROM rattle_rows").unwrap();
    assert_eq!(text.rows, vec![values]);
    let binary = db.execute("SELECT n,u,f,s,b,z FROM rattle_rows WHERE id = ?", &[Value::UInt(1)]).unwrap();
    assert_eq!(binary.rows, text.rows);
    // The failed statement can start a transaction without returning status.
    db.query("SET autocommit=0").unwrap();
    assert!(matches!(db.query("INSERT INTO rattle_rows(id) VALUES(1)"), Err(Error::Server { code: 1062, .. })));
    db.rollback().unwrap();
    db.query("SET autocommit=1").unwrap();
    db.query("DROP TEMPORARY TABLE rattle_rows").unwrap();
    db.close().unwrap();

    config.transport = Transport::Tls { roots: vec![fs::read(dir.join("other.der")).unwrap()] };
    match Connection::connect(&config) {
        Err(Error::Tls(tls::stream::Error::Failed(failure))) => {
            assert_eq!(failure.alert.description, tls::AlertDescription::UnknownCa);
            assert!(!failure.from_peer);
        }
        _ => panic!("expected the client to reject the untrusted server certificate"),
    }
}

fn settings(user: &str, transport: Transport) -> Config {
    let dir = PathBuf::from(std::env::var("RATTLE_MYSQL_TEST_DIR").unwrap());
    let mut config = Config::new("127.0.0.1", user, &fs::read_to_string(dir.join("password")).unwrap(), transport);
    config.port = fs::read_to_string(dir.join("port")).unwrap().parse().unwrap();
    config.database = Some("rattle_test".into());
    config
}

fn verified() -> Transport {
    let dir = PathBuf::from(std::env::var("RATTLE_MYSQL_TEST_DIR").unwrap());
    Transport::Tls { roots: vec![fs::read(dir.join("ca.der")).unwrap()] }
}

/// Needs a second account, `rattle_plain`, with the same password, that has not signed in since
/// the server started.
#[test]
#[ignore = "requires an isolated MySQL 8 instance and RATTLE_MYSQL_TEST_DIR"]
fn real_mysql_without_tls() {
    // The server has no cached login yet and asks for the password itself, which is not sent.
    let plain = settings("rattle_plain", Transport::Unencrypted);
    assert!(matches!(Connection::connect(&plain), Err(Error::Authentication(_))));
    Connection::connect(&settings("rattle_plain", verified())).unwrap().close().unwrap();

    let mut db = Connection::connect(&plain).unwrap();
    let cipher = db.query("SHOW SESSION STATUS LIKE 'Ssl_cipher'").unwrap();
    assert_eq!(cipher.rows[0][1], Value::Text(String::new()));
    let sum = db.execute("SELECT CAST(? + 1 AS SIGNED)", &[Value::Int(41)]).unwrap();
    assert_eq!(sum.rows, vec![vec![Value::Int(42)]]);
    db.close().unwrap();
}

#[test]
#[ignore = "requires an isolated MySQL 8 instance and RATTLE_MYSQL_TEST_DIR"]
fn real_mysql_dates_and_times_read_the_same_in_both_protocols() {
    let mut db = Connection::connect(&settings("rattle_test", verified())).unwrap();
    // Without the default mode, a date of zeroes can be stored.
    db.query("SET sql_mode = '', time_zone = '+00:00'").unwrap();
    db.query("CREATE TEMPORARY TABLE rattle_times (
        id INT PRIMARY KEY, d DATE, dt DATETIME, dt6 DATETIME(6), ts TIMESTAMP(3) NULL, t TIME, t6 TIME(6)
    )").unwrap();
    let rows = [
        ["2027-01-02", "2027-01-02 13:05:09", "2027-01-02 13:05:09.000001", "2027-01-02 13:05:09.250", "13:05:09", "-838:59:58.999999"],
        ["1000-01-01", "9999-12-31 23:59:59", "2027-01-02 00:00:00.000000", "1970-01-02 00:00:00.000", "-838:59:59", "00:00:00.000000"],
        ["0000-00-00", "0000-00-00 00:00:00", "0000-00-00 00:00:00.000000", "0000-00-00 00:00:00.000", "00:00:00", "838:59:59.000000"],
    ];
    for (id, row) in rows.iter().enumerate() {
        let mut values = vec![Value::Int(id as i64)];
        values.extend(row.iter().map(|text| Value::Text((*text).to_owned())));
        db.execute("INSERT INTO rattle_times VALUES (?,?,?,?,?,?,?)", &values).unwrap();
    }
    let expected: Vec<Vec<Value>> = rows.iter()
        .map(|row| row.iter().map(|text| Value::Text((*text).to_owned())).collect())
        .collect();
    let select = "SELECT d, dt, dt6, ts, t, t6 FROM rattle_times ORDER BY id";
    assert_eq!(db.query(select).unwrap().rows, expected);
    assert_eq!(db.execute(select, &[]).unwrap().rows, expected);
    let now = db.query("SELECT NOW()").unwrap();
    assert!(matches!(&now.rows[0][0], Value::Text(text) if text.len() == 19));
    db.close().unwrap();
}
