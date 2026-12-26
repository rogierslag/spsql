# spsql

Forget to run `BEGIN;` in psql and your next update can be committed immediately. Both spsql clients refuse that update locally. Even a SELECT requires an explicit transaction.

## Try it

Use a disposable database first. Set `PGHOST`, `PGPORT`, `PGUSER` and `PGDATABASE` or pass a single connection URI. Keep credentials out of the URI and shell history. Go supports `.pgpass`. Rust reads `PGPASSWORD` and does not read `.pgpass`. For remote connections, configure certificate verification with `PGSSLMODE=verify-full` and the appropriate root certificate.

```sh
./bin/spsql-go postgresql://localhost/postgres
./bin/spsql-rust postgresql://localhost/postgres
```

Try the following lines one at a time.

```sql
SELECT 1;
BEGIN;
CREATE TEMP TABLE demo (id int);
INSERT INTO demo VALUES (42);
SELECT * FROM demo;
ROLLBACK;
SELECT 1;
```

Only the middle SELECT runs. The rollback removes the table. Both clients show the user, endpoint, database and transaction state.

| Prompt | What you can do |
| --- | --- |
| LOCKED | Enter BEGIN; |
| TX | Run one supported statement, ROLLBACK; or COMMIT; |
| FAILED | Enter ROLLBACK; |

Enter the displayed random code to confirm a commit. Any other answer leaves the transaction open. Use the up arrow for session history, `\r` to clear unfinished input and `\q` to disconnect. PostgreSQL discards uncommitted changes when the connection closes. If the connection fails during COMMIT, verify the outcome separately before retrying.

## What the clients enforce

Go uses pgx with PgConn.TxStatus and ExecParams. Rust uses postgres-client with tx_status and query_typed, rustls for TLS and rustyline for terminal input. Both use a single connection and the extended query protocol, even for SQL without parameters. PostgreSQL rejects multiple statements in one request. A rejected batch can put the transaction in FAILED. There is no automatic reconnect.

Each BEGIN sets local limits of 5 seconds for lock acquisition and 5 minutes idle in a transaction. The clients retain shorter server limits. Use `PGOPTIONS` for shorter values, for example `PGOPTIONS='-c lock_timeout=1s' ./bin/spsql-go`. These settings apply to the transaction and can be changed by SQL functions. The prompt shows the last server response. An idle disconnect may only become visible on the next query.

## Scope of this first version

- End a statement with a semicolon at the end of a line. Each such line completes the current input, including in pasted text. Avoid multiline literals with a semicolon at the end of an intermediate line. Leading comments and trailing inline comments are unsupported.
- The first whitespace-delimited word must be SELECT, INSERT, UPDATE, DELETE, WITH, VALUES, TABLE, SHOW, EXPLAIN, MERGE, TRUNCATE, CREATE, ALTER or DROP. Transaction commands are matched separately. No COPY, psql scripts or shell escapes.
- Results are buffered in memory. Limit large queries. SQL errors are interactive and do not determine the process exit code.
- This protects against forgetting BEGIN. It does not check WHERE clauses or replace database privileges. Sequence increments and external effects from functions can survive rollback.

- The Rust client displays common text, integer, floating-point and boolean values directly. Other binary types display the type and hex bytes. Cast a column to text for PostgreSQL formatting, e.g. `SELECT now()::text;`.
- In Rust a supplied URI sets the connection destination. `PGSSLMODE` and `PGSSLROOTCERT` override its TLS settings. With no URI, use `PGHOST`, `PGPORT`, `PGUSER` and `PGDATABASE`.

## Download a build

Open a successful [GitHub Actions run](https://github.com/rogierslag/spsql/actions/workflows/ci.yml) and download the artifact for your platform. Linux amd64, Linux arm64 and macOS arm64 each include a Go archive, a Rust archive and SHA256SUMS. Linux binaries are static. The macOS binaries use system libraries. Neither client requires libpq or libedit.

After extracting the Linux amd64 artifact, for example, run

```sh
shasum -a 256 -c SHA256SUMS
tar -xzf spsql-rust-linux-amd64.tar.gz
./spsql-rust --help
```

## Build and test

Run `make go` with Go 1.25 or newer, or `make rust` with stable Rust 1.98 or newer, Cargo and a C compiler for ring. Run `make` to build both in bin/.

Run `make test` as a regular user with Python 3, initdb, pg_ctl, createdb and psql on `PATH`. It starts a temporary PostgreSQL cluster on a private Unix socket, runs the same checks against both clients and shuts the cluster down. A separate psql connection checks which rows were committed.

GitHub Actions runs both clients against the latest patch release of every [supported PostgreSQL major version](https://www.postgresql.org/support/versioning/) on each platform. CI checks the running server version before testing. Run `bash tests/supported.sh` with `curl` and `jq` to see the current list.
