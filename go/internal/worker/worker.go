// Package worker answers the Python side's heavy work over stdin and stdout, one JSON object per
// line (brain/utils/go_worker.py starts it as a child process: no port, nothing to reach from the
// network). Requests run concurrently; each answer carries the id of its request.
//
//	-> {"id": 1, "op": "search", "args": {...}}
//	<- {"id": 1, "ok": true, "result": {...}}
//	<- {"id": 1, "ok": false, "error": "...", "unsupported": true}
package worker

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"runtime"
	"sync"

	"github.com/zynxx24/SquidWings/go/internal/fsearch"
	"github.com/zynxx24/SquidWings/go/internal/webextract"
)

// Protocol is checked by Python at start: a stale binary after an update is not used.
const Protocol = 1

// maxRequestBytes bounds one request line (a large HTML page fits easily).
const maxRequestBytes = 64 << 20

type request struct {
	ID   int64           `json:"id"`
	Op   string          `json:"op"`
	Args json.RawMessage `json:"args"`
}

type response struct {
	ID          int64  `json:"id"`
	OK          bool   `json:"ok"`
	Result      any    `json:"result,omitempty"`
	Error       string `json:"error,omitempty"`
	Unsupported bool   `json:"unsupported,omitempty"`
}

// Serve reads requests until in closes (Python exited), so the worker never outlives its parent.
func Serve(in io.Reader, out io.Writer) error {
	reader := bufio.NewReaderSize(in, 1<<20)
	writer := bufio.NewWriter(out)
	var mu sync.Mutex
	send := func(r response) {
		line, err := json.Marshal(r)
		if err != nil {
			line, _ = json.Marshal(response{ID: r.ID, Error: "jawaban tidak bisa ditulis: " + err.Error()})
		}
		mu.Lock()
		defer mu.Unlock()
		_, _ = writer.Write(append(line, '\n'))
		_ = writer.Flush()
	}
	slots := make(chan struct{}, runtime.NumCPU())
	var wg sync.WaitGroup
	defer wg.Wait()
	for {
		line, err := readLine(reader)
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return err
		}
		var req request
		if err := json.Unmarshal(line, &req); err != nil {
			send(response{ID: -1, Error: "permintaan bukan JSON: " + err.Error()})
			continue
		}
		slots <- struct{}{}
		wg.Add(1)
		go func() {
			defer wg.Done()
			defer func() { <-slots }()
			send(handle(req))
		}()
	}
}

func readLine(r *bufio.Reader) ([]byte, error) {
	var line []byte
	for {
		chunk, isPrefix, err := r.ReadLine()
		if err != nil {
			return nil, err
		}
		line = append(line, chunk...)
		if len(line) > maxRequestBytes {
			return nil, fmt.Errorf("permintaan lebih dari %d MB", maxRequestBytes>>20)
		}
		if !isPrefix {
			return line, nil
		}
	}
}

func handle(req request) (resp response) {
	resp.ID = req.ID
	defer func() {
		if p := recover(); p != nil {
			resp = response{ID: req.ID, Error: fmt.Sprintf("worker Go gagal di %s: %v", req.Op, p)}
		}
	}()
	switch req.Op {
	case "hello":
		return response{ID: req.ID, OK: true, Result: map[string]int{"protocol": Protocol}}
	case "search":
		var args fsearch.Request
		if err := json.Unmarshal(req.Args, &args); err != nil {
			return response{ID: req.ID, Error: "argumen search salah: " + err.Error()}
		}
		re, err := fsearch.Compile(args.Pattern, args.Regex, args.CaseSensitive)
		if err != nil {
			return response{ID: req.ID, Error: err.Error(), Unsupported: true}
		}
		return response{ID: req.ID, OK: true, Result: fsearch.Search(args, re)}
	case "extract":
		var args struct {
			HTML string `json:"html"`
		}
		if err := json.Unmarshal(req.Args, &args); err != nil {
			return response{ID: req.ID, Error: "argumen extract salah: " + err.Error()}
		}
		return response{ID: req.ID, OK: true, Result: webextract.Extract(args.HTML)}
	}
	return response{ID: req.ID, Error: "op tidak dikenal: " + req.Op, Unsupported: true}
}
