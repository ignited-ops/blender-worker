// Command relay runs on the relay server. It accepts the Mac Studio agent's
// outbound connections and forwards member requests through them.
package main

import (
	"crypto/tls"
	"flag"
	"fmt"
	"log"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/ignited-ops/blender-worker/internal/relayserver"
)

func envOr(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}

func main() {
	listen := flag.String("listen", envOr("RELAY_LISTEN", ":8080"), "address to listen on")
	tokenFile := flag.String("token-file", envOr("RELAY_TOKEN_FILE", ""), "file holding the agent token (or set RELAY_TOKEN)")
	allow := flag.String("allow", envOr("RELAY_ALLOW", ""), "comma separated networks members may connect from, e.g. 10.20.0.0/16,10.30.5.7")
	trustXFF := flag.Bool("trust-forwarded-for", envOr("RELAY_TRUST_FORWARDED_FOR", "") == "1", "take the client address from X-Forwarded-For (only behind a gateway you control)")
	cert := flag.String("tls-cert", envOr("RELAY_TLS_CERT", ""), "TLS certificate file (optional)")
	key := flag.String("tls-key", envOr("RELAY_TLS_KEY", ""), "TLS key file (optional)")
	flag.Parse()

	token := strings.TrimSpace(os.Getenv("RELAY_TOKEN"))
	if *tokenFile != "" {
		b, err := os.ReadFile(*tokenFile)
		if err != nil {
			log.Fatalf("read token file: %v", err)
		}
		token = strings.TrimSpace(string(b))
	}
	if len(token) < 16 {
		log.Fatal("an agent token of at least 16 characters is required: set RELAY_TOKEN or --token-file")
	}
	nets, err := relayserver.ParseAllow(*allow)
	if err != nil {
		log.Fatalf("--allow: %v", err)
	}
	if len(nets) == 0 {
		log.Fatal("--allow (or RELAY_ALLOW) is required: list the networks members connect from. " +
			"Flamenco has no login, so everyone who can reach this port can run code on the render machine.")
	}

	srv := &http.Server{
		Addr: *listen,
		Handler: relayserver.New(relayserver.Config{
			Token:             token,
			Allow:             nets,
			TrustForwardedFor: *trustXFF,
		}),
		ReadHeaderTimeout: 15 * time.Second,
		// No read/write timeouts: project uploads and frame downloads are
		// large and long-running.
		// The tunnel needs connection hijacking, which HTTP/2 does not offer.
		TLSNextProto: map[string]func(*http.Server, *tls.Conn, http.Handler){},
	}
	log.Printf("relay listening on %s, members allowed from %s", *listen, fmt.Sprint(nets))
	if *cert != "" || *key != "" {
		log.Fatal(srv.ListenAndServeTLS(*cert, *key))
	}
	log.Fatal(srv.ListenAndServe())
}
