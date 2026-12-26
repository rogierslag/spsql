"""Run against the isolated database created by test.sh."""
import os
import re
import select
import subprocess as sp
from pathlib import Path

assert os.environ["PGHOST"].startswith("/") and os.environ["PGDATABASE"] == "spsql_test"


def query(sql):
    return sp.check_output(["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-c", sql], text=True).strip()


def read_until(p, suffix):
    data = b""
    while not data.endswith(suffix):
        assert select.select([p.stdout], [], [], 5)[0], data
        chunk = os.read(p.stdout.fileno(), 4096)
        assert chunk, data
        data += chunk
    return data.decode()


def check(binary):
    def send(line, state="TX", expected=""):
        p.stdin.write((line + "\n").encode())
        p.stdin.flush()
        out = read_until(p, b"> ")
        assert out.endswith(f"[{state}]> ") and expected in out, (line, out)
        assert "no transaction in progress" not in out.lower()

    insert = "INSERT INTO checks VALUES (42);"
    with sp.Popen([binary], stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.STDOUT) as p:
        assert "[LOCKED]" in read_until(p, b"> ")
        for sql in [insert, "ROLLBACK;", "BEGIN; " + insert, "SELECT 1;", "COMMIT;"]:
            send(sql, "LOCKED", "Refused")
        send("begin;")
        send("SHOW lock_timeout;", expected="5s")
        send("SHOW idle_in_transaction_session_timeout;", expected="5min")
        send("SELECT 'a;b', NULL;", expected="<NULL>")
        send("SELECT 1\n + 2 AS three;", expected="three")
        send(insert, expected="INSERT 0 1")
        for sql in ["END;", "COMMIT AND CHAIN;", "PREPARE TRANSACTION 'x';", "/*ignore*/ COMMIT;", "BEGIN;"]:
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
        send(insert)
        send("COMMIT;\nno", expected="cancelled")
        assert query("SELECT count(*) FROM checks") == "0"
        p.stdin.write(b"COMMIT;\n")
        p.stdin.flush()
        code = re.search(r"Type ([a-f0-9]{8}) to commit", read_until(p, b"to commit: "))[1]
        send(code, "LOCKED", "COMMIT")
        send("DELETE FROM checks;", "LOCKED", "Refused")
        send("BEGIN;")
        send("DELETE FROM checks;", expected="DELETE 1")
        p.stdin.close()
        assert p.wait(timeout=5) == 0
    assert query("SELECT * FROM checks") == "42"
    query("TRUNCATE checks")
    strict = sp.check_output([binary], text=True,
        input="BEGIN;\nSHOW lock_timeout;\nROLLBACK;\n",
        env=dict(os.environ, PGOPTIONS="-c lock_timeout=123ms"))
    assert "123ms" in strict, strict
    print(binary.name, "passed")


query("CREATE TABLE checks (i int)")
for language in ["go", "rust"]:
    check(Path(__file__).resolve().parents[1] / "bin" / ("spsql-" + language))
