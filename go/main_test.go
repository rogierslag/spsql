package main

import "testing"

func TestScanner(t *testing.T) {
	for _, tc := range []struct {
		line              string
		complete, allowed bool
		command           string
	}{
		{"/* comment */ COMMIT; -- ok", true, false, "COMMIT"},
		{"END;", true, false, "END"},
		{"PREPARE /* x */ TRANSACTION 'tx';", true, false, ""},
		{"COPY checks FROM STDIN;", true, false, ""},
		{"DELETE FROM t -- comment;", false, true, ""},
		{"SELECT(1);", true, true, ""},
		{"SELECT $x$foo;", false, true, ""},
		{"COMMIT; DELETE FROM t;", true, false, ""},
		{"ROLLBACK TO x;", true, true, ""},
	} {
		var scan scanner
		if scan.feed(tc.line+"\n") != tc.complete || scan.allowed() != tc.allowed || scan.command() != tc.command {
			t.Errorf("%q: %+v", tc.line, scan)
		}
	}
}
