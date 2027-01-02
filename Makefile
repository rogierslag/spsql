.PHONY: all go rust test test-local
all: go rust

go:
	mkdir -p bin
	cd go && go build -trimpath -o ../bin/spsql-go .

rust:
	mkdir -p bin
	cd rust && cargo build --locked --release
	cp "$${CARGO_TARGET_DIR:-rust/target}/release/spsql-rust" bin/

test: all
	bash tests/endpoints.sh

test-local: all
	bash tests/test.sh
