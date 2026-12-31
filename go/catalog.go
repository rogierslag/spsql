package main

import (
	"embed"
	"strconv"
	"strings"
)

// Both clients embed these queries. Lines starting with --+ add verbose columns.
//
//go:embed catalog/*.sql
var catalogFiles embed.FS

type catalogRequest struct {
	sql      string
	params   [][]byte
	expanded bool
}

func validFilters(filters, allowed string) bool {
	for _, c := range filters {
		if !strings.ContainsRune(allowed, c) || strings.Count(filters, string(c)) > 1 {
			return false
		}
	}
	return true
}

func catalogQuery(line string) *catalogRequest {
	cmd := strings.Fields(line)[0]
	arg := strings.TrimSpace(line[len(cmd):])
	// The first x in \dx belongs to the command.
	var verbose, system, expanded bool
	for len(cmd) > 2 && cmd != "\\dx" {
		last := cmd[len(cmd)-1]
		if last != '+' && last != 'S' && last != 'x' {
			break
		}
		switch {
		case last == '+' && !verbose:
			verbose = true
		case last == 'S' && !system:
			system = true
		case last == 'x' && !expanded:
			expanded = true
		default:
			return nil
		}
		cmd = cmd[:len(cmd)-1]
	}
	if system {
		switch cmd {
		case "\\du", "\\dg", "\\drg", "\\dn", "\\dL", "\\dd", "\\dT", "\\dD", "\\do", "\\dc", "\\dO", "\\da", "\\dp", "\\z":
		default:
			if !strings.HasPrefix(cmd, "\\df") && (!strings.HasPrefix(cmd, "\\d") || strings.Trim(cmd[2:], "tivmsE") != "") {
				return nil
			}
		}
	}
	if strings.ContainsRune(arg, '`') {
		return nil
	}
	name, schema, ok := catalogPattern(arg)
	if !ok || arg != "" && name == "" {
		return nil
	}
	if system && arg == "" {
		name = "%"
	}
	args := [][]byte{[]byte(name)}
	var file string
	switch cmd {
	case "\\du", "\\dg":
		file = "roles"
	case "\\db":
		file = "tablespaces"
	case "\\drg":
		file = "memberships"
	case "\\drds":
		file = "role_settings"
	case "\\ddp":
		file = "default_privileges"
	case "\\dconfig":
		file = "settings"
	case "\\dC":
		file = "casts"
	case "\\dL":
		file = "languages"
	case "\\dA":
		file = "methods"
	case "\\dAc":
		file = "classes"
	case "\\dAf":
		file = "families"
	case "\\dAo":
		file = "family_operators"
	case "\\dAp":
		file = "family_functions"
	case "\\dl", "\\lo_list":
		file = "large_objects"
	case "\\dy":
		file = "event_triggers"
	case "\\dRp":
		file = "publications"
	case "\\dRs":
		file = "subscriptions"
	case "\\des":
		file = "servers"
	case "\\deu":
		file = "mappings"
	case "\\dew":
		file = "wrappers"
	case "\\dn":
		file = "schemas"
	case "\\l", "\\list", "\\dx":
		file = "databases"
		if cmd == "\\dx" {
			file = "extensions"
		}
	default:
		args = append(args, []byte(schema))
		switch {
		case cmd == "\\da" || strings.HasPrefix(cmd, "\\df") && validFilters(cmd[3:], "anptw"):
			kind := strings.TrimPrefix(cmd, "\\df")
			if cmd == "\\da" {
				kind = "a"
			}
			args = append(args, []byte(kind))
			file = "functions"
		case strings.HasPrefix(cmd, "\\dP"):
			filters := cmd[3:]
			if !validFilters(filters, "itn") {
				return nil
			}
			args = append(args, []byte(filters))
			file = "partitions"
		case cmd == "\\sv", cmd == "\\sf":
			if arg == "" {
				return nil
			}
			args = append(args, []byte(strconv.FormatBool(verbose)))
			if cmd == "\\sf" {
				file = "routines"
			} else {
				file = "views"
			}
		case cmd == "\\dT":
			file = "types"
		case cmd == "\\dD":
			file = "domains"
		case cmd == "\\do":
			file = "operators"
		case cmd == "\\dc":
			file = "conversions"
		case cmd == "\\dO":
			file = "collations"
		case cmd == "\\dd":
			file = "comments"
		case cmd == "\\det":
			file = "foreign_tables"
		case cmd == "\\dF":
			file = "pg_ts_config"
		case cmd == "\\dFd":
			file = "pg_ts_dict"
		case cmd == "\\dFp":
			file = "pg_ts_parser"
		case cmd == "\\dFt":
			file = "pg_ts_template"
		case cmd == "\\dX":
			file = "statistics"
		case cmd == "\\dp" || cmd == "\\z":
			if verbose {
				return nil
			}
			file = "privileges"
		case cmd == "\\d" && arg != "":
			file = "describe"
		case strings.HasPrefix(cmd, "\\d") && validFilters(cmd[2:], "tivmsE"):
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
					return nil
				}
			}
			if kinds == "" {
				kinds = "rpvmSf"
			}
			args = append(args, []byte(kinds))
		default:
			return nil
		}
	}
	if len(args) == 1 && schema != "" {
		return nil
	}
	data, err := catalogFiles.ReadFile("catalog/" + file + ".sql")
	if err != nil {
		panic(err)
	}
	sql := string(data)
	if verbose {
		if !strings.Contains(sql, "--+") {
			return nil
		}
		sql = strings.ReplaceAll(sql, "--+", "")
	}
	return &catalogRequest{sql, args, expanded}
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
