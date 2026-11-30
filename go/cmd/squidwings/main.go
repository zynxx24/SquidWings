// Command squidwings is the Go side of SquidWings (docs/GO_MIGRATION.md).
//
// Without arguments it is the gateway: it starts the Python server on an internal loopback port,
// serves the chat page's static files itself and passes every other request to Python.
// `squidwings worker` is started by Python itself (brain/utils/go_worker.py) for the heavy tools.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"

	"github.com/zynxx24/SquidWings/go/internal/backend"
	"github.com/zynxx24/SquidWings/go/internal/gateway"
	"github.com/zynxx24/SquidWings/go/internal/worker"
)

func main() {
	// `squidwings worker`: the heavy tools for the Python side, over stdin and stdout.
	if len(os.Args) > 1 && os.Args[1] == "worker" {
		if err := worker.Serve(os.Stdin, os.Stdout); err != nil {
			log.Printf("[worker] %v", err)
			os.Exit(1)
		}
		return
	}
	if err := run(); err != nil {
		log.Printf("[gateway] %v", err)
		os.Exit(1)
	}
}

func run() error {
	host := flag.String("host", "127.0.0.1", "alamat gateway (sementara hanya loopback, lihat docs/GO_MIGRATION.md)")
	port := flag.Int("port", 8080, "port gateway")
	backendPort := flag.Int("backend-port", 8090, "port internal server Python")
	attach := flag.String("attach", "", "pakai server Python yang sudah jalan di alamat ini (contoh http://127.0.0.1:8090), tanpa menyalakan yang baru")
	root := flag.String("root", "", "folder repo SquidWings (bawaan: induk folder go/)")
	python := flag.String("python", "", "interpreter Python (bawaan: .venv repo)")
	tunnel := flag.Bool("tunnel", false, "buka link Cloudflare untuk HP ke gateway ini; PIN akses tetap diperiksa Python, link dikirim ke Telegram")
	noUpdate := flag.Bool("no-update", false, "jangan ambil versi terbaru dari GitHub saat menyala dan tiap 12 jam")
	flag.Parse()

	if ip := net.ParseIP(*host); *host != "localhost" && (ip == nil || !ip.IsLoopback()) {
		return fmt.Errorf("--host %s ditolak: sampai access PIN pindah ke Go (fase 3), gateway hanya untuk komputer ini. Untuk HP, pakai --tunnel", *host)
	}
	if *tunnel && *attach != "" {
		return errors.New("--tunnel tidak bisa dengan --attach: tunnel dibuka oleh server Python yang dinyalakan gateway")
	}
	repo, err := repoRoot(*root)
	if err != nil {
		return err
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	target := *attach
	var py *backend.Process
	if target == "" {
		log.Printf("[gateway] menyalakan server Python di 127.0.0.1:%d", *backendPort)
		cfg := backend.Config{Root: repo, Python: *python, Port: *backendPort, NoUpdate: *noUpdate}
		if *tunnel {
			cfg.TunnelPort = *port
		}
		py, err = backend.Start(ctx, cfg)
		if err != nil {
			return err
		}
		defer py.Stop()
		target = py.URL
	}
	backendURL, err := url.Parse(target)
	if err != nil || backendURL.Host == "" {
		return fmt.Errorf("alamat server Python tidak valid: %q", target)
	}

	server := &http.Server{
		Addr:              net.JoinHostPort(*host, fmt.Sprint(*port)),
		Handler:           gateway.New(backendURL, filepath.Join(repo, "web", "static")),
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       120 * time.Second,
	}
	listener, err := net.Listen("tcp", server.Addr)
	if err != nil {
		return fmt.Errorf("port %d sedang dipakai program lain; pilih yang lain dengan --port: %w", *port, err)
	}
	served := make(chan error, 1)
	go func() { served <- server.Serve(listener) }()
	log.Printf("[gateway] SquidWings siap di http://%s (Python di %s)", server.Addr, target)

	var pythonDone <-chan error
	if py != nil {
		pythonDone = py.Done()
	}
	select {
	case <-ctx.Done():
		log.Printf("[gateway] berhenti")
	case err := <-served:
		if !errors.Is(err, http.ErrServerClosed) {
			return err
		}
	case err := <-pythonDone:
		return fmt.Errorf("server Python berhenti sendiri (%v); gateway ikut berhenti", err)
	}
	shutdown, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	return server.Shutdown(shutdown)
}

// repoRoot is --root, or the folder above go/ that holds main.py.
func repoRoot(given string) (string, error) {
	candidates := []string{given}
	if given == "" {
		if wd, err := os.Getwd(); err == nil {
			candidates = []string{wd, filepath.Dir(wd)}
		}
		if exe, err := os.Executable(); err == nil {
			candidates = append(candidates, filepath.Dir(filepath.Dir(exe)), filepath.Dir(filepath.Dir(filepath.Dir(exe))))
		}
	}
	for _, dir := range candidates {
		if dir == "" {
			continue
		}
		if _, err := os.Stat(filepath.Join(dir, "main.py")); err == nil {
			return filepath.Abs(dir)
		}
	}
	return "", errors.New("folder repo SquidWings (berisi main.py) tidak ketemu; berikan dengan --root")
}
