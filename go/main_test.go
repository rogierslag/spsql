package main

import "testing"

func TestAllowed(t *testing.T) {
	for _, sql := range []string{"SELECT 1;", "update checks set i=2;", "WITH c AS (SELECT 1) SELECT * FROM c;"} {
		if !allowed(sql) {
			t.Errorf("refused %q", sql)
		}
	}
	for _, sql := range []string{"COMMIT;", "END;", "ROLLBACK;", "/* */ END;", "PREPARE TRANSACTION 'tx';", "COPY checks FROM STDIN;"} {
		if allowed(sql) {
			t.Errorf("allowed %q", sql)
		}
	}
}
