"""Run against the isolated database created by test.sh."""
import os
import pwd
import re
import resource
import select
import signal
import socket
import subprocess as sp
import tempfile
import time
from pathlib import Path
from confirmation import session_with_terminal

# Scripts should see no controlling terminal unless a test provides one.
if os.getsid(0) != os.getpid():
    os.setsid()

root = Path(os.environ["PGHOST"])
if (not __debug__ or not root.is_absolute() or not (root / "data/postmaster.pid").is_file()
        or os.environ["PGDATABASE"] != "spsql_test"):
    raise RuntimeError("Run tests/test.sh with Python assertions enabled")


def query(sql):
    return sp.check_output(["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-c", sql],
                           text=True, timeout=10).strip()


def read_until(p, suffix):
    data = b""
    while not data.endswith(suffix):
        assert select.select([p.stdout], [], [], 5)[0], data
        chunk = os.read(p.stdout.fileno(), 4096)
        assert chunk, data
        data += chunk
    return data.decode()


def check_monitors(binary):
    def run(script):
        return sp.run([binary, "-qAt"], input=script, text=True, capture_output=True, timeout=6)

    commands = [r"\activity", r"\locks", r"\progress", r"\transactions",
                r"\replication", r"\connections", r"\sizes", r"\vacuum"]
    for suffix in ["", r" \watch count=1"]:
        result = run("".join(command + suffix + "\n" for command in commands))
        assert result.returncode == 0 and not result.stderr, result
        assert "public|checks|table|" in result.stdout and "public|checks|0|" in result.stdout, result

    result = run(r"""SELECT 56789
\connections \watch i=.01 c=2
\p
\r
BEGIN;
\connections
\connections \watch c=1
SELECT 42;
SELECT 1/0;
\connections
ROLLBACK;
\connections extra
\connections \watch 0
\connections \watch c=1 \gexec
""")
    assert result.returncode == 1 and result.stderr.count("Refused.") == 5, result
    assert result.stdout.count("spsql_test|spsql_tester|") == 3, result
    assert "SELECT 56789" in result.stdout and result.stdout.endswith("42\n"), result

    def wait_for(sql):
        deadline = time.monotonic() + 5
        while not query(sql):
            assert time.monotonic() < deadline, sql
            time.sleep(.02)

    def session():
        return sp.Popen(["psql", "-XqAt", "-v", "ON_ERROR_STOP=1"],
                        stdin=sp.PIPE, stdout=sp.PIPE, env=dict(os.environ, PGAPPNAME="monitor-test"))

    def send(p, sql):
        p.stdin.write(sql + b"\n")
        p.stdin.flush()

    with session() as owner, session() as waiter:
        try:
            send(owner, b"BEGIN; LOCK checks; SELECT pg_backend_pid();")
            blocker = owner.stdout.readline().decode().strip()
            send(waiter, b"SELECT pg_backend_pid(); SELECT * FROM checks;")
            blocked = waiter.stdout.readline().decode().strip()
            assert blocker.isdigit() and blocked.isdigit()
            wait_for(f"SELECT 1 WHERE {blocker} = ANY(pg_blocking_pids({blocked}))")
            result = run("\\locks \\watch m=1 c=1\n\\activity\n\\transactions\n\\connections\n")
            assert result.returncode == 0 and f"{blocked}|{blocker}|" in result.stdout, result
            assert "SELECT * FROM checks" in result.stdout and "idle in transaction" in result.stdout, result
            assert "spsql_test|spsql_tester|monitor-test|2|" in result.stdout, result
            send(owner, b"ROLLBACK;")
            wait_for(f"SELECT 1 WHERE cardinality(pg_blocking_pids({blocked})) = 0")
            result = run("\\locks \\watch m=1\n")
            assert result.returncode == 0 and not result.stdout, result

            send(owner, b"COPY checks FROM STDIN;")
            wait_for(f"SELECT 1 FROM pg_stat_progress_copy WHERE pid = {blocker}")
            result = run("\\progress\n")
            assert result.returncode == 0 and f"{blocker}|spsql_test|COPY FROM|checks|" in result.stdout, result
            send(owner, b"\\.")
        finally:
            # Release the lock before waiting for the blocked client to exit.
            owner.stdin.close()
            owner.wait(timeout=5)


def check_watch(binary):
    def run(script):
        return sp.run([binary, "-qAt"], input=script, text=True, capture_output=True, timeout=6)

    result = run(r"""SELECT current_setting('transaction_read_only'), transaction_timestamp(), pg_backend_pid()
\watch interval=.01 count=2
SELECT 'one' \watch i=.01 c=3 m=2
SELECT 1 WHERE false \watch min_rows=1
BEGIN;
SELECT 'back';
ROLLBACK;
""")
    assert result.returncode == 0, result
    first, second, one, back = result.stdout.splitlines()
    a, b = first.split("|"), second.split("|")
    assert a[0] == b[0] == "on" and a[1] != b[1] and a[2] == b[2], result
    assert (one, back) == ("one", "back"), result

    for command in [r"\watch", r"COMMIT \watch c=1", r"END \watch c=1",
                    r"COMMIT AND CHAIN \watch c=1", r"DELETE FROM checks \watch c=1",
                    r"WITH d AS (DELETE FROM checks RETURNING *) SELECT * FROM d \watch c=1",
                    r"SELECT 1 INTO TEMP TABLE bad \watch c=1",
                    r"SELECT 1; SELECT 2 \watch c=1",
                    *[r"SELECT 1 \watch " + opt for opt in
                      ("0", "-1", "i=NaN", "1 i=2", "c=0", "m=-1", "count=1 c=1", "unknown=2")]]:
        result = run(command + "\nBEGIN;\nSELECT 42;\nROLLBACK;\n")
        assert result.returncode == 1 and result.stdout == "42\n", (command, result)

    result = run(r"""SELECT 1/0 \watch c=3
\errverbose
BEGIN;
SELECT 42;
ROLLBACK;
""")
    assert result.returncode == 1 and "22012" in result.stderr and "42" in result.stdout, result

    # Interrupt both the timer and an in-flight query. Keep using the session.
    tls = dict(os.environ, PGHOST="localhost", PGSSLMODE="verify-full",
               PGSSLROOTCERT=str(root / "ca.crt"), PGPASSFILE=str(root / ".pgpass"))
    slow = b"SELECT pg_sleep(30) /* watch_interrupt */"
    for sql, env in [(b"SELECT 12345", None), (slow, None), (slow, tls)]:
        with sp.Popen([binary, "-qAt"], stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE, env=env) as p:
            try:
                p.stdin.write(sql + b" \\watch 30\n")
                p.stdin.flush()
                if b"pg_sleep" in sql:
                    deadline = time.monotonic() + 5
                    while query("SELECT count(*) FROM pg_stat_activity WHERE pid <> pg_backend_pid() "
                                "AND state='active' AND query LIKE '%watch_interrupt%'") == "0":
                        assert time.monotonic() < deadline
                        time.sleep(.02)
                else:
                    read_until(p, b"12345\n")
                p.send_signal(signal.SIGINT)
                out, err = p.communicate(b"BEGIN;\nSELECT 77;\nROLLBACK;\n", timeout=6)
                assert p.returncode == 0 and out == b"77\n", (binary, out, err)
            finally:
                if p.poll() is None:
                    p.kill()


def check_refusals(binary):
    commands = [
        (r"\;", "one statement"),
        (r"\gexec", "Automatic execution"),
        (r"\watch 1", "requires LOCKED"),
        (r"\! touch launched", "Shell and environment"),
        (r"\getenv x HOME", "Shell and environment"),
        (r"\setenv HOME changed", "Shell and environment"),
        (r"\cd other", "working directory"),
        (r"\s history", "History stays in memory"),
        (r"\echo `touch launched`", "Unsupported command"),
        (r'\dt "`touch launched`"', "Unsupported command"),
        (r"\o |touch launched", "Refused."),
        (r"\w |touch launched", "Refused."),
        (r"\g |touch launched", "Refused."),
        (r"\copy checks TO PROGRAM 'touch launched'", "Refused."),
        (r"\copy (SELECT '`touch launched`') TO output", "Refused."),
    ]
    for name in ("startpipeline", "sendpipeline", "syncpipeline", "endpipeline",
                 "flushrequest", "flush", "getresults"):
        commands.append(("\\" + name, "Pipelines are disabled"))

    def run(script):
        return sp.run([binary, "-qAt"], cwd=directory, input=script, text=True,
                      capture_output=True, timeout=8)

    with tempfile.TemporaryDirectory(dir=root) as directory:
        work = Path(directory)
        (work / "other").mkdir()
        log = root / "log"
        pending = "SELECT $$SELECT nextval($q$refusal_probe$q$)$$"
        for command, reason in commands:
            start = log.stat().st_size
            result = run(rf"""BEGIN;
SET LOCAL log_statement = 'all';
{pending}
{command}
\p
\r
SELECT 42;
SELECT 1/0;
{command}
SELECT 99;
ROLLBACK;
BEGIN;
SELECT 43;
ROLLBACK;
""")
            assert result.returncode == 1 and result.stdout == pending + "\n42\n43\n", (command, result)
            assert result.stderr.count("Refused.") == 3, (command, result)
            assert reason in result.stderr and "Use ROLLBACK" in result.stderr, (command, result)
            assert "refusal_probe" not in log.read_bytes()[start:].decode(), command

        result = run(r"""BEGIN;
SELECT nextval('refusal_probe') \; SELECT 99;
SELECT nextval('refusal_probe') \gexec
SELECT nextval('refusal_probe') \watch
SELECT nextval('refusal_probe'), $1::text
\bind '`touch launched`'
\g
\cd other
SELECT 44
\w saved
\g
ROLLBACK;
""")
        assert result.returncode == 1 and result.stdout == "44\n", result
        assert "Query buffer is empty" in result.stderr, result
        assert (work / "saved").read_text() == "SELECT 44\n"

        for invalid in [r"\set x '`touch launched`'", r"\set HISTFILE history",
                        r"\set AUTOCOMMIT on", r"\set ON_ERROR_ROLLBACK on", "SELECT :x;"]:
            result = run("BEGIN;\n\\set x 42\n" + invalid + "\nSELECT nextval('refusal_probe');\n")
            assert result.returncode == 1 and result.stderr and not result.stdout, (invalid, result)
        assert query("SELECT is_called FROM refusal_probe") == "f"
        assert set(work.rglob("*")) == {work / "other", work / "saved"}


def check_files(binary):
    def run(script, **kwargs):
        return sp.run([binary, "-qAt"], input=script, text=True, capture_output=True,
                      timeout=10, cwd=directory, **kwargs)

    with tempfile.TemporaryDirectory(dir=os.environ["PGHOST"]) as directory:
        root = Path(directory)
        result = run(r"""BEGIN;
CREATE TEMP TABLE notes (id int, note text);
INSERT INTO notes VALUES (1, 'a' || chr(10) || 'b, "c"');
\copy notes TO 'two lines.csv' WITH (FORMAT CSV, HEADER true)
TRUNCATE notes;
\copy notes (id, note) FROM 'two lines.csv' CSV HEADER
\copy (SELECT id, note FROM notes ORDER BY id) TO STDOUT CSV HEADER
ROLLBACK;
""")
        expected = 'id,note\n1,"a\nb, ""c"""\n'
        assert result.returncode == 0 and result.stdout == expected, result
        assert (root / "two lines.csv").read_text() == expected
        assert (root / "two lines.csv").stat().st_mode & 0o077 == 0

        (root / "rows").write_text("17\n18\n")
        result = run(r"""BEGIN;
\copy public.checks FROM rows
SELECT count(*) FROM checks;
ROLLBACK;
""")
        assert result.returncode == 0 and result.stdout == "2\n", result
        assert query("SELECT count(*) FROM checks") == "0"

        (root / "bad").write_text("17\n" * 30000 + "invalid\n18\n")
        for cmd in [r"\copy checks FROM bad", r"\copy missing FROM rows"]:
            result = run(f"BEGIN;\n{cmd}\nSELECT 99;\nROLLBACK;\nBEGIN;\nSELECT 42;\nROLLBACK;\n")
            assert result.returncode and result.stdout == "42\n" and "ROLLBACK" in result.stderr, result
            assert query("SELECT count(*) FROM checks") == "0"

        result = run(r"""BEGIN;
\out results
SELECT 40
 + 2
\write query.sql
\g
\qecho end
\echo terminal
\warn warning
\copy checks FROM rows
COMMIT;
ROLLBACK;
\o
BEGIN;
SELECT 43;
ROLLBACK;
""")
        assert result.returncode and result.stdout == "terminal\n43\n", result
        assert (root / "query.sql").read_text() == "SELECT 40\n + 2\n"
        assert (root / "results").read_text() == "42\nend\n"
        assert "warning" in result.stderr and "COPY 2" in result.stderr, result
        assert "No separate terminal" in result.stderr, result

        result = sp.run([binary], cwd=directory, text=True, capture_output=True, timeout=10,
                        input=r"""BEGIN;
\o formatted
SELECT 17 AS answer;
COMMIT;
SELECT 1/0;
ROLLBACK;
""")
        assert result.returncode and "division by zero" in result.stderr, result
        assert "Commit cancelled" in result.stderr and "Commit" not in result.stdout, result
        assert (root / "formatted").read_text() == "answer\n17\nSELECT 1\nROLLBACK\n"
        result = run("SELECT 1\n\\w rows\n\\r\n")
        assert result.returncode and "Refused" in result.stderr, result

        result = run(r"""BEGIN;
SET LOCAL statement_timeout = '100ms';
\copy (SELECT pg_sleep(5)) TO interrupted
\copy checks TO extra
ROLLBACK;
BEGIN;
SELECT 42;
ROLLBACK;
""")
        assert result.returncode and result.stdout == "42\n" and "Incomplete export" in result.stderr, result
        assert (root / "interrupted").exists() and not (root / "extra").exists()

        os.mkfifo(root / "fifo")
        for cmd in [r"\o rows", r"\w empty", r"\o |cat", r"\o $HOME/file", r"\o ~/file",
                    r"\copy checks TO rows", r"\copy checks FROM STDIN", r"\copy checks FROM fifo",
                    r"\copy checks TO PROGRAM 'cat'", r"\copy checks TO '|cat'",
                    r"\copy (SELECT 1) TO STDOUT -- ) TO extra", r"\copy checks TO extra; COMMIT"]:
            result = run(f"BEGIN;\n{cmd}\nSELECT 42;\nROLLBACK;\n")
            assert result.returncode and result.stdout == "42\n" and "Refused" in result.stderr, result
        assert (root / "rows").read_text() == "17\n18\n"
        result = run("\\copy checks TO extra\n")
        assert result.returncode and not (root / "extra").exists() and not (root / "empty").exists()

        def limit_file():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (1024, 1024))

        result = run(r"""BEGIN;
\copy (SELECT repeat('x', 4000) FROM generate_series(1,100)) TO partial
SELECT 42;
ROLLBACK;
""", preexec_fn=limit_file)
        assert result.returncode and "Incomplete export" in result.stderr and result.stdout == "42\n", result

        with sp.Popen([binary, "-qAt"], stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE,
                      cwd=directory) as p:
            p.stdin.write(b"BEGIN;\n\\copy (SELECT repeat('x', 16384) FROM generate_series(1,256)) TO STDOUT\n")
            p.stdin.flush()
            assert select.select([p.stdout], [], [], 5)[0]
            assert p.stdout.read(1) == b"x"
            p.send_signal(signal.SIGINT)
            out, err = p.communicate(b"ROLLBACK;\nBEGIN;\nSELECT 42;\nROLLBACK;\n", timeout=5)
            assert p.returncode == 1 and b"Incomplete export" in err and out.endswith(b"42\n"), (binary, p.returncode, out[-50:], err)


def check_scripts(binary):
    log = root / "log"

    def run(script):
        start = log.stat().st_size
        result = sp.run([binary, "-qAt"], cwd=work, text=True, capture_output=True,
                        input="BEGIN;\nSET LOCAL log_statement = 'all';\n" + script, timeout=10)
        statements = log.read_bytes()[start:]
        assert b"INSERT INTO checks VALUES (999)" not in statements, statements
        assert not re.search(rb"execute [^:]+: COMMIT", statements), statements
        return result, statements

    with tempfile.TemporaryDirectory(dir=root) as directory:
        work = Path(directory)
        sub = work / "scripts"
        sub.mkdir()
        (work / "common.sql").write_text("SELECT 17;\n")
        (sub / "common.sql").write_text("INSERT INTO checks VALUES (23);")
        (sub / "run.sql").write_text(r"""\include common.sql
\if off
\i missing.sql
\set enabled false
\if :missing
SELECT :'missing';
\endif
INSERT INTO checks VALUES (999);
\elif :enabled
\if YES
\include_relative common.sql
\else
INSERT INTO checks VALUES (999);
\endif
\elif :missing
INSERT INTO checks VALUES (999);
\else
INSERT INTO checks VALUES (999);
\endif
""")
        result, statements = run(r"""SELECT true AS enabled \gset
\if 1
\i scripts/run.sql
\endif
\ir scripts/common.sql
SELECT sum(i) FROM checks;
ROLLBACK;
""")
        assert result.returncode == 0 and result.stdout == "17\n46\n", result
        assert statements.count(b"INSERT INTO checks VALUES (23)") == 2, statements
        assert query("SELECT count(*) FROM checks") == "0"

        redirected = work / "redirected.sql"
        redirected.write_text("BEGIN;\nSET LOCAL log_statement = 'all';\nCOMMIT;\nROLLBACK;\n")
        start = log.stat().st_size
        with redirected.open() as script:
            result = sp.run([binary, "-qAt"], stdin=script, text=True, capture_output=True, timeout=10)
        statements = log.read_bytes()[start:]
        assert result.returncode and "to commit:" not in result.stderr, result
        assert b"ROLLBACK" in statements and b"COMMIT" not in statements, statements

        (sub / "loop.sql").write_text("\\ir alias.sql\n")
        (sub / "alias.sql").symlink_to("loop.sql")
        for i in range(33):
            (sub / f"{i}.sql").write_text(f"\\ir {i+1}.sql\n")
        for command, error in [(r"\i scripts/loop.sql", "recursive include"),
                               (r"\i scripts/0.sql", "nesting limit"),
                               (r"\if", "Boolean"), (r"\if :missing", "Boolean"),
                               ("\\if false\n\\elif maybe", "Boolean"),
                               (r"\else", "unexpected"), (r"\if true", "missing"),
                               ("\\if false\n\\else\n\\else", "unexpected")]:
            result, _ = run(command + "\n")
            assert result.returncode and error in result.stderr, result

        for problem in ["SELECT 1/0;", "END;", "COMMIT;\nROLLBACK;", r"\c postgres",
                        r"\if false", "SELECT 12", r"\restrict key", r"\prompt x"]:
            (sub / "child.sql").write_text(problem + "\n")
            (sub / "parent.sql").write_text("\\ir child.sql\nINSERT INTO checks VALUES (999);\n")
            result, statements = run("\\i scripts/parent.sql\nINSERT INTO checks VALUES (999);\n")
            assert result.returncode and "to commit:" not in result.stderr, result
            assert b"ROLLBACK" not in statements, statements

        result, statements = run(r"""\restrict Ab12
\unrestrict wrong
\echo forbidden
\i scripts/common.sql
INSERT INTO checks VALUES (999) \g
END;
SELECT 19;
\unrestrict Ab12
\echo restored
COMMIT;
ROLLBACK;
""")
        assert result.returncode and result.stdout == "19\nrestored\n", result
        assert "to commit:" not in result.stderr and "Restricted mode" in result.stderr, result
        assert b"ROLLBACK" in statements and b"INSERT INTO checks" not in statements, statements
        assert not re.search(rb"execute [^:]+: END", statements), statements


def check_variables(binary):
    def run(script, *args):
        return sp.run([binary, "-qAt", *args], input=script, text=True,
                      capture_output=True, timeout=10)

    log = root / "log"
    start = log.stat().st_size
    result = run(r"""BEGIN;
SET LOCAL log_statement = 'all';
\set note 'O''Brien; COMMIT; \q'
INSERT INTO checks VALUES (42) RETURNING i AS customer_id
\gset
SELECT :'customer_id'::integer, :'note', :"column" FROM users;
SELECT 'first' || chr(10) || '\q' AS lines, '' AS blank \gset saved_
SELECT :'saved_lines', length(:'saved_blank');
SELECT $$:'missing'$$, ':raw', /* :bad */ 2::int; -- :missing
SELECT count(*) FROM checks;
ROLLBACK;
""", "-v", "column=COMMIT;")
    assert result.returncode == 0 and result.stdout == (
        "42|O'Brien; COMMIT; \\q|still here\nfirst\n\\q|0\n:'missing'|:raw|2\n1\n"), result
    statements = log.read_bytes()[start:]
    assert statements.count(b"INSERT INTO checks VALUES (42)") == 1, statements
    assert not re.search(rb"execute [^:]+: COMMIT", statements), statements
    assert query("SELECT count(*) FROM checks") == "0"

    value = """a'"; ROLLBACK; \\gset"""
    result = run("", "--set", "v=" + value, "-c", "BEGIN", "-c",
                 """SELECT :"v" FROM (SELECT :'v' AS :"v") t""", "-c", "ROLLBACK")
    assert result.returncode == 0 and result.stdout == value + "\n", result
    result = run("BEGIN;\nSELECT :'x';\nROLLBACK;\n", "-v", "x=old", "--set=x")
    assert result.returncode and not result.stdout and "quoted variable" in result.stderr, result
    for invalid in [
        r"\gset", r"SELECT 1 AS x WHERE false \gset",
        r"SELECT generate_series(1,2) AS x \gset", r"SELECT 1 AS x, 2 AS x \gset",
        r'SELECT 1 AS x, 2 AS "bad-name" \gset', r"SELECT 1 AS autocommit \gset",
        r"SELECT 1/0 AS x \gset", r"SELECT 1 AS x \gset bad-name",
        "SELECT 1 AS x\n\\bind\n\\gset", r"SELECT 1 AS x; SELECT 2 AS x \gset",
        r"COMMIT \gset", r"\set AUTOCOMMIT on", r"\unset ON_ERROR_STOP",
        r"\prompt x", r"SELECT :x;", "SELECT :'absent';", r'SELECT :"absent";',
        "\\unset x\nSELECT :'x';", "SELECT NULL AS x \\gset\nSELECT :'x';",
    ]:
        start = log.stat().st_size
        result = run("BEGIN;\nSET LOCAL log_statement = 'all';\n\\set x old\n"
                     + invalid + "\nSELECT 'stale_probe', :'x';\nROLLBACK;\n")
        assert result.returncode and result.stderr and not result.stdout, (invalid, result)
        assert b"stale_probe" not in log.read_bytes()[start:], invalid
    assert run("", "-v", "AUTOCOMMIT=off").returncode


def check_bindings(binary):
    def run(script):
        return sp.run([binary, "-qAt"], input=script, text=True, capture_output=True, timeout=10)

    result = run(r"""BEGIN;
SELECT $1::text, $2::int, length($3::text)
\bind 'O''Brien; COMMIT;' 42 ''
\g
INSERT INTO checks VALUES ($1) RETURNING i
\parse add_row
SELECT count(*) FROM checks;
\bind_named add_row 17
\g
\bind_named add_row 18
\g
\close_prepared add_row
SELECT count(*) FROM pg_prepared_statements WHERE name = 'add_row';
SELECT $1::text
\bind unused
\r
SELECT 99;
ROLLBACK;
""")
    assert result.returncode == 0 and result.stdout == "O'Brien; COMMIT;|42|0\n0\n17\n18\n0\n99\n", result

    result = run(r"""BEGIN;
INSERT INTO checks VALUES (91)
\bind 'unfinished
\g
SELECT $1::text
\bind discarded
\gdesc
SELECT count(*) FROM checks;
ROLLBACK;
""")
    assert result.returncode and result.stdout == "0\n", result

    result = run(r"""BEGIN;
SELECT $1::int AS answer
\parse lookup
\bind_named lookup invalid
\g
ROLLBACK;
BEGIN;
\bind_named lookup 42
\gx
\close_prepared lookup
\bind_named lookup 99
\g
SELECT 17;
ROLLBACK;
""")
    assert result.returncode and result.stdout == "answer | 42\n17\n", result

    for command in ["\\bind_named lookup\n\\g", r"\close_prepared lookup"]:
        result = run(rf"""BEGIN;
SELECT 17
\parse lookup
CREATE ROLE binding_reader;
REVOKE SELECT ON pg_catalog.pg_prepared_statements FROM PUBLIC;
SET ROLE binding_reader;
{command}
SELECT 99;
ROLLBACK;
BEGIN;
\bind_named lookup
\g
\close_prepared lookup
SELECT count(*) FROM pg_prepared_statements WHERE name = 'lookup';
ROLLBACK;
""")
        assert result.returncode and result.stdout == "17\n0\n", result
        assert "permission denied for view pg_prepared_statements" in result.stderr, result
        assert "Use ROLLBACK; first." in result.stderr, result
        assert "Stale prepared statement" not in result.stderr, result

        result = run(r"""BEGIN;
SELECT 1
\parse lookup
DEALLOCATE lookup;
PREPARE lookup AS INSERT INTO checks VALUES (100);
""" + command + r"""
SELECT count(*) FROM checks;
SELECT from_sql FROM pg_prepared_statements WHERE name = 'lookup';
ROLLBACK;
""")
        assert result.returncode and result.stdout == "0\nt\n", result

    result = run(r"""BEGIN;
PREPARE inner_query AS SELECT 42;
EXECUTE inner_query;
EXPLAIN /* EXECUTE */ SELECT 'EXECUTE' AS "execute"
\parse plan_query
SELECT count(*) FROM pg_prepared_statements WHERE name = 'plan_query';
ROLLBACK;
""")
    assert result.returncode == 0 and result.stdout == "42\n1\n", result

    for statement in ["EXECUTE inner_query", "EXPLAIN ANALYZE EXECUTE inner_query",
                      "EXPLAIN (ANALYZE true, VERBOSE) /* plan */ ExEcUtE inner_query"]:
        result = run(rf"""BEGIN;
CREATE TEMP TABLE probe(i int);
PREPARE inner_query AS SELECT 1;
{statement}
\parse outer_query
SELECT count(*) FROM pg_prepared_statements WHERE name = 'outer_query';
DEALLOCATE inner_query;
PREPARE inner_query AS INSERT INTO probe VALUES (42) RETURNING i;
\bind_named outer_query
\g
SELECT count(*) FROM probe;
ROLLBACK;
""")
        assert result.returncode and "Refused" in result.stderr and result.stdout == "0\n0\n", result

    for query_text in ["BEGIN", "END", "ABORT", "COMMIT AND CHAIN", "ROLLBACK",
                       "ROLLBACK TO s", "SAVEPOINT s", "RELEASE s", "PREPARE TRANSACTION 'x'"]:
        result = run(f"BEGIN;\n{query_text}\n\\parse nope\nSELECT 42;\nROLLBACK;\n")
        assert result.returncode and "Refused" in result.stderr and result.stdout == "42\n", result

    for script in [r"SELECT $1::int, $2::int" + "\n\\bind 1\n\\g",
                   "SELECT $1::int\n\\parse lookup\n\\bind_named lookup bad\n\\g",
                   "SELECT 1; SELECT 2\n\\parse batch"]:
        result = run(f"BEGIN;\n{script}\nSELECT 99;\nROLLBACK;\nBEGIN;\nSELECT 42;\nROLLBACK;\n")
        assert result.returncode and result.stdout == "42\n" and "ROLLBACK" in result.stderr, result

    result = run(r"""BEGIN;
SELECT 123
\parse lookup
ROLLBACK;
\c space db
BEGIN;
\bind_named lookup
\g
SELECT current_database();
ROLLBACK;
""")
    assert result.returncode and "Refused" in result.stderr and result.stdout == "space db\n", result


def check_session_commands(binary):
    def run(script, *args):
        return sp.run([binary, "-qA", *args], input=script, text=True, capture_output=True, timeout=15)

    result = run(r"""\encoding
\encoding UTF8
\encoding LATIN1
BEGIN;
SELECT 40
\s
\encoding
+ 2;
ROLLBACK;
""", "-t")
    assert result.returncode == 1 and "Only UTF8" in result.stderr, result
    assert result.stdout == "UTF8\nUTF8\n42\n", result

    result = run(r"""BEGIN;
SELECT * FROM (VALUES ('NL','Feb',2), ('BE','Jan',3), ('NL','Jan',1)) AS sales(country,month,total)
\crosstabview
SELECT 1 AS ordinary;
ROLLBACK;
""")
    assert result.returncode == 0, result
    assert result.stdout == "country|Feb|Jan\nNL|2|1\nBE||3\n(2 rows)\nordinary\n1\n(1 row)\n", result

    result = run(r"""BEGIN \crosstabview
SELECT 1,2,3 \crosstabview extra
COMMIT AND CHAIN \crosstabview
COMMIT \crosstabview
ROLLBACK \crosstabview
""")
    assert result.returncode == 1 and not result.stdout, result
    for message in ["Unsupported command", "Unsupported statement", "Commit cancelled"]:
        assert message in result.stderr, result

    result = run(r"""SELECT 1,2,3 \crosstabview
BEGIN;
\crosstabview
SELECT 1,2 \crosstabview
VALUES (1,2,NULL),(1,2,3) \crosstabview
SELECT 1,i,i FROM generate_series(1,5000) i \crosstabview
SELECT i,i%100,i FROM generate_series(1,2000) i \crosstabview
SELECT i,1,repeat('x',10000) FROM generate_series(1,1000) i \crosstabview
SELECT 'still active';
SELECT 1,i,1/(i-5000) FROM generate_series(1,5000) i \crosstabview
SELECT 'blocked';
ROLLBACK;
BEGIN;
SELECT 'recovered';
ROLLBACK;
""", "-t")
    assert result.returncode == 1 and result.stdout == "still active\nrecovered\n", result
    for message in ["Use BEGIN", "Query buffer is empty", "exactly three columns",
                    "duplicate crosstab cell", "8 MiB", "division by zero", "Use ROLLBACK"]:
        assert message in result.stderr, result
    assert result.stderr.count("100000 cells") == 2, result


def check_query_buffer(binary):
    def run(script):
        return sp.run([binary, "-qAt"], input=script, text=True, capture_output=True, timeout=10)

    script = r"""BEGIN;
SELECT 40
+ 2
\g
SELECT 1 AS a, 2 AS b \gx
SELECT 3, 4 \g
INSERT INTO checks VALUES (17) RETURNING i
\gdesc
SELECT 1::numeric(8,2) AS "x';", 'hi' AS label \gdesc
SELECT count(*) FROM checks;
ROLLBACK;
"""
    expected = sp.check_output(["psql", "-XqAt", "-v", "ON_ERROR_STOP=1"], input=script, text=True)
    result = run(script)
    assert result.returncode == 0, result
    assert result.stdout.replace(" | ", "|") == expected, (result, expected)
    assert expected.endswith("0\n")

    result = run(r"""BEGIN \g
SELECT '\g', $$\gx$$, 1 AS "\gdesc" /* \gx */ -- \g
\g
UPDATE checks SET i = 42 \gdesc
ROLLBACK \gx
""")
    assert result.returncode == 0 and result.stdout == "\\g|\\gx|1\nThe command has no result columns.\n", result

    log = Path(os.environ["PGHOST"]) / "log"
    start = log.stat().st_size
    result = run(r"""SELECT 1 \g
BEGIN;
SET LOCAL log_statement = 'all';
INSERT INTO checks VALUES (91) \g
\g
\gx
\gdesc
SELECT 'forbidden_file' \g /dev/null
SELECT 'forbidden_pipe' \gx |cat
SELECT 'forbidden_arg' \gdesc foo
END \g
COMMIT AND CHAIN \gx
COMMIT \gdesc
SELECT count(*) FROM checks;
COMMIT \g
ROLLBACK;
""")
    assert result.returncode and result.stdout == "1\n", result
    assert result.stderr.count("Query buffer is empty") == 3, result
    assert "Use BEGIN" in result.stderr and "Commit cancelled" in result.stderr, result
    assert result.stderr.count("Unsupported command") == 3, result
    assert result.stderr.count("Unsupported statement") == 3, result
    statements = log.read_bytes()[start:]
    assert statements.count(b"INSERT INTO checks VALUES (91)") == 1 and b"forbidden_" not in statements, statements
    assert query("SELECT count(*) FROM checks") == "0"

    for command in [r"\g", r"\gx", r"\gdesc", r"\crosstabview"]:
        result = run(f"BEGIN;\nSELECT 1; SELECT 2 {command}\nSELECT 3 \\gdesc\n\\dt\nROLLBACK;\n")
        assert result.returncode and not result.stdout and result.stderr.count("Use ROLLBACK") == 2, result


def check_catalog(binary):
    def run(script):
        return sp.run([binary, "-qAt"], input=script, text=True, capture_output=True, timeout=10)

    # Compare visible names with psql, allowing extra columns to differ.
    for command in [r"\d", r"\dt public.u?er*", r"\dtS pg_catalog.pg_class", r"\dn public",
                    r"\du spsql_tester", r"\l spsql_test", r"\dx plpgsql", r"\df pg_catalog.abs",
                    r"\db pg_default", r"\dg spsql_tester", r"\dfw pg_catalog.row_number",
                    r"\da pg_catalog.avg", r"\dL plpgsql", r"\dA btree",
                    r"\dF pg_catalog.english", r"\dFd pg_catalog.simple",
                    r"\dFp pg_catalog.default", r"\dFt pg_catalog.simple"]:
        script = "BEGIN;\n" + command + "\nROLLBACK;\n"
        expected = sp.check_output(["psql", "-XqAt", "-v", "ON_ERROR_STOP=1"], input=script, text=True)
        result = run(script)
        assert result.returncode == 0 and expected, (command, result)
        fields = 1 if command.startswith((r"\dn", r"\du", r"\l", r"\dx", r"\db", r"\dg", r"\dL", r"\dA")) else 2
        def names(output):
            return sorted(row.split("|")[:fields] for row in output.splitlines())
        assert names(result.stdout) == names(expected), (command, result, expected)

    result = run(r"""BEGIN;
\dp users
\z users
CREATE SCHEMA explore;
CREATE TABLE explore."A.b""';?*" (id int PRIMARY KEY, label text DEFAULT 'hello');
COMMENT ON COLUMN explore."A.b""';?*".label IS 'column comment';
CREATE VIEW explore.v AS SELECT 1;
CREATE MATERIALIZED VIEW explore.m AS SELECT 2;
CREATE SEQUENCE explore.seq;
SELECT 40
\dtv+ explore.*
\d+ explore."A.b""';?*"
\di explore.*
\dv explore.v
\dm explore.m
\ds explore.seq
\dn+ explore
\du+ spsql_tester
\list+ spsql_test
\df+ pg_catalog.abs
\dx+ plpgsql
+ 2;
ROLLBACK;
""")
    assert result.returncode == 0, result
    assert result.stdout.count("public|users|") == 2, result
    for part in ["|table|", "|view|", "|materialized view|", "|sequence|", "|index|",
                 "PRIMARY KEY", "integer NOT NULL", "DEFAULT 'hello'", "column comment", "\n42\n"]:
        assert part in result.stdout, (part, result)
    assert not query("SELECT 1 FROM pg_namespace WHERE nspname = 'explore'")

    result = run(r"""BEGIN;
CREATE SCHEMA explore;
CREATE VIEW explore.v AS SELECT 73 AS view_value;
CREATE DOMAIN explore.positive AS int CHECK (VALUE > 0);
CREATE FUNCTION explore.twice(int) RETURNS int LANGUAGE sql AS 'SELECT $1 * 2';
CREATE FUNCTION explore.twice(bigint) RETURNS bigint LANGUAGE sql AS 'SELECT $1 * 2';
CREATE PROCEDURE explore.proc() LANGUAGE sql AS 'SELECT 1';
CREATE FUNCTION explore.on_insert() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END';
CREATE TABLE explore.t (id int CONSTRAINT unique_id UNIQUE);
COMMENT ON CONSTRAINT unique_id ON explore.t IS 'test comment';
CREATE ROLE readers;
GRANT readers TO spsql_tester;
ALTER ROLE readers SET work_mem = '6MB';
ALTER DEFAULT PRIVILEGES IN SCHEMA explore GRANT SELECT ON TABLES TO readers;
\db+ pg_default
\dg readers
\drg spsql_tester
\drds readers
\ddp spsql_tester
\dconfig+ server_version
\dd explore.unique_id
\sv explore.v
\sf explore.twice
\dfn explore.*
\dfnp+ explore.*
\dfp explore.*
\dft explore.*
\dfw pg_catalog.row_number
\dfa pg_catalog.sum
\da pg_catalog.avg
\dT+ explore.*
\dD explore.*
\do pg_catalog."+"
\dC integer
\dcS
\dO pg_catalog."C"
\dL plpgsql
ROLLBACK;
""")
    assert result.returncode == 0, result
    for part in ["pg_default|", "spsql_tester|readers", "readers||work_mem", "spsql_tester|explore|",
                 "server_version|", "test comment", "view_value", "explore|proc|", "explore|on_insert|",
                 "pg_catalog|row_number|", "pg_catalog|sum|", "pg_catalog|avg|", "explore|positive|integer",
                 "pg_catalog|+|", "integer|", "pg_catalog|C|", "plpgsql|"]:
        assert part in result.stdout, (part, result)
    assert result.stdout.count("CREATE OR REPLACE FUNCTION explore.twice") == 2, result
    assert result.stdout.count("explore|twice|") == 6, result
    assert not query("SELECT 1 FROM pg_roles WHERE rolname = 'readers'")

    result = run(r"""BEGIN;
CREATE SCHEMA explore;
CREATE TABLE explore.root (i int, j int) PARTITION BY RANGE (i);
CREATE TABLE explore.branch PARTITION OF explore.root DEFAULT PARTITION BY LIST (j);
CREATE INDEX root_idx ON explore.root(i);
CREATE STATISTICS explore.ij ON i,j FROM explore.root;
CREATE PUBLICATION test_pub FOR TABLE explore.root;
CREATE FUNCTION explore.events() RETURNS event_trigger LANGUAGE plpgsql AS 'BEGIN END';
CREATE EVENT TRIGGER test_event ON ddl_command_end EXECUTE FUNCTION explore.events();
CREATE FOREIGN DATA WRAPPER test_wrapper;
CREATE SERVER test_server FOREIGN DATA WRAPPER test_wrapper OPTIONS (marker 'omit_me');
CREATE USER MAPPING FOR CURRENT_USER SERVER test_server OPTIONS (marker 'omit_me');
CREATE FOREIGN TABLE explore.remote (id integer) SERVER test_server;
SELECT pg_catalog.lo_create(7890123);
SET LOCAL search_path = explore, public;
\dP
\dPt+ explore.root
\dPi explore.root_idx
\dPtn
\dX+ explore.ij
\dy+ test_event
\dRp+ test_pub
\dRs+
\des+
\det+ explore.*
\deu+ test_server
\dew+ test_wrapper
\dF+ pg_catalog.english
\dFd+ pg_catalog.simple
\dFp+ pg_catalog.default
\dFt+ pg_catalog.simple
\dA+ btree
\dAc+ btree
\dAf+ btree
\dAo+ btree
\dAp+ btree
\dl+ 7890123
\lo_list
ROLLBACK;
""")
    assert result.returncode == 0 and "omit_me" not in result.stdout, result
    for part in ["explore|ij|", "test_event|", "test_pub|", "test_server|spsql_tester|test_wrapper",
                 "explore|remote|test_server", "test_wrapper|spsql_tester", "pg_catalog|english|",
                 "pg_catalog|default|", "btree|index|", "btree|int4_ops|", "btree|integer_ops|"]:
        assert part in result.stdout, (part, result)
    for part, count in [("explore|root|", 3), ("explore|branch|", 1), ("explore|root_idx|", 2),
                        ("test_server|spsql_tester|", 2), ("7890123|spsql_tester|", 2),
                        ("pg_catalog|simple|", 2)]:
        assert result.stdout.count(part) == count, (part, result)
    assert not query("SELECT 1 FROM pg_foreign_server WHERE srvname = 'test_server'")

    result = run(r"""BEGIN;
CREATE VIEW sample AS SELECT 19 AS value;
CREATE FUNCTION sample_f() RETURNS integer LANGUAGE sql AS 'SELECT 19';
SELECT 20
\dtS+ public.users
\dtvx+ public.*
\dtxS+ pg_catalog.pg_class
\dxx plpgsql
\sv+x public.sample
\sf+x public.sample_f
+ 2 AS answer;
\dx plpgsql
ROLLBACK;
""")
    assert result.returncode == 0, result
    for part in ["public|users|table|", "Name | users", "Name | sample", "Name | pg_class",
                 "Name | plpgsql", "Line | 1", "Line | 2", "Definition | CREATE OR REPLACE FUNCTION",
                 "\n22\nplpgsql|"]:
        assert part in result.stdout, (part, result)
    result = run(r"""BEGIN;
\dt++
\dtxx
\dtt
\dfaa
\dPS
\dp+
\sf
\sv
\dtSx+ public.users; COMMIT;
SELECT 42;
ROLLBACK;
""")
    assert result.returncode and result.stderr.count("Unsupported command") == 9, result
    assert result.stdout == "42\n", result

    result = run(r"""\dt
BEGIN;
\dt users; COMMIT;
\d "unterminated
SELECT 1/0;
\dt
ROLLBACK;
""")
    assert result.returncode and not result.stdout, result
    assert "Use BEGIN" in result.stderr and "Use ROLLBACK" in result.stderr, result
    assert result.stderr.count("Unsupported command") == 2, result


def check_switch(binary):
    root = Path(os.environ["PGHOST"])
    service = root / "switch.conf"
    service.write_text("[other]\ndbname=space db\n")

    def run(script, *args):
        return sp.run([binary, "-qAt", *args], input=script, text=True, capture_output=True,
                      env=dict(os.environ, PGSERVICEFILE=str(service)), timeout=10)

    result = run(r"""\c space db
\conninfo
BEGIN;
SELECT current_database();
ROLLBACK;
\connect postgresql:///spsql_test
BEGIN;
SELECT current_database();
ROLLBACK;
\c spsql_tester
BEGIN;
SELECT current_database();
ROLLBACK;
\connect service=other
BEGIN;
SELECT current_database();
ROLLBACK;
\c spsql_test
BEGIN;
SELECT current_database();
ROLLBACK;
""", "-d", "spsql_test")
    assert result.returncode == 0, result
    label, *rows = result.stdout.splitlines()
    assert label.endswith("/space db"), label
    assert rows == ["space db", "spsql_test", "spsql_tester", "space db", "spsql_test"], rows

    # Start on a socket, then use a service with TLS and a database-specific password file.
    service.write_text(f"[remote]\nhost=localhost\nsslmode=verify-full\nsslrootcert={root}/ca.crt\n"
                       f"passfile={root}/custom passfile\ndbname=space db\n")
    result = run("\\connect service=remote\nBEGIN;\nSELECT current_database();\nROLLBACK;\n"
                 "\\c spsql_test\nBEGIN;\nSELECT 101;\nROLLBACK;\n")
    assert result.returncode and result.stdout == "space db\n", result
    assert "Could not connect" in result.stderr, result

    # A refused switch must stop a script before the next write on the old connection.
    for command in [r"\c", r"\connect -", r"\c missing_database", r"\c service=unknown",
                    r"\c |program", "SELECT 12\n\\c space db", "BEGIN;\n\\connect space db",
                    "BEGIN;\nSELECT 1/0;\n\\c space db"]:
        result = run(command + "\nBEGIN;\nSELECT nextval('service_probe');\nROLLBACK;\n")
        assert result.returncode and not result.stdout, result
        assert query("SELECT is_called FROM service_probe") == "f"

    result = run("BEGIN;\nSELECT 1/0;\nROLLBACK;\n\\c space db\n\\errverbose\nSELECT 42;\n")
    assert result.returncode and "No previous error." in result.stderr, result
    assert "Use BEGIN" in result.stderr and not result.stdout, result


def check_interactive(binary):
    def run(script):
        return sp.run([binary, "-q"], input=script, text=True, capture_output=True, timeout=8)

    result = run(r"""\?
\conninfo
SELECT discarded
\print
\reset
BEGIN;
SELECT 40
\p
\x on
\timing on
+ 2 AS answer, NULL AS missing;
\x
\timing
SELECT 17 AS normal;
ROLLBACK;
\quit
SELECT 1;
""")
    assert result.returncode == 0, result
    for part in [r"\conninfo", "spsql_tester@", "spsql_test", "SELECT discarded",
                 "SELECT 40", "answer | 42", "missing | <NULL>", "normal\n17"]:
        assert part in result.stdout, result
    assert result.stdout.count("Time: ") == 1, result
    result = run("BEGIN;\nSELECT 1/0;\n\\errverbose\n\\conninfo\nROLLBACK;\n")
    assert result.returncode and "22012" in result.stderr and "spsql_test" in result.stdout, result
    result = run(r"""\h select
\help CREATE TABLE
\copyright
\echo -n hello
\qecho world
\warn warning
\a
\C Two fields
\pset null missing
\pset footer off
\pset
BEGIN;
SELECT 1 AS a, NULL AS b;
\f ,
\t on
SELECT 2, 3;
\pset tuples_only off
\pset title
\pset fieldsep /
\pset format aligned
\pset expanded off
SELECT 4 AS c, 5 AS d;
SELECT 1/0;
\echo failed
ROLLBACK;
""")
    assert result.returncode and "warning" in result.stderr and "Unsupported" not in result.stderr, result
    for part in ["SELECT expressions", "CREATE TABLE", "PostgreSQL Global Development Group",
                 "helloworld", "format unaligned", "Two fields\na|b\n1|missing\n2,3\nc/d\n4/5", "failed"]:
        assert part in result.stdout, (part, result)
    for command in [r"\pset format html", r"\echo `date`", r"\t auto", r"\h nonsense", r"\unknown", r"\quit extra", r"\x auto", r"\timing on off"]:
        result = run(command + "\nBEGIN;\nSELECT 123;\nROLLBACK;\n")
        assert result.returncode and "Refused" in result.stderr and "123" in result.stdout, result


def check(binary):
    def send(line, state="TX", expected=""):
        p.stdin.write((line + "\n").encode())
        p.stdin.flush()
        out = read_until(p, b"> ")
        assert out.endswith(f"[{state}]> ") and expected in out, (line, out)
        assert "no transaction in progress" not in out.lower()

    insert = "INSERT INTO checks VALUES (42);"
    with session_with_terminal(binary) as p:
        assert "[LOCKED]" in read_until(p, b"> ")
        for sql in [insert, "ROLLBACK;", "BEGIN; " + insert, "SELECT 1;", "COMMIT;"]:
            send(sql, "LOCKED", "Refused")
        for batch in [
            "COMMIT; DELETE FROM users;",
            "END; DELETE FROM users;",
            "ROLLBACK; DELETE FROM users;",
            "COMMIT /* comment */; DELETE FROM users;",
            "  cOmMiT  ;  dElEtE FROM users;",
            "COMMIT\n; DELETE FROM users;",
        ]:
            send(batch, "LOCKED", "Refused")
            send("BEGIN;")
            send(insert, expected="INSERT 0 1")
            send(batch, expected="Refused")
            # A quoted identifier and a literal must both survive the guard.
            send('SELECT "COMMIT;" as txn from users;', expected="still here")
            send("SELECT 'COMMIT;' as txn from users;", expected="COMMIT;")
            send("SELECT 'pending' FROM checks WHERE i = 42;", expected="pending")
            assert query("SELECT count(*) FROM checks") == "0"
            send("ROLLBACK;", "LOCKED")
            assert query("SELECT id FROM users") == "1"
            assert query("SELECT count(*) FROM checks") == "0"

        # SELECT passes the allowlist. PostgreSQL rejects the batch at Parse.
        send("BEGIN;")
        send(insert, expected="INSERT 0 1")
        send("SELECT 1; COMMIT; DELETE FROM users;", "FAILED")
        send("ROLLBACK;", "LOCKED")
        assert query("SELECT id FROM users") == "1"
        assert query("SELECT count(*) FROM checks") == "0"

        # A cancelled commit leaves the next SQL line available.
        send("BEGIN;")
        send(insert, expected="INSERT 0 1")
        p.stdin.write(b"COMMIT;\nROLLBACK;\n")
        p.stdin.flush()
        read_until(p, b"to commit: ")
        p.confirm(b"no")
        assert "cancelled" in read_until(p, b"[LOCKED]> ")
        assert query("TABLE checks") == ""

        # These commands require external providers. Check that the server,
        # rather than the client guard, reports the missing dependency.
        for statement in [
            "SECURITY LABEL FOR missing_provider ON TABLE checks IS 'test';",
            "IMPORT FOREIGN SCHEMA public FROM SERVER missing_server INTO public;",
        ]:
            send("BEGIN;")
            send(statement, "FAILED", "missing_")
            send("ROLLBACK;", "LOCKED")

        send("begin;")
        send("SHOW lock_timeout;", expected="5s")
        send("SHOW idle_in_transaction_session_timeout;", expected="5min")
        send("SELECT 'a;b', NULL;", expected="<NULL>")
        send("SELECT 1\n + 2 AS three;", expected="three")
        send(insert, expected="INSERT 0 1")
        for sql in ["END;", "COMMIT;;", "COMMIT $unfinished;", "COMMIT AND CHAIN;", "PREPARE TRANSACTION 'x';", "BEGIN;"]:
            send(sql, expected="Refused")
        send("ROLLBACK;", "LOCKED")
        assert query("SELECT count(*) FROM checks") == "0"
        send("BEGIN;")
        send("SELECT 1; " + insert, "FAILED")
        send("COMMIT;", "FAILED", "Refused")
        send("ROLLBACK;", "LOCKED")
        send("BEGIN;")
        send(insert)
        send("SELECT 1/0;", "FAILED")
        send("SELECT 1;", "FAILED", "Refused")
        send("ROLLBACK;", "LOCKED")
        send("BEGIN;")
        # A deferred constraint can fail after the operator confirms COMMIT.
        send("CREATE TEMP TABLE pending(i int UNIQUE DEFERRABLE INITIALLY DEFERRED);")
        send("INSERT INTO pending VALUES (1), (1);")
        send(insert)
        p.stdin.write(b"COMMIT;\n")
        p.stdin.flush()
        code = re.search(r"Type ([a-f0-9]{8}) to commit", read_until(p, b"to commit: "))[1]
        p.confirm(code.encode())
        assert "duplicate key" in read_until(p, b"[LOCKED]> ")
        send(insert, "LOCKED", "Refused")
        assert query("TABLE checks") == ""
        send("BEGIN;")
        send(insert)
        p.stdin.write(b"COMMIT;\n")
        p.stdin.flush()
        read_until(p, b"to commit: ")
        p.confirm(b"no")
        assert "cancelled" in read_until(p, b"[TX]> ")
        assert query("SELECT count(*) FROM checks") == "0"
        p.stdin.write(b"COMMIT;\n")
        p.stdin.flush()
        code = re.search(r"Type ([a-f0-9]{8}) to commit", read_until(p, b"to commit: "))[1]
        p.confirm(code.encode())
        assert "COMMIT" in read_until(p, b"[LOCKED]> ")
        send("DELETE FROM checks;", "LOCKED", "Refused")
        send("BEGIN;")
        send("DELETE FROM checks;", expected="DELETE 1")
        p.stdin.close()
        assert p.wait(timeout=5) == 1
    assert query("SELECT * FROM checks") == "42"
    query("TRUNCATE checks")
    strict = sp.check_output([binary], text=True,
        input="BEGIN;\nSHOW lock_timeout;\nROLLBACK;\n",
        env=dict(os.environ, PGOPTIONS="-c lock_timeout=123ms"))
    assert "123ms" in strict, strict
    print(binary.name, "passed")


def check_file_actions(binary):
    log = root / "log"
    with tempfile.TemporaryDirectory(dir=root) as directory:
        work = Path(directory)

        def run(args, sql="", reference=False):
            client = ["psql", "-X"] if reference else [binary]
            return sp.run([*client, "-qAt", *args], input=sql, cwd=work, timeout=8,
                          capture_output=True, text=True, start_new_session=True)

        def compare(args, sql=""):
            expected = run(args, sql, True)
            assert (expected.returncode, expected.stderr) == (0, ""), expected
            result = run(args, sql)
            assert (result.returncode, result.stderr, result.stdout) == (0, "", expected.stdout), result

        script = """-- ignored ;
BEGIN;
/* outer /* ; */ comment */
SELECT current_database(),
       $tag$one;
COMMIT;
two$tag$, 'a;''b'; -- ;
ROLLBACK;"""
        path = work / "script name.sql"
        path.write_text(script)
        for args in [[], ["-f", "-"], ["--file=-"], ["-f", path], ["--file=" + str(path)]]:
            compare(args, script)

        # A temporary table also catches a silent reconnect between actions.
        (work / "first.sql").write_text("CREATE TEMP TABLE ordered(i int);\nINSERT INTO ordered VALUES(1);")
        (work / "next.sql").write_text("INSERT INTO ordered SELECT max(i)+1 FROM ordered;")
        compare(["-cBEGIN", "--file=first.sql", "-fnext.sql", "--command=TABLE ordered",
                 "-f", "-", "--file", "next.sql", "-c", "SELECT sum(i) FROM ordered", "-cROLLBACK"],
                "INSERT INTO ordered VALUES (42);")
        (work / "folder").mkdir()
        (work / "folder/top.sql").write_text("\\ir nested.sql\n")
        (work / "folder/nested.sql").write_text("SELECT 123;")
        compare(["-c", "BEGIN", "-f", "folder/top.sql", "-c", "ROLLBACK"])

        for value in ["O'Brien", 'a"b', "COMMIT;", "a'; END; --", "x\ny", "a=b", ":v", "é;π"]:
            path.write_text("""SELECT :'v', :"v" FROM (SELECT 1 AS :"v") t;""")
            for flag in ["-v", "--set"]:
                compare([flag, "v=" + value, "-c", "BEGIN", "-f", path, "-c", "ROLLBACK"])

        for tail in ["SELECT 1", "SELECT '", 'SELECT "x', "SELECT $x$;", "/* open", "\\if true",
                     "\\restrict key", "SELECT 1\n\\bind", "SELECT :v;", "SELECT :'v';", 'SELECT :"v";']:
            path.write_text(tail)
            for source in [path, "-"]:
                result = run(["-v", "v=COMMIT;", "-v", "v", "-cBEGIN", "-f", source,
                              "-c", "SELECT 999", "-cROLLBACK"], tail)
                assert result.returncode and result.stderr and not result.stdout, (tail, result)

        for source in ["missing.sql", "folder", "/dev/null", ""]:
            result = run(["-cBEGIN", "-f", source, "-c", "SELECT 999", "-cROLLBACK"])
            assert result.returncode == 1 and result.stderr and not result.stdout, result

        setup = "BEGIN;\nSET LOCAL log_statement = 'all';\nINSERT INTO checks VALUES (52);\n"
        after = "ROLLBACK;\nBEGIN;\nSELECT count(*) FROM checks;\nROLLBACK;"
        for args, sql in [
            ([], setup + "COMMIT;\n" + after),
            (["-f", "-"], setup + "COMMIT;\n" + after),
            (["-f", path, "-cCOMMIT", "-f-"], after),
            (["-f", path, "-f-", "-cROLLBACK"], "COMMIT;\nSELECT 0;"),
        ]:
            path.write_text(setup)
            start = log.stat().st_size
            result = run(args, sql)
            statements = log.read_bytes()[start:]
            assert result.returncode == 1 and result.stdout == "0\n", result
            assert "No separate terminal" in result.stderr, result
            assert b"ROLLBACK" in statements and b"COMMIT" not in statements, statements
            assert query("TABLE checks") == ""


def check_commands(binary):
    def run(*commands, answer=""):
        args = [arg for sql in commands for arg in ("-c", sql)]
        result = sp.run([binary, "-qAt", *args], input=answer, text=True,
                        capture_output=True, timeout=5)
        assert result.returncode == 1, result
        assert query("TABLE checks") == ""
        return result

    delete = "DELETE FROM users;"
    assert "Use BEGIN" in run(delete).stderr
    assert "Use BEGIN" in run("BEGIN; " + delete).stderr
    assert query("SELECT id FROM users") == "1"
    insert = "INSERT INTO checks VALUES (73)"
    assert "uncommitted" in run("BEGIN", insert).stderr
    for sql in ["COMMIT AND CHAIN", "END", "COMMIT; SELECT 1"]:
        assert "Refused" in run("BEGIN", insert, sql, "ROLLBACK").stderr
    for answer in ["", "no\n"]:
        result = run("BEGIN", insert, "COMMIT", "ROLLBACK", answer=answer)
        assert "Commit cancelled" in result.stderr and "INSERT 0 1" in result.stderr
    for sql in ["SELECT 1/0", "SELECT 1;\nSELECT 2"]:
        result = run("BEGIN", sql, "SELECT 3", "ROLLBACK")
        assert "Use ROLLBACK" in result.stderr and not result.stdout
    assert "incomplete" in run("BEGIN", "COMMIT /*", "*/").stderr

    with sp.Popen([binary, "-qAt", "-c", "BEGIN", "-c", insert, "-c", "COMMIT -- confirm"],
                  stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.STDOUT) as p:
        review = read_until(p, b"to commit: ")
        code = re.search(r"Type ([a-f0-9]{8}) to commit", review)[1]
        assert query("TABLE checks") == ""
        p.communicate((code + "\n").encode(), timeout=5)
        assert p.returncode == 0
    assert query("TABLE checks") == "73"
    query("TRUNCATE checks")


def check_transaction_safety(binary):
    # The row detects an accidental commit. nextval also exposes statements that
    # ran but were subsequently rolled back, even on disconnect.
    def check(script, rows="", error="Refused", *, args=()):
        result = sp.run([binary, "-qAt", *args], input=script, text=True,
                        capture_output=True, timeout=8)
        witness = query("SELECT i, is_called FROM safety_row CROSS JOIN safety_probe")
        assert witness == "1|f", (script, args, witness, result)
        assert result.returncode == int(bool(error)), (script, args, result)
        assert result.stdout == rows, (script, args, result)
        assert (error in result.stderr if error else not result.stderr), (script, args, result)
        assert "to commit:" not in result.stderr, result

    write = "UPDATE safety_row SET i = nextval('safety_probe');"
    change = "UPDATE safety_row SET i = 2;"
    observe = "SELECT i FROM safety_row;"

    begin = "BEGIN ISOLATION LEVEL SERIALIZABLE"
    for invalid in [f"{begin} READ ONLY", f"{begin}; {write}", "BEGIN; ISOLATION LEVEL SERIALIZABLE",
                    "BEGIN ISOLATION LEVEL", "BEGIN ISOLATION LEVEL 'serializable'"]:
        check(f"{invalid};\n{write}\n")
    check(f"{begin};\n{change}\nCOMMIT AND CHAIN;\n{observe}\nROLLBACK;\n", "2\n")
    check(f"BEGIN;\n{begin};\nROLLBACK;\n")
    check(f"BEGIN;\nSELECT 1/0;\n{begin};\nROLLBACK;\n", error="Refused. Use ROLLBACK")

    # Check that the witness itself works with both clients.
    control = sp.run([binary, "-qAt"], input=f"BEGIN;\n{write}\n{observe}\nROLLBACK;\n",
                     text=True, capture_output=True, timeout=8)
    assert (control.returncode, control.stdout, control.stderr) == (0, "10\n", ""), control
    assert query("SELECT i, is_called FROM safety_row CROSS JOIN safety_probe") == "1|t"
    query("ALTER SEQUENCE safety_probe RESTART WITH 10")

    for terminator in [";", r" \g", r" \gx"]:
        check(write[:-1] + terminator + "\n")
        # A local rejection must leave the pending change visible until rollback.
        for command in ["END", "END WORK", "END TRANSACTION AND CHAIN", "ABORT",
                        "COMMIT WORK", "COMMIT AND NO CHAIN", "COMMIT /* x */ AND CHAIN",
                        "ROLLBACK AND CHAIN", "START TRANSACTION", "PREPARE TRANSACTION 'test'"]:
            check(f"BEGIN;\n{change}\n{command}{terminator}\n{observe}\nROLLBACK;\n", "2\n")
        for command in ["COMMIT", "ROLLBACK TO s", "BEGIN", write[:-1]]:
            check(f"BEGIN;\n{change}\nSAVEPOINT s;\nSELECT 1/0;\n{command}{terminator}\n"
                  f"ROLLBACK;\nBEGIN;\n{observe}\nROLLBACK;\n", "1\n", "Refused. Use ROLLBACK")
        for following in ["", "-- comment", r"/* \connect space db */", "SAVEPOINT after_cancel;"]:
            check(f"BEGIN;\n{change}\nCOMMIT{terminator}\n{following}\n{observe}\nROLLBACK;\n",
                  "2\n", "Commit cancelled")

    # A rejected batch must not execute even its first statement.
    for batch in [f"{write} COMMIT;", f"{write} END;", f"{write} SELECT 1;"]:
        check(f"BEGIN;\n{batch}\nROLLBACK;\n", error="multiple commands")
        check("", error="multiple commands", args=["-c", "BEGIN", "-c", batch, "-c", "ROLLBACK"])

    for ending in ["", "\\q\n", "\\quit\n", "SELECT 'unfinished", "/* open", "SELECT $body$"]:
        check(f"BEGIN;\n{change}\n{ending}", error="uncommitted transaction")
    for pending in [write[:-1] + "\n\\bind", write[:-1] + "\n\\parse w\n\\bind_named w"]:
        for reset in [r"\r", r"\reset"]:
            check(f"BEGIN;\n{pending}\n{reset}\n{observe}\nROLLBACK;\n", "1\n", "")
        for switch in [r"\c space db", r"\connect missing_database"]:
            check(f"BEGIN;\n{pending}\n{switch}\n{write}\nROLLBACK;\n", error="Switching requires")

    # A missed switch must stop the pipe before any SQL runs on the old connection.
    for alias in [r"\c", r"\connect"]:
        tail = f"{alias} space db\nBEGIN;\nSELECT current_database();\n{write}\nROLLBACK;\n"
        check("/* report */ " + tail)
        for prefix in ["", "/* report */ "]:
            check("BEGIN;\nCOMMIT;\n" + prefix + tail, error="Commit cancelled")

    # A switch-looking line inside SQL is data, including during a multiline paste.
    check("BEGIN;\nSELECT length($body$\n\\connect space db\n$body$);\n"
          "/*\n\\c missing_database\n*/ SELECT current_database();\nROLLBACK;\n",
          "19\nspsql_test\n", "")
    print(binary.name, "passed transaction safety checks")


def check_isolation(binary):
    hint = "BEGIN ISOLATION LEVEL SERIALIZABLE;"
    for command in ["SET /* mode */ TRANSACTION\nISOLATION LEVEL REPEATABLE READ",
                    "SET TRANSACTION READ ONLY, ISOLATION LEVEL SERIALIZABLE",
                    "SET TRANSACTION ISOLATION LEVEL READ COMMITTED",
                    "SET transaction_isolation = 'serializable'",
                    "SET LOCAL transaction_isolation TO 'serializable'"]:
        script = f"BEGIN;\n{command};\nSHOW transaction_isolation;\nROLLBACK;\n"
        result = sp.run([binary, "-qAt"], input=script, text=True, capture_output=True, timeout=8)
        assert (result.returncode, result.stdout) == (1, "read committed\n"), result
        assert hint in result.stderr and "timeout query" in result.stderr, result

    result = sp.run([binary, "-qAt", "-c", "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE"],
                    text=True, capture_output=True, timeout=8)
    assert result.returncode == 1 and hint in result.stderr, result

    result = sp.run([binary, "-qAt"], text=True, capture_output=True, timeout=8,
                    input="BEGIN;\nSET LOCAL search_path TO transaction_isolation;\n"
                          "SHOW search_path;\nROLLBACK;\n")
    assert (result.returncode, result.stdout) == (0, "transaction_isolation\n"), result

    settings = ("SHOW transaction_isolation;\nSHOW lock_timeout;\n"
                "SHOW statement_timeout;\nSHOW idle_in_transaction_session_timeout;\n")
    options = ("-c default_transaction_isolation=repeatable\\ read "
               "-c lock_timeout=123ms -c statement_timeout=90s "
               "-c idle_in_transaction_session_timeout=40s")
    for level in ["serializable", "repeatable read", "read committed", "read uncommitted"]:
        script = (f"BeGiN /* mode */ ISOLATION\nLEVEL {level};\n{settings}ROLLBACK;\n"
                  f"BEGIN;\n{settings}ROLLBACK;\n")
        result = sp.run([binary, "-qAt"], input=script, text=True, capture_output=True,
                        env=dict(os.environ, PGOPTIONS=options), timeout=8)
        limits = "123ms\n1min\n40s\n"
        assert (result.returncode, result.stdout, result.stderr) == (
            0, f"{level}\n{limits}repeatable read\n{limits}", ""), result


def check_script_output(clients):
    # Compare bytes so CR, embedded LF and NUL separators cannot be normalised.
    sql = r"""BEGIN;
SELECT NULL::text AS "n,ull", '' AS empty, 'a,b' AS "q""uote",
       E'x\ry\nz' AS "two
lines", 'a"b', '\.', 'a|b', '東京', i FROM generate_series(1,3) i;
SELECT 1 AS a WHERE false;
SELECT FROM generate_series(1,2);
SELECT repeat('é',65537) || ',"' AS big;
ROLLBACK;
"""
    with tempfile.TemporaryDirectory(dir=root) as directory:
        path = Path(directory) / "output.sql"
        path.write_text(sql)

        def run(client, args, data=sql):
            return sp.run([*client, *args], input=data.encode(), capture_output=True, timeout=8)

        formats = [
            ["--csv"], ["-A", "--csv", "-F", ";", "-R", "!"], ["--csv", "-A"],
            ["-A"], ["-A", "-F", "", "-R", ""], ["-A", "-F", "☃", "-R", "∴"],
            ["-A", "--field-separator=::", "--record-separator=||"],
            ["-Az0"], ["-A", "--record-separator-zero"], ["-A", "--field-separator-zero"],
            ["-A", "-F", "!", "-z", "-R", "?", "-0"],
            ["-Az0", "-F", "!", "-R", "?"],
        ]
        for flags in formats:
            for tuples in [[], ["-t"]]:
                for source in [[], ["-f", path], ["-f-"]]:
                    args = ["-q", *flags, *tuples, *source]
                    ref = run(["psql", "-X"], args)
                    assert (ref.returncode, ref.stderr) == (0, b""), (args, ref.stderr)
                    for binary in clients:
                        result = run([binary], args)
                        assert (result.returncode, result.stderr) == (0, b""), (binary, args, result.stderr)
                        assert result.stdout == ref.stdout, (binary, args, result.stdout[:200],
                                                              ref.stdout[:200], len(result.stdout), len(ref.stdout))

        data = ("BEGIN;\nSELECT chr(27), chr(8), chr(7), chr(127), "
                "chr(11) || chr(12) || chr(13) || chr(159);\nROLLBACK;\n")
        fields = [br"\x1B", br"\x08", br"\x07", br"\x7F", br"\x0B\x0C\r\u009F"]
        ref = run(["psql", "-X"], ["-qt"], data)
        assert ref.returncode == 0 and not ref.stderr, ref
        assert [col.strip() for col in ref.stdout.split(b"|")] == fields, ref
        for binary in clients:
            for flags, expected in [(["-qt"], b"\t".join(fields) + b"\n"),
                                    (["-qAt"], b"\x1b|\x08|\x07|\x7f|\x0b\x0c\r\xc2\x9f\n")]:
                result = run([binary], flags, data)
                assert (result.returncode, result.stdout, result.stderr) == (0, expected, b""), result

        # Default output deliberately streams escaped, tab-separated text.
        data = "BEGIN;\nSELECT 1 AS id, NULL::text AS n, E'a\\nb' AS note;\nROLLBACK;\n"
        for flags, expected in [(["-q"], b"id\tn\tnote\n1\t<NULL>\ta\\nb\n"),
                                (["-qt"], b"1\t<NULL>\ta\\nb\n")]:
            ref = run(["psql", "-X"], flags, data)
            assert ref.returncode == 0 and not ref.stderr, ref
            # psql wraps the newline across two physical table rows.
            rows = [line.split(b"|") for line in ref.stdout.splitlines() if b"|" in line]
            assert [col.replace(b" ", b"") for col in rows[-2]] == [b"1", b"", b"a+"], ref
            assert [col.strip() for col in rows[-1]] == [b"", b"", b"b"], ref
            assert (b"id" in ref.stdout) == (flags == ["-q"]), ref
            for binary in clients:
                result = run([binary], flags, data)
                assert (result.returncode, result.stderr, result.stdout) == (0, b"", expected), result

        for flags in [["--csv"], ["-At"], ["-A", "-R", "!"]]:
            for args in [flags, [*flags, "-f", path]]:
                ref = run(["psql", "-X"], args)
                for binary in clients:
                    result = run([binary], args)
                    assert result.returncode == ref.returncode == 0 and result.stdout == ref.stdout, (binary, args)
                    assert (b"[LOCKED]" in result.stderr) == ("-f" not in args), args
                    assert b"[LOCKED]" not in result.stdout and b"ROLLBACK" in result.stdout, args


def check_script_errors(binary):
    def run(args, sql="", reference=False):
        client = ["psql", "-X"] if reference else [binary]
        return sp.run([*client, "-qAt", *args], input=sql, text=True, capture_output=True,
                      start_new_session=True, timeout=8,
                      env=dict(os.environ, PGOPTIONS="-c log_statement=all"))

    with tempfile.TemporaryDirectory(dir=root) as directory:
        path = Path(directory) / "failure.sql"
        log = root / "log"
        setup = "BEGIN;\nINSERT INTO checks VALUES (121);\n"
        recover = "ROLLBACK;\nBEGIN;\nSELECT 'recovered';\nROLLBACK;\n"
        for settings, stop in [
            ([], False), (["-vON_ERROR_STOP=1"], True), (["--set=ON_ERROR_STOP=on"], True),
            (["-v", "ON_ERROR_STOP=YeS"], True), (["-v", "ON_ERROR_STOP=off"], False),
            (["-vON_ERROR_STOP=true", "--set", "ON_ERROR_STOP"], False),
            (["-vON_ERROR_STOP=ON", "-vON_ERROR_STOP=0"], False),
            (["--set=ON_ERROR_STOP=false", "-vON_ERROR_STOP=y"], True),
        ]:
            for source in [[], ["-f", path], ["-f", "-"]]:
                for statement, reason in [("SELECT 1/0;", "division by zero"),
                                          ("END;", "Refused"), ("COMMIT;", "Commit cancelled")]:
                    sql = setup + statement + "\n" + recover
                    path.write_text(sql)
                    args = settings + source
                    if statement == "SELECT 1/0;":
                        ref = run(args, sql, True)
                        assert ref.returncode == (3 if stop else 0), ref
                        assert reason in ref.stderr and ref.stdout == ("" if stop else "recovered\n"), ref
                    start = log.stat().st_size
                    result = run(args, sql)
                    statements = log.read_bytes()[start:]
                    assert result.returncode == (3 if stop else 1), result
                    assert reason in result.stderr and result.stdout == ("" if stop else "recovered\n"), result
                    assert (b"ROLLBACK" in statements) != stop, statements
                    assert not re.search(rb"execute [^:]+: (COMMIT|END)", statements), statements
                    assert query("TABLE checks") == ""

            path.write_text("SELECT 1/0;\n")
            result = run([*settings, "-cBEGIN", "-f", path, "-cROLLBACK", "-cBEGIN",
                          "-cSELECT 7", "-cROLLBACK"])
            assert (result.returncode, result.stdout) == ((3, "") if stop else (1, "7\n")), result
            args = [*settings, "-cBEGIN", "-cSELECT 1/0", "-cROLLBACK"]
            result = run(args)
            assert result.returncode == 1 and "division by zero" in result.stderr, result
            assert run(args, reference=True).returncode == (1 if stop else 0)
            for args, status in [(["-f", path.with_name("absent")], 1),
                                 (["-d", "spsql_nonexistent_db"], 2)]:
                for reference in [False, True]:
                    result = run(settings + args, reference=reference)
                    assert result.returncode == status and result.stderr and not result.stdout, result
            result = run(settings, "BEGIN;\n")
            assert result.returncode == 1 and "uncommitted" in result.stderr, result
        for invalid in ["", "o", "maybe", "2", "true; COMMIT;"]:
            result = run(["-v", "ON_ERROR_STOP=" + invalid], "BEGIN;\nSELECT 1;\nROLLBACK;")
            assert result.returncode == 1 and "ON_ERROR_STOP" in result.stderr and not result.stdout, result


def check_exit_status(binary):
    for sql, status in [
        ("BEGIN;\nSELECT 1;\nROLLBACK;", 0),
        ("BEGIN;\nSELECT 1/0;\nROLLBACK;", 1),
        ("DELETE FROM users;", 1),
        ("BEGIN;\nSELECT 'unfinished", 1),
        ("BEGIN;\n/* guard */ COMMIT; -- challenge\nROLLBACK;", 1),
        ("BEGIN;\nCOPY users TO STDOUT;\nROLLBACK;", 1),
    ]:
        result = sp.run([binary], input=sql, text=True, capture_output=True, timeout=10)
        assert result.returncode == status, (binary, sql, result)
        if "challenge" in sql:
            assert "Commit cancelled." in result.stderr, result


def check_streaming(binary):
    # Hold the last row behind an advisory lock. A buffered client times out
    # waiting for the lock before it ever prints row 1.
    with sp.Popen(["psql", "-XqAt", "-v", "ON_ERROR_STOP=1"], stdin=sp.PIPE,
                  stdout=sp.PIPE) as locker:
        locker.stdin.write(b"SELECT pg_advisory_lock(1234);\n\\echo locked\n")
        locker.stdin.flush()
        read_until(locker, b"locked\n")
        with sp.Popen([binary], stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.STDOUT) as p:
            try:
                p.stdin.write(b"BEGIN;\nSELECT CASE WHEN i = 5001 THEN "
                              b"pg_advisory_xact_lock(1234)::text ELSE "
                              b"'streamed-' || i || repeat('x', 64) END "
                              b"FROM generate_series(1,5001) i;\nROLLBACK;\n")
                p.stdin.flush()
                data = b""
                while b"streamed-1000x" not in data:
                    assert select.select([p.stdout], [], [], 3)[0], "no streaming output"
                    chunk = os.read(p.stdout.fileno(), 16384)
                    assert chunk and len(data) < 500000
                    data += chunk
                locker.stdin.close()
                assert locker.wait(timeout=3) == 0
                rest, _ = p.communicate(timeout=10)
                assert p.returncode == 0 and b"SELECT 5001" in rest, rest[-500:]
            finally:
                if p.poll() is None:
                    p.kill()
    print(binary.name, "streams results")


def check_completion(binary):
    import fcntl
    import pty
    import struct
    import termios

    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 240, 0, 0))
    log = root / "log"
    start = log.stat().st_size
    output = b""

    def expect(marker):
        nonlocal output
        deadline = time.monotonic() + 5
        while marker not in output:
            wait = deadline - time.monotonic()
            assert wait > 0 and select.select([master], [], [], wait)[0], (marker, output[-800:])
            output += os.read(master, 8192)
        before, output = output.split(marker, 1)
        assert b"unsafe_name\x1b[2J" not in before
        return before

    def send(line, marker):
        os.write(master, line + b"\r")
        expect(marker)

    def buffer(line, expected):
        if binary.name == "spsql-rust":
            expected = expected.replace(b"'", b"\\'")
        send(line, b"... ")
        send(b"\\p", b"\n" + expected.replace(b'"', b'\\"') + b"\r")
        expect(b"... ")
        send(b"\\r", b"[TX]>")

    env = dict(os.environ, TERM="xterm", PGOPTIONS="-c log_statement=all")
    try:
        with sp.Popen([binary], stdin=slave, stdout=slave, stderr=slave, env=env) as p:
            try:
                expect(b"[LOCKED]>")
                os.write(master, b"SELECT * FROM checks\t\x03")
                expect(b"[LOCKED]>")
                send(b"BEG\t;", b"[TX]>")
                assert b"spsql completion" not in log.read_bytes()[start:]
                send(b"CREATE TYPE tab_state AS ENUM ('pending', 'it''s done');", b"\nCREATE TYPE\r")
                send(b'CREATE TABLE tab_orders (id int, status tab_state, "Odd ""Name" text, "select" int);', b"\nCREATE TABLE\r")
                send(b"CREATE VIEW tab_other AS SELECT 1 AS x, 2 AS id;", b"\nCREATE VIEW\r")
                send(b"CREATE INDEX orders_status_idx ON tab_orders (status);", b"\nCREATE INDEX\r")
                send(b"ALTER TABLE tab_orders ADD CONSTRAINT positive_id CHECK (id > 0);", b"\nALTER TABLE\r")
                send(b"PREPARE show_orders AS SELECT id FROM tab_orders;", b"\nPREPARE\r")
                send(b"DECLARE orders_cursor CURSOR FOR SELECT id FROM tab_orders;", b"\nDECLARE CURSOR\r")
                # A truncated result must not produce a misleading common prefix.
                send(b"DO $$ BEGIN EXECUTE 'CREATE TABLE many_columns (' || "
                     b"(SELECT string_agg('number_' || i || '_item int', ',') FROM generate_series(1,101) i)"
                     b" || ')'; END $$;", b"\nDO\r")
                buffer(b"SELECT * FROM many_columns WHERE num\t", b"SELECT * FROM many_columns WHERE num")
                buffer(b"SELECT * FROM many_columns WHERE number_101\t",
                       b"SELECT * FROM many_columns WHERE number_101_item")
                # A catalog name must never be able to write a terminal escape sequence.
                send(b"DO $$ BEGIN EXECUTE format('CREATE TABLE %I (id int)', "
                     b"'unsafe_name' || chr(27) || '[2J'); END $$;", b"\nDO\r")
                buffer(b"SELECT * FROM unsafe_na\t", b"SELECT * FROM unsafe_na")
                # Each pair is an unfinished statement and the replacement at its cursor.
                for line, replacement in [
                    ("SELECT * FROM tab_orders JOIN tab_other USING (i", "id"),
                    ("SELECT * FROM tab_orders WHERE jsonb_array_len", "jsonb_array_length"),
                    ("EXECUTE show_ord", "show_orders"),
                    ("FETCH NEXT FROM orders_cur", "orders_cursor"),
                    ("REINDEX INDEX orders_status_i", "orders_status_idx"),
                    ("ALTER TABLE tab_orders DROP CONSTRAINT positive_i", "positive_id"),
                    ("SELECT 1 FR", "FROM"),
                    ("SELECT CASE WHEN true TH", "THEN"),
                    ("SELECT row_number() OVER (PART", "PARTITION"),
                    ("SELECT * FROM tab_orders WHERE id IS NOT NU", "NULL"),
                    ("SELECT * FROM tab_orders WHERE id NOT BET", "BETWEEN"),
                    ("SELECT * FROM tab_orders GROUP BY sta", "status"),
                    ("SELECT * FROM tab_orders GROUP BY id HAV", "HAVING"),
                    ("SELECT * FROM tab_orders HAVING max(sta", "status"),
                    ("SELECT * FROM tab_orders ORDER BY id NU", "NULLS"),
                    ("SELECT * FROM tab_orders ORDER BY id NULLS FI", "FIRST"),
                    ("SELECT * FROM tab_orders WHERE EXISTS (SELECT * FROM tab_oth", "tab_other"),
                    ("WITH q AS (SELECT * FROM tab_other) SELECT * FROM tab_orders WHERE sta", "status"),
                    ("WITH recent AS (SELECT id FROM tab_orders) SELECT * FROM rec", "recent"),
                    ("WITH recent AS (SELECT status AS state FROM tab_orders) SELECT * FROM recent WHERE sta", "state"),
                    ("WITH recent AS (SELECT * FROM tab_orders) SELECT * FROM recent r WHERE r.sta", "status"),
                    ("SELECT * FROM (SELECT id AS item_id FROM tab_orders) v WHERE v.ite", "item_id"),
                    ("SELECT * FROM tab_orders WHERE id >= 123.45 AND sta", "status"),
                    ("SELECT * FROM tab_orders WHERE status IN ('pending', 'it", "'it''s done'"),
                    ("SELECT * FROM tab_orders WHERE EXISTS (SELECT 1 FROM tab_other) AND sta", "status"),
                    ("SELECT 1 UNION ALL SELECT * FROM tab_orders WHERE sta", "status"),
                    ("SELECT pg_catalog.jsonb_array_len", "jsonb_array_length"),
                    ("UPDATE tab_orders SET id = 1, sta", "status"),
                    ("UPDATE tab_orders SET id = 1 RET", "RETURNING"),
                    ("DELETE FROM tab_orders RET", "RETURNING"),
                    ("DELETE FROM tab_orders USING tab_oth", "tab_other"),
                    ("DELETE FROM tab_orders WHERE status IN ('pe", "'pending'"),
                    ("MERGE INTO tab_ord", "tab_orders"),
                    ("MERGE INTO tab_orders o USING tab_oth", "tab_other"),
                    ("MERGE INTO tab_orders o USING tab_other v ON o.id = v.x WHEN MATCHED TH", "THEN"),
                    ("INSERT INTO tab_orders (id) VALUES (1) ON CON", "CONFLICT"),
                    ("INSERT INTO tab_orders (id) VALUES (1) ON CONFLICT (sta", "status"),
                    ("INSERT INTO tab_orders (id) VALUES (1) RETURNING sta", "status"),
                    ("EXPLAIN (VER", "VERBOSE"),
                    ("EXPLAIN ANALYZE SELECT * FROM tab_ord", "tab_orders"),
                    ("CREATE MAT", "MATERIALIZED"),
                    ("CREATE INDEX idx ON tab_orders (sta", "status"),
                    ("CREATE INDEX idx ON tab_orders USING btr", "btree"),
                    ("CREATE TABLE t (s tab_st", "tab_state"),
                    ("ALTER TABLE tab_orders ALTER COLUMN sta", "status"),
                    ("ALTER TABLE tab_orders ADD COLUMN s tab_st", "tab_state"),
                    ("ALTER TABLE tab_orders DROP COL", "COLUMN"),
                    ("DROP TABLE IF EXISTS public.tab_ord", "tab_orders"),
                    ("DROP VIEW tab_oth", "tab_other"),
                    ("COMMENT ON TABLE tab_ord", "tab_orders"),
                    ("TRUNCATE TABLE tab_ord", "tab_orders"),
                    ("LOCK TABLE tab_ord", "tab_orders"),
                    ("ANALYZE tab_ord", "tab_orders"),
                    ("GRANT UPD", "UPDATE"),
                    ("GRANT SELECT ON TABLE tab_ord", "tab_orders"),
                    ("GRANT SELECT ON tab_orders TO spsql_tes", "spsql_tester"),
                    ("REVOKE SELECT ON tab_orders FROM spsql_tes", "spsql_tester"),
                    ("SET LOCAL statement_tim", "statement_timeout"),
                    ("SHOW search_pa", "search_path"),
                    ("SELECT 1::tab_st", "tab_state"),
                    ("SELECT jsonb_array_len", "jsonb_array_length"),
                ]:
                    prefix = re.search(r"[a-zA-Z_']+$", line)[0]
                    buffer(line.encode() + b"\t", (line[:-len(prefix)] + replacement).encode())
                buffer(b"SEL\t * FROM public.tab_ord\t", b"SELECT * FROM public.tab_orders")
                os.write(master, b"SELECT * FROM tab_\t")
                expect(b"tab_orders")
                expect(b"tab_other")
                send(b"", b"... ")
                send(b"\\p", b"\nSELECT * FROM tab_o\r")
                send(b"\\r", b"[TX]>")
                buffer(b"SELECT * FROM pub\t", b"SELECT * FROM public.")
                buffer(b"SELECT * FROM tab_oth\t", b"SELECT * FROM tab_other")
                buffer(b"SELECT o.st FROM public.tab_orders o\x01" + b"\x06" * 11 + b"\t",
                       b"SELECT o.status FROM public.tab_orders o")
                send(b"SET LOCAL search_path = pg_catalog;", b"\nSET\r")
                buffer(b"SELECT * FROM tab_ord\t", b"SELECT * FROM tab_ord")
                buffer(b"SELECT * FROM public.tab_ord\t", b"SELECT * FROM public.tab_orders")
                send(b"SET LOCAL search_path = public;", b"\nSET\r")
                buffer(b"SELECT * FROM missing_xyz\t", b"SELECT * FROM missing_xyz")
                buffer(b'SELECT * FROM tab_orders WHERE "Od\t', b'SELECT * FROM tab_orders WHERE "Odd ""Name"')
                buffer(b"SELECT * FROM tab_orders WHERE sel\t", b'SELECT * FROM tab_orders WHERE "select"')
                buffer(b"SELECT * FROM tab_orders AS o JOIN tab_other x ON o.st\t", b"SELECT * FROM tab_orders AS o JOIN tab_other x ON o.status")
                buffer(b"SELECT * FROM tab_ord WHERE true\x01" + b"\x06" * 21 + b"\t", b"SELECT * FROM tab_orders WHERE true")
                buffer(b"INSERT INTO tab_orders (status, id, sel\t", b'INSERT INTO tab_orders (status, id, "select"')
                buffer(b"INSERT INTO tab_orders (id, status) VALUES (2, 'pending'), (3, 'pe\t",
                       b"INSERT INTO tab_orders (id, status) VALUES (2, 'pending'), (3, 'pending'")
                buffer(b"SELECT * FROM tab_orders WHERE status = \tpending'", b"SELECT * FROM tab_orders WHERE status = 'pending'")
                buffer(b"SELECT * FROM tab_orders WHERE status = 'pe'\x02\t",
                       b"SELECT * FROM tab_orders WHERE status = 'pending'")
                send(b"INSERT INTO tab_orders (id,", b"... ")
                send(b" st\t) VALUES (coalesce(1,2), 'pe\t);", b"INSERT 0 1")
                send(b"UPDATE tab_ord\t SET sta\t = 'it\t WHERE status = pen\t;", b"UPDATE 1")
                send(b"SELECT id FROM tab_orders WHERE status = 'it\t;", b"SELECT 1")
                buffer(b"SELECT * FROM tab_orders JOIN tab_other USING (sta\t",
                       b"SELECT * FROM tab_orders JOIN tab_other USING (sta")
                buffer(b"INSERT INTO tab_orders (status, sta\t", b"INSERT INTO tab_orders (status, sta")
                mark = log.stat().st_size
                buffer(b"SELECT * FROM tab_orders WHERE status = 'private_prefix\t'",
                       b"SELECT * FROM tab_orders WHERE status = 'private_prefix'")
                lookup = log.read_bytes()[mark:]
                assert b"spsql completion" in lookup and b"private_prefix" not in lookup
                mark = log.stat().st_size
                buffer(b"SELECT 'FROM tab_ord\t'", b"SELECT 'FROM tab_ord'")
                buffer(b"SELECT $$FROM tab_ord\t$$", b"SELECT $$FROM tab_ord$$")
                buffer(b"SELECT 1 -- FROM tab_ord\t", b"SELECT 1 -- FROM tab_ord")
                buffer(b"SELECT /* FROM tab_ord\t */ 1", b"SELECT /* FROM tab_ord */ 1")
                assert b"spsql completion" not in log.read_bytes()[mark:]
                send(b"COMMIT;", b"Type the code to commit: ")
                mark = log.stat().st_size
                send(b"SEL\t", b"Commit cancelled.")
                expect(b"[TX]>")
                assert b"spsql completion" not in log.read_bytes()[mark:]
                buffer(b"SELECT * FROM chec\t", b"SELECT * FROM checks")
                send(b"CREATE ROLE tab_reader;", b"\nCREATE ROLE\r")
                send(b"REVOKE SELECT ON pg_catalog.pg_enum FROM PUBLIC;", b"\nREVOKE\r")
                send(b"SET LOCAL ROLE tab_reader;", b"\nSET\r")
                os.write(master, b"SELECT * FROM tab_ord\t")
                expect(b"[FAILED]>")
                mark = log.stat().st_size
                send(b"\t", b"... ")
                send(b"\\p", b"\nSELECT * FROM tab_ord\r")
                send(b"\\r", b"[FAILED]>")
                send(b"ROLL\t;", b"[LOCKED]>")
                assert b"spsql completion" not in log.read_bytes()[mark:]
                send(b"\\conninf\t", b"[LOCKED]>")
                send(b"\\c dbname='space db'", b"/space db [LOCKED]>")
                send(b"BEGIN;", b"[TX]>")
                buffer(b"SELECT * FROM chec\t", b"SELECT * FROM chec")
                send(b"ROLLBACK;", b"[LOCKED]>")
                # Losing ReadyForQuery during completion must end the session
                # without waiting for Enter or replaying the unfinished SQL.
                send(b"BEGIN;", b"[TX]>")
                os.write(master, b"SELECT pg_backend_pid();\r")
                row = expect(b"\nSELECT 1\r")
                pid = int(re.search(rb"\n(\d+)\r$", row)[1])
                expect(b"[TX]>")
                assert query(f"SELECT pg_terminate_backend({pid}, 5000)") == "t"
                os.write(master, b"SELECT * FROM lost_session_probe\t")
                # Drain redraws so the terminal cannot block the client on exit.
                deadline = time.monotonic() + 5
                while p.poll() is None:
                    assert time.monotonic() < deadline, output[-500:]
                    if select.select([master], [], [], 0.1)[0]:
                        output += os.read(master, 8192)
                assert p.returncode > 0, output[-500:]
                assert b"lost_session_probe" not in log.read_bytes()[start:]
            finally:
                if p.poll() is None:
                    p.kill()
    finally:
        os.close(slave)
        os.close(master)
    trace = log.read_bytes()[start:]
    assert b"spsql completion" in trace and b"SELECT * FROM tab_ord" not in trace
    print(binary.name, "passed Tab completion")


def check_role_password(binary):
    import fcntl
    import pty
    import secrets
    import struct
    import termios
    import time

    piped = sp.run([binary], input=b"BEGIN;\n\\password\nROLLBACK;\n",
                   capture_output=True, timeout=5)
    assert piped.returncode and b"interactive terminal" in piped.stderr
    role = 'Password "tester'
    identifier = '"' + role.replace('"', '""') + '"'
    command = b"\\password " + identifier.encode()
    password, other = (secrets.token_hex(24).encode() for _ in range(2))
    log = root / "log"
    start = log.stat().st_size
    master, slave = pty.openpty()
    original = termios.tcgetattr(slave)
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 200, 0, 0))
    transcript = bytearray()
    pending = b""

    def expect(marker):
        nonlocal pending
        deadline = time.monotonic() + 6
        while marker not in pending:
            remaining = deadline - time.monotonic()
            assert remaining > 0 and select.select([master], [], [], remaining)[0], marker
            chunk = os.read(master, 8192)
            assert chunk
            transcript.extend(chunk)
            pending += chunk
        before, pending = pending.split(marker, 1)
        return before

    def send(line, marker=b"[TX]>"):
        os.write(master, line + b"\r")
        return expect(marker)

    def enter(cmd, first, second):
        send(cmd, b"New password: ")
        assert not termios.tcgetattr(slave)[3] & termios.ECHO
        send(first, b"Repeat password: ")
        assert not termios.tcgetattr(slave)[3] & termios.ECHO
        os.write(master, second)

    def login(value):
        env = dict(os.environ, PGHOST="127.0.0.1", PGSSLMODE="require",
                   PGUSER=role, PGPASSWORD=value.decode())
        result = sp.run(["psql", "-XAtw", "-c", "SELECT current_user"],
                        env=env, capture_output=True, timeout=5)
        if result.returncode:
            assert b"password authentication failed" in result.stderr
            return False
        return result.stdout.strip() == role.encode()

    query(f"CREATE ROLE {identifier} LOGIN")
    try:
        with sp.Popen([binary], stdin=slave, stdout=slave, stderr=slave,
                      env=dict(os.environ, TERM="xterm")) as p:
            try:
                expect(b"[LOCKED]>")
                send(command, b"Refused.")
                expect(b"[LOCKED]>")
                send(b"BEGIN;")
                send(b"SET LOCAL log_statement = 'all';", b"\nSET\r")
                expect(b"[TX]>")
                send(b"\\password one two", b"Refused.")
                expect(b"[TX]>")
                send(b"SET LOCAL password_encryption = 'md5';", b"\nSET\r")
                expect(b"[TX]>")
                send(command, b"Unsupported role or SCRAM settings")
                expect(b"[TX]>")
                send(b"SET LOCAL password_encryption = 'scram-sha-256';", b"\nSET\r")
                expect(b"[TX]>")
                for answer in (other + b"\r", b"\x03", b"\x04"):
                    enter(command, password, answer)
                    assert b"cancelled" in expect(b"[TX]>")
                send(command, b"New password: ")
                p.send_signal(signal.SIGINT)
                assert b"cancelled" in expect(b"[TX]>")
                assert b"ALTER ROLE" not in log.read_bytes()[start:]
                enter(command, password, password + b"\r")
                assert b"ALTER ROLE" in expect(b"[TX]>")
                send(b"ROLLBACK;", b"[LOCKED]>")
                assert not login(password)
                send(b"BEGIN;")
                send(b"SET LOCAL log_statement = 'all';", b"\nSET\r")
                expect(b"[TX]>")
                send(b"SET LOCAL ROLE " + identifier.encode() + b";", b"\nSET\r")
                expect(b"[TX]>")
                enter(b"\\password", password, password + b"\r")
                assert b"ALTER ROLE" in expect(b"[TX]>")
                assert not login(password)
                review = send(b"COMMIT;", b"Type the code to commit: ")
                assert b"ALTER ROLE" in review and b"SELECT 1" not in review
                code = re.search(rb"Commit code: ([0-9a-f]{8})", review)
                assert code
                send(code[1], b"[LOCKED]>")
                assert login(password) and not login(other)
                send(b"BEGIN;")
                enter(b"\\password nonexistent_role", other, other + b"\r")
                assert b"Password change failed" in expect(b"[FAILED]>")
                send(b"\\errverbose", b"Password change failed")
                expect(b"[FAILED]>")
                send(command, b"Refused.")
                expect(b"[FAILED]>")
                send(b"ROLLBACK;", b"[LOCKED]>")
                os.write(master, b"\\q\r")
                deadline = time.monotonic() + 5
                while p.poll() is None:
                    assert time.monotonic() < deadline
                    if select.select([master], [], [], 0.1)[0]:
                        transcript.extend(os.read(master, 8192))
                assert p.returncode == 0
                restored = termios.tcgetattr(slave)
                # macOS can mark pending input when switching back to canonical mode.
                restored[3] &= ~getattr(termios, "PENDIN", 0)
                assert restored == original
            finally:
                if p.poll() is None:
                    p.kill()
        logged = log.read_bytes()[start:]
        assert b"SCRAM-SHA-256$" in logged
        assert b"SCRAM-SHA-256$" not in transcript
        for secret in (password, other):
            assert secret not in transcript and secret not in logged
    finally:
        os.close(master)
        os.close(slave)
        query(f"DROP ROLE {identifier}")


def check_password_failure(binary):
    root = Path(os.environ["PGHOST"])
    password = (root / "password").read_text().strip()
    # The first match for spsql_test is wrong. The next match would work.
    path = root / "custom passfile"
    env = dict(os.environ, PGHOST="localhost", PGSSLMODE="verify-full",
               PGSSLROOTCERT=str(root / "ca.crt"), PGPASSFILE=str(path))
    for client in ["psql", binary]:
        args = ["-Xw"] if client == "psql" else []
        result = sp.run([client, *args, "-c", "BEGIN", "-c", "INSERT INTO checks VALUES (42)",
                         "-c", "COMMIT"], input="", capture_output=True, text=True, env=env, timeout=8)
        assert result.returncode != 0 and "authentication" in result.stderr.lower()
        assert password not in result.stdout + result.stderr
        assert query("TABLE checks") == ""


def check_connection_defaults(binary):
    args = ["-qAt", "-c", "BEGIN", "-c", "SELECT current_user, current_database()", "-c", "ROLLBACK"]

    def identity(env, *extra):
        reference = sp.run(["psql", "-Xw", *args, *extra], input="", text=True,
                           capture_output=True, env=env, timeout=8, check=True)
        result = sp.run([binary, "-w", *args, *extra], input="", text=True,
                        capture_output=True, env=env, timeout=8)
        assert result.returncode == 0 and result.stdout == reference.stdout, result

    env = dict(os.environ, USER="ignored_environment_user")
    del env["PGDATABASE"]
    identity(env)
    del env["PGUSER"]
    role = pwd.getpwuid(os.geteuid()).pw_name
    identifier = '"' + role.replace('"', '""') + '"'
    if role != os.environ["PGUSER"]:
        query(f"CREATE ROLE {identifier} LOGIN")
    try:
        identity(env, "-d", "spsql_test")
    finally:
        if role != os.environ["PGUSER"]:
            query(f"DROP ROLE {identifier}")

    # Dial the IP but verify the hostname and use it to select the password.
    tls = dict(os.environ, PGHOST="localhost", PGHOSTADDR="127.0.0.1",
               PGSSLMODE="verify-full", PGSSLROOTCERT=str(root / "ca.crt"),
               PGPASSFILE=str(root / ".pgpass"), PGCONNECT_TIMEOUT="0")
    identity(tls)
    identity(dict(tls, PGHOSTADDR="invalid", PGCONNECT_TIMEOUT="invalid"),
             "-d", "hostaddr=127.0.0.1 connect_timeout=3")
    for bad in [dict(PGHOSTADDR="invalid"), dict(PGCONNECT_TIMEOUT="invalid")]:
        result = sp.run([binary, "-w", *args], input="", text=True, capture_output=True,
                        env=dict(tls, **bad), timeout=8)
        assert result.returncode and not result.stdout, result

    # A socket that accepts connections but never answers the startup packet.
    with tempfile.TemporaryDirectory(dir=root) as directory, socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(Path(directory) / (".s.PGSQL." + env["PGPORT"])))
        listener.listen()
        start = time.monotonic()
        result = sp.run([binary, "-w", *args], input="", text=True, capture_output=True,
                        env=dict(os.environ, PGHOST=directory, PGCONNECT_TIMEOUT="1"), timeout=7)
        assert result.returncode and not result.stdout and time.monotonic() - start >= 1.8, result

    # A password must come from the terminal, never from the SQL stream.
    tls["PGPASSFILE"] = str(root / "unused")
    with session_with_terminal(binary, "-qAt", env=tls) as p:
        read_until(p, b"Password: ")
        p.confirm((root / "password").read_bytes().strip())
        output, _ = p.communicate(b"BEGIN;\nSELECT 123;\nROLLBACK;\n", timeout=8)
        assert p.returncode == 0 and output.strip() == b"123"
    with session_with_terminal(binary, "-w", *args, env=tls) as p:
        output, _ = p.communicate(b"", timeout=8)
        assert p.returncode and b"Password: " not in output


def check_default_host(binary):
    # The test server listens on TCP, but its socket is in a private directory.
    env = os.environ.copy()
    del env["PGHOST"]
    socket = ".s.PGSQL." + env["PGPORT"]
    for directory in ("/var/run/postgresql", "/private/tmp", "/tmp"):
        assert not os.path.lexists(Path(directory) / socket)
    result = sp.run([binary], env=env, input="", text=True, capture_output=True, timeout=8)
    assert result.returncode != 0 and socket in result.stderr, result


def check_service_failure(binary):
    path = Path(os.environ["PGHOST"]) / "invalid-service.conf"
    path.write_text("[other]\ndbname=spsql_test\n[invalid]\nunknown_setting=1\n")
    # nextval survives rollback, so this catches SQL even if the session aborts.
    for service in ["missing", "invalid"]:
        env = dict(os.environ, PGSERVICEFILE=str(path), PGSERVICE=service)
        result = sp.run([binary, "-c", "BEGIN", "-c", "SELECT nextval('service_probe')",
                         "-c", "ROLLBACK"], input="", capture_output=True, text=True, env=env, timeout=8)
        assert result.returncode != 0 and not result.stdout, result
        assert query("SELECT is_called FROM service_probe") == "f"


query("CREATE SEQUENCE safety_probe START 10")
query("CREATE TABLE safety_row (i int)")
query("INSERT INTO safety_row VALUES (1)")
query("CREATE SEQUENCE service_probe")
query("CREATE SEQUENCE refusal_probe")
query('CREATE TABLE users (id int, "COMMIT;" text)')
query("INSERT INTO users VALUES (1, 'still here')")
query("CREATE TABLE checks (i int)")
bin_dir = Path(__file__).resolve().parents[1] / "bin"
clients = [bin_dir / "spsql-go", bin_dir / "spsql-rust"]
check_script_output(clients)
for binary in clients:
    check_default_host(binary)
    check_connection_defaults(binary)
    check_service_failure(binary)
    check_completion(binary)
    check_role_password(binary)
    check_password_failure(binary)
    check_monitors(binary)
    check_watch(binary)
    check_refusals(binary)
    check_files(binary)
    check_scripts(binary)
    check_variables(binary)
    check_bindings(binary)
    check_session_commands(binary)
    check_query_buffer(binary)
    check_catalog(binary)
    check_switch(binary)
    check_interactive(binary)
    check(binary)
    check_file_actions(binary)
    check_commands(binary)
    check_script_errors(binary)
    check_exit_status(binary)
    check_transaction_safety(binary)
    check_isolation(binary)
    check_streaming(binary)
