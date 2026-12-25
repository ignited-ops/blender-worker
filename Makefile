.PHONY: build dist test clean

build:
	go build -o bin/relay ./cmd/relay
	go build -o bin/agent ./cmd/agent

# Binaries for the real machines: the relay server (Linux) and the Mac Studio.
dist:
	GOOS=linux  GOARCH=amd64 CGO_ENABLED=0 go build -trimpath -o dist/relay-linux-amd64  ./cmd/relay
	GOOS=linux  GOARCH=arm64 CGO_ENABLED=0 go build -trimpath -o dist/relay-linux-arm64  ./cmd/relay
	GOOS=darwin GOARCH=arm64 CGO_ENABLED=0 go build -trimpath -o dist/agent-darwin-arm64 ./cmd/agent

test:
	go vet ./...
	go test ./... -count=1 -race

clean:
	rm -rf bin dist
