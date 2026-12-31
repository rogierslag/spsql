"""Replay each generated session against both clients in the test.sh cluster."""
import os
import random
import re
import select
import subprocess as sp
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from confirmation import session_with_terminal

root = Path(os.environ["PGHOST"])
if (not __debug__ or not root.is_absolute() or not (root / "data/postmaster.pid").is_file()
        or os.environ["PGDATABASE"] != "spsql_test"):
    raise RuntimeError("Run tests/test.sh with Python assertions enabled")

databases = ["spsql_test", "space db"]
bin_dir = Path(__file__).resolve().parents[1] / "bin"


@contextmanager
def process(*args):
    with sp.Popen(args, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.STDOUT) as p:
        try:
            yield p
        finally:
            if p.poll() is None:
                p.kill()


def receive(p, suffix):
    deadline = time.monotonic() + 5
    data = b""
    while not data.endswith(suffix):
        remaining = deadline - time.monotonic()
        assert remaining > 0 and select.select([p.stdout], [], [], remaining)[0], data[-500:]
        chunk = os.read(p.stdout.fileno(), 4096)
        assert chunk, data[-500:]
        data += chunk
    return data.decode()


def send(p, line, suffix=b"> "):
    p.stdin.write((line + "\n").encode())
    p.stdin.flush()
    return receive(p, suffix)


def observer(stack, database):
    # Keep one independent, autocommitting psql session per database.
    p = stack.enter_context(process("psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-d", database))
    reply = send(p, "CREATE SEQUENCE executions; CREATE TABLE ledger (n int); "
                 "INSERT INTO ledger VALUES (0); SELECT 'ready';", b"\n")
    assert reply == "ready\n", reply
    return p


def run(client, observers, seed, trace):
    rng = random.Random(seed)
    committed = [0, 1000]
    executions = [1, 1]
    for p, n in zip(observers, committed):
        reply = send(p, f"UPDATE ledger SET n={n}; SELECT setval('executions', 1);", b"\n")
        assert reply == "1\n", reply

    def verify():
        # A sequence increment survives even if a later rollback hides the write.
        for p, n, count in zip(observers, committed, executions):
            actual = send(p, "SELECT n, last_value FROM ledger CROSS JOIN executions;", b"\n")
            assert actual == f"{n}|{count}\n", (n, count, actual)

    db = 0
    state = "LOCKED"
    failed = False
    saved = None
    prepared = False
    write = "UPDATE ledger SET n=n+1 WHERE nextval('executions') > 0"

    def prompt(reply):
        assert reply.endswith(f"/{databases[db]} [{state}]> "), reply

    def step(line, suffix=b"> "):
        trace.append(line)
        return send(p, line, suffix)

    with session_with_terminal(client) as p:
        prompt(receive(p, b"> "))
        for _ in range(16):
            if state == "LOCKED":
                action = rng.choice(["begin"] * 5 + ["switch", "refuse"])
            elif state == "FAILED":
                action = rng.choice(["rollback", "rollback", "refuse", "reject_commit"])
            else:
                choices = ["write"] * 3 + ["save", "error", "cancel", "commit", "rollback",
                                           "alias", "bind", "reset", "named"]
                if saved is not None:
                    choices += ["restore", "release"]
                action = rng.choice(choices)

            if action == "begin":
                reply = step("BEGIN;")
                state, pending, saved = "TX", committed[db], None
            elif action == "switch":
                db = 1 - db
                reply = step("\\connect " + databases[db])
                prepared = False
            elif action in ("refuse", "reject_commit", "alias"):
                line = {"refuse": write + ";", "reject_commit": "COMMIT;",
                        "alias": rng.choice(["END;", "COMMIT AND CHAIN;", "ABORT;"])}[action]
                reply = step(line)
                assert "Refused" in reply, reply
                failed = True
            elif action == "error":
                reply = step("SELECT 1/0;")
                assert "division by zero" in reply, reply
                state, failed = "FAILED", True
            elif action == "rollback":
                reply = step("ROLLBACK;")
                state = "LOCKED"
            elif action in ("commit", "cancel"):
                review = step("COMMIT;", b"to commit: ")
                code = re.search(r"Type ([0-9a-f]{8}) to commit: $", review)
                assert code and f"/{databases[db]}\n" in review, review
                verify()
                trace.append(f"<{action}>")
                p.confirm(code[1].encode() if action == "commit" else b"no")
                reply = receive(p, b"> ")
                if action == "commit":
                    assert "COMMIT\n" in reply, reply
                    committed[db], state = pending, "LOCKED"
                else:
                    assert "Commit cancelled" in reply, reply
                    failed = True
            elif action == "save":
                reply = step("SAVEPOINT s;")
                saved = pending
            elif action == "restore":
                reply = step("ROLLBACK TO s;")
                pending = saved
            elif action == "release":
                reply = step("RELEASE s;")
                saved = None
            else:
                if action == "write":
                    reply = step(write + rng.choice([";", r" \g", r" \gx"]))
                else:
                    if action != "named" or not prepared:
                        step(write.replace("n+1", "n+$1"), b"... ")
                        verify()
                    if action == "named":
                        if not prepared:
                            prompt(step(r"\parse increment"))
                            prepared = True
                            verify()
                        step(r"\bind_named increment 1", b"... ")
                    else:
                        step(r"\bind 1", b"... ")
                    verify()
                    reply = step(r"\r" if action == "reset" else r"\g")
                if action != "reset":
                    assert "UPDATE 1\n" in reply, reply
                    pending += 1
                    executions[db] += 1

            prompt(reply)
            verify()
            if state == "TX":
                reply = step("SELECT 'balance=' || n FROM ledger;")
                prompt(reply)
                assert f"balance={pending}\n" in reply, reply

        trace.append("<EOF>")
        output, _ = p.communicate(timeout=5)
        assert p.returncode == int(failed or state != "LOCKED"), (p.returncode, output)
        verify()


seed = int(os.getenv("SPSQL_FUZZ_SEED", "42731"))
count = int(os.getenv("SPSQL_SESSIONS", "32"))
if count < 1:
    raise ValueError("SPSQL_SESSIONS must be positive")
print(f"Stateful sessions per client: {count}, first seed {seed}", flush=True)
with ExitStack() as stack:
    observers = [observer(stack, db) for db in databases]
    for case in range(seed, seed + count):
        for name in ["spsql-go", "spsql-rust"]:
            trace = []
            try:
                run(bin_dir / name, observers, case, trace)
            except Exception:
                print(f"{name} failed. Replay with SPSQL_FUZZ_SEED={case} SPSQL_SESSIONS=1 make test")
                print("\n".join(trace))
                raise
