"""Compare the effects of the same SQL in psql and both clients."""
import os
import random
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


# Exercise the other transaction-safe statement families with real effects.
sql += """
BEGIN;
CREATE TEMP TABLE events (id integer primary key, note text);
INSERT INTO events VALUES (1, 'initial');
ALTER TABLE events ADD COLUMN tag text;
COMMENT ON TABLE events IS 'a; comment';
GRANT SELECT ON events TO PUBLIC;
REVOKE SELECT ON events FROM PUBLIC;
LOCK TABLE events IN SHARE MODE;
ANALYZE events;
ANALYSE events;
REINDEX TABLE events;
CLUSTER events USING events_pkey;
SET LOCAL work_mem = '2MB';
SHOW work_mem;
RESET work_mem;
DECLARE test_cursor CURSOR FOR SELECT 'result=' || note FROM events;
FETCH NEXT FROM test_cursor;
MOVE BACKWARD 1 FROM test_cursor;
CLOSE test_cursor;
LISTEN spsql_test;
NOTIFY spsql_test;
UNLISTEN spsql_test;
CREATE PROCEDURE pg_temp.edit_note() LANGUAGE SQL AS $$UPDATE events SET note='called'$$;
CALL pg_temp.edit_note();
"""
if int(sp.check_output(["psql", "-XAtc", "SHOW server_version_num"])) >= 150000:
    sql += """
MERGE INTO events e USING (VALUES (2, 'merge')) AS v(id, note) ON e.id=v.id
WHEN NOT MATCHED THEN INSERT (id, note) VALUES (v.id, v.note);
"""
sql += """
CREATE MATERIALIZED VIEW event_view AS SELECT * FROM checks;
REFRESH MATERIALIZED VIEW event_view;
TABLE event_view;
WITH ids AS (SELECT note FROM events) SELECT 'result=' || string_agg(note, ',' ORDER BY note) FROM ids;
VALUES ('result=values');
EXPLAIN SELECT * FROM events;
DROP MATERIALIZED VIEW event_view;
TRUNCATE events;
SELECT 'result=' || count(*) FROM events;
ROLLBACK;
"""


def fuzz_cases(seed, count):
    """Generate valid SQL with statement-like text hidden in different tokens."""
    rng = random.Random(seed)
    separators = [" ", "\t", " /* ; /* inner */ ; */ ", " -- comment;\n", "\n"]
    fragments = [";", "COMMIT;", "END;", "/* */", "--", "$tag$", "é", "文", "\n", "'", '"', "\\"]
    for i in range(count):
        raw = "".join(rng.choices(fragments, k=rng.randint(2, 20))) + ";\nmore"
        literal = "'" + raw.replace("'", "''") + "'"
        delimiter = f"$case_{i}$"
        dollar = delimiter + raw + delimiter
        escaped = "E" + literal.replace("\\", "\\\\")
        identifier = '"' + raw[:18].replace('"', '""') + '"'
        value = rng.choice([literal, escaped, dollar])
        tokens = [rng.choice(["SELECT", "SeLeCt"]), f"'result={i}='", "||",
                  f"md5({identifier})", "FROM", f"(VALUES ({value}))", "AS", f"v({identifier});"]
        yield "".join(rng.choice(separators) + t for t in tokens)


seed = int(os.getenv("SPSQL_FUZZ_SEED", "42731"))
print("SQL fuzz seed", seed)
cases = 128
sql += "BEGIN;\n" + "\n".join(fuzz_cases(seed, cases)) + "\nROLLBACK;\n"


def results(command):
    output = sp.run(command, input=sql, text=True, capture_output=True, timeout=15)
    assert output.returncode == 0, (command, output.stdout, output.stderr)
    return [line.strip() for line in output.stdout.splitlines() if line.startswith("result=")]


reference = results(["psql", "-XAt", "-v", "ON_ERROR_STOP=1"])
assert len(reference) == 13 + cases and reference[0] == "result=1", reference
for language in ["go", "rust"]:
    binary = Path(__file__).resolve().parents[1] / "bin" / ("spsql-" + language)
    actual = results([binary])
    assert actual == reference, (binary, actual, reference)
    print(binary.name, "matches psql")
