package main

import (
	"bufio"
	"context"
	"crypto/rand"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"text/tabwriter"

	"github.com/chzyer/readline"
	"github.com/jackc/pgx/v5/pgconn"
)

const transactionLimits = `SELECT pg_catalog.set_config(name,
       least(nullif(setting::int, 0), cap_ms)::text, true) AS effective_timeout,
       name
FROM pg_catalog.pg_settings
JOIN (VALUES ('lock_timeout', 5000),
             ('idle_in_transaction_session_timeout', 300000)) AS limits(name, cap_ms)
USING (name)`

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func run() error {
	flag.Usage = func() {
		fmt.Fprintln(os.Stderr, "Usage: spsql-go [postgresql://user@host/database] (or use PG* variables)")
	}
	flag.Parse()
	if flag.NArg() > 1 {
		flag.Usage()
		return errors.New("expected one connection string")
	}
	cfg, err := pgconn.ParseConfig(flag.Arg(0))
	if err != nil {
		return errors.New("invalid connection settings")
	}
	cfg.RuntimeParams["application_name"] = "spsql-go"
	ctx := context.Background()
	db, err := pgconn.ConnectConfig(ctx, cfg)
	if err != nil {
		return err
	}
	defer db.Close(ctx)
	var read func(string) (string, error)
	if readline.IsTerminal(int(os.Stdin.Fd())) {
		terminal, err := readline.NewEx(&readline.Config{DisableAutoSaveHistory: true, HistoryLimit: 100})
		if err != nil {
			return err
		}
		defer terminal.Close()
		read = func(prompt string) (string, error) {
			terminal.SetPrompt(prompt)
			line, e := terminal.Readline()
			if e == nil && strings.HasSuffix(prompt, "> ") && line != "" {
				terminal.SaveHistory(line)
			}
			return line, e
		}
	} else {
		reader := bufio.NewReader(os.Stdin)
		read = func(prompt string) (string, error) { fmt.Print(prompt); return reader.ReadString('\n') }
	}
	label := fmt.Sprintf("%s@%s/%s", cfg.User, db.Conn().RemoteAddr(), cfg.Database)
	fmt.Println("Use BEGIN; to start, end SQL lines with ; and quit with \\q.")
	var pending string
	for {
		state := map[byte]string{'I': "LOCKED", 'T': "TX", 'E': "FAILED"}[db.TxStatus()]
		if db.IsClosed() || state == "" {
			return errors.New("connection unavailable")
		}
		prompt := fmt.Sprintf("%s [%s]> ", safe(label), state)
		if pending != "" {
			prompt = "... "
		}
		line, e := read(prompt)
		if errors.Is(e, readline.ErrInterrupt) {
			pending = ""
			continue
		}
		if e == io.EOF {
			return nil
		}
		if e != nil {
			return e
		}
		s := strings.TrimSpace(line)
		if s == "\\q" {
			return nil
		}
		if s == "\\r" {
			pending = ""
			continue
		}
		if s == "" && pending == "" {
			continue
		}
		// Preserve whitespace inside multiline string literals.
		pending += strings.TrimSuffix(line, "\n") + "\n"
		if !strings.HasSuffix(s, ";") {
			continue
		}
		sql := strings.TrimSpace(pending)
		pending = ""
		command := strings.TrimSpace(strings.TrimSuffix(sql, ";"))
		switch {
		case state == "LOCKED":
			if !strings.EqualFold(command, "BEGIN") {
				fmt.Println("Refused. Use BEGIN; first.")
				continue
			}
			sql = "BEGIN"
		case strings.EqualFold(command, "ROLLBACK"):
			sql = "ROLLBACK"
		case state == "FAILED":
			fmt.Println("Refused. Use ROLLBACK; first.")
			continue
		case strings.EqualFold(command, "COMMIT"):
			var token [4]byte
			if _, err := rand.Read(token[:]); err != nil {
				return err
			}
			code := fmt.Sprintf("%x", token)
			answer, e := read("Type " + code + " to commit: ")
			if e != nil || strings.TrimSpace(answer) != code {
				fmt.Println("Commit cancelled.")
				continue
			}
			sql = "COMMIT"
		default:
			if !allowed(sql) {
				fmt.Println("Refused. Unsupported statement.")
				continue
			}
		}
		if err := execute(db, sql); err != nil {
			return err
		}
		if sql == "BEGIN" && db.TxStatus() == 'T' {
			if err := execute(db, transactionLimits); err != nil {
				return err
			}
		}
	}
}

func allowed(sql string) bool {
	word := strings.Fields(sql)[0]
	switch strings.ToUpper(word) {
	case "SELECT", "INSERT", "UPDATE", "DELETE", "WITH", "VALUES", "TABLE", "SHOW", "EXPLAIN", "MERGE", "TRUNCATE", "CREATE", "ALTER", "DROP":
		return true
	}
	return false
}

func safe(s string) string {
	q := strconv.Quote(s)
	return q[1 : len(q)-1]
}

func execute(db *pgconn.PgConn, sql string) error {
	ctx := context.Background()
	// ExecParams enforces a single statement even with zero parameters.
	result := db.ExecParams(ctx, sql, nil, nil, nil, nil).Read()
	if result.Err != nil {
		if db.IsClosed() {
			return fmt.Errorf("connection lost during execution, outcome unknown: %w", result.Err)
		}
		fmt.Println(safe(result.Err.Error()))
		return nil
	}
	out := tabwriter.NewWriter(os.Stdout, 0, 0, 2, ' ', 0)
	for _, f := range result.FieldDescriptions {
		fmt.Fprintf(out, "%s\t", safe(f.Name))
	}
	if len(result.FieldDescriptions) > 0 {
		fmt.Fprintln(out)
	}
	for _, row := range result.Rows {
		for _, cell := range row {
			value := "<NULL>"
			if cell != nil {
				value = safe(string(cell))
			}
			fmt.Fprintf(out, "%s\t", value)
		}
		fmt.Fprintln(out)
	}
	out.Flush()
	fmt.Println(result.CommandTag.String())
	return nil
}
