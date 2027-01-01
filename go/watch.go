package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgconn"
)

type watchOptions struct {
	interval       time.Duration
	count, minimum int64
}

func parseWatch(command string) (watchOptions, bool) {
	w := watchOptions{}
	for _, arg := range strings.Fields(command)[1:] {
		key, value, named := strings.Cut(arg, "=")
		if !named {
			key, value = "i", arg
		}
		if value == "" || strings.Trim(value, "0123456789.") != "" {
			return w, false
		}
		switch key {
		case "i", "interval":
			d, err := time.ParseDuration(value + "s")
			if err != nil || d < time.Millisecond || d > 24*time.Hour || w.interval != 0 {
				return w, false
			}
			w.interval = d
		case "c", "count", "m", "min_rows":
			n, err := strconv.ParseInt(value, 10, 32)
			if err != nil || n < 1 {
				return w, false
			}
			target := &w.count
			if key[0] == 'm' {
				target = &w.minimum
			}
			if *target != 0 {
				return w, false
			}
			*target = n
		default:
			return w, false
		}
	}
	if w.interval == 0 {
		w.interval = 2 * time.Second
	}
	return w, true
}

func monitorOnce(db *pgconn.PgConn, sql string, output outputOptions) error {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	_, err := watchSample(ctx, db, sql, output)
	return err
}

func watch(db *pgconn.PgConn, sql string, output outputOptions, w watchOptions) error {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	for sample := int64(1); ctx.Err() == nil; sample++ {
		if !output.quiet {
			fmt.Fprintf(os.Stderr, "Watch %d | READ ONLY | every %gs | %s UTC\n", sample, w.interval.Seconds(), time.Now().UTC().Format("15:04:05"))
		}
		rows, err := watchSample(ctx, db, sql, output)
		if err != nil || sample == w.count || rows < w.minimum {
			return err
		}
		select {
		case <-ctx.Done():
			return nil
		case <-time.After(w.interval):
		}
	}
	return nil
}

func watchSample(ctx context.Context, db *pgconn.PgConn, sql string, output outputOptions) (int64, error) {
	internal := outputOptions{quiet: true, hideLimits: true}
	var tag string
	err := execute(db, "", "BEGIN READ ONLY", nil, internal, &tag)
	if err != nil && db.TxStatus() == 'I' {
		return 0, err
	}
	if err == nil && db.TxStatus() == 'T' {
		err = execute(db, "", transactionLimits, nil, internal, &tag)
	}
	if err == nil && db.TxStatus() == 'T' && ctx.Err() == nil {
		// Cancel out of band so pgx can drain the original connection to ReadyForQuery.
		done := make(chan struct{})
		cancel := context.AfterFunc(ctx, func() {
			defer close(done)
			timeout, stop := context.WithTimeout(context.Background(), 5*time.Second)
			defer stop()
			if db.CancelRequest(timeout) != nil {
				fmt.Fprintln(os.Stderr, "Cancel request failed. Waiting for the query to finish.")
			}
		})
		start := time.Now()
		err = execute(db, "", sql, nil, output, &tag)
		if !cancel() {
			<-done
		}
		if output.timing {
			fmt.Printf("Time: %.3f ms\n", time.Since(start).Seconds()*1000)
		}
	}
	var pg *pgconn.PgError
	if db.IsClosed() || (err != nil && !errors.As(err, &pg)) || (err == nil && db.TxStatus() != 'T') || (err != nil && db.TxStatus() != 'E') {
		return 0, errors.New("watch stopped with uncertain connection state")
	}
	var rollback string
	if execute(db, "", "ROLLBACK", nil, internal, &rollback) != nil || db.TxStatus() != 'I' || rollback != "ROLLBACK" {
		return 0, errors.New("watch rollback failed")
	}
	if ctx.Err() != nil && (err == nil || pg.Code == "57014") {
		return 0, nil
	}
	if err != nil {
		return 0, err
	}
	return strconv.ParseInt(strings.TrimPrefix(tag, "SELECT "), 10, 64)
}
