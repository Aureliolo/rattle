# db-token

Makes the short-lived tokens that sign in to a database of AWS in place of a password: Aurora DSQL, and RDS or Aurora for PostgreSQL. It goes with [`postgres`](../postgres/README.md).

```rust
use db_token::{Credentials, Signer};
use postgres::{Config, Connection, Options};

// Keys of a role are temporary and have a third part: Credentials::new(..).with_session_token(&token)
let signer = Signer::new("us-east-1", Credentials::new(&key_id, &secret_key))?;
let config = Config::new("CLUSTER.dsql.us-east-1.on.aws", 5432, "admin").database("postgres").tls(roots);
let mut db = Connection::connect_with_token(&config, &Options::default(), signer.for_dsql(&config))?;
```

`for_rds` does the same for RDS. Both give a function that signs for the host, port and user of the `Config` and makes a new token each time it is asked, for `Connection::connect_with_token` or `Pool::with_token`. `dsql` and `rds` give one token for a time you name.

| | Aurora DSQL | RDS and Aurora PostgreSQL |
|---|---|---|
| The keys need | `dsql:DbConnectAdmin` for the user `admin`, `dsql:DbConnect` for any other | `rds-db:connect` |
| The user needs | nothing for `admin`; for another, a role linked to the IAM role | the role `rds_iam` |
| Host | the cluster's endpoint | the endpoint's own name, not another one that leads there |

[Sign-in tokens](../postgres/README.md#sign-in-tokens) says when `postgres` sends one.

## Read this first

This is plain Rust, **tested and not proved**, and it has had **no outside review**. The tokens in the tests are the ones that the tests of AWS's own SDK publish. **No database has been asked to take one yet**: that needs an account.

## What it keeps

| Property | How |
|---|---|
| A token only crosses the network inside TLS | `postgres` refuses a token for a `Config` without `tls`, before it connects |
| Keys and tokens are never printed | `Debug` of `Signer` leaves the secret key out, and no `Config` or `Pool` holds a token |
| Nothing odd is signed | A region, host, user or time that can't be right is refused with a reason |
| A token is of little use later | It can sign in for 15 minutes (`LIFETIME`). A connection that is signed in goes on |

Making a token sends nothing to AWS, so wrong keys or a missing permission only show when the database refuses the sign-in.

## What it doesn't do

- Find the keys. A server on AWS gets short-lived ones from its environment or the metadata service. `for_dsql` and `for_rds` keep the keys they were given, so with keys that change, pass `connect_with_token` a function that reads the newest ones and calls `dsql` or `rds` with `db_token::now()`.
- Tokens for other clouds. Google Cloud and Azure take an access token as it is: give it to `connect_with_token`.

```sh
stack/test.sh db-token
```
