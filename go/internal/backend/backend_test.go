package backend

import (
	"reflect"
	"testing"
)

func TestArgumentsKeepPythonOnLoopbackAndUpdating(t *testing.T) {
	got := Arguments(Config{Port: 8090})
	want := []string{"main.py", "web", "--host", "127.0.0.1", "--port", "8090", "--strict-port"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("Arguments = %v, want %v", got, want)
	}
}

func TestArgumentsNoUpdateAndTunnelToTheGateway(t *testing.T) {
	got := Arguments(Config{Port: 8090, NoUpdate: true, TunnelPort: 8080, Args: []string{"--no-trading"}})
	want := []string{"main.py", "--no-update", "web", "--host", "127.0.0.1", "--port", "8090", "--strict-port",
		"--tunnel", "--tunnel-port", "8080", "--no-trading"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("Arguments = %v, want %v", got, want)
	}
}
