// Package agentserver is what the Mac Studio agent serves over the tunnel:
// the Flamenco Manager on localhost and the read-only render output browser.
// Nothing else on the machine is reachable through the tunnel.
package agentserver

import (
	"encoding/json"
	"fmt"
	"log"
	"net/http"
	"net/http/httputil"
	"net/url"

	"github.com/ignited-ops/blender-worker/internal/renders"
)

// Config configures the agent handler.
type Config struct {
	FlamencoURL string // e.g. http://127.0.0.1:8080
	RendersDir  string
	// BlenderVersion is reported by the health endpoint so members can check
	// that their Blender matches the render machine's.
	BlenderVersion string
	Logf           func(format string, args ...any)
}

// New builds the handler served over the tunnel.
func New(cfg Config) (http.Handler, error) {
	if cfg.Logf == nil {
		cfg.Logf = log.Printf
	}
	target, err := url.Parse(cfg.FlamencoURL)
	if err != nil || target.Host == "" {
		return nil, fmt.Errorf("invalid Flamenco URL %q", cfg.FlamencoURL)
	}
	rh, err := renders.New(cfg.RendersDir)
	if err != nil {
		return nil, fmt.Errorf("renders directory: %w", err)
	}

	proxy := &httputil.ReverseProxy{
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(target)
			pr.Out.Host = pr.In.Host
			// Keep the X-Forwarded-* headers set by the relay.
			for _, h := range []string{"X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto"} {
				if v := pr.In.Header.Values(h); len(v) > 0 {
					pr.Out.Header[h] = v
				}
			}
		},
		FlushInterval: -1,
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			if r.Context().Err() != nil {
				return
			}
			cfg.Logf("agent: %s %s failed: %v", r.Method, r.URL.Path, err)
			w.Header().Set("Content-Type", "text/plain; charset=utf-8")
			w.WriteHeader(http.StatusBadGateway)
			fmt.Fprintln(w, "Mac Studio 已连接，但上面的 Flamenco Manager 没有响应。")
			fmt.Fprintln(w, "请管理员在 Mac Studio 上运行 scripts/doctor.sh studio 检查。")
		},
	}

	mux := http.NewServeMux()
	mux.Handle(renders.Prefix, rh)
	mux.HandleFunc("/_agent/healthz", func(w http.ResponseWriter, r *http.Request) {
		st := map[string]any{"agent": "ok", "flamenco": "ok", "blender": cfg.BlenderVersion}
		code := http.StatusOK
		resp, err := http.Get(target.String() + "/api/v3/version")
		if err != nil {
			st["flamenco"] = err.Error()
			code = http.StatusServiceUnavailable
		} else {
			resp.Body.Close()
			if resp.StatusCode != http.StatusOK {
				st["flamenco"] = resp.Status
				code = http.StatusServiceUnavailable
			}
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(code)
		_ = json.NewEncoder(w).Encode(st)
	})
	mux.Handle("/", proxy)
	return mux, nil
}
