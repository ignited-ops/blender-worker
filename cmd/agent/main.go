// Command agent runs on the Mac Studio. It dials the relay server and serves
// the local Flamenco Manager and the render output directory over that
// connection.
package main

import (
	"context"
	"flag"
	"log"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/ignited-ops/blender-worker/internal/agentserver"
	"github.com/ignited-ops/blender-worker/internal/tunnel"
)

func envOr(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}

// blenderVersion returns e.g. "5.3.1", or "" when it cannot be determined.
func blenderVersion(bin string) string {
	if bin == "" {
		return ""
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, bin, "--version").Output()
	if err != nil {
		log.Printf("cannot read Blender version from %s: %v", bin, err)
		return ""
	}
	for _, line := range strings.Split(string(out), "\n") {
		if rest, ok := strings.CutPrefix(strings.TrimSpace(line), "Blender "); ok {
			return strings.Fields(rest)[0]
		}
	}
	return ""
}

func main() {
	relay := flag.String("relay", envOr("AGENT_RELAY_URL", ""), "relay address, e.g. http://render-relay.example.internal:8080")
	tokenFile := flag.String("token-file", envOr("AGENT_TOKEN_FILE", ""), "file holding the agent token (or set AGENT_TOKEN)")
	flamenco := flag.String("flamenco", envOr("AGENT_FLAMENCO_URL", "http://127.0.0.1:8080"), "local Flamenco Manager address")
	rendersDir := flag.String("renders", envOr("AGENT_RENDERS_DIR", "/Users/Shared/flamenco/renders"), "render output directory to publish read-only")
	blender := flag.String("blender", envOr("AGENT_BLENDER_BIN", ""), "Blender executable; its version is reported to members (optional)")
	conns := flag.Int("conns", 8, "idle connections to keep parked on the relay")
	flag.Parse()

	token := strings.TrimSpace(os.Getenv("AGENT_TOKEN"))
	if *tokenFile != "" {
		b, err := os.ReadFile(*tokenFile)
		if err != nil {
			log.Fatalf("read token file: %v", err)
		}
		token = strings.TrimSpace(string(b))
	}
	if *relay == "" || token == "" {
		log.Fatal("--relay and a token (AGENT_TOKEN or --token-file) are required")
	}

	handler, err := agentserver.New(agentserver.Config{
		FlamencoURL:    *flamenco,
		RendersDir:     *rendersDir,
		BlenderVersion: blenderVersion(*blender),
	})
	if err != nil {
		log.Fatal(err)
	}
	name, _ := os.Hostname()
	d := &tunnel.Dialer{RelayURL: *relay, Token: token, Name: name, Conns: *conns}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	go d.Run(ctx)

	srv := &http.Server{
		Handler:           handler,
		ReadHeaderTimeout: 30 * time.Second,
		// Longer than the relay's idle timeout, so the relay retires quiet
		// connections first and never reuses one we already closed.
		IdleTimeout: 120 * time.Second,
	}
	go func() {
		<-ctx.Done()
		d.Close()
		shutdown, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = srv.Shutdown(shutdown)
	}()
	log.Printf("agent serving Flamenco %s and %s through relay %s", *flamenco, *rendersDir, *relay)
	if err := srv.Serve(d); err != nil && err != http.ErrServerClosed {
		log.Fatal(err)
	}
}
