package main

import (
	"embed"
	"strings"
)

//go:embed monitor/*.sql
var monitors embed.FS

func monitorQuery(cmd string) string {
	switch cmd {
	case `\activity`, `\locks`, `\progress`, `\transactions`, `\replication`, `\connections`, `\sizes`, `\vacuum`:
		data, err := monitors.ReadFile("monitor/" + strings.TrimPrefix(cmd, `\`) + ".sql")
		if err != nil {
			panic(err)
		}
		return string(data)
	}
	return ""
}
