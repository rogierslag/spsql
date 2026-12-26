"""Run once per binary so RUSAGE_CHILDREN measures just that client."""
import os
import resource
import subprocess as sp
import sys

assert os.environ["PGHOST"].startswith("/") and os.environ["PGDATABASE"] == "spsql_test"
binary = sys.argv[1]
# The payload alone exceeds the memory budget. Drain it without retaining it.
with sp.Popen([binary], stdin=sp.PIPE, stdout=sp.PIPE) as p:
    p.stdin.write(b"BEGIN;\nSELECT repeat('x', 96) FROM generate_series(1, 2000000);\nROLLBACK;\n")
    p.stdin.close()
    size = 0
    tail = b""
    while chunk := p.stdout.read(65536):
        size += len(chunk)
        tail = (tail + chunk)[-512:]
    assert p.wait(timeout=5) == 0 and b"SELECT 2000000" in tail and b"ROLLBACK" in tail, tail
    assert size >= 96 * 2_000_000, size
peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
mib = peak / (1024**2 if sys.platform == "darwin" else 1024)
print(f"{binary} used {mib:.1f} MiB peak RSS for two million rows")
assert 0 < mib < 128, mib
