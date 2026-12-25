// Package e2e wires a real relay, a real agent and a fake Flamenco together
// over loopback TCP and exercises the paths Flamenco depends on.
package e2e

import (
	"archive/zip"
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/ignited-ops/blender-worker/internal/agentserver"
	"github.com/ignited-ops/blender-worker/internal/relayserver"
	"github.com/ignited-ops/blender-worker/internal/tunnel"
)

const token = "test-token-0123456789"

type env struct {
	t        *testing.T
	relay    *httptest.Server
	relaySrv *relayserver.Server
	renders  string
	upstream *httptest.Server
	stop     context.CancelFunc
}

func fakeFlamenco() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/api/v3/version", func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"version":"fake"}`)
	})
	// Hashes the upload without buffering it, like a Shaman file upload.
	mux.HandleFunc("/upload", func(w http.ResponseWriter, r *http.Request) {
		h := sha256.New()
		n, _ := io.Copy(h, r.Body)
		fmt.Fprintf(w, "%d %s", n, hex.EncodeToString(h.Sum(nil)))
	})
	mux.HandleFunc("/whoami", func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprintf(w, "host=%s xff=%s", r.Host, r.Header.Get("X-Forwarded-For"))
	})
	// Streams slowly; the client must see the first chunk before the last.
	mux.HandleFunc("/stream", func(w http.ResponseWriter, r *http.Request) {
		for i := 0; i < 3; i++ {
			fmt.Fprintf(w, "chunk%d\n", i)
			w.(http.Flusher).Flush()
			time.Sleep(150 * time.Millisecond)
		}
	})
	// A WebSocket-style upgrade that echoes raw bytes.
	mux.HandleFunc("/socket", func(w http.ResponseWriter, r *http.Request) {
		c, brw, err := w.(http.Hijacker).Hijack()
		if err != nil {
			return
		}
		defer c.Close()
		brw.WriteString("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
		brw.Flush()
		io.Copy(c, brw)
	})
	return mux
}

func start(t *testing.T) *env {
	t.Helper()
	e := &env{t: t, renders: t.TempDir()}
	e.upstream = httptest.NewServer(fakeFlamenco())
	e.relaySrv = relayserver.New(relayserver.Config{
		Token:     token,
		Allow:     []netip.Prefix{netip.MustParsePrefix("127.0.0.0/8"), netip.MustParsePrefix("::1/128")},
		AgentWait: 2 * time.Second,
		Logf:      func(string, ...any) {},
	})
	e.relay = httptest.NewServer(e.relaySrv)
	e.startAgent(token)
	t.Cleanup(func() {
		e.stop()
		e.relay.CloseClientConnections()
		e.relay.Close()
		e.upstream.Close()
	})
	return e
}

func (e *env) startAgent(tok string) {
	h, err := agentserver.New(agentserver.Config{FlamencoURL: e.upstream.URL, RendersDir: e.renders, Logf: func(string, ...any) {}})
	if err != nil {
		e.t.Fatal(err)
	}
	d := &tunnel.Dialer{RelayURL: e.relay.URL, Token: tok, Conns: 4, IdleMaxAge: 500 * time.Millisecond, Logf: func(string, ...any) {}}
	ctx, cancel := context.WithCancel(context.Background())
	e.stop = cancel
	go d.Run(ctx)
	srv := &http.Server{Handler: h}
	go srv.Serve(d)
	go func() { <-ctx.Done(); d.Close(); srv.Close() }()
}

func (e *env) waitAgent(want bool) {
	e.t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		if (e.relaySrv.AgentConnections() > 0) == want {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	e.t.Fatalf("agent connected=%v not reached", want)
}

func get(t *testing.T, url string) (int, string) {
	t.Helper()
	resp, err := http.Get(url)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, string(b)
}

func TestProxyBasics(t *testing.T) {
	e := start(t)
	e.waitAgent(true)
	code, body := get(t, e.relay.URL+"/whoami")
	if code != 200 || !strings.Contains(body, "xff=127.0.0.1") {
		t.Fatalf("got %d %q", code, body)
	}
	if !strings.Contains(body, "host="+strings.TrimPrefix(e.relay.URL, "http://")) {
		t.Fatalf("host header not preserved: %q", body)
	}
	code, body = get(t, e.relay.URL+"/_agent/healthz")
	if code != 200 || !strings.Contains(body, `"flamenco":"ok"`) {
		t.Fatalf("health: %d %q", code, body)
	}
}

type patternReader struct{ left int64 }

func (p *patternReader) Read(b []byte) (int, error) {
	if p.left == 0 {
		return 0, io.EOF
	}
	if int64(len(b)) > p.left {
		b = b[:p.left]
	}
	for i := range b {
		b[i] = byte((p.left - int64(i)) % 251)
	}
	p.left -= int64(len(b))
	return len(b), nil
}

func TestLargeUploadStreams(t *testing.T) {
	e := start(t)
	e.waitAgent(true)
	const size = 200 << 20
	want := sha256.New()
	io.Copy(want, &patternReader{left: size})

	req, _ := http.NewRequest(http.MethodPost, e.relay.URL+"/upload", &patternReader{left: size})
	req.ContentLength = size
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(resp.Body)
	exp := fmt.Sprintf("%d %s", size, hex.EncodeToString(want.Sum(nil)))
	if string(b) != exp {
		t.Fatalf("upload mismatch:\n got %s\nwant %s", b, exp)
	}
}

func TestConcurrentRequests(t *testing.T) {
	e := start(t)
	e.waitAgent(true)
	var wg sync.WaitGroup
	errs := make(chan string, 64)
	for i := 0; i < 40; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			resp, err := http.Post(e.relay.URL+"/upload", "application/octet-stream", &patternReader{left: 1 << 20})
			if err != nil {
				errs <- err.Error()
				return
			}
			defer resp.Body.Close()
			b, _ := io.ReadAll(resp.Body)
			if resp.StatusCode != 200 || !strings.HasPrefix(string(b), "1048576 ") {
				errs <- fmt.Sprintf("%d %s", resp.StatusCode, b)
			}
		}()
	}
	wg.Wait()
	close(errs)
	for m := range errs {
		t.Error(m)
	}
}

func TestStreamingIsNotBuffered(t *testing.T) {
	e := start(t)
	e.waitAgent(true)
	start := time.Now()
	resp, err := http.Get(e.relay.URL + "/stream")
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	line, err := bufio.NewReader(resp.Body).ReadString('\n')
	if err != nil || line != "chunk0\n" {
		t.Fatalf("first chunk: %q %v", line, err)
	}
	if d := time.Since(start); d > 250*time.Millisecond {
		t.Fatalf("first chunk took %s, response is being buffered", d)
	}
}

func TestWebSocketUpgradePassesThrough(t *testing.T) {
	e := start(t)
	e.waitAgent(true)
	c, err := net.Dial("tcp", strings.TrimPrefix(e.relay.URL, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	c.SetDeadline(time.Now().Add(5 * time.Second))
	fmt.Fprintf(c, "GET /socket HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
	br := bufio.NewReader(c)
	resp, err := http.ReadResponse(br, nil)
	if err != nil || resp.StatusCode != 101 {
		t.Fatalf("upgrade failed: %v %v", resp, err)
	}
	for _, msg := range []string{"hello", "world"} {
		fmt.Fprint(c, msg)
		buf := make([]byte, len(msg))
		if _, err := io.ReadFull(br, buf); err != nil || string(buf) != msg {
			t.Fatalf("echo %q: got %q %v", msg, buf, err)
		}
	}
}

func TestAgentDownGives502ThenRecovers(t *testing.T) {
	e := start(t)
	e.waitAgent(true)
	e.stop()
	e.waitAgent(false)
	http.DefaultTransport.(*http.Transport).CloseIdleConnections()
	code, body := get(t, e.relay.URL+"/whoami")
	if code != http.StatusBadGateway || !strings.Contains(body, "Mac Studio") {
		t.Fatalf("got %d %q", code, body)
	}
	code, _ = get(t, e.relay.URL+"/_relay/healthz")
	if code != http.StatusServiceUnavailable {
		t.Fatalf("healthz with agent down: %d", code)
	}
	e.startAgent(token)
	e.waitAgent(true)
	if code, _ := get(t, e.relay.URL+"/whoami"); code != 200 {
		t.Fatalf("after reconnect: %d", code)
	}
}

func TestIdleRotationKeepsServing(t *testing.T) {
	e := start(t)
	e.waitAgent(true)
	// IdleMaxAge is 500ms in tests: connections rotate several times here.
	for i := 0; i < 12; i++ {
		if code, _ := get(t, e.relay.URL+"/whoami"); code != 200 {
			t.Fatalf("request %d: %d", i, code)
		}
		time.Sleep(150 * time.Millisecond)
	}
	if n := e.relaySrv.AgentConnections(); n > 4 {
		t.Fatalf("dead connections accumulate in the pool: %d", n)
	}
}

func TestWrongTokenIsRejected(t *testing.T) {
	e := start(t)
	e.waitAgent(true)
	e.stop()
	e.waitAgent(false)
	e.startAgent("wrong-token-0123456789")
	time.Sleep(300 * time.Millisecond)
	if n := e.relaySrv.AgentConnections(); n != 0 {
		t.Fatalf("agent with wrong token got %d connections", n)
	}
}

func TestAllowList(t *testing.T) {
	srv := relayserver.New(relayserver.Config{
		Token: token,
		Allow: []netip.Prefix{netip.MustParsePrefix("10.9.0.0/16")},
		Logf:  func(string, ...any) {},
	})
	ts := httptest.NewServer(srv)
	defer ts.Close()
	if code, _ := get(t, ts.URL+"/"); code != http.StatusForbidden {
		t.Fatalf("loopback should be denied, got %d", code)
	}
	// The health endpoint alone is readable from the relay host itself.
	if code, _ := get(t, ts.URL+"/_relay/healthz"); code != http.StatusServiceUnavailable {
		t.Fatalf("healthz from loopback: got %d", code)
	}
	// Spoofed X-Forwarded-For must not help when the option is off.
	req, _ := http.NewRequest("GET", ts.URL+"/", nil)
	req.Header.Set("X-Forwarded-For", "10.9.1.1")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusForbidden {
		t.Fatalf("spoofed XFF accepted: %d", resp.StatusCode)
	}
}

func TestRenders(t *testing.T) {
	e := start(t)
	e.waitAgent(true)
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	dir := filepath.Join(e.renders, "alice", "shot 01")
	must(os.MkdirAll(dir, 0o755))
	must(os.WriteFile(filepath.Join(dir, "0001.png"), []byte("frame-one"), 0o644))
	must(os.WriteFile(filepath.Join(dir, "preview.mp4"), []byte("0123456789"), 0o644))
	must(os.WriteFile(filepath.Join(e.renders, ".secret"), []byte("x"), 0o644))
	outside := filepath.Join(t.TempDir(), "outside.txt")
	must(os.WriteFile(outside, []byte("outside"), 0o644))
	must(os.Symlink(outside, filepath.Join(e.renders, "link.txt")))

	base := e.relay.URL + "/_renders/"
	code, body := get(t, base+"alice/shot%2001/")
	if code != 200 || !strings.Contains(body, "0001.png") || !strings.Contains(body, "preview.mp4") {
		t.Fatalf("index: %d %q", code, body)
	}
	if code, body := get(t, base+"alice/shot%2001/0001.png"); code != 200 || body != "frame-one" {
		t.Fatalf("file: %d %q", code, body)
	}
	code, body = get(t, base+"alice/?format=text")
	if code != 200 || !strings.Contains(body, "9\tshot 01/0001.png") || !strings.Contains(body, "10\tshot 01/preview.mp4") {
		t.Fatalf("text listing: %d %q", code, body)
	}

	// Resume support.
	req, _ := http.NewRequest("GET", base+"alice/shot%2001/preview.mp4", nil)
	req.Header.Set("Range", "bytes=4-")
	resp, err := http.DefaultClient.Do(req)
	must(err)
	b, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if resp.StatusCode != http.StatusPartialContent || string(b) != "456789" {
		t.Fatalf("range: %d %q", resp.StatusCode, b)
	}

	// Zip download.
	resp, err = http.Get(base + "alice/?zip")
	must(err)
	zb, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	zr, err := zip.NewReader(bytes.NewReader(zb), int64(len(zb)))
	must(err)
	names := map[string]bool{}
	for _, f := range zr.File {
		names[f.Name] = true
	}
	if !names["alice/shot 01/0001.png"] || !names["alice/shot 01/preview.mp4"] || len(names) != 2 {
		t.Fatalf("zip contents: %v", names)
	}

	// Nothing outside the directory, nothing hidden, nothing writable.
	for _, p := range []string{".secret", "link.txt", "../", "..%2f..%2fetc/passwd", "alice/../../x"} {
		if code, _ := get(t, base+p); code != http.StatusNotFound {
			t.Errorf("%q: expected 404, got %d", p, code)
		}
	}
	req, _ = http.NewRequest(http.MethodDelete, base+"alice/shot%2001/0001.png", nil)
	resp, err = http.DefaultClient.Do(req)
	must(err)
	resp.Body.Close()
	if resp.StatusCode != http.StatusMethodNotAllowed {
		t.Fatalf("DELETE: %d", resp.StatusCode)
	}
}
