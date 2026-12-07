//go:build darwin

package main

import (
	"errors"
	"os"
	"os/exec"
	"strconv"
	"strings"
)

func processIdentity(pid int) (Identity, error) {
	cmd := exec.Command("ps", "-p", strconv.Itoa(pid), "-o", "lstart=")
	cmd.Env = append(os.Environ(), "LC_ALL=C")
	out, err := cmd.Output()
	if err != nil {
		return Identity{}, err
	}
	started := strings.TrimSpace(string(out))
	if started == "" {
		return Identity{}, errors.New("could not read process start time")
	}
	return Identity{PID: pid, Started: started}, nil
}
