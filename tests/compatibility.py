"""CLI and transaction contracts against the disposable cluster in test.sh."""
import os
import subprocess as sp
import unittest
import unittest.mock
from pathlib import Path
from urllib.parse import quote

root = Path(os.environ["PGHOST"])
assert root.is_absolute() and (root / "data/postmaster.pid").is_file()
assert os.environ["PGDATABASE"] == "spsql_test"
port = os.environ["PGPORT"]
user = os.environ["PGUSER"]
bin_dir = Path(__file__).resolve().parents[1] / "bin"
clients = [bin_dir / "spsql-go", bin_dir / "spsql-rust"]
dsn = f"host={root} port={port} user={user}"
uri = f"postgresql://{user}@{quote(str(root), safe='')}:{port}"
identity = "BEGIN;\nSELECT 'identity=' || current_database() || '/' || current_user;\nROLLBACK;\n"


def invoke(binary, args=(), sql=identity, **env):
    return sp.run([binary, *args], input=sql, text=True, capture_output=True,
                  env={**os.environ, **env}, timeout=8, start_new_session=True)


class Compatibility(unittest.TestCase):
    def destination(self, *args, **env):
        reference = invoke("psql", ["-XAt", *args], **env)
        self.assertEqual(reference.returncode, 0, reference.stderr)
        expected = next(s for s in reference.stdout.splitlines() if s.startswith("identity="))
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, args, **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout.splitlines())

    def test_partial_dsn(self):
        self.destination(dsn)

    def test_uri_without_database(self):
        self.destination(uri)

    def test_explicit_over_environment(self):
        self.destination(dsn + " dbname='space db'", PGDATABASE="wrong", PGUSER="wrong")

    def test_short_flags(self):
        self.destination("-h", str(root), "-p", port, "-U", user, "-d", "space db",
                         PGHOST=str(root / "missing"), PGPORT="1", PGUSER="wrong")

    def test_long_flags(self):
        self.destination(f"--host={root}", "--port", port, "--username", user,
                         "--dbname=space db", PGUSER="wrong", PGPORT="1")

    def test_positional(self):
        self.destination("space db", user, PGUSER="wrong")

    def test_database_uri(self):
        self.destination("-d", uri + "/space%20db", PGDATABASE="wrong")

    def test_socket_and_port_defaults(self):
        self.destination("dbname='space db'")

    def test_uri_query(self):
        self.destination("postgresql:///space%20db?user=" + user, PGUSER="wrong")

    def test_help_without_connection(self):
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, ["--help"], PGHOST=str(root / "missing"))
                self.assertEqual(result.returncode, 0)
                self.assertIn("Usage:", result.stdout + result.stderr)
                self.assertNotIn("identity=", result.stdout)

    def test_invalid_options(self):
        for binary in clients:
            for args in [["-h"], ["--unknown"], ["-p", "0"], ["-p", "65536"],
                         ["spsql_test", user, "extra"], ["--host="], ["-U"], ["-d", "missing_db"]]:
                with self.subTest(binary=binary.name, args=args):
                    result = invoke(binary, args)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("identity=", result.stdout)

    def output(self, sql, *args):
        sql = "BEGIN;\n" + sql + "\nROLLBACK;\n"
        reference = invoke("psql", ["-X", *args], sql)
        self.assertEqual(reference.returncode, 0, reference.stderr)
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, args, sql)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (0, reference.stdout, reference.stderr))

    def test_pipe_format(self):
        self.output("SELECT 1 AS id, 'O''Brien' AS name;", "-qAt")

    def test_field_separator(self):
        self.output("SELECT 'A', 'B', 'C';", "--quiet", "--no-align", "--tuples-only", "-F", ",")

    def test_nulls_and_empty_fields(self):
        self.output("SELECT NULL::text, '<NULL>', '', 'text', NULL::int;", "-qAt")

    def test_control_characters(self):
        self.output(r"""SELECT E'a\tb\nc', 'x"y', 'a\b', '東京';""", "-qAt")

    def test_stderr(self):
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, ["-qAt"], "BEGIN;\nSELECT 1/0;\nROLLBACK;\n")
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertIn("division by zero", result.stderr)

    def test_header_and_counts(self):
        self.output("SELECT 1 AS id, 'one' AS label;\nSELECT 2 AS id WHERE false;", "-qA")

    def test_error_after_rows(self):
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, ["-qAt"], "BEGIN;\nSELECT 9;\nSELECT 1/0;\nROLLBACK;\n")
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "9\n")
                self.assertIn("division by zero", result.stderr)

    def test_unfinished_write(self):
        for binary in clients:
            for ending in ["", "\\q\n"]:
                with self.subTest(binary=binary.name, ending=ending):
                    result = invoke(binary, sql="BEGIN;\nINSERT INTO checks VALUES (67);\n" + ending)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("uncommitted", result.stderr.lower())
                    self.assertEqual(sp.check_output(["psql", "-XAtc", "TABLE checks"]), b"")

    def test_invalid_input(self):
        for binary in clients:
            for sql in ["SELECT 'x\x00';", "/* unterminated", "SELECT $tag$;"]:
                with self.subTest(binary=binary.name, sql=sql):
                    result = invoke(binary, sql="BEGIN;\n" + sql)
                    self.assertNotEqual(result.returncode, 0)

    def test_transaction_aliases(self):
        for binary in clients:
            for sql in ["ABORT;", "END WORK;", "COMMIT AND CHAIN;", "START TRANSACTION;",
                        "PREPARE /* outer /* nested */ */ TRANSACTION 'tx';",
                        "ROLLBACK PREPARED 'tx';", "COMMIT PREPARED 'tx';"]:
                with self.subTest(binary=binary.name, sql=sql):
                    result = invoke(binary, ["-qAt"], "BEGIN;\n" + sql + "\nSELECT 77;\nROLLBACK;\n")
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("Refused", result.stderr)
                    self.assertEqual(result.stdout, "77\n")

    def test_password_file(self):
        password = (root / "password").read_text().strip()
        settings = dict(PGHOST="localhost", PGSSLMODE="verify-full",
                        PGSSLROOTCERT=str(root / "ca.crt"))
        default = root / ".pgpass"
        custom = root / "custom passfile"
        # libpq can resolve the home directory via the OS account database.
        # Always give psql the disposable file explicitly.
        reference = invoke("psql", ["-XwAt"], PGPASSFILE=str(default), **settings)
        self.assertEqual(reference.returncode, 0, reference.stderr)
        with unittest.mock.patch.dict(os.environ):
            del os.environ["PGPASSFILE"]
            for binary in clients:
                result = invoke(binary, ["-qAt"], **settings)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"identity=spsql_test/{user}", result.stdout.splitlines())
        settings["PGPASSFILE"] = str(custom)
        self.destination("dbname='space db'", **settings)
        self.destination(PGPASSWORD=password, **settings)
        settings["PGPASSFILE"] = str(default)
        keyword = f"passfile='{custom}' dbname='space db'"
        uri_arg = f"postgresql:///space%20db?passfile={quote(str(custom), safe='')}"
        self.destination(keyword, **settings)
        self.destination(uri_arg, **settings)
        # A usable fallback must not rescue a missing or insecure file.
        insecure = root / "insecure"
        insecure.write_text("*:*:*:*:wrong\n")
        insecure.chmod(0o644)
        missing = f"passfile='{root}/missing'"
        for arg, env_file in [(f"passfile='{insecure}'", default),
                              (f"postgresql:///spsql_test?passfile={insecure}", default),
                              (missing, default), ("spsql_test", insecure)]:
            settings["PGPASSFILE"] = str(env_file)
            for binary in ["psql", *clients]:
                with self.subTest(binary=str(binary), arg=arg):
                    args = ["-Xw"] if binary == "psql" else []
                    result = invoke(binary, [*args, arg], **settings)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("identity=", result.stdout)
                    self.assertTrue(password not in result.stdout + result.stderr)
                    if arg != missing:
                        self.assertRegex(result.stderr.lower(), "permissions|group or world")

    def test_service_file_selection(self):
        default = root / ".pg_service.conf"
        system = root / "pg_service.conf"
        system.write_text("[example]\ndbname=space db\n")
        default.write_text("[example]\ndbname=spsql_test\n")
        try:
            settings = dict(PGSERVICE="example", PGSYSCONFDIR=str(root))
            for binary in clients:
                result = invoke(binary, **settings)
                self.assertIn(f"identity=spsql_test/{user}", result.stdout.splitlines())
                result = invoke(binary, PGSERVICEFILE=str(root / "absent"), **settings)
                self.assertNotEqual(result.returncode, 0)
            default.unlink()
            for binary in clients:
                result = invoke(binary, **settings)
                self.assertIn(f"identity=space db/{user}", result.stdout.splitlines())
        finally:
            default.unlink(missing_ok=True)
            system.unlink()

    def test_service_precedence(self):
        path = root / "services.conf"
        path.write_text(f"""# Disposable cluster
[local]
host={root}
port={port}
user={user}
dbname=space db
[wrong]
host={root}/missing
port=1
user=missing
dbname=missing
[secure]
host=localhost
port={port}
user={user}
dbname=space db
sslmode=verify-full
sslrootcert={root}/ca.crt
passfile={root}/custom passfile
""")
        settings = dict(PGSERVICEFILE=str(path), PGSERVICE="local")
        self.destination(**settings, PGHOST=str(root / "missing"), PGPORT="1",
                         PGDATABASE="missing", PGUSER="missing")
        settings["PGSERVICE"] = "wrong"
        self.destination("-h", str(root), "-p", port, "-U", user, "-d", "spsql_test", **settings)
        self.destination("service=local dbname=spsql_test", **settings)
        self.destination("-h", str(root / "missing"), "-p", "1", "-U", "missing",
                         uri + "/spsql_test?service=local", **settings)
        self.destination("-h", str(root), "-p", port, "-U", user,
                         "postgresql:///space%20db?service=wrong", **settings)
        # Compare the live transport as well as the database and role.
        args = ["-qAt", "-d", "postgresql:///?service=secure", "-c", "BEGIN", "-c",
                "SELECT inet_server_addr(), inet_server_port(), current_database(), "
                "current_user, ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()", "-c", "ROLLBACK"]
        settings.update(PGSSLMODE="disable", PGSSLROOTCERT=str(root / "other.crt"))
        for binary in ["psql", *clients]:
            with self.subTest(binary=str(binary)):
                result = invoke(binary, args, **settings)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (0, f"127.0.0.1|{port}|space db|{user}|t\n", ""))
                result = invoke(binary, [f"service=secure sslrootcert={root}/other.crt"], **settings)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("identity=", result.stdout)
                self.assertRegex(result.stderr.lower(), "certificate|issuer|authority")

    def test_explicit_tls(self):
        # Even if the environment asks to disable TLS, the DSN must win.
        self.destination(f"host=localhost port={port} sslmode=verify-full sslrootcert={root}/ca.crt",
                         PGSSLMODE="disable", PGPASSWORD=(root / "password").read_text().strip())

    def test_untrusted_certificate(self):
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, PGHOST="localhost", PGSSLMODE="verify-full",
                                PGSSLROOTCERT=str(root / "other.crt"),
                                PGPASSWORD=(root / "password").read_text().strip())
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("identity=", result.stdout)
                self.assertRegex(result.stderr.lower(), "certificate|issuer|authority")

    def test_commands(self):
        for flags in ["-qAt", "-A"]:
            args = [flags, "-cBEGIN", "--command", "SELECT 'a;b', 2; -- done",
                    "--command=SELECT $$first;\nsecond$$", "-c", "ROLLBACK;"]
            reference = invoke("psql", ["-X", *args])
            self.assertEqual(reference.returncode, 0, reference.stderr)
            for binary in clients:
                with self.subTest(binary=binary.name, flags=flags):
                    result = invoke(binary, args)
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (0, reference.stdout, reference.stderr))

    def test_unsupported_invocations(self):
        for binary in clients:
            for args in [["-c"], ["-f", "/dev/null"], ["--single-transaction"],
                         ["-c", "BEGIN", "-c", "SELECT 123", "-f"]]:
                with self.subTest(binary=binary.name, args=args):
                    result = invoke(binary, args)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("identity=", result.stdout)
                    self.assertNotIn("[LOCKED]", result.stdout)
                    self.assertNotIn("123", result.stdout)

    def test_default_quotes(self):
        sql = """BEGIN;
SELECT 'O''Brien' AS surname, 'a"b' AS label;
ROLLBACK;
"""
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, sql=sql)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("O'Brien" + "\t" + r'a\"b', result.stdout.splitlines())

    def test_mixed_comments(self):
        # The second line belongs to the DELETE even with a semicolon in
        # a nested comment. Observe the rows before rollback.
        self.output("""CREATE TEMP TABLE sample (id int);
INSERT INTO sample VALUES (1), (2);
DELETE FROM sample /* ; /* nested */ */ -- ;
WHERE id = 1;
SELECT id FROM sample;
""", "-qAt")
    def test_repeated_connection_options(self):
        for short, long, bad, good in [
            ("-d", "--dbname", "missing", "space db"),
            ("-U", "--username", "missing", user),
            ("-p", "--port", "1", port),
            ("-h", "--host", str(root / "missing"), str(root)),
        ]:
            with self.subTest(option=short):
                self.destination(short, bad, long, good)

    def test_attached_option_values(self):
        self.destination(f"-h{root}", f"-p{port}", f"-U{user}", "-dspsql_test")

    def test_dsn_over_flags(self):
        self.destination("-h", str(root / "missing"), "-p", "1", "-U", "missing",
                         "-d", dsn + " dbname=spsql_test")

    def test_uri_query_over_defaults(self):
        self.destination(uri + "/spsql_test?dbname=space%20db", PGDATABASE="missing")

    def test_bad_password_is_not_printed(self):
        secret = "invalid-test-value"
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, [f"postgresql://{user}:{secret}@localhost:{port}/spsql_test"],
                                PGSSLMODE="verify-full", PGSSLROOTCERT=str(root / "ca.crt"))
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(secret, result.stdout + result.stderr)

    def test_no_silent_fallback(self):
        # The default Unix socket works. Using it after ignoring these
        # settings would incorrectly connect to a different destination.
        for settings in [
            dict(PGHOSTADDR="127.0.0.1", PGSSLMODE="disable"),
            dict(PGSERVICE="missing", PGSERVICEFILE=str(root / "missing.conf")),
        ]:
            for binary in ["psql", *clients]:
                with self.subTest(binary=binary, settings=settings):
                    result = invoke(binary, **settings)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("identity=", result.stdout)
                    self.assertNotIn("[LOCKED]", result.stdout)

    def test_repeated_separator(self):
        self.output("SELECT 1, 2, 3;", "-qAt", "-F", ",", "--field-separator=::")

    def test_empty_separator(self):
        self.output("SELECT 'A', 'B', 'C';", "-qAt", "-F", "")

    def test_zero_column_rows(self):
        for flags in ["-qA", "-qAt"]:
            with self.subTest(flags=flags):
                self.output("SELECT FROM generate_series(1,2);\nSELECT FROM generate_series(1,0);", flags)

    def test_wide_rows(self):
        self.output("SELECT repeat('é', 65537), 3, NULL;", "-qAt")

    def test_types(self):
        self.output("""SELECT 1.2300::numeric, 'NaN'::float, 'infinity'::date, false,
                    '2026-03-01 01:02:03.123456'::timestamp, ARRAY['a,b',NULL,''], 'aa'::bytea,
                    '{"a":[true,null]}'::jsonb, '12345678-1234-1234-1234-123456789abc'::uuid;""", "-qAt")

    def test_returning(self):
        self.output("""CREATE TEMP TABLE pending (id int);
INSERT INTO pending VALUES (1),(2) RETURNING id;
UPDATE pending SET id=id+1 WHERE id=2 RETURNING id;
DELETE FROM pending WHERE id=1 RETURNING id;
TABLE pending;""", "-qAt")

    def test_crlf_and_no_final_newline(self):
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, ["-qAt"], "BEGIN;\r\nSELECT 7; -- ;\r\nROLLBACK;")
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "7\n", ""))

    def test_non_ascii_transaction_names(self):
        for binary in clients:
            for word in ["BEGıN", "COMMıT", "ROLLBACK"]:
                with self.subTest(binary=binary.name, word=word):
                    start = "" if word.startswith("B") else "BEGIN;\n"
                    result = invoke(binary, ["-qAt"], start + word + ";\n")
                    self.assertIn("Refused", result.stderr)
                    self.assertNotIn("to commit", result.stderr)

    def test_meta_commands_in_literals(self):
        self.output("SELECT $tag$first;\n\\q\n\\r\nlast$tag$;", "-qAt")

    def test_reset_pending_input(self):
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, ["-qAt"], "BEGIN;\nSELECT 3 +\n\\r\nSELECT 8;\nROLLBACK;")
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "8\n", ""))

    def test_rejected_encoding_change(self):
        for binary in clients:
            for setting in ["standard_conforming_strings=off", "client_encoding='LATIN1'"]:
                with self.subTest(binary=binary.name, setting=setting):
                    result = invoke(binary, ["-qAt"], f"BEGIN;\nSET {setting};\nSELECT 17;\nROLLBACK;")
                    self.assertNotEqual(result.returncode, 0)
                    # PostgreSQL 19 rejects this SET itself, leaving the
                    # transaction failed. Older versions let the client detect it.
                    if setting == "standard_conforming_strings=off" and (
                        "non-standard string literals are not supported" in result.stderr
                    ):
                        self.assertIn("Refused. Use ROLLBACK", result.stderr)
                    else:
                        self.assertIn("requires UTF8", result.stderr)
                    self.assertEqual(result.stdout, "")

    def test_statement_timeout(self):
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, ["-qAt"], "BEGIN;\nSELECT pg_sleep(2);\nSELECT 9;\nROLLBACK;",
                                PGOPTIONS="-c statement_timeout=150ms")
                self.assertEqual(result.returncode, 1)
                self.assertIn("statement timeout", result.stderr)
                self.assertIn("Refused", result.stderr)
                self.assertEqual(result.stdout, "")

    def test_read_only(self):
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, ["-qAt"], "BEGIN;\nINSERT INTO checks VALUES (83);\nROLLBACK;",
                                PGOPTIONS="-c default_transaction_read_only=on")
                self.assertEqual(result.returncode, 1)
                self.assertIn("read-only", result.stderr)
                self.assertEqual(result.stdout, "")

    def test_quiet_commit_eof(self):
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, ["-qAt"], "BEGIN;\nINSERT INTO checks VALUES (99);\nCOMMIT;\n")
                self.assertEqual(result.returncode, 1)
                self.assertIn("No separate terminal", result.stderr)
                self.assertIn("Commit cancelled", result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(sp.check_output(["psql", "-XAtc", "TABLE checks"]), b"")

    def test_repeated_switches(self):
        self.output("SELECT 1, 2;", "-qAt", "--quiet", "-At")

    def test_late_query_error(self):
        sql = """BEGIN;
SELECT 100000/(i-10000) FROM generate_series(1,10000) i;
SELECT 'blocked';
ROLLBACK;
BEGIN;
SELECT 'recovered';
ROLLBACK;"""
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, ["-qAt"], sql)
                self.assertEqual(result.returncode, 1)
                self.assertIn("division by zero", result.stderr)
                self.assertIn("Refused", result.stderr)
                self.assertTrue(result.stdout.startswith("-10\n"))
                self.assertNotIn("blocked", result.stdout)
                self.assertTrue(result.stdout.endswith("recovered\n"))

    def test_invalid_utf8_input(self):
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = sp.run([binary, "-qAt"], input=b"BEGIN;\nSELECT '\xff';\nROLLBACK;\n",
                                capture_output=True, timeout=8)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, b"")
                self.assertTrue(result.stderr)

    def test_empty_result_header(self):
        self.output('SELECT 1 AS "empty|column" WHERE false;', "-qA")

    def test_multibyte_separator(self):
        self.output("SELECT 'é', NULL, '東京';", "-qA", "-F", " → ")

    def test_statement_limit(self):
        for binary in clients:
            for configured, expected in [("0", "60000"), ("3min", "60000"), ("2s", "2000")]:
                with self.subTest(binary=binary.name, configured=configured):
                    result = invoke(binary, ["-qAt"], """BEGIN;
SELECT setting FROM pg_settings WHERE name='statement_timeout';
ROLLBACK;""", PGOPTIONS=f"-c statement_timeout={configured}")
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (0, expected + "\n", ""))

    def test_commit_review(self):
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, ["-qAt"], """BEGIN;
DELETE FROM checks;
ROLLBACK;
BEGIN;
INSERT INTO checks VALUES (1),(2);
SAVEPOINT before_update;
UPDATE checks SET i=3 WHERE 'private-value' <> '';
ROLLBACK TO before_update;
COMMIT;
COMMIT;
ROLLBACK;""", SPSQL_ENV="PRODUCTION")
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr.count(f"Commit on [PRODUCTION] {user}@"), 2)
                self.assertIn("/spsql_test", result.stderr)
                self.assertEqual(result.stderr.count("INSERT 0 2\n  SAVEPOINT\n  UPDATE 2\n  ROLLBACK"), 2)
                self.assertNotIn("DELETE", result.stderr)
                self.assertNotIn("private-value", result.stderr)
                self.assertLess(result.stderr.index("UPDATE 2"), result.stderr.index("Commit cancelled"))

    def test_review_bound_and_environment(self):
        for binary in clients:
            with self.subTest(binary=binary.name):
                result = invoke(binary, [], "BEGIN;\n" + "SELECT 1;\n" * 23 + "COMMIT;\nROLLBACK;",
                                SPSQL_ENV="prod\n\x1b[31m")
                self.assertNotIn("[prod\\n", result.stdout)
                self.assertIn("Commit on [prod\\n", result.stderr)
                self.assertNotIn("\x1b", result.stdout + result.stderr)
                self.assertIn("3 earlier statements omitted", result.stderr)
                self.assertEqual(result.stderr.count("  SELECT 1\n"), 20)


if __name__ == "__main__":
    unittest.main()
