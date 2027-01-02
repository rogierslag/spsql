# Working on spsql

Go and Rust implement the same interactive PostgreSQL client. Keep user-visible behavior in sync. Document intentional differences in README.MD.

## Transaction rules

- Read the transaction state from the server after each request. End the session if the connection state is uncertain. Never reconnect and replay a query.
- Allow only BEGIN while idle and only ROLLBACK after a transaction error. Preserve the random commit challenge. Check alternative transaction commands such as END and COMMIT AND CHAIN.
- Send one statement per extended-protocol request, including statements without parameters. Keep the statement allowlist in both clients. Never split SQL on semicolons.
- Keep history in memory. Keep passwords out of prompts, logs and fixtures.

## Verification

Run the following checks from the repository root.

```sh
(cd go && gofmt -l . && go vet ./... && go test ./...)
(cd rust && cargo fmt --check && cargo clippy --locked --all-targets -- -D warnings && cargo test --locked)
make test
```

### PostgreSQL versions

- Run `make test` for both clients on the latest patch releases of the oldest and newest supported PostgreSQL majors. It uses `tests/supported.sh`, the same release list CI uses to test every supported major.
- Check the `Testing PostgreSQL` lines in the output and report the exact versions tested. If either version is missing or fails, report which one and why.
- Use `make test-local` for additional checks with the PostgreSQL tools on `PATH`. A single local run does not cover both required versions.

Add shared regression cases to tests/check.py when behavior changes. Use the temporary cluster created by tests/test.sh. Never point tests at a shared database. Keep both dependency lock files current. Keep the Rust client free of libpq and libedit, and verify Linux artifacts remain static.
