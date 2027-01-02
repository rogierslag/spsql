# spsql

Forget to run `BEGIN;` in psql and your next update can be committed immediately. Both spsql clients refuse that update locally. Even a SELECT needs a transaction. For monitoring, `\watch` starts a read-only transaction for each sample.

## Try it

Use a disposable database first. Use `-h` for the host, `-p` for the port, `-U` for the user and `-d` for the database. You can also pass the database and user as positional arguments. Both clients default to the operating system account, a database with the same name as the selected user and port 5432.

Keep credentials out of the URI and shell history. Both clients can use your existing [password file](#password-files). For remote connections, configure certificate verification with `PGSSLMODE=verify-full` and the appropriate root certificate.

```sh
./bin/spsql-go -h localhost -p 5432 -U operator -d postgres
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
| LOCKED | Enter `BEGIN;`, run a [monitoring shortcut](#inspect-database-activity), monitor a query with `\watch` or switch databases with `\connect`. |
| TX | Run one supported statement, ROLLBACK; or COMMIT; |
| FAILED | Enter ROLLBACK; |

Set `SPSQL_ENV=PRODUCTION` in the operator environment to label the prompt and commit review. The default is `UNLABELLED`. The label comes from the operator. Always check the displayed user, endpoint and database before committing.

Before asking for confirmation, both clients print the last 20 successful PostgreSQL command tags to stderr. For example, `UPDATE 3` means the statement updated three rows. The review counts omitted statements and includes work later undone by savepoints. It shows execution history without copying SQL literals. It cannot tell you the net effect of triggers or functions.

Use the following commands on their own line at the prompt or on stdin. The `-c` option still takes SQL only.

| Command | What it does |
| --- | --- |
| `\?` | Show supported commands. |
| `\h`, `\help` | Show a local syntax summary for accepted SQL statements. Use a prefix such as `\h create table` or `*` for all topics. The summary is independent of the server version. |
| `\copyright` | Show the PostgreSQL license. |
| `\echo`, `\qecho`, `\warn` | Print literal text to stdout, the current result destination or stderr, respectively. Use `-n` to omit the newline. No variable or shell expansion. |
| `\a`, `\t [on\|off]`, `\f text`, `\C text` | Toggle unaligned output, toggle tuples only, set the field separator or set a title. Use `\C` to clear it. |
| `\pset` | List settings. Set `format` (aligned or unaligned), `fieldsep`, `title`, `null`, `tuples_only`, `expanded` or `footer`. Boolean settings accept on/off or toggle. Aligned uses the usual streaming tab format. Footer controls unaligned row counts. Other formats and options are refused. |
| `\password [role]` | Change a role password at the terminal inside a transaction. |
| `\encoding [UTF8]` | Show the current client encoding. Both SQL scanners require UTF8. Specifying UTF8 leaves it unchanged. The client refuses other encodings locally. |
| `\s` | Show the last 100 interactive history entries, including those from before a database switch. Connection commands, continuation lines, prompt answers and commit codes stay out of history. Unfinished SQL stays in the buffer. |
| `\conninfo` | Print the environment, user, endpoint and database from the prompt. |
| `\p`, `\print` | Show unfinished SQL with control characters escaped. |
| `\r`, `\reset` | Discard unfinished SQL. |
| `\x`, `\timing` | Toggle expanded rows or query duration. Append `on` or `off` to set either explicitly. |
| `\errverbose` | Show the last server error with SQLSTATE and available detail, hint, context and routine. |
| `\q`, `\quit` | Disconnect. |

These commands work in every transaction state. Unknown commands and unsupported arguments such as `\x auto` fail without sending SQL.

### Complete SQL with Tab

Press Tab at the SQL prompt to insert a match. If several names match, both clients extend the common prefix and show the alternatives. Tab never submits the query. SQL keywords and backslash commands are local. In `LOCKED`, the only suggested SQL statement is `BEGIN`. In `FAILED`, it is `ROLLBACK`.

In `TX`, both clients use the PostgreSQL 19 grammar to suggest keywords at the cursor. For example, Tab after `ORDER BY id NULLS` offers `FIRST` and `LAST`. The grammar stays the same on older servers, so a suggestion can require a newer PostgreSQL version. The usual [spsql restrictions](#which-psql-commands-does-spsql-refuse) still apply.

Try these examples with a table called `public.orders` and an enum column called `status` with a value of `pending`.

| Type this, then press Tab | What spsql completes |
| --- | --- |
| `SELECT * FROM public.ord` | `public.orders` |
| `SELECT * FROM public.orders AS o WHERE o.sta` | `o.status` |
| `SELECT * FROM orders ORDER BY sta` | `status` |
| `SELECT row_number() OVER (PART` | `PARTITION` |
| `WITH recent AS (SELECT id FROM orders) SELECT * FROM rec` | `recent` |
| `DELETE FROM orders RET` | `RETURNING` |
| `MERGE INTO ord` | `orders` |
| `CREATE INDEX orders_idx ON orders (sta` | `status` |
| `ALTER TABLE orders ALTER COLUMN sta` | `status` |
| `GRANT SELECT ON TABLE ord` | `orders` |
| `SHOW search_pa` | `search_path` |
| `INSERT INTO orders (id, sta` | `status`, skipping columns already listed |
| `INSERT INTO orders (id, status) VALUES (42, 'pen` | `'pending'`, including the closing quote |
| `UPDATE orders SET status = pen` | `'pending'`, including both quotes |

Unlike psql 18, spsql also suggests columns after each comma in an `INSERT` column list. It uses that list to match values to columns in each row. Enum completion also works in simple assignments, comparisons and `IN` lists. Other strings, dollar-quoted bodies and comments stay untouched.

Use the search path or specify a schema. Start a mixed-case name with `"`. Qualify columns when joining tables. In `JOIN … USING` with two tables, Tab suggests columns present in both. For simple CTEs and derived tables, spsql recognizes projected names, aliases and `SELECT *` from a single table. It cannot infer every output name or type in a nested query.

Depending on the clause, Tab can also suggest functions, procedures, types, indexes, constraints, triggers, roles, schemas, databases, settings, prepared statements and cursors. If the SQL before the cursor is incomplete in an unexpected place, completion may have no suggestions.

Each lookup reads the PostgreSQL catalogs on the current connection. It never samples table data or reuses results after a role or database change. Both clients skip names with control characters and omit catalog results when there are more than 100 matches. Enum labels are filtered locally, so the limit applies to the whole enum. If a lookup fails, the query stays in the editor. In `FAILED`, press Ctrl-C to clear it and enter `ROLLBACK;`.

### Which psql commands does spsql refuse?

The commit code gives you a chance to review database changes. By the time you see it, a shell command could already have overwritten a file. Rolling back won't restore it.

| Refused in both clients | Why and what to use instead |
| --- | --- |
| `\;` | spsql checks the transaction state after each statement. A semicolon can also occur in a string, comment or function body. Finish each statement separately with `;` or `\g`. |
| `\gexec` | A result cell could supply the next statement. Review the result and enter the next query yourself. An empty buffer never repeats the previous query. |
| `\!`, backticks in command arguments, pipes to programs and COPY with `PROGRAM` | These can run local or server programs. Use `\o` or `\copy` with a local file and run any processing separately. |
| `\getenv`, `\setenv`, `\cd` | Environment variables can expose credentials or affect later connections. A directory change can redirect a later import or export. Configure the environment before starting spsql and use explicit paths. |
| `\startpipeline`, `\sendpipeline`, `\syncpipeline`, `\endpipeline`, `\flushrequest`, `\flush`, `\getresults` | A later request could already be on its way when the first one fails. Use separate statements in a script. Both clients wait for PostgreSQL to report the transaction state before sending the next one. |
| Raw `:name` in SQL and settings such as `AUTOCOMMIT` and `ON_ERROR_ROLLBACK` | Use `:'name'` for a value or `:"name"` for an identifier. Variables cannot change the transaction checks or skip commit confirmation. |
| `\s file` and `HISTFILE` | Earlier queries can contain sensitive values. History stays in memory. Review the current buffer with `\p` and save just that query with `\w file`. |

### Monitor a query

At the `LOCKED` prompt, end the query with `\watch` in place of the semicolon. This example checks index builds every two seconds and stops when the query returns no rows.

```sql
SELECT pid, phase, blocks_done, blocks_total
FROM pg_catalog.pg_stat_progress_create_index
WHERE datname = current_database()
\watch 2 min_rows=1
```

Use `\watch i=0.5 c=10` to take ten samples with a half-second wait between them. The first runs immediately. The interval defaults to two seconds and accepts 0.001 through 86400 seconds. Use `interval` or `i`, `count` or `c`, and `min_rows` or `m`. Counts and row thresholds must be positive integers. The threshold applies to the number of rows returned. A `SELECT count(*)` without grouping still returns one row when the count is zero.

Each sample runs on the same connection in a fresh `BEGIN READ ONLY` transaction with the usual timeouts. spsql rolls it back before waiting. Press Ctrl+C to stop. A query error also stops the watch. If spsql cannot confirm the transaction state, it disconnects. It never reconnects or repeats a previous query from an empty buffer.

Use a single `SELECT`, `TABLE`, `VALUES` or read-only `WITH` query. The clients conservatively reject unquoted `INTO`, `INSERT`, `UPDATE`, `DELETE` and `MERGE` tokens in SELECT and WITH queries. Check any functions you call before repeating them. PostgreSQL allows some side effects even in a read-only transaction. For example, a session advisory lock survives rollback.

### Inspect database activity

Run a shortcut on its own for one sample. To see which sessions are blocked and wait for the last blocker to clear, use the second line.

```text
\locks
\locks \watch 1 m=1
```

| Command | What it shows |
| --- | --- |
| `\activity` | Other active queries, their duration, wait events and the first 200 characters of SQL. |
| `\locks` | One row per blocked session and blocking PID, including the blocker’s state. The duration is the age of the blocked query. |
| `\progress` | Vacuum, analyze, index builds, cluster, COPY and base backup progress. Counters describe the current operation or phase. A total can be unknown. |
| `\transactions` | Other open transactions, oldest first, with the time spent in the current state. |
| `\replication` | WAL senders, sync state, bytes sent but not yet replayed, and write, flush and replay lag. |
| `\connections` | Client connections grouped by database, role and application, including this connection. |
| `\sizes` | The 20 largest user tables and indexes in this database, ranked separately as objects. |
| `\vacuum` | Estimated live and dead rows per user table in this database and the last manual and automatic vacuum and analyze times. |

At `LOCKED`, each shortcut uses a fresh read-only transaction. Append `\watch` on the same line to repeat it, for example `\progress \watch i=2 c=30`. Inside an existing transaction, a single sample uses that transaction and may show cached statistics. The shortcuts leave unfinished SQL alone. After a transaction error, roll back first.

PostgreSQL limits what you can see about other sessions. Check the SQL in `\activity` before sharing output. It can contain sensitive values. For work in other databases, `\progress` shows relation OIDs because names can only be resolved locally.

### Reuse a value in several queries

Look up the customer once and use the ID in the next query.

```sql
BEGIN;
SELECT 42 AS customer_id
\gset
SELECT :'customer_id'::integer;
ROLLBACK;
```

Use `\gset [prefix]` in place of the semicolon. It runs the current query once in an active transaction and stores the result without printing it. With `\gset order_`, the example sets `order_customer_id`. A NULL removes the variable. An empty string stays empty.

Use `\gset` with a nonempty query buffer. It refuses transaction control and pending bindings. The query must return exactly one row. If any variable name is invalid, reserved or duplicated, all variables keep their previous values. The query itself may already have changed rows. Use `ROLLBACK;` to undo those changes.

- Use `\set customer_id 42` to supply the value yourself and `\unset customer_id` to remove it. Omitting the value sets an empty string. Quote a single argument with spaces as in `\set surname 'O''Brien Smith'`.
- At the terminal, `\prompt 'Customer ID? ' customer_id` reads one answer. Omit the message to use the variable name. Input is visible. Keep secrets out of variables as expanded SQL can appear in the query buffer and server logs.
- Pass `-v customer_id=42` or `--set=customer_id=42` before starting a session. Repeat the option to set more variables. A name without `=` removes the variable. These options also work with `-c`.

Names are case sensitive and contain ASCII letters, digits and underscores. Both clients reserve [client settings](go/reserved.txt), including `AUTOCOMMIT` and `ON_ERROR_STOP`, regardless of case.

Use `:'name'` for a SQL literal and `:"name"` for one identifier. Unlike psql, spsql refuses raw `:name` and undefined variables. For an array slice, put a space after the colon as in `items[1: 2]` to keep `:2` from looking like a raw variable. Expansion happens as you enter SQL, outside quotes and comments. Values never expand into commands or further references. With piped or redirected input, a variable error, a failed `\gset` or any `\prompt` stops the script immediately so later queries cannot reuse an old value.

### Run part of a maintenance script

Suppose you start spsql in the project directory and run `\i maintenance/check.sql`. The following lines in `check.sql` load `maintenance/details.sql` only when the query returns true.

```sql
BEGIN;
SELECT EXISTS (SELECT 1 FROM orders WHERE shipped_at IS NULL) AS pending_orders
\gset
\if :pending_orders
  \ir details.sql
\else
  \echo All orders have shipped.
\endif
ROLLBACK;
```

- `\i` and `\include` resolve paths from the working directory. `\ir` and `\include_relative` start from the directory of the file that contains the command. At the prompt or on stdin they use the working directory. Use single quotes around paths with spaces. The same local filename rules apply as for `\copy`. Includes can nest up to 32 files. Reusing a file after it finishes is fine. Including a file already on the stack fails.
- Use `\if`, zero or more `\elif` branches, an optional `\else` and `\endif`. Blocks can nest. Supply one Boolean or a variable such as `:pending_orders`. Both clients accept `true`, `false`, `yes`, `no`, `on`, `off`, their unambiguous prefixes, `1` and `0`, ignoring case. Skipped branches execute no commands and expand no variables. A missing or invalid condition stops the session when evaluated.
- `\restrict Ab12` disables all backslash commands, including inline commands such as `\g`. Only `\unrestrict Ab12` restores them. Choose a case-sensitive key of ASCII letters and digits. SQL still goes through the transaction checks.

Put each script command on its own line with an empty query buffer. Finish each statement, binding, conditional and restricted section in the same file. Included files share the connection, transaction and variables. Unlike psql, spsql stops the whole session on the first failure in an included file. It refuses database switches, prompts, quit commands and commits from these files. At the terminal you can review the changes and commit after the file finishes.

Both clients refuse `COMMIT` in includes and after a script uses an include, conditional or restriction command. You can still review the transaction and use a separate `-c COMMIT` after the file finishes.

### Execute or describe a query

Use `\g` in place of a semicolon to run the current query. Use `\gx` to expand just that result. Both accept the same SQL as the semicolon form, including the confirmation step for `COMMIT`. You can put the command at the end of the SQL or on the next line.

```sql
BEGIN;
SELECT 42 AS answer \g
SELECT current_user, current_database()
\gx
CREATE TEMP TABLE demo (id int);
INSERT INTO demo (id) VALUES (42) RETURNING id \gdesc
ROLLBACK;
```

In an active transaction, `\gdesc` asks PostgreSQL for the column names and types without executing the statement. In this example it shows the type of `id` and inserts no rows. A server error still requires `ROLLBACK`. Both clients refuse to describe `BEGIN`, `COMMIT` and a full `ROLLBACK`.

All three commands consume the current buffer. An empty buffer is an error and never repeats a previous query. Output goes to stdout unless redirected with `\o`. Both clients refuse arguments, including formatting options, file names and pipes.

### Compare monthly sales by country

Use `\crosstabview` in place of the semicolon. The first column identifies the row, the second supplies the column heading and the third supplies the value.

```sql
BEGIN;
SELECT * FROM (VALUES ('NL', 'Jan', 12), ('BE', 'Jan', 4), ('NL', 'Feb', 9))
  AS sales(country, month, total)
\crosstabview
ROLLBACK;
```

| country | Jan | Feb |
| --- | ---: | ---: |
| NL | 12 | 9 |
| BE | 4 | |

Rows and columns appear in the order they first occur. Missing cells stay blank. A SQL NULL uses the current NULL setting. If two rows supply the same cell, spsql refuses the result. Use `GROUP BY` and `sum()` in the query if you want totals.

Unlike psql, spsql accepts no arguments and requires exactly three result columns. It uses the same buffer and transaction checks as `\g` and turns off expanded display for this result only. The query has already run when spsql checks the result. Use `ROLLBACK;` to undo any changes.

A sparse result can still produce a large table. Both clients limit the pivot to 100 data columns, 100,000 cells including gaps and 8 MiB of input values. If a limit is exceeded, the client finishes reading the response and checks the transaction state. Ordinary queries still stream.

### Save SQL, results or rows

You can save the SQL you are working on, the result as you see it or the rows as CSV. In this example, `query.sql` contains the two lines of SQL. Running `\g` writes the formatted result to `result.txt`. PostgreSQL handles CSV quoting, including the newline in the second column.

```sql
BEGIN;
CREATE TEMP TABLE notes (id int, note text);
INSERT INTO notes VALUES (1, 'first' || chr(10) || 'second');
SELECT id, note
FROM notes
\w query.sql
\o result.txt
\g
\o
\copy notes TO 'notes.csv' WITH (FORMAT CSV, HEADER)
\copy (SELECT id FROM notes ORDER BY id) TO STDOUT CSV
TRUNCATE notes;
\copy notes (id, note) FROM 'notes.csv' CSV HEADER
ROLLBACK;
```

- `\w file` or `\write file` saves the current SQL buffer. It leaves the query in place and refuses an empty buffer.
- `\o file` or `\out file` redirects subsequent results, including headers, footers, command tags and `\qecho`. Use either command without a filename to restore stdout. Errors, warnings, the commit review and the confirmation code go to stderr.
- `\copy` requires an active transaction. Export a table or a parenthesized query with `TO file` or `TO STDOUT`. Import into a table with `FROM file`. Transfers stream independently of `\o` and display settings. `TO STDOUT` writes the raw data, including any terminal control characters.
- Use a simple unquoted table name, optionally preceded by a schema and followed by a column list. Queries start with `SELECT`, `WITH`, `TABLE` or `VALUES`. Keep the command on one ASCII line. The query cannot contain comments, semicolons, backslashes or dollar signs. The default is PostgreSQL text format. For CSV, append `CSV`, `CSV HEADER`, `WITH (FORMAT CSV)` or `WITH (FORMAT CSV, HEADER)`.

Unlike `psql`, both clients require a new file for every output and an existing regular file for imports. Use a local path with ASCII letters, digits, dots, slashes, underscores, plus signs or hyphens. Single-quote paths containing spaces. Pipes, shell expansion, `PROGRAM`, server files and inline input are disabled.

Rolling back undoes the import. All local files remain, including partial exports. If you interrupt a transfer or a file operation fails during COPY, the client aborts the import or drains the remaining export before reading the server's transaction state. This can take until the query finishes. An incomplete export is reported on stderr. If PostgreSQL reports a transaction error, use `ROLLBACK;`. If the state is unknown, the client disconnects.

### Bind query parameters

If you have the SQL and the values separately, leave the placeholders in the query and omit the final semicolon. PostgreSQL receives the values separately over the extended query protocol.

```sql
BEGIN;
SELECT $1::text, $2::int
\bind 'O''Brien; example' 42
\g

SELECT $1::text
\parse lookup
\bind_named lookup 'first value'
\g
\bind_named lookup 'second value'
\gx
\close_prepared lookup
ROLLBACK;
```

Use these commands on separate lines in an active transaction. Unlike `psql`, spsql accepts a limited argument syntax. Separate values with whitespace, use single quotes for spaces and double a single quote inside a quoted value. Backslashes are literal. All values are text, including `NULL`. Use `''` for an empty string.

Follow a binding immediately with `\g` or `\gx` to run it once. Use `\r` or `\reset` to discard it. Errors also clear the binding. If PostgreSQL rejects the parameters, roll back before trying again.

`\parse` consumes the current query without running it. It refuses transaction control, `EXECUTE` and `EXPLAIN` with an unquoted `EXECUTE` token. Replacing the statement named by `EXECUTE` would change what runs without changing the saved SQL. Start with an empty buffer for `\bind_named` and `\close_prepared`. Both accept only statements prepared with `\parse` on this connection. Before executing or closing one, spsql checks its name, SQL and origin in `pg_catalog.pg_prepared_statements`. This prevents a SQL `DEALLOCATE` followed by `PREPARE` from substituting a different query. Switching databases forgets all names.

### Change a role password

Typing a password in an `ALTER ROLE` statement can leave it in history and PostgreSQL logs. Use `\password` on its own line with an empty query buffer. Unlike psql, spsql requires an interactive terminal and an open transaction.

```sql
BEGIN;
\password
COMMIT;
```

By default this changes the current role, including after `SET ROLE`. Use `\password reporting` for a named role. Names are case-sensitive. Double-quote names with spaces or punctuation, as in `\password "Report Reader"`. Write a literal double quote as `""`.

Enter the new password twice. Neither entry appears on screen or in history. An empty entry, a mismatch, Ctrl-C or Ctrl-D cancels the change. Review the `ALTER ROLE` tag and enter the usual commit code to apply it, or use `ROLLBACK;` to discard it.

Both clients generate the SCRAM-SHA-256 verifier locally. They require `password_encryption = 'scram-sha-256'` and 4,096 to 1,000,000 SCRAM iterations. They use 4,096 on servers without `scram_iterations`. They refuse passwords that fail SASLprep and never send the plaintext password. PostgreSQL statement and error logs can still contain the verifier, even after a rollback. Protect those logs as credentials.

### Switch databases

Use `\c reporting` or `\connect reporting` at the `LOCKED` prompt with an empty query buffer. Finish or roll back any transaction first. Use `\r` to discard unfinished SQL.

A database name reuses the current connection settings and looks up the password for that database. A connection string such as `\connect service=reporting` or `\c postgresql://localhost/reporting` starts from the usual environment and service defaults. It replaces the previous connection settings. The target is required. Both clients omit these commands from history. Use a password file to keep credentials off the screen.

After a successful switch, check the displayed endpoint, user and database before entering `BEGIN;`. In quiet mode use `\conninfo`. A failed switch leaves the interactive connection unchanged. With piped input, a failed or refused switch stops the script so subsequent SQL cannot run against the previous database. Neither client retries a query.

### Explore the database

Start a transaction with `BEGIN;` before using any of the following commands. Each command runs one catalog query on the same connection. It leaves unfinished SQL in the buffer. After a server error, use `ROLLBACK;` before starting another transaction.

| Command | What it shows |
| --- | --- |
| `\d` | Visible tables, views, materialized views, sequences and foreign tables. |
| `\d public.users` | Columns, defaults, indexes and constraints for matching relations, plus definitions for views. |
| `\dt`, `\di`, `\dv`, `\dm`, `\ds`, `\dE` | Tables, indexes, views, materialized views, sequences or foreign tables. Combine filters with e.g. `\dtv`. |
| `\dn`, `\du`, `\l` or `\list` | Schemas, roles or databases. |
| `\df`, `\dx` | Functions and procedures, or installed extensions. |
| `\sv`, `\sf` | Show the view query or routine definition for each match, including overloads. |
| `\dfa` or `\da`, `\dfn`, `\dfp`, `\dft`, `\dfw` | Aggregates, ordinary functions, procedures, trigger functions or window functions. Combine filters, e.g. `\dfnp`. |
| `\db`, `\dg`, `\drg`, `\drds`, `\ddp` | Tablespaces, roles, memberships, role setting names and default privileges. Filter the last three by role. Setting values are omitted to avoid exposing secrets. |
| `\dconfig`, `\dd` | Non-default settings (use `*` for all) and comments on constraints, rules, triggers and operators. Connection strings and sensitive settings are redacted. |
| `\dT`, `\dD`, `\do`, `\dC`, `\dc`, `\dO`, `\dL` | Types, domains, operators, casts, conversions, collations and languages. Quote operator symbols as identifiers. Casts match either displayed type name. |
| `\dP`, `\dPt`, `\dPi`, `\dPn`, `\dX` | Partitioned relations, tables or indexes, nested partitions and extended statistics. Combine `t`, `i` and `n`. A pattern includes nested relations. |
| `\dy`, `\dRp`, `\dRs` | Event triggers, publications and subscriptions in this database. Connection strings are omitted. |
| `\des`, `\det`, `\deu`, `\dew` | Foreign servers, tables, user mappings (by server) and wrappers. Options are omitted, including in verbose output. |
| `\dF`, `\dFd`, `\dFp`, `\dFt` | Text search configurations, dictionaries, parsers and templates. |
| `\dA`, `\dAc`, `\dAf`, `\dAo`, `\dAp` | Access methods, operator classes, families, operators and support functions. Filter by access method. |
| `\dl` or `\lo_list` | Large object metadata by object ID. |
| `\dp` or `\z` | Relation and column privileges. |

Use `*` for any number of characters and `?` for one, as in `\dt public.user*`. Double quotes preserve case, dots and literal wildcards, as in `\d "Sales"."Order Items"`. Unquoted ASCII letters fold to lowercase. Relations and functions accept a schema pattern. Without a schema, visibility follows the search path.

Append `S` to include system objects where they are hidden by default. An explicit pattern also searches system objects. Append `+` for extra columns, for example `\dtS+` or `\d+ users`. Append `x` to expand just that result, e.g. `\dtSx+`. Use `\d+x` for relations and `\dxx` for extensions because `\dx` lists extensions. Use `\x` separately to change the session setting.

`\sf` and `\sv` require a pattern. With `+` they return one row per numbered line of the server definition. `\dp`, `\z`, `\drds`, `\ddp` and `\dd` have no `+` form. Duplicate modifiers and unsupported forms are refused. Both clients use their normal row format and return zero rows for unmatched patterns. They support one glob pattern per command and omit psql's regular expressions and additional arguments such as function argument filters.

### Commit or disconnect

Enter the displayed random code to confirm a commit. Any other answer leaves the transaction open. Use the up arrow for session history, `\r` to clear unfinished input and `\q` to disconnect. PostgreSQL discards uncommitted changes when the connection closes. If the connection fails during COMMIT, verify the outcome separately before retrying.

## Connection services

If you use `PGSERVICE=reporting psql`, you can select the same service in either client.

```sh
PGSERVICE=reporting ./bin/spsql-go
./bin/spsql-rust -d 'service=reporting dbname=postgres'
```

The second command takes the connection settings from `[reporting]` and selects the `postgres` database. Check the endpoint, database and user in the prompt before running `BEGIN;`.

Both clients resolve each setting separately. The first value in this table wins.

| Priority | Go and Rust |
| --- | --- |
| 1 | Explicit fields in a connection URI or keyword string, including `service` |
| 2 | `-h`, `-p`, `-U`, a plain database name and positional arguments |
| 3 | Settings from the service selected by `service` or `PGSERVICE` |
| 4 | Environment variables such as `PGHOST`, `PGPORT`, `PGUSER`, `PGDATABASE` and `PGSSLMODE` |

Use `PGHOSTADDR` to connect to a specific IP address. If you also set `PGHOST`, use the hostname that matches the TLS certificate and the entry in your password file. Rust accepts a single address. Both clients default to `sslmode=prefer` for TCP.

By default, neither client sets a connection deadline. Set `PGCONNECT_TIMEOUT` or `connect_timeout` in seconds to limit the wait. Positive values below two seconds count as two seconds. Zero and negative values mean no deadline. The transaction limits apply after `BEGIN`.

Without a host or an IP address, both clients look for a Unix socket in the first existing directory among `/var/run/postgresql`, `/private/tmp` and `/tmp`, in that order. On macOS, `/tmp` points to `/private/tmp`. A missing socket ends the connection attempt. The clients default to TCP only if none of these directories exist. Use `-h localhost` to connect over TCP or `-h /tmp` to select a socket directory. If your installation of psql uses a different directory at build time, set `PGHOST` to that directory.

Both clients use `PGSERVICEFILE` when set. Otherwise they look for `~/.pg_service.conf`. If that file is absent and you set `PGSYSCONFDIR`, they look for `pg_service.conf` there. A missing section in the selected file ends the session. Set `PGSERVICEFILE` explicitly if you normally rely on a system installation of libpq.

For a service that works in both clients, use one section per name and one nonempty value per key. Rust accepts `host`, `hostaddr`, `port`, `user`, `dbname`, `password`, `passfile`, `sslmode`, `sslrootcert`, `sslnegotiation`, `options`, `application_name` and `connect_timeout`. It rejects other keys and duplicate settings. Go uses the pgx service parser, which accepts additional options and takes the last duplicate value.

## Password files

Both clients look for a password in the connection string first, then in the service and finally in `PGPASSWORD`. If none supplies a password, they use `~/.pgpass` by default. Run `chmod 0600 ~/.pgpass` to keep it private. Both clients ignore files that grant any permissions to the group or other users.

To select a different file, use `PGPASSFILE` or specify `passfile` in the connection string. These examples work with either binary.

```sh
PGPASSFILE=/private/db/pgpass ./bin/spsql-go -h localhost -U operator -d postgres
./bin/spsql-rust -d 'host=localhost user=operator dbname=postgres passfile=/private/db/pgpass'
./bin/spsql-go 'postgresql://operator@localhost/postgres?passfile=/private/db/pgpass'
```

An explicit `passfile` takes precedence over a service’s `passfile`, which takes precedence over `PGPASSFILE`. If the selected file is missing or too permissive, neither client tries another file. Within the file, the first entry matching the host, port, database and user wins. Put specific entries before wildcard entries. Both clients wait for authentication to succeed before running any SQL.

If the server needs a password and none is available, both clients prompt once on the terminal with echo disabled. They never read a password from piped SQL. Use `-w` or `--no-password` in scripts to disable prompts, including during `\connect`. Without a terminal, authentication fails.

Rust prompts only for a missing password. The Go driver reports the same authentication failure for a missing password and a rejected password. Go can therefore also prompt after PostgreSQL rejects a password from a file, service or connection string. A rejected nonempty `PGPASSWORD` ends the attempt in both clients.

## What the clients enforce

Both clients use a single connection and the extended query protocol, even for SQL without parameters. PostgreSQL rejects multiple statements in one request. A rejected batch can put the transaction in `FAILED`. There is no automatic reconnect.

Go uses pgx with `PgConn.TxStatus` and `ExecParams`. Rust uses `postgres-client` for connection setup, `rustls` for TLS and `postgres-protocol` to read rows and the transaction status from PostgreSQL's `ReadyForQuery` message.

To run one transaction at serializable isolation, use `BEGIN ISOLATION LEVEL SERIALIZABLE;`. You can also specify `REPEATABLE READ`, `READ COMMITTED` or `READ UNCOMMITTED`. The next plain `BEGIN;` uses the session default.

Choose the isolation level in `BEGIN`. Both clients immediately run a query to set the timeouts. They refuse a later `SET TRANSACTION ISOLATION LEVEL` locally and leave the current transaction open with its original isolation level.

Each BEGIN sets local limits of 5 seconds for lock acquisition, 60 seconds per statement and 5 minutes idle in a transaction. The clients retain shorter server limits. Use `PGOPTIONS` for shorter values, for example `PGOPTIONS='-c lock_timeout=1s' ./bin/spsql-go`. These settings apply to the transaction and can be changed by SQL functions. The prompt shows the last server response. An idle disconnect may only become visible on the next query.

## Input and output

When typing or piping SQL, end each statement with a semicolon, `\g` or `\gx`. Both clients recognise line comments, nested block comments, quoted identifiers, strings, escape strings and dollar-quoted bodies. For example, the semicolon in this comment is part of the comment. The client waits for the `WHERE` clause before sending the delete.

```sql
DELETE FROM demo -- remove one record;
WHERE id = 42;
```

- Send one statement at a time. The clients never split a line into separate queries. A standalone `COMMIT;` always requires confirmation, even with comments.
- Inside an active transaction you can use ordinary queries, DML, DDL, savepoints, cursors, prepared statements and session settings. The clients keep an explicit list of supported commands. After an SQL error only a full `ROLLBACK;` is accepted.
- The scanner requires `client_encoding=UTF8` and `standard_conforming_strings=on`. Changing either to an unsupported value closes the session. Use dollar quotes around procedural bodies containing semicolons.
- Both clients stream tab-separated rows in PostgreSQL text format, escaping control characters. Memory use depends on the size of individual rows. A later error can invalidate results already displayed.
- With piped or redirected input, the clients normally keep processing so you can roll back. Failed database switches and variable errors stop the script. By default they exit with status 1 if a statement failed, a statement was refused, a commit was cancelled or input ended mid-statement. Interactive SQL errors return you to the prompt. Script structure errors and failures in included files end the session.

### Run a script

These commands work with psql and either spsql binary. Each prints the database name once.

```sh
printf '%s\n' 'BEGIN;' 'SELECT current_database();' 'ROLLBACK;' > check.sql
./bin/spsql-go -qAt -f check.sql
./bin/spsql-rust -qAt < check.sql
cat check.sql | ./bin/spsql-go -qAt --file=-
```

Mix `-c` and `-f` in execution order on one connection. For example, if `report.sql` contains only `SELECT current_database();`, use `./bin/spsql-rust -qAt -c BEGIN -f report.sql -c ROLLBACK`. Use regular files and finish each statement in its own file. A missing file stops execution when the client reaches it. Database switches, prompts and quit commands are unavailable with `-f`.

If a pipe, redirection or any `-f -` supplies SQL, the client asks for the random code on stderr and reads it from `/dev/tty`. Without a separate terminal it cancels the commit. The next line is still SQL, so a following `ROLLBACK;` works. With named files and `-c` alone, stdin is available for confirmation.

### Run a query with `-c`

A single `psql -c 'SELECT current_user'` works without an explicit transaction. With either spsql client, pass `BEGIN`, the query and `ROLLBACK` separately.

```sh
./bin/spsql-go -qAt -c BEGIN -c 'SELECT current_user' -c ROLLBACK
```

Each `-c` or `--command` takes one SQL statement. The final semicolon is optional. Both clients run the arguments in order on one connection. Putting `BEGIN; SELECT current_user; ROLLBACK;` in a single argument fails.

Use `-c COMMIT` to keep changes. With only `-c` arguments, the client reads the confirmation code from stdin. A wrong code or EOF cancels the commit. By default later arguments can still roll back the transaction. Both clients exit with status 1 if a command failed, was refused or a commit was cancelled, even if a later rollback succeeds. Leaving a transaction open also gives exit status 1.

### Stop a script on the first error

Use `./bin/spsql-go -v ON_ERROR_STOP=on -qAt -f check.sql` to skip the rest of the script and all later arguments after a SQL error, refusal or cancelled commit. PostgreSQL discards any open transaction on disconnect. Use `--set=ON_ERROR_STOP=off` to continue so that a later `ROLLBACK` can run. The last assignment wins. This setting is available only on the command line.

| Exit status | What happened |
| --- | --- |
| 0 | All requests succeeded and the transaction is closed. |
| 1 | A request failed with the default settings, a `-c` command failed, input was invalid or incomplete, a file could not be opened or the transaction was left open. |
| 2 | The initial database connection failed. |
| 3 | `ON_ERROR_STOP` stopped a file or stdin script after a SQL error, refusal or cancelled commit. |

Unlike psql, spsql remembers an earlier failure even when a later rollback succeeds. Check the exit status before using the output. A query may already have printed rows when it fails.

### Piped queries

```sh
printf 'BEGIN;\nSELECT current_database(), current_user;\nROLLBACK;\n' | ./bin/spsql-rust -qAt -F ','
```

With piped input, `-q` suppresses prompts and status output. Errors and commit challenges go to stderr. Use `-A` for unaligned output, `-t` to omit headers and row counts, and `-F` to choose a separator. Unaligned output uses `|` by default and represents NULL as an empty field. When redirected, unaligned output includes literal delimiters and newlines in values. It does not quote CSV fields.

Use `-R` or `--record-separator` between unaligned records. The last record still ends with a newline. With `-0` (`--record-separator-zero`), every record ends with a NUL byte. Use `-z` (`--field-separator-zero`) for NUL between fields.

For a CSV file, use `--csv` and redirect stdout. Both clients quote commas, double quotes and line breaks in column names and values. As in psql, NULL and an empty string both produce empty fields. Add `-t` to skip the header. CSV uses a comma and a newline regardless of `-F` and `-R`.

```sh
./bin/spsql-go -q --csv -c BEGIN -c 'SELECT current_database(), current_user' -c ROLLBACK > users.csv
./bin/spsql-rust -qAt -R ' / ' -c BEGIN -c 'SELECT generate_series(1,3)' -c ROLLBACK
```

The default aligned mode streams tab-separated text with `<NULL>` for NULL. It omits psql's column padding and borders. Both clients print tabs, newlines and carriage returns inside fields as `\t`, `\n` and `\r` so each row fits on one line. Other control characters use psql's hex escapes, such as `\x1B` for Escape and `\x7F` for Delete.

Redirected unaligned output preserves control characters. When writing directly to a terminal, both clients escape control characters even in CSV and unaligned mode.

Ending a pipe with an open transaction returns status 1, even if every query succeeded. PostgreSQL discards uncommitted changes when the connection closes. End a read-only session with `ROLLBACK;`.

## Limits

- SQL `COPY`, shell escapes, two-phase commits and transaction aliases such as `END` remain disabled.
- The transaction guard does not validate `WHERE` clauses or replace database privileges. Sequence increments and external effects from functions can survive rollback.
- The supported options cover common invocations. See [issue #2](https://github.com/rogierslag/spsql/issues/2) for remaining compatibility work, including additional psql metacommands.

## Security checks

Pull requests run dependency review, `govulncheck`, `cargo audit` and Gitleaks with redacted output. The last three also run on pushes to `main` and release tags. You can run them manually from Security checks. Dependabot checks Go, Rust and GitHub Actions for updates weekly. GitHub also runs CodeQL, secret scanning and push protection.

## Download a build

Download the Go or Rust archive for your platform and `SHA256SUMS` from the [latest release](https://github.com/rogierslag/spsql/releases/latest). The Linux amd64 and arm64 binaries are static. The macOS arm64 binaries use system libraries. Neither client requires libpq or libedit.

For example, to verify and run the Rust client on Linux amd64, run

```sh
grep -F ' ./spsql-rust-linux-amd64.tar.gz' SHA256SUMS | shasum -a 256 -c
tar -xzf spsql-rust-linux-amd64.tar.gz
./spsql-rust --help
```

For unreleased builds, download the artifact for your platform from a successful [GitHub Actions run](https://github.com/rogierslag/spsql/actions/workflows/ci.yml).

## Publish a release

Push a tag in the form `vMAJOR.MINOR.PATCH`, for example `v0.1.0`. The tag sets the release version for both clients. Leave the Rust package version at `0.0.1`. Once all three platforms, the security audits and the extended transaction tests pass, GitHub Actions publishes the six tested archives and a single `SHA256SUMS` file on GitHub Releases.

## Build and test

Run `make go` with Go 1.27.5 or newer, or `make rust` with stable Rust 1.98 or newer, Cargo and a C compiler for ring. Run `make` to build both in bin/.

Both clients embed [the completion table](go/grammar.txt). Normal builds need no parser generator. To regenerate the table, check out PostgreSQL at `REL_19_0` and run `python3 tools/completion_grammar.py /path/to/postgres/src` from this repository with Bison 3.8.2 on `PATH`. The table contains grammar transitions and keyword metadata. Only the interactive editor uses it.

Run `make test` as a regular user with Python 3, `openssl`, `curl` and `jq`. It looks up the oldest and newest supported PostgreSQL majors and runs both clients against the latest patch of each. Install both versions using Homebrew on macOS or the versioned PostgreSQL packages on Debian or Ubuntu.

To test a single installation, run `make test-local` with its `initdb`, `pg_ctl`, `createdb` and `psql` on `PATH`.

Each run creates a temporary cluster with a private Unix socket. It also opens a random port on IPv4 loopback for TLS and SCRAM tests using a temporary certificate and password. It shuts down the cluster and removes its files on exit.

The same suite runs against both clients. It checks which rows survive a lost connection, including when PostgreSQL commits but the reply never reaches the client. It exercises `Ctrl+C` in a pseudo-terminal and checks that each client streams two million rows with peak resident memory below 128 MiB.

The CLI suite compares the database and user reported by the server, checks complete output for piped queries and tests transaction refusals. It compares password file selection and permissions with `psql` using temporary files. After a failed login, a separate connection checks that the attempted insert left the table empty.

The SQL comparison with `psql` adds 128 generated cases per run. CI uses the GitHub Actions run ID as the seed. To reproduce a run, use `SPSQL_FUZZ_SEED=123 make test` with the seed from its log and the same Python version.

### Transaction tests and CI

`tests/stateful.py` runs the same 16 actions per seed against Go and Rust. A model tracks the active database, transaction state, pending writes and savepoints. Separate psql connections check both databases after each action. A sequence records writes even if the transaction rolls back. Each session ends by closing stdin, including sessions with pending work.

| When | What runs |
| --- | --- |
| `make test` | Both clients on the oldest and newest supported PostgreSQL majors, including 32 generated sessions per client per version. |
| Pull request, push to main or release tag | Formatting, linting, unit tests, runtime dependency checks and the full integration suite on each supported PostgreSQL major for Linux amd64, Linux arm64 and macOS arm64. Each combination replays the same 32 sessions per client. |
| Release tag or manual dispatch of Extended transaction tests | Full integration suite on Linux amd64 using Ubuntu's PostgreSQL package, with 2,048 sessions per client. |

The extended run uses the GitHub Actions run ID as its first seed. A failure prints the action trace and the command to replay that session. For example, run `SPSQL_FUZZ_SEED=42731 SPSQL_SESSIONS=1 make test` with the same Python version. The count controls only the generated sessions. The SQL comparison still runs its 128 cases.

To repeat the full suite with 25 different seeds, run

```sh
make && for seed in $(seq 42731 42755); do
  SPSQL_FUZZ_SEED=$seed bash tests/test.sh || break
done
```

GitHub Actions runs both clients against the latest patch release of every [supported PostgreSQL major version](https://www.postgresql.org/support/versioning/) on each platform. CI checks the running server version before testing. Run `bash tests/supported.sh` with `curl` and `jq` to see the current list.

## Licence

Both spsql clients use the [MIT licence](LICENSE) and come without warranty.
Material from PostgreSQL remains under the [PostgreSQL licence](go/postgres-copyright.txt).
Run `\copyright` in either client to read it. Release archives also include the licences of third-party dependencies.
