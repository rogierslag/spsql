"""Failure cases for the disposable cluster started by test.sh."""
import os
import re
import select
import socket
import struct
import subprocess as sp
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event

root = Path(os.environ["PGHOST"])
assert root.is_absolute() and os.environ["PGDATABASE"] == "spsql_test"
assert (root / "data/postmaster.pid").is_file()


def query(sql):
    return sp.check_output(["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-c", sql],
                           text=True, timeout=5).strip()


def read_until(fd, marker):
    data = b""
    deadline = time.monotonic() + 8
    while marker not in data:
        remaining = deadline - time.monotonic()
        assert remaining > 0 and select.select([fd], [], [], remaining)[0], data[-500:]
        chunk = os.read(fd, 8192)
        assert chunk, data[-500:]
        data += chunk
    return data


@contextmanager
def session(binary, **settings):
    with sp.Popen([binary], stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.STDOUT,
                  env=dict(os.environ, **settings)) as p:
        try:
            read_until(p.stdout.fileno(), b"[LOCKED]>")
            yield p
        finally:
            if p.poll() is None:
                p.kill()


def send(p, sql, marker=b"[TX]>"):
    p.stdin.write((sql + "\n").encode())
    p.stdin.flush()
    return read_until(p.stdout.fileno(), marker)


def tls(binary):
    settings = dict(os.environ, PGHOST="localhost", PGSSLMODE="verify-full",
                    PGSSLROOTCERT=str(root / "ca.crt"),
                    PGPASSWORD=(root / "password").read_text().strip())
    sql = "BEGIN;\nSELECT 'encrypted' FROM pg_stat_ssl WHERE pid=pg_backend_pid() AND ssl;\nROLLBACK;\n"
    for overrides in [{}, {"PGHOST": "127.0.0.1"}, {"PGPASSWORD": "invalid"}]:
        result = sp.run([binary], input=sql, text=True, capture_output=True,
                        env={**settings, **overrides}, timeout=10)
        output = result.stdout + result.stderr
        assert settings["PGPASSWORD"] not in output
        if not overrides:
            assert result.returncode == 0 and "encrypted" in output, output
        else:
            assert result.returncode != 0 and "encrypted" not in output, output
            reason = "certificate" if "PGHOST" in overrides else "password|authentication|scram"
            assert re.search(reason, output, re.I), output


def lock_timeout(binary):
    with session(binary) as owner, session(binary, PGOPTIONS="-c lock_timeout=150ms") as waiter:
        send(owner, "BEGIN;")
        send(owner, "LOCK TABLE checks IN ACCESS EXCLUSIVE MODE;")
        send(waiter, "BEGIN;")
        error = send(waiter, "INSERT INTO checks VALUES (3);", b"[FAILED]>")
        assert b"lock timeout" in error, error
        assert b"Refused" in send(waiter, "COMMIT;", b"[FAILED]>")
        send(waiter, "ROLLBACK;", b"[LOCKED]>")
        send(owner, "ROLLBACK;", b"[LOCKED]>")
    assert query("SELECT count(*) FROM checks") == "0"


def disconnect(binary, idle):
    settings = {"PGOPTIONS": "-c idle_in_transaction_session_timeout=750ms"} if idle else {}
    with session(binary, **settings) as p:
        send(p, "BEGIN;")
        row = send(p, "INSERT INTO checks VALUES (7) RETURNING pg_backend_pid();")
        pid = int(re.search(rb"\n(\d+)\nINSERT 0 1", row)[1])
        if not idle:
            assert query(f"SELECT pg_terminate_backend({pid})") == "t"
        deadline = time.monotonic() + 6
        while query(f"SELECT 1 FROM pg_stat_activity WHERE pid={pid}"):
            assert time.monotonic() < deadline, "backend did not disconnect"
            time.sleep(0.1)
        output, _ = p.communicate(b"SELECT 'replayed';\n", timeout=5)
        assert p.returncode != 0 and b"replayed" not in output, output
        assert b"[LOCKED]" not in output and b"[TX]" not in output, output
        if idle:
            log = (root / "log").read_text()
            assert re.search(rf"\[{pid}\].*idle-in-transaction timeout", log), log[-500:]
    assert query("SELECT count(*) FROM checks") == "0"


def interrupted_commit(binary):
    # A deferred trigger waits for the other session during COMMIT. Terminate
    # only the disposable client's backend once PostgreSQL reports that wait.
    query("""
        CREATE FUNCTION wait_at_commit() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM pg_advisory_xact_lock(901);
            RETURN NEW;
        END;
        $$;
        CREATE CONSTRAINT TRIGGER wait_at_commit AFTER INSERT ON checks
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION wait_at_commit();
    """)
    with session(binary) as owner, session(binary) as p:
        send(owner, "BEGIN;")
        send(owner, "SELECT pg_advisory_xact_lock(901);")
        send(p, "BEGIN;")
        row = send(p, "INSERT INTO checks VALUES (8) RETURNING pg_backend_pid();")
        pid = int(re.search(rb"\n(\d+)\nINSERT 0 1", row)[1])
        prompt = send(p, "COMMIT;", b"to commit: ")
        code = re.search(rb"Type ([a-f0-9]{8}) to commit", prompt)[1]
        p.stdin.write(code + b"\n")
        p.stdin.flush()
        deadline = time.monotonic() + 4
        while not query(f"SELECT 1 FROM pg_locks WHERE pid={pid} AND locktype='advisory' AND NOT granted"):
            assert time.monotonic() < deadline, "COMMIT did not reach the trigger"
            time.sleep(0.05)
        assert query(f"SELECT pg_terminate_backend({pid})") == "t"
        out, _ = p.communicate(timeout=5)
        assert p.returncode != 0 and b"verify any pending commit" in out.lower(), out
        assert b"[LOCKED]" not in out, out
        send(owner, "ROLLBACK;", b"[LOCKED]>")
    assert query("SELECT count(*) FROM checks") == "0"
    query("DROP TRIGGER wait_at_commit ON checks; DROP FUNCTION wait_at_commit()")


def relay(listener, upstream, drop_response):
    # Once the client submits the challenge code, withhold all further
    # responses. Closing only after a separate session sees the row proves
    # the commit happened even though the client never got confirmation.
    with listener.accept()[0] as client, socket.socket(socket.AF_UNIX) as server:
        server.connect(str(upstream))
        while True:
            ready = select.select([client, server], [], [], 10)[0]
            assert ready, "relay stalled"
            for source in ready:
                chunk = source.recv(65536)
                if not chunk:
                    return
                if source is client:
                    server.sendall(chunk)
                elif drop_response.is_set():
                    assert query("SELECT i FROM checks") == "9"
                    return
                else:
                    client.sendall(chunk)


def lost_commit_reply(binary):
    name = ".s.PGSQL." + os.environ["PGPORT"]
    with tempfile.TemporaryDirectory(dir=root) as directory, socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(Path(directory) / name))
        listener.listen()
        listener.settimeout(10)
        drop = Event()
        with ThreadPoolExecutor(1) as pool:
            worker = pool.submit(relay, listener, root / name, drop)
            with session(binary, PGHOST=directory) as p:
                send(p, "BEGIN;")
                send(p, "INSERT INTO checks VALUES (9);")
                prompt = send(p, "COMMIT;", b"to commit: ")
                code = re.search(rb"Type ([a-f0-9]{8}) to commit", prompt)[1]
                drop.set()
                out, _ = p.communicate(code + b"\n", timeout=8)
                worker.result()
                assert p.returncode != 0 and b"verify any pending commit" in out.lower(), out
                assert b"COMMIT" not in out and b"[LOCKED]" not in out, out
                # pgx may send a CancelRequest on a separate socket during
                # asynchronous cleanup. A new startup message is a reconnect.
                while select.select([listener], [], [], 0)[0]:
                    with listener.accept()[0] as extra:
                        header = extra.recv(8, socket.MSG_WAITALL)
                        assert len(header) == 8, "incomplete connection header"
                        length, code = struct.unpack("!II", header)
                        assert code == 80877102 and length >= 16, "client reconnected"
    assert query("SELECT i FROM checks") == "9"
    query("TRUNCATE checks")


for language in ["go", "rust"]:
    binary = Path(__file__).resolve().parents[1] / "bin" / ("spsql-" + language)
    tls(binary)
    lock_timeout(binary)
    disconnect(binary, idle=False)
    disconnect(binary, idle=True)
    interrupted_commit(binary)
    lost_commit_reply(binary)
    print(binary.name, "passed TLS, SCRAM, lock and idle timeouts and connection loss")
