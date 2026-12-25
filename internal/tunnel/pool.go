// Package tunnel implements the reverse connection between the relay server
// and the Mac Studio agent.
//
// The agent dials the relay (never the other way round) and parks a handful of
// idle connections there. When a member request arrives, the relay claims one
// idle connection, performs a one-byte handshake to make sure the other end is
// alive, and then uses the connection as a plain HTTP/1.1 transport to the
// agent. The agent replaces every claimed connection with a fresh idle one.
//
// The connection is opened with a WebSocket-style upgrade request so that
// gateways which only pass upgraded connections let it through, but the bytes
// after the upgrade are a raw stream, not WebSocket frames.
package tunnel

import (
	"context"
	"crypto/sha1"
	"crypto/subtle"
	"encoding/base64"
	"errors"
	"net"
	"net/http"
	"strings"
	"sync"
	"time"
)

const (
	// Path is where the agent connects on the relay.
	Path = "/_tunnel"

	goByte  = 0x01 // relay -> agent: this connection is now in use
	ackByte = 0x02 // agent -> relay: ready to serve

	handshakeTimeout = 3 * time.Second
	wsGUID           = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
)

// ErrNoAgent is returned when no live agent connection is available.
var ErrNoAgent = errors.New("no agent connected")

// Pool holds the idle connections parked by the agent on the relay.
type Pool struct {
	mu     sync.Mutex
	idle   []*idleConn
	notify chan struct{}
}

type idleConn struct {
	c       net.Conn
	claimed bool
	done    chan struct{}
}

// NewPool returns an empty pool.
func NewPool() *Pool {
	return &Pool{notify: make(chan struct{}, 1)}
}

// Idle reports how many idle agent connections are parked.
func (p *Pool) Idle() int {
	p.mu.Lock()
	defer p.mu.Unlock()
	return len(p.idle)
}

// Handler accepts agent connections. token must match the bearer token sent
// by the agent.
func (p *Pool) Handler(token string) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
		if token == "" || subtle.ConstantTimeCompare([]byte(got), []byte(token)) != 1 {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		if !strings.EqualFold(r.Header.Get("Upgrade"), "websocket") {
			http.Error(w, "upgrade required", http.StatusUpgradeRequired)
			return
		}
		hj, ok := w.(http.Hijacker)
		if !ok {
			http.Error(w, "hijacking not supported", http.StatusInternalServerError)
			return
		}
		conn, brw, err := hj.Hijack()
		if err != nil {
			return
		}
		resp := "HTTP/1.1 101 Switching Protocols\r\n" +
			"Upgrade: websocket\r\n" +
			"Connection: Upgrade\r\n" +
			"Sec-WebSocket-Accept: " + acceptKey(r.Header.Get("Sec-WebSocket-Key")) + "\r\n\r\n"
		if _, err := brw.WriteString(resp); err != nil {
			conn.Close()
			return
		}
		if err := brw.Flush(); err != nil {
			conn.Close()
			return
		}
		_ = conn.SetDeadline(time.Time{})
		p.add(conn)
	})
}

func acceptKey(key string) string {
	h := sha1.Sum([]byte(key + wsGUID))
	return base64.StdEncoding.EncodeToString(h[:])
}

func (p *Pool) add(c net.Conn) {
	ic := &idleConn{c: c, done: make(chan struct{})}
	p.mu.Lock()
	p.idle = append(p.idle, ic)
	p.mu.Unlock()
	go p.watch(ic)
	select {
	case p.notify <- struct{}{}:
	default:
	}
}

// watch blocks on the idle connection. The agent sends nothing while idle, so
// a returning Read means the connection died (or was claimed, in which case
// the claimer interrupted the Read on purpose).
func (p *Pool) watch(ic *idleConn) {
	defer close(ic.done)
	var b [1]byte
	_, _ = ic.c.Read(b[:])
	p.mu.Lock()
	claimed := ic.claimed
	if !claimed {
		for i, x := range p.idle {
			if x == ic {
				p.idle = append(p.idle[:i], p.idle[i+1:]...)
				break
			}
		}
	}
	p.mu.Unlock()
	if !claimed {
		ic.c.Close()
	}
}

func (p *Pool) take() *idleConn {
	p.mu.Lock()
	defer p.mu.Unlock()
	if len(p.idle) == 0 {
		return nil
	}
	ic := p.idle[0]
	p.idle = p.idle[1:]
	ic.claimed = true
	return ic
}

// Get claims a live agent connection, waiting until ctx is done if none is
// parked right now.
func (p *Pool) Get(ctx context.Context) (net.Conn, error) {
	for {
		ic := p.take()
		if ic == nil {
			select {
			case <-p.notify:
				continue
			case <-time.After(200 * time.Millisecond):
				continue
			case <-ctx.Done():
				return nil, ErrNoAgent
			}
		}
		// Stop the watcher before using the connection ourselves.
		_ = ic.c.SetReadDeadline(time.Now())
		<-ic.done
		if err := activate(ic.c); err != nil {
			ic.c.Close()
			continue
		}
		return ic.c, nil
	}
}

func activate(c net.Conn) error {
	_ = c.SetDeadline(time.Now().Add(handshakeTimeout))
	if _, err := c.Write([]byte{goByte}); err != nil {
		return err
	}
	var b [1]byte
	if _, err := c.Read(b[:]); err != nil {
		return err
	}
	if b[0] != ackByte {
		return errors.New("tunnel: bad handshake")
	}
	return c.SetDeadline(time.Time{})
}
