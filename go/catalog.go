package main

import (
	"embed"
	"strings"
)

// Both clients embed these queries. Lines starting with --+ add verbose columns.
//
//go:embed catalog/*.sql
var catalogFiles embed.FS

func catalogQuery(line string) (string, [][]byte, bool) {
	cmd := strings.Fields(line)[0]
	arg := strings.TrimSpace(line[len(cmd):])
	cmd, verbose := strings.CutSuffix(cmd, "+")
	cmd, system := strings.CutSuffix(cmd, "S")
	name, schema, ok := catalogPattern(arg)
	if !ok || arg != "" && name == "" {
		return "", nil, false
	}
	if system && arg == "" {
		name = "%"
	}
	args := [][]byte{[]byte(name)}
	var file string
	switch cmd {
	case "\\du":
		file = "roles"
	case "\\dn":
		file = "schemas"
	case "\\l", "\\list", "\\dx":
		if system {
			return "", nil, false
		}
		file = "databases"
		if cmd == "\\dx" {
			file = "extensions"
		}
	default:
		args = append(args, []byte(schema))
		switch {
		case cmd == "\\df":
			file = "functions"
		case cmd == "\\dp" || cmd == "\\z":
			if verbose {
				return "", nil, false
			}
			file = "privileges"
		case cmd == "\\d" && arg != "":
			file = "describe"
		case strings.HasPrefix(cmd, "\\d"):
			file = "relations"
			kinds := ""
			for _, c := range cmd[2:] {
				switch c {
				case 't':
					kinds += "rp"
				case 'v':
					kinds += "v"
				case 'm':
					kinds += "m"
				case 's':
					kinds += "S"
				case 'i':
					kinds += "iI"
				case 'E':
					kinds += "f"
				default:
					return "", nil, false
				}
			}
			if kinds == "" {
				kinds = "rpvmSf"
			}
			args = append(args, []byte(kinds))
		default:
			return "", nil, false
		}
	}
	if len(args) == 1 && schema != "" {
		return "", nil, false
	}
	data, err := catalogFiles.ReadFile("catalog/" + file + ".sql")
	if err != nil {
		panic(err)
	}
	sql := string(data)
	if verbose {
		sql = strings.ReplaceAll(sql, "--+", "")
	}
	return sql, args, true
}

// Convert psql globs to LIKE parameters. Empty strings mean no filter.
func catalogPattern(arg string) (string, string, bool) {
	var part strings.Builder
	schema := ""
	quoted := false
	for len(arg) > 0 {
		c := arg[0]
		arg = arg[1:]
		if c == '"' {
			if !quoted || !strings.HasPrefix(arg, "\"") {
				quoted = !quoted
				continue
			}
			arg = arg[1:]
		} else if !quoted {
			switch c {
			case '.':
				if schema != "" || part.Len() == 0 {
					return "", "", false
				}
				schema = part.String()
				part.Reset()
				continue
			case '*':
				part.WriteByte('%')
				continue
			case '?':
				part.WriteByte('_')
				continue
			default:
				if !ident(c) && c != '$' && c != '%' {
					return "", "", false
				}
				if c >= 'A' && c <= 'Z' {
					c += 'a' - 'A'
				}
			}
		}
		if c == '_' || c == '%' || c == '\\' {
			part.WriteByte('\\')
		}
		part.WriteByte(c)
	}
	return part.String(), schema, !quoted
}
