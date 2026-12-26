"""Compare the effects of the same SQL in psql and both clients."""
import os
import subprocess as sp
from pathlib import Path

assert os.environ["PGHOST"].startswith("/") and os.environ["PGDATABASE"] == "spsql_test"

# Read the result inside the transaction. Rolling back alone would hide a
# premature DELETE and make an incorrect implementation look safe.
sql = r"""
BEGIN;
CREATE TEMP TABLE sample(id int, note text);
INSERT INTO sample VALUES (1, 'a'), (2, 'b');
DELETE FROM sample -- remove one record;
WHERE id = 1;
SELECT 'result=' || count(*) FROM sample;
 /* leading ; /* nested ; */ still ;
    a comment */ UPDATE sample SET note = 'a;
b''c' WHERE id = 2; -- trailing ;
SELECT 'result=' || md5(note) FROM sample;
UPDATE sample SET note = E'escaped\';
line' WHERE id = 2;
SELECT 'result=' || md5(note) FROM sample;
UPDATE sample SET note = $body$one;
COMMIT;
$other$;
two$body$ WHERE id = 2;
SELECT 'result=' || md5(note) FROM sample;
SELECT 'result=' || "a;
b" FROM (VALUES (7)) AS x("a;
b");
SELECT 'result=' || $$x;y$$;
UPDATE sample SET note = E'first'
'second;
third' WHERE id = 2;
SELECT 'result=' || md5(note) FROM sample;
DO $block$
BEGIN
    UPDATE sample SET note = 'from procedure';
END;
$block$;
PREPARE inspect_sample AS SELECT 'result=' || note FROM sample;
EXECUTE inspect_sample;
DEALLOCATE inspect_sample;
SAVEPOINT before_change;
UPDATE sample SET note = 'different';
ROLLBACK TO SAVEPOINT before_change;
RELEASE SAVEPOINT before_change;
SELECT 'result=' || md5(note) FROM sample;
ROLLBACK;
"""


def results(command):
    output = sp.run(command, input=sql, text=True, capture_output=True, timeout=15)
    assert output.returncode == 0, (command, output.stdout, output.stderr)
    return [line.strip() for line in output.stdout.splitlines() if line.startswith("result=")]


reference = results(["psql", "-XAt", "-v", "ON_ERROR_STOP=1"])
assert len(reference) == 9 and reference[0] == "result=1", reference
for language in ["go", "rust"]:
    binary = Path(__file__).resolve().parents[1] / "bin" / ("spsql-" + language)
    actual = results([binary])
    assert actual == reference, (binary, actual, reference)
    print(binary.name, "matches psql")
