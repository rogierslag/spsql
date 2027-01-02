package main

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"errors"
	"fmt"
	"os"
	"os/signal"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/chzyer/readline"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/xdg-go/scram"
	"github.com/xdg-go/stringprep"
	"golang.org/x/sys/unix"
)

const passwordSettings = `SELECT current_user, pg_catalog.current_setting('password_encryption'),
 COALESCE(pg_catalog.current_setting('scram_iterations', true), '4096'),
 pg_catalog.current_setting('max_identifier_length')`

var passwordRole = regexp.MustCompile(`^([a-zA-Z_][a-zA-Z_0-9$]*|"([^"]|"")+")$`)

// Read directly from the terminal so neither value enters the line editor.
func readSecret(tty *os.File, interrupt chan os.Signal, prompt string) string {
	if _, err := fmt.Fprint(os.Stderr, prompt); err != nil {
		return ""
	}
	defer fmt.Fprintln(os.Stderr)
	var value []byte
	poll := []unix.PollFd{{Fd: int32(tty.Fd()), Events: unix.POLLIN}}
	for {
		select {
		case <-interrupt:
			return ""
		default:
		}
		n, err := unix.Poll(poll, 100)
		if err == unix.EINTR || (err == nil && n == 0) {
			continue
		}
		if err != nil {
			return ""
		}
		var b [1]byte
		if _, err := tty.Read(b[:]); err != nil {
			return ""
		}
		switch b[0] {
		case 3, 4:
			return ""
		case '\r', '\n':
			if !utf8.Valid(value) {
				return ""
			}
			return string(value)
		case 8, 127:
			_, size := utf8.DecodeLastRune(value)
			value = value[:len(value)-size]
		default:
			value = append(value, b[0])
		}
	}
}

// Connect2 handles password-file permissions and credential precedence. Retry
// only an authentication failure, before the caller can send any SQL.
func connectDatabase(ctx context.Context, dsn string, noPassword bool) (*pgconn.PgConn, error) {
	db, err := pgconn.Connect2(ctx, dsn, pgconn.ConnectOptions2{})
	var failure *pgconn.ConnectionError
	var server *pgconn.PgError
	if err == nil || noPassword || os.Getenv("PGPASSWORD") != "" ||
		!errors.As(err, &failure) || !errors.As(failure.Err, &server) || server.Code != "28P01" {
		return db, err
	}
	password, readErr := loginPassword()
	if readErr != nil {
		return nil, readErr
	}
	if password == "" {
		return nil, err
	}
	return pgconn.Connect2(ctx, dsn, pgconn.ConnectOptions2{
		PasswordProvider: func(_ context.Context, info pgconn.ConnectionInfo) (string, error) {
			if info.User != failure.Info.User || info.Database != failure.Info.Database || info.Host != failure.Info.Host || info.Port != failure.Info.Port {
				return "", errors.New("connection target changed during authentication")
			}
			return password, nil
		},
	})
}

func loginPassword() (password string, err error) {
	tty := os.Stdin
	if !readline.IsTerminal(int(tty.Fd())) {
		tty, err = os.Open("/dev/tty")
		if err != nil {
			return "", nil
		}
		defer tty.Close()
	}
	interrupt := make(chan os.Signal, 1)
	signal.Notify(interrupt, os.Interrupt)
	defer signal.Stop(interrupt)
	fd := int(tty.Fd())
	old, err := readline.MakeRaw(fd)
	if err != nil {
		return "", err
	}
	defer func() { err = readline.Restore(fd, old) }()
	return readSecret(tty, interrupt, "Password: "), nil
}

func newPassword() (password string, err error) {
	interrupt := make(chan os.Signal, 1)
	signal.Notify(interrupt, os.Interrupt)
	defer signal.Stop(interrupt)
	old, err := readline.MakeRaw(0)
	if err != nil {
		return "", err
	}
	defer func() { err = readline.Restore(0, old) }()
	first := readSecret(os.Stdin, interrupt, "New password: ")
	if first == "" || first != readSecret(os.Stdin, interrupt, "Repeat password: ") {
		return "", nil
	}
	select {
	case <-interrupt:
		return "", nil
	default:
		return first, nil
	}
}

func passwordSQL(db *pgconn.PgConn, arg string) (string, error) {
	if arg != "" && !passwordRole.MatchString(arg) {
		fmt.Fprintln(os.Stderr, "Refused. Expected one role name.")
		return "", nil
	}
	result := db.ExecParams(context.Background(), passwordSettings, nil, nil, nil, nil).Read()
	if result.Err != nil {
		return "", result.Err
	}
	if db.TxStatus() != 'T' || len(result.Rows) != 1 || len(result.Rows[0]) != 4 {
		return "", fmt.Errorf("unexpected password settings response")
	}
	row := result.Rows[0]
	role := string(row[0])
	if arg != "" {
		role = arg
		if arg[0] == '"' {
			role = strings.ReplaceAll(arg[1:len(arg)-1], `""`, `"`)
		}
	}
	limit, _ := strconv.Atoi(string(row[3]))
	iterations, _ := strconv.Atoi(string(row[2]))
	if len(role) > limit || string(row[1]) != "scram-sha-256" || iterations < 4096 || iterations > 1000000 {
		fmt.Fprintln(os.Stderr, "Refused. Unsupported role or SCRAM settings.")
		return "", nil
	}
	password, err := newPassword()
	if err != nil {
		return "", err
	}
	prepared, err := stringprep.SASLprep.Prepare(password)
	if err != nil || prepared == "" {
		fmt.Fprintln(os.Stderr, "Password change cancelled.")
		return "", nil
	}
	client, err := scram.SHA256.NewClientUnprepped("", prepared, "")
	if err != nil {
		return "", fmt.Errorf("cannot prepare password")
	}
	salt := make([]byte, 16)
	rand.Read(salt)
	keys, err := client.GetStoredCredentialsWithError(scram.KeyFactors{Salt: string(salt), Iters: iterations})
	if err != nil {
		return "", fmt.Errorf("cannot generate password verifier")
	}
	encode := base64.StdEncoding.EncodeToString
	return fmt.Sprintf(`ALTER ROLE "%s" PASSWORD 'SCRAM-SHA-256$%d:%s$%s:%s'`, strings.ReplaceAll(role, `"`, `""`), iterations, encode(salt), encode(keys.StoredKey), encode(keys.ServerKey)), nil
}
