// Command squidwings is the web side of SquidWings in Go (docs/RUST_MIGRATION.md): the
// gateway. It starts the Python server on an internal loopback port, serves the chat page's static
// files itself and passes every other request to Python. Heavy work runs in the Rust worker
// (rust/, started by Python), machine learning stays in Python.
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
)

func main() {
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
	gamePort := flag.Int("game-port", 8095, "port berisi game saja untuk link mabar ke teman, tanpa akses ke SquidWings; dibuka hanya bila add-on game aktif; 0 = mati")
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

	gw := gateway.New(backendURL, filepath.Join(repo, "web", "static"))
	server := newServer(*host, *port, gw)
	listener, err := net.Listen("tcp", server.Addr)
	if err != nil {
		return fmt.Errorf("port %d sedang dipakai program lain; pilih yang lain dengan --port: %w", *port, err)
	}
	served := make(chan error, 1)
	go func() { served <- server.Serve(listener) }()
	if *gamePort != 0 && gw.GameOn() { // Python is up by now; switching the add-on on needs a restart anyway
		game := newServer(*host, *gamePort, gw.GameOnly(filepath.Join(repo, "addons", "game", "web", "static")))
		if gameListener, err := net.Listen("tcp", game.Addr); err != nil {
			log.Printf("[gateway] port game %d sedang dipakai, link khusus mabar tidak tersedia (pilih yang lain dengan --game-port): %v", *gamePort, err)
		} else {
			go func() {
				if err := game.Serve(gameListener); !errors.Is(err, http.ErrServerClosed) {
					log.Printf("[gateway] port game berhenti: %v", err)
				}
			}()
			defer game.Close()
		}
	}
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

func newServer(host string, port int, h http.Handler) *http.Server {
	return &http.Server{Addr: net.JoinHostPort(host, fmt.Sprint(port)), Handler: h, ReadHeaderTimeout: 10 * time.Second, IdleTimeout: 120 * time.Second}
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
