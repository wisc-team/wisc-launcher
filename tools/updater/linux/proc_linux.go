//go:build linux

package main

import (
	"errors"
	"fmt"
	"os"
	"strings"
)

func processIdentity(pid int) (Identity, error) {
	raw, err := os.ReadFile(fmt.Sprintf("/proc/%d/stat", pid))
	if err != nil {
		return Identity{}, err
	}
	text := string(raw)
	rparen := strings.LastIndex(text, ")")
	if rparen == -1 || rparen+2 >= len(text) {
		return Identity{}, errors.New("invalid /proc/stat format")
	}
	fields := strings.Fields(text[rparen+2:])
	if len(fields) < 20 {
		return Identity{}, errors.New("invalid /proc/stat fields")
	}
	return Identity{PID: pid, Started: fields[19]}, nil
}
