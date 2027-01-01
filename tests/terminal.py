"""Drive each real line editor through a pseudo-terminal."""
import fcntl
import os
import pty
import select
import struct
import subprocess as sp
import termios
import time
from pathlib import Path

assert os.environ["PGHOST"].startswith("/") and os.environ["PGDATABASE"] == "spsql_test"


def check(binary):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 180, 0, 0))

    output = b""

    def expect(marker):
        nonlocal output
        deadline = time.monotonic() + 5
        while marker not in output:
            remaining = deadline - time.monotonic()
            assert remaining > 0 and select.select([master], [], [], remaining)[0], output[-500:]
            output += os.read(master, 8192)
        before, output = output.split(marker, 1)
        return before

    try:
        with sp.Popen([binary], stdin=slave, stdout=slave, stderr=slave,
                      env=dict(os.environ, TERM="xterm", SPSQL_ENV="PRODUCTION")) as p:
            try:
                expect(b"[PRODUCTION]")
                expect(b"[LOCKED]>")
                os.write(master, b"\\echo history-marker\r")
                expect(b"[LOCKED]>")
                os.write(master, b"\\connect dbname='space db'\r")
                expect(b"/space db [LOCKED]")
                expect(b"[LOCKED]>")
                os.write(master, b"\x1b[A\r")
                expect(b"history-marker")
                expect(b"[LOCKED]>")
                os.write(master, b"\\c missing_database\r")
                expect(b"Connection unchanged.")
                expect(b"/space db [LOCKED]>")
                os.write(master, b"\\c spsql_test\r")
                expect(b"/spsql_test [LOCKED]>")
                os.write(master, b"\\s\r")
                expect(b"history-marker")
                history = expect(b"/spsql_test [LOCKED]>")
                assert b"missing_database" not in history and b"space db" not in history, history
                os.write(master, b"SELECT 'sample-' || 42 \\watch c=1\r")
                expect(b"Watch 1 | READ ONLY")
                expect(b"sample-42")
                expect(b"[LOCKED]>")
                os.write(master, b"BEGIN;\r")
                expect(b"[TX]>")
                os.write(master, b"\\c space db\r")
                expect(b"Connection unchanged.")
                expect(b"/spsql_test [TX]>")
                os.write(master, b"\\prompt 'Customer ID? ' customer\r")
                expect(b"Customer ID? ")
                os.write(master, b"41\r")
                expect(b"[TX]>")
                os.write(master, b"SELECT 7 AS customer, 8 AS customer \\gset\r")
                expect(b"Refused.")
                expect(b"[TX]>")
                os.write(master, b"SELECT 'customer-' || (:'customer'::int + 1);\r")
                expect(b"customer-42")
                expect(b"[TX]>")
                os.write(master, b"SELECT nextval('refusal_probe')\r")
                expect(b"... ")
                os.write(master, b"\\gexec\r")
                expect(b"Automatic execution is disabled")
                expect(b"... ")
                os.write(master, b"\\r\r")
                expect(b"[TX]>")
                os.write(master, b"SELECT 1/0;\r")
                expect(b"[FAILED]>")
                os.write(master, b"\\watch\r")
                expect(b"requires LOCKED")
                expect(b"[FAILED]>")
                os.write(master, b"ROLLBACK;\r")
                expect(b"[LOCKED]>")
                os.write(master, b"BEGIN;\r")
                expect(b"[TX]>")
                os.write(master, b"INSERT INTO checks VALUES (17);\r")
                expect(b"INSERT 0 1")
                expect(b"[TX]>")
                os.write(master, b"DELETE FROM checks WHERE 'unfinished\r")
                expect(b"... ")
                os.write(master, b"\x03")
                expect(b"[TX]>")
                os.write(master, b"SELECT 'kept-' || i FROM checks;\r")
                expect(b"kept-17")
                expect(b"[TX]>")
                os.write(master, b"COMMIT;\r")
                expect(b"Commit on [PRODUCTION]")
                expect(b"INSERT 0 1")
                expect(b"Commit code: ")
                expect(b"Type the code to commit: ")
                os.write(master, b"\x03")
                expect(b"Commit cancelled.")
                expect(b"[TX]>")
                os.write(master, b"ROLLBACK;\r")
                expect(b"[LOCKED]>")
                os.write(master, b"\\q\r")
                # Drain the editor's terminal restoration sequences before waiting.
                deadline = time.monotonic() + 5
                while p.poll() is None:
                    assert time.monotonic() < deadline, output[-500:]
                    if select.select([master], [], [], 0.1)[0]:
                        output += os.read(master, 8192)
                assert p.returncode == 0, output[-500:]
            finally:
                if p.poll() is None:
                    p.kill()
        result = sp.run([binary, "-q", "-c", "BEGIN"], stdin=slave,
                        capture_output=True, timeout=5)
        assert result.returncode == 1 and b"uncommitted" in result.stderr, result
    finally:
        os.close(slave)
        os.close(master)
    # Redirected CSV preserves line breaks. A terminal must escape controls
    # without breaking the quoting of commas or double quotes.
    master, slave = pty.openpty()
    try:
        result = sp.run([binary, "-qt", "--csv", "-cBEGIN", "-c",
                         """SELECT 'a,b', 'a"b', 'x' || chr(10) || 'y', chr(27)""", "-cROLLBACK"],
                        stdin=sp.DEVNULL, stdout=slave, stderr=sp.PIPE, timeout=5)
        assert result.returncode == 0 and not result.stderr, result
        assert select.select([master], [], [], 5)[0]
        row = os.read(master, 4096)
        assert row.startswith(b'"a,b","a""b",x\\ny,') and b"\x1b" not in row, row
    finally:
        os.close(slave)
        os.close(master)
    count = sp.check_output(["psql", "-XAtc", "SELECT count(*) FROM checks"])
    assert count.strip() == b"0"
    assert sp.check_output(["psql", "-XAtc", "SELECT is_called FROM refusal_probe"]).strip() == b"f"
    print(binary.name, "passed interactive cancellation")


for language in ["go", "rust"]:
    check(Path(__file__).resolve().parents[1] / "bin" / ("spsql-" + language))
