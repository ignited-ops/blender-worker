package tunnel

import (
	"bufio"
	"context"
	"crypto/rand"
	"crypto/tls"
	"encoding/base64"
	"errors"
	"fmt"
	"log"
	mrand "math/rand"
	"net"
	"net/http"
	"net/url"
	"sync"
	"sync/atomic"
	"time"
)

// Dialer keeps a fixed number of idle connections parked on the relay and
// hands each one to Accept once the relay claims it. It implements
// net.Listener, so an http.Server can serve directly on it.
type Dialer struct {
	RelayURL string // http(s)://host[:port]
	Token    string
	Name     string // shown in relay logs
	Conns    int    // idle connections to keep parked (default 8)
	// IdleMaxAge is how long an idle connection is kept before it is replaced.
	// Rotating protects against firewalls that silently drop quiet connections.
	IdleMaxAge time.Duration
	TLSConfig  *tls.Config
	Logf       func(format string, args ...any)

	once     sync.Once
	accept   chan net.Conn
	closed   chan struct{}
	parked   atomic.Int32
	lastErrM sync.Mutex
	lastErr  string
}

func (d *Dialer) init() {
	d.once.Do(func() {
		d.accept = make(chan net.Conn)
		d.closed = make(chan struct{})
		if d.Conns <= 0 {
			d.Conns = 8
		}
		if d.IdleMaxAge <= 0 {
			d.IdleMaxAge = 90 * time.Second
		}
		if d.Logf == nil {
			d.Logf = log.Printf
		}
	})
}

// Parked reports how many idle connections are currently parked on the relay.
func (d *Dialer) Parked() int { d.init(); return int(d.parked.Load()) }

// Run maintains the idle connections until ctx is done.
func (d *Dialer) Run(ctx context.Context) {
	d.init()
	var wg sync.WaitGroup
	for i := 0; i < d.Conns; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			d.slot(ctx)
		}()
	}
	wg.Wait()
}

func (d *Dialer) slot(ctx context.Context) {
	backoff := time.Second
	for ctx.Err() == nil {
		c, err := d.dial(ctx)
		if err != nil {
			d.reportErr(err)
			select {
			case <-time.After(backoff + time.Duration(mrand.Int63n(int64(backoff/2)+1))):
			case <-ctx.Done():
				return
			}
			if backoff < 30*time.Second {
				backoff *= 2
			}
			continue
		}
		backoff = time.Second
		d.reportErr(nil)
		if d.park(ctx, c) {
			select {
			case d.accept <- c:
			case <-ctx.Done():
				c.Close()
				return
			case <-d.closed:
				c.Close()
				return
			}
		}
	}
}

// park waits for the relay to claim the connection. It returns false when the
// connection should be discarded and replaced.
func (d *Dialer) park(ctx context.Context, c net.Conn) bool {
	d.parked.Add(1)
	defer d.parked.Add(-1)
	stop := context.AfterFunc(ctx, func() { c.Close() })
	defer stop()

	age := d.IdleMaxAge + time.Duration(mrand.Int63n(int64(d.IdleMaxAge/4)+1))
	_ = c.SetReadDeadline(time.Now().Add(age))
	var b [1]byte
	if _, err := c.Read(b[:]); err != nil || b[0] != goByte {
		c.Close()
		return false
	}
	_ = c.SetDeadline(time.Now().Add(handshakeTimeout))
	if _, err := c.Write([]byte{ackByte}); err != nil {
		c.Close()
		return false
	}
	_ = c.SetDeadline(time.Time{})
	return true
}

func (d *Dialer) reportErr(err error) {
	msg := ""
	if err != nil {
		msg = err.Error()
	}
	d.lastErrM.Lock()
	changed := msg != d.lastErr
	wasErr := d.lastErr != ""
	d.lastErr = msg
	d.lastErrM.Unlock()
	if !changed {
		return
	}
	if err != nil {
		d.Logf("tunnel: cannot reach relay %s: %v (retrying)", d.RelayURL, err)
	} else if wasErr {
		d.Logf("tunnel: connected to relay %s again", d.RelayURL)
	}
}

func (d *Dialer) dial(ctx context.Context) (net.Conn, error) {
	u, err := url.Parse(d.RelayURL)
	if err != nil {
		return nil, err
	}
	if u.Scheme != "http" && u.Scheme != "https" {
		return nil, fmt.Errorf("relay url must start with http:// or https://, got %q", d.RelayURL)
	}
	host := u.Host
	if u.Port() == "" {
		if u.Scheme == "https" {
			host = net.JoinHostPort(u.Hostname(), "443")
		} else {
			host = net.JoinHostPort(u.Hostname(), "80")
		}
	}
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	nd := &net.Dialer{KeepAlive: 15 * time.Second}
	c, err := nd.DialContext(ctx, "tcp", host)
	if err != nil {
		return nil, err
	}
	if u.Scheme == "https" {
		cfg := &tls.Config{}
		if d.TLSConfig != nil {
			cfg = d.TLSConfig.Clone()
		}
		if cfg.ServerName == "" {
			cfg.ServerName = u.Hostname()
		}
		cfg.NextProtos = []string{"http/1.1"}
		tc := tls.Client(c, cfg)
		if err := tc.HandshakeContext(ctx); err != nil {
			c.Close()
			return nil, err
		}
		c = tc
	}
	if dl, ok := ctx.Deadline(); ok {
		_ = c.SetDeadline(dl)
	}

	var keyBytes [16]byte
	_, _ = rand.Read(keyBytes[:])
	req := "GET " + Path + " HTTP/1.1\r\n" +
		"Host: " + u.Host + "\r\n" +
		"Upgrade: websocket\r\n" +
		"Connection: Upgrade\r\n" +
		"Sec-WebSocket-Version: 13\r\n" +
		"Sec-WebSocket-Key: " + base64.StdEncoding.EncodeToString(keyBytes[:]) + "\r\n" +
		"Authorization: Bearer " + d.Token + "\r\n" +
		"X-Agent-Name: " + d.Name + "\r\n\r\n"
	if _, err := c.Write([]byte(req)); err != nil {
		c.Close()
		return nil, err
	}
	br := bufio.NewReader(c)
	resp, err := http.ReadResponse(br, &http.Request{Method: http.MethodGet})
	if err != nil {
		c.Close()
		return nil, err
	}
	if resp.StatusCode != http.StatusSwitchingProtocols {
		c.Close()
		switch resp.StatusCode {
		case http.StatusUnauthorized:
			return nil, errors.New("relay rejected the token (401)")
		default:
			return nil, fmt.Errorf("relay answered %s instead of upgrading", resp.Status)
		}
	}
	_ = c.SetDeadline(time.Time{})
	return &bufConn{Conn: c, r: br}, nil
}

// bufConn reads through the bufio.Reader used for the upgrade response, so
// bytes the relay sent right after the response are not lost.
type bufConn struct {
	net.Conn
	r *bufio.Reader
}

func (b *bufConn) Read(p []byte) (int, error) { return b.r.Read(p) }

// Accept implements net.Listener.
func (d *Dialer) Accept() (net.Conn, error) {
	d.init()
	select {
	case c := <-d.accept:
		return c, nil
	case <-d.closed:
		return nil, net.ErrClosed
	}
}

// Close implements net.Listener.
func (d *Dialer) Close() error {
	d.init()
	select {
	case <-d.closed:
	default:
		close(d.closed)
	}
	return nil
}

// Addr implements net.Listener.
func (d *Dialer) Addr() net.Addr { return tunnelAddr(d.RelayURL) }

type tunnelAddr string

func (a tunnelAddr) Network() string { return "tunnel" }
func (a tunnelAddr) String() string  { return string(a) }
