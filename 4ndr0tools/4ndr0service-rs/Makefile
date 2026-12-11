# File: Makefile
# Description: Ergonomic build, test, and enterprise install/uninstall targets for 4ndr0service-rs.
# Delegates installation and Scorch Protocol teardown to ./install.sh (single source of truth).

.PHONY: help build test check fmt clippy install install-dry uninstall clean

BIN_NAME    := 4ndr0service-rs
CARGO       := cargo
INSTALL_SH  := ./install.sh
BIN_DIR          ?=
XDG_CACHE_HOME   ?= $(HOME)/.cache
CARGO_TARGET_DIR ?= $(XDG_CACHE_HOME)/4ndr0service-rs/target
export CARGO_TARGET_DIR
INSTALL_ARGS := $(if $(BIN_DIR),--bin-dir "$(BIN_DIR)",)

help:
	@printf "4ndr0service-rs targets:\n"
	@printf "  make build        Compile optimized release binary\n"
	@printf "  make test         Run all workspace and ndr0libs unit tests\n"
	@printf "  make check        Run cargo fmt --check, clippy -D warnings, and tests\n"
	@printf "  make install      Build and atomically install via install.sh (set BIN_DIR=... to override)\n"
	@printf "  make install-dry  Simulate full install via install.sh --dry-run\n"
	@printf "  make uninstall    Scorch Protocol teardown via install.sh --uninstall\n"
	@printf "  make clean        Remove Cargo build artifacts\n"

build:
	$(CARGO) build --release --bin $(BIN_NAME)

fmt:
	$(CARGO) fmt --all -- --check

clippy:
	$(CARGO) clippy --all-targets -- -D warnings

test:
	$(CARGO) test --manifest-path ../4ndr0libs/4ndr0libs-rs/Cargo.toml
	$(CARGO) test --workspace

check: fmt clippy test

install:
	$(INSTALL_SH) --yes $(INSTALL_ARGS)

install-dry:
	$(INSTALL_SH) --dry-run --yes $(INSTALL_ARGS)

uninstall:
	$(INSTALL_SH) --uninstall --yes $(INSTALL_ARGS)

clean:
	$(CARGO) clean
