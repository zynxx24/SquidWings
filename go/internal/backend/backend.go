// Package backend runs the Python server behind the gateway (docs/GO_MIGRATION.md, phase 0) and
// stops it with the gateway, child processes included.
package backend

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"time"
)

// Config says how to start Python: the repo root, the interpreter and the internal port.
type Config struct {
	Root   string
	Python string // empty: the repo's .venv
	Port   int
	// NoUpdate skips Python's update from GitHub at start and every 12 hours (main.py --no-update).
	NoUpdate bool
	// TunnelPort, when set, opens the Cloudflare tunnel and points it at this port (the gateway).
	TunnelPort int
	Args       []string // extra arguments for `main.py web`
}

// Process is a running Python server.
type Process struct {
	cmd  *exec.Cmd
	done chan error
	URL  string
}

// Interpreter is the repo's virtualenv Python (Windows: .venv\Scripts\python.exe).
func Interpreter(root string) string {
	if runtime.GOOS == "windows" {
		return filepath.Join(root, ".venv", "Scripts", "python.exe")
	}
	return filepath.Join(root, ".venv", "bin", "python")
}

// Arguments is the command line for Python: `main.py web` on 127.0.0.1:<Port>, never on another
// address. Python keeps updating itself (it restarts in place with execv, so the process stays
// the same) unless NoUpdate. With TunnelPort the public link goes to the gateway; Python still
// checks the access PIN, because the gateway passes the tunnel's headers on.
func Arguments(cfg Config) []string {
	args := []string{"main.py"}
	if cfg.NoUpdate {
		args = append(args, "--no-update")
	}
	args = append(args, "web", "--host", "127.0.0.1", "--port", fmt.Sprint(cfg.Port), "--strict-port")
	if cfg.TunnelPort > 0 {
		args = append(args, "--tunnel", "--tunnel-port", fmt.Sprint(cfg.TunnelPort))
	}
	return append(args, cfg.Args...)
}

// Start launches Python (Arguments) and waits until /api/health answers.
func Start(ctx context.Context, cfg Config) (*Process, error) {
	python := cfg.Python
	if python == "" {
		python = Interpreter(cfg.Root)
	}
	if _, err := os.Stat(python); err != nil {
		return nil, fmt.Errorf("Python tidak ditemukan di %s; jalankan dulu: python scripts/setup.py", python)
	}
	cmd := exec.Command(python, Arguments(cfg)...)
	cmd.Dir = cfg.Root
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	cmd.Env = append(os.Environ(), "PYTHONUNBUFFERED=1")
	ownGroup(cmd)
	if err := cmd.Start(); err != nil {
		return nil, fmt.Errorf("server Python tidak bisa dijalankan: %w", err)
	}
	p := &Process{cmd: cmd, done: make(chan error, 1), URL: fmt.Sprintf("http://127.0.0.1:%d", cfg.Port)}
	go func() { p.done <- cmd.Wait() }()
	if err := p.waitReady(ctx, 180*time.Second); err != nil {
		p.Stop()
		return nil, err
	}
	return p, nil
}

func (p *Process) waitReady(ctx context.Context, limit time.Duration) error {
	deadline := time.Now().Add(limit)
	client := &http.Client{Timeout: 3 * time.Second}
	for time.Now().Before(deadline) {
		select {
		case err := <-p.done:
			p.done <- err
			return fmt.Errorf("server Python berhenti saat menyala: %v", err)
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(500 * time.Millisecond):
		}
		resp, err := client.Get(p.URL + "/api/health")
		if err == nil {
			resp.Body.Close()
			if resp.StatusCode < 500 {
				return nil
			}
		}
	}
	return errors.New("server Python belum siap setelah 3 menit; lihat log di atas")
}

// Done delivers Python's exit error once it stops.
func (p *Process) Done() <-chan error { return p.done }

// Stop ends Python and everything it started: a polite signal first, then a kill after 10 seconds.
func (p *Process) Stop() {
	if p.cmd.Process == nil {
		return
	}
	interruptGroup(p.cmd)
	select {
	case err := <-p.done:
		p.done <- err
	case <-time.After(10 * time.Second):
		killGroup(p.cmd)
	}
}
