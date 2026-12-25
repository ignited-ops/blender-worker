// Package relayserver is the HTTP side of the relay: it accepts the agent's
// tunnel connections and forwards member requests through them.
package relayserver

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/netip"
	"net/url"
	"strings"
	"time"

	"github.com/ignited-ops/blender-worker/internal/tunnel"
)

// Config configures the relay handler.
type Config struct {
	// Token the agent must present.
	Token string
	// Allow lists the networks members may connect from. Empty means nobody.
	Allow []netip.Prefix
	// TrustForwardedFor makes the relay take the client address from the last
	// X-Forwarded-For entry. Only enable it behind a gateway you control.
	TrustForwardedFor bool
	// AgentWait is how long a request waits for an agent connection.
	AgentWait time.Duration
	Logf      func(format string, args ...any)
}

// Server is the relay HTTP handler.
type Server struct {
	cfg   Config
	pool  *tunnel.Pool
	proxy *httputil.ReverseProxy
	mux   *http.ServeMux
}

// ParseAllow parses a comma separated list of CIDRs or single addresses.
func ParseAllow(s string) ([]netip.Prefix, error) {
	var out []netip.Prefix
	for _, part := range strings.Split(s, ",") {
		part = strings.TrimSpace(part)
		if part == "" {
			continue
		}
		if p, err := netip.ParsePrefix(part); err == nil {
			out = append(out, p.Masked())
			continue
		}
		a, err := netip.ParseAddr(part)
		if err != nil {
			return nil, fmt.Errorf("invalid network %q", part)
		}
		out = append(out, netip.PrefixFrom(a, a.BitLen()))
	}
	return out, nil
}

// New builds the relay handler.
func New(cfg Config) *Server {
	if cfg.AgentWait <= 0 {
		cfg.AgentWait = 5 * time.Second
	}
	if cfg.Logf == nil {
		cfg.Logf = log.Printf
	}
	s := &Server{cfg: cfg, pool: tunnel.NewPool(), mux: http.NewServeMux()}

	target := &url.URL{Scheme: "http", Host: "mac-studio.tunnel"}
	s.proxy = &httputil.ReverseProxy{
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(target)
			pr.Out.Host = pr.In.Host
			pr.Out.Header.Del("X-Forwarded-For")
			pr.SetXForwarded()
		},
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				ctx, cancel := context.WithTimeout(ctx, cfg.AgentWait)
				defer cancel()
				return s.pool.Get(ctx)
			},
			MaxIdleConns:        64,
			MaxIdleConnsPerHost: 64,
			// Must stay below the agent's idle timeout so the relay is the one
			// that retires quiet connections.
			IdleConnTimeout:    60 * time.Second,
			DisableCompression: true,
		},
		FlushInterval: -1,
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			if r.Context().Err() != nil {
				return // client went away
			}
			cfg.Logf("relay: %s %s failed: %v", r.Method, r.URL.Path, err)
			w.Header().Set("Content-Type", "text/plain; charset=utf-8")
			w.WriteHeader(http.StatusBadGateway)
			fmt.Fprintln(w, "渲染机（Mac Studio）当前没有连接到中转服务器，或者处理请求时连接中断。")
			fmt.Fprintln(w, "请确认 Mac Studio 已开机并且 agent 服务在运行，然后重试。")
		},
	}

	s.mux.Handle(tunnel.Path, s.pool.Handler(cfg.Token))
	s.mux.HandleFunc("/_relay/healthz", s.health)
	s.mux.Handle("/", s.proxy)
	return s
}

// AgentConnections reports how many idle agent connections are parked.
func (s *Server) AgentConnections() int { return s.pool.Idle() }

func (s *Server) health(w http.ResponseWriter, r *http.Request) {
	n := s.pool.Idle()
	w.Header().Set("Content-Type", "application/json")
	if n == 0 {
		w.WriteHeader(http.StatusServiceUnavailable)
	}
	_ = json.NewEncoder(w).Encode(map[string]any{
		"agent_connected":        n > 0,
		"idle_agent_connections": n,
	})
}

func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	start := time.Now()
	client := s.clientAddr(r)
	lw := &logWriter{ResponseWriter: w}

	switch {
	case r.URL.Path == tunnel.Path:
		// Agent connections authenticate with the token, not the allow list.
		s.mux.ServeHTTP(lw, r)
	case r.URL.Path == "/_relay/healthz" && client.IsLoopback():
		// Lets the administrator check the tunnel from the relay host itself.
		s.mux.ServeHTTP(lw, r)
	case !s.allowed(client):
		http.Error(lw, "forbidden: your network is not allowed to use this relay", http.StatusForbidden)
	default:
		s.mux.ServeHTTP(lw, r)
	}

	if r.URL.Path == "/_relay/healthz" || lw.hijacked {
		return
	}
	s.cfg.Logf("%s %s %s -> %d %dB %s", client, r.Method, r.URL.Path, lw.status(), lw.bytes, time.Since(start).Round(time.Millisecond))
}

func (s *Server) clientAddr(r *http.Request) netip.Addr {
	if s.cfg.TrustForwardedFor {
		if xff := r.Header.Get("X-Forwarded-For"); xff != "" {
			parts := strings.Split(xff, ",")
			if a, err := netip.ParseAddr(strings.TrimSpace(parts[len(parts)-1])); err == nil {
				return a.Unmap()
			}
		}
	}
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		host = r.RemoteAddr
	}
	a, _ := netip.ParseAddr(host)
	return a.Unmap()
}

func (s *Server) allowed(a netip.Addr) bool {
	if !a.IsValid() {
		return false
	}
	for _, p := range s.cfg.Allow {
		if p.Contains(a) {
			return true
		}
	}
	return false
}

type logWriter struct {
	http.ResponseWriter
	code     int
	bytes    int64
	hijacked bool
}

func (l *logWriter) WriteHeader(code int) {
	if l.code == 0 {
		l.code = code
	}
	l.ResponseWriter.WriteHeader(code)
}

func (l *logWriter) Write(p []byte) (int, error) {
	if l.code == 0 {
		l.code = http.StatusOK
	}
	n, err := l.ResponseWriter.Write(p)
	l.bytes += int64(n)
	return n, err
}

func (l *logWriter) status() int {
	if l.code == 0 {
		return http.StatusOK
	}
	return l.code
}

// Unwrap lets http.ResponseController reach Flush and Hijack on the
// underlying writer, which the reverse proxy needs for streaming and
// WebSocket upgrades.
func (l *logWriter) Unwrap() http.ResponseWriter { return l.ResponseWriter }

// Hijack is needed by the tunnel handler, which type-asserts http.Hijacker.
func (l *logWriter) Hijack() (net.Conn, *bufio.ReadWriter, error) {
	hj, ok := l.ResponseWriter.(http.Hijacker)
	if !ok {
		return nil, nil, http.ErrNotSupported
	}
	l.hijacked = true
	return hj.Hijack()
}
